import asyncio
import contextlib
import logging
import os
from collections import OrderedDict
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp

from alerts_api import (
    AlertLevelState,
    AlertsApiError,
    AlertsInUaClient,
    refresh_alert_level,
)
from config import Config
from control_bot import load_control_bot_config, poll_control_bot
from notifier import (
    Notification,
    Notifier,
    PushoverError,
    PushoverNotifier,
    PushoverTransientError,
)
from monitoring_state import MonitoringState
from official_messages import (
    OfficialMessage,
    OfficialMessageSource,
    TelethonMessageSource,
    classify_ballistic_message,
    create_telegram_client,
    should_notify_supplementary,
)

logger = logging.getLogger(__name__)
OUTAGE_NOTIFICATION_THRESHOLD_SECONDS = 300
MAX_RECONNECT_DELAY_SECONDS = 60
MAX_NOTIFICATION_ATTEMPTS = 4
MAX_RECENT_MESSAGES = 2048
ALERT_LEVEL_REFRESH_INTERVAL_SECONDS = 10.0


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
    delivery_allowed: Callable[[], bool] | None = None,
) -> bool:
    for attempt in range(MAX_NOTIFICATION_ATTEMPTS):
        if delivery_allowed is not None and not delivery_allowed():
            logger.info("Notification retry suppressed by runtime state")
            return False
        try:
            await notifier.send(notification)
            return True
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
    return False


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
    alert_level_state: AlertLevelState | None = None,
    monitoring_state: MonitoringState | None = None,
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
            if not recent_messages.add_if_new(message):
                continue
            if (
                monitoring_state is not None
                and not monitoring_state.notifications_enabled
            ):
                logger.info(
                    "Notification suppressed because monitoring is %s",
                    monitoring_state.effective_state.value,
                )
                continue
            classification = classify_ballistic_message(
                message.text, config.keywords_red
            )
            if (
                classification == "none"
                and alert_level_state is not None
                and alert_level_state.level == "yellow"
                and should_notify_supplementary(message, config.keywords_yellow)
            ):
                classification = "shahed"
            if classification == "none":
                continue

            timestamp = message.timestamp.astimezone(ZoneInfo("Europe/Kyiv"))
            if classification == "dismiss":
                title = f"Dismiss — {config.city}"
                event = "Dismiss: Ballistic threat"
                logger.info("Ballistic dismissal matched message from %s", message.source)
            elif classification == "shahed":
                title = "Shahed"
                event = "Shahed"
                logger.info("Yellow-alert keyword matched message from %s", message.source)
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
                sent = await send_notification_with_retry(
                    notifier,
                    notification,
                    delivery_allowed=(
                        lambda: monitoring_state.notifications_enabled
                        if monitoring_state is not None
                        else True
                    ),
                )
                if sent:
                    logger.info(
                        "Pushover notification sent for message from %s",
                        message.source,
                    )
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
    alert_level_state: AlertLevelState | None = None,
    monitoring_state: MonitoringState | None = None,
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
                alert_level_state,
                monitoring_state,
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
                if (
                    monitoring_state is not None
                    and monitoring_state.effective_state.value == "paused"
                ):
                    logger.info(
                        "Telegram outage notification suppressed because monitoring is paused"
                    )
                    await _wait_before_reconnect(shutdown_event, reconnect_delay)
                    reconnect_delay = min(
                        reconnect_delay * 2, MAX_RECONNECT_DELAY_SECONDS
                    )
                    continue
                try:
                    sent = await send_notification_with_retry(
                        notifier,
                        _outage_notification(config),
                        delivery_allowed=(
                            lambda: monitoring_state is None
                            or monitoring_state.effective_state.value != "paused"
                        ),
                    )
                    if not sent:
                        logger.info(
                            "Telegram outage notification suppressed by runtime state"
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


async def monitor_alert_level(
    client: AlertsInUaClient,
    city: str,
    state: AlertLevelState,
    shutdown_event: asyncio.Event,
    refresh_interval: float = ALERT_LEVEL_REFRESH_INTERVAL_SECONDS,
    refresh_immediately: bool = True,
) -> None:
    first_refresh = True
    while not shutdown_event.is_set():
        if refresh_immediately or not first_refresh:
            try:
                await refresh_alert_level(client, city, state)
            except (AlertsApiError, aiohttp.ClientError, asyncio.TimeoutError) as error:
                state.level = None
                logger.warning("alerts.in.ua update failed: %s", error)
        first_refresh = False

        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=refresh_interval)
            return
        except asyncio.TimeoutError:
            pass


async def run_service(
    config: Config,
    shutdown_event: asyncio.Event,
    test_level: str | None = None,
) -> None:
    state_path = Path(
        os.environ.get("MONITORING_STATE_FILE", "monitoring_state.json").strip()
        or "monitoring_state.json"
    )
    monitoring_state = MonitoringState(state_path)

    bot_task: asyncio.Task[None] | None = None
    try:
        bot_config = load_control_bot_config()
        bot_task = asyncio.create_task(
            poll_control_bot(bot_config, monitoring_state, shutdown_event),
            name="telegram-control-bot",
        )
    except ValueError as error:
        logger.warning("Telegram control bot disabled: %s", error)

    if not config.official_channels:
        logger.warning(
            "No official Telegram channels configured; no warnings will be received"
        )
        try:
            await shutdown_event.wait()
        finally:
            if bot_task is not None:
                bot_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bot_task
        return

    user_key = _required_environment_variable("PUSHOVER_USER_KEY")
    api_token = _required_environment_variable("PUSHOVER_API_TOKEN")
    alerts_token = os.environ.get("ALERTS_IN_UA_TOKEN", "").strip()
    if test_level is None:
        alerts_token = _required_environment_variable("ALERTS_IN_UA_TOKEN")

    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        notifier = PushoverNotifier(session, user_key, api_token)
        alerts_client = AlertsInUaClient(session, alerts_token, test_level)
        alert_level_state = AlertLevelState()
        try:
            await refresh_alert_level(alerts_client, config.city, alert_level_state)
        except (AlertsApiError, aiohttp.ClientError, asyncio.TimeoutError) as error:
            logger.warning("Initial alerts.in.ua update failed: %s", error)

        alert_task = asyncio.create_task(
            monitor_alert_level(
                alerts_client,
                config.city,
                alert_level_state,
                shutdown_event,
                refresh_immediately=False,
            ),
            name="alerts-api-monitor",
        )
        try:
            await supervise_message_source(
                config,
                _telegram_message_source,
                notifier,
                shutdown_event,
                alert_level_state=alert_level_state,
                monitoring_state=monitoring_state,
            )
        finally:
            alert_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await alert_task
            if bot_task is not None:
                bot_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bot_task
