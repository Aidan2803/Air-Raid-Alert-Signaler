import asyncio
import contextlib
import logging
import os
from collections import OrderedDict
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import aiohttp

from config import Config
from notifier import (
    Notification,
    Notifier,
    PushoverError,
    PushoverNotifier,
    PushoverTransientError,
)
from official_messages import (
    OfficialMessage,
    OfficialMessageSource,
    TelethonMessageSource,
    classify_ballistic_message,
    create_telegram_client,
)

logger = logging.getLogger(__name__)
OUTAGE_NOTIFICATION_THRESHOLD_SECONDS = 300
MAX_RECONNECT_DELAY_SECONDS = 60
MAX_NOTIFICATION_ATTEMPTS = 4
MAX_RECENT_MESSAGES = 2048


def _required_environment_variable(name: str) -> str:
    value = os.environ.get(name)
    if value is None or not value.strip():
        raise ValueError(f"Required environment variable {name} is not set")
    return value.strip()


def _telegram_message_source(
    on_connected: Callable[[], None] | None = None,
) -> TelethonMessageSource:
    api_id_value = _required_environment_variable("TELEGRAM_API_ID")
    try:
        api_id = int(api_id_value)
    except ValueError:
        raise ValueError("TELEGRAM_API_ID must be an integer") from None
    if api_id <= 0:
        raise ValueError("TELEGRAM_API_ID must be positive")

    api_hash = _required_environment_variable("TELEGRAM_API_HASH")
    session_path = os.environ.get("TELEGRAM_SESSION", "telegram_session").strip()
    if not session_path:
        raise ValueError("TELEGRAM_SESSION must be a non-empty path")

    client = create_telegram_client(session_path, api_id, api_hash)
    return TelethonMessageSource(client, on_connected)


class _RecentMessages:
    def __init__(self) -> None:
        self._keys: OrderedDict[tuple[str, str], None] = OrderedDict()

    def add_if_new(self, message: OfficialMessage) -> bool:
        message_key = (
            str(message.message_id)
            if message.message_id is not None
            else f"{message.timestamp.isoformat()}:{message.text}"
        )
        key = (message.source, message_key)
        if key in self._keys:
            return False

        self._keys[key] = None
        if len(self._keys) > MAX_RECENT_MESSAGES:
            self._keys.popitem(last=False)
        return True


async def send_notification_with_retry(
    notifier: Notifier,
    notification: Notification,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    for attempt in range(MAX_NOTIFICATION_ATTEMPTS):
        try:
            await notifier.send(notification)
            return
        except (PushoverTransientError, aiohttp.ClientError, asyncio.TimeoutError) as error:
            if attempt + 1 == MAX_NOTIFICATION_ATTEMPTS:
                raise
            delay = min(2**attempt, 8)
            logger.warning(
                "Pushover request failed; retry %d/%d in %d seconds (%s)",
                attempt + 1,
                MAX_NOTIFICATION_ATTEMPTS,
                delay,
                type(error).__name__,
            )
            await sleep(delay)


async def _next_message_or_shutdown(
    stream: AsyncGenerator[OfficialMessage, None],
    shutdown_event: asyncio.Event,
) -> OfficialMessage | None:
    message_task = asyncio.create_task(anext(stream))
    shutdown_task = asyncio.create_task(shutdown_event.wait())
    done, _ = await asyncio.wait(
        (message_task, shutdown_task),
        return_when=asyncio.FIRST_COMPLETED,
    )

    if shutdown_task in done:
        message_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
            await message_task
        return None

    shutdown_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await shutdown_task
    return message_task.result()


async def forward_supplementary_messages(
    config: Config,
    source: OfficialMessageSource,
    notifier: Notifier,
    shutdown_event: asyncio.Event | None = None,
    recent_messages: _RecentMessages | None = None,
) -> None:
    stream = source.stream(config.official_channels)
    if recent_messages is None:
        recent_messages = _RecentMessages()
    try:
        while shutdown_event is None or not shutdown_event.is_set():
            try:
                if shutdown_event is None:
                    message = await anext(stream)
                else:
                    message = await _next_message_or_shutdown(stream, shutdown_event)
            except StopAsyncIteration:
                return
            if message is None:
                return
            classification = classify_ballistic_message(message.text)
            if classification == "none":
                continue

            if not recent_messages.add_if_new(message):
                continue

            timestamp = message.timestamp.astimezone(ZoneInfo("Europe/Kyiv"))
            if classification == "dismiss":
                title = f"Dismiss — {config.city}"
                event = "Dismiss: Ballistic threat"
                logger.info("Ballistic dismissal matched message from %s", message.source)
            else:
                title = f"Ballistic! — {config.city}"
                event = "Ballistic!"
                logger.info("Ballistic keyword matched message from %s", message.source)

            notification = Notification(
                title=title,
                message=(
                    f"City: {config.city}\n"
                    f"Event: {event}\n"
                    f"Time: {timestamp.isoformat()}\n"
                    f"Source: {message.source}\n\n"
                    f"{message.text}"
                ),
                sound=config.notification_sound,
            )
            try:
                await send_notification_with_retry(notifier, notification)
                logger.info("Pushover notification sent for message from %s", message.source)
            except (PushoverError, aiohttp.ClientError, asyncio.TimeoutError) as error:
                logger.error("Pushover delivery failed: %s", error)
    finally:
        await stream.aclose()


def _outage_notification(config: Config) -> Notification:
    timestamp = datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Kyiv"))
    return Notification(
        title=f"Telegram connection lost — {config.city}",
        message=(
            f"City: {config.city}\n"
            "Event: Official Telegram source unavailable\n"
            f"Time: {timestamp.isoformat()}"
        ),
        sound=config.notification_sound,
    )


async def _wait_before_reconnect(
    shutdown_event: asyncio.Event,
    delay: float,
) -> None:
    try:
        await asyncio.wait_for(shutdown_event.wait(), timeout=delay)
    except asyncio.TimeoutError:
        pass


async def supervise_message_source(
    config: Config,
    source_factory: Callable[[Callable[[], None]], OfficialMessageSource],
    notifier: Notifier,
    shutdown_event: asyncio.Event,
    outage_threshold: float = OUTAGE_NOTIFICATION_THRESHOLD_SECONDS,
) -> None:
    loop = asyncio.get_running_loop()
    recent_messages = _RecentMessages()
    outage_started: float | None = None
    outage_notification_attempted = False
    reconnect_delay = 1.0

    def source_connected() -> None:
        nonlocal outage_started, outage_notification_attempted, reconnect_delay
        outage_started = None
        outage_notification_attempted = False
        reconnect_delay = 1.0

    while not shutdown_event.is_set():
        source = source_factory(source_connected)
        try:
            await forward_supplementary_messages(
                config,
                source,
                notifier,
                shutdown_event,
                recent_messages,
            )
            if shutdown_event.is_set():
                return
            raise ConnectionError("Telegram message stream stopped")
        except (OSError, asyncio.TimeoutError) as error:
            logger.warning("Telegram source interrupted: %s", error)
            if outage_started is None:
                outage_started = loop.time()

            outage_duration = loop.time() - outage_started
            if (
                outage_duration >= outage_threshold
                and not outage_notification_attempted
            ):
                outage_notification_attempted = True
                try:
                    await send_notification_with_retry(
                        notifier, _outage_notification(config)
                    )
                except (
                    PushoverError,
                    aiohttp.ClientError,
                    asyncio.TimeoutError,
                ) as notification_error:
                    logger.error(
                        "Could not notify about Telegram outage: %s",
                        notification_error,
                    )

            await _wait_before_reconnect(shutdown_event, reconnect_delay)
            reconnect_delay = min(reconnect_delay * 2, MAX_RECONNECT_DELAY_SECONDS)


async def run_service(
    config: Config,
    shutdown_event: asyncio.Event,
) -> None:
    if not config.official_channels:
        logger.warning(
            "No official Telegram channels configured; no warnings will be received"
        )
        await shutdown_event.wait()
        return

    user_key = _required_environment_variable("PUSHOVER_USER_KEY")
    api_token = _required_environment_variable("PUSHOVER_API_TOKEN")

    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        notifier = PushoverNotifier(session, user_key, api_token)
        await supervise_message_source(
            config,
            _telegram_message_source,
            notifier,
            shutdown_event,
        )
