import asyncio
import json
import logging
import os
from dataclasses import dataclass
from collections.abc import Mapping
from datetime import timedelta
from zoneinfo import ZoneInfo

import aiohttp

from monitoring_state import MonitoringMode, MonitoringState


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ControlBotConfig:
    bot_token: str
    allowed_user_id: int


def _required_environment_variable(
    environment: Mapping[str, str],
    name: str,
) -> str:
    value = environment.get(name)
    if value is None or not value.strip():
        raise ValueError(f"Required environment variable {name} is not set")
    return value.strip()


def load_control_bot_config(
    environment: Mapping[str, str] | None = None,
) -> ControlBotConfig:
    """Load Telegram control-bot credentials from environment variables."""
    values = os.environ if environment is None else environment
    bot_token = _required_environment_variable(values, "TELEGRAM_BOT_TOKEN")
    user_id_value = _required_environment_variable(
        values,
        "TELEGRAM_ALLOWED_USER_ID",
    )

    try:
        allowed_user_id = int(user_id_value)
    except ValueError:
        raise ValueError("TELEGRAM_ALLOWED_USER_ID must be an integer") from None
    if allowed_user_id <= 0:
        raise ValueError("TELEGRAM_ALLOWED_USER_ID must be positive")

    return ControlBotConfig(
        bot_token=bot_token,
        allowed_user_id=allowed_user_id,
    )


def is_authorized(
    user_id: int,
    chat_type: str,
    allowed_user_id: int,
) -> bool:
    """Allow only the configured user in a private chat."""
    return user_id == allowed_user_id and chat_type == "private"


def build_control_keyboard() -> dict:
    """Build the reusable inline keyboard control panel."""
    return {
        "inline_keyboard": [
            [
                {"text": "⏸ Pause", "callback_data": "pause"},
                {"text": "▶ Resume", "callback_data": "resume"},
            ],
            [
                {"text": "🔕 Mute 30m", "callback_data": "mute_30m"},
                {"text": "🔕 Mute 1h", "callback_data": "mute_1h"},
            ],
            [
                {"text": "🔕 Mute 2h", "callback_data": "mute_2h"},
                {"text": "🔕 Mute 8h", "callback_data": "mute_8h"},
            ],
            [{"text": "🔄 Refresh status", "callback_data": "status"}],
        ]
    }


def _status_text(state: MonitoringState) -> str:
    mode = state.effective_state
    if mode is MonitoringMode.ACTIVE:
        return "🟢 Notifications: active"
    if mode is MonitoringMode.PAUSED:
        return "🔴 Notifications: paused"

    deadline = state.mute_deadline
    if deadline is not None:
        local_deadline = deadline.astimezone(ZoneInfo("Europe/Kyiv"))
        return f"🟡 Notifications: muted until {local_deadline.strftime('%H:%M')}"
    return "🟡 Notifications: muted"


def _parse_mute_duration(text: str) -> timedelta:
    parts = text.strip().split(maxsplit=1)
    if len(parts) == 1:
        return timedelta(minutes=30)

    value = parts[1].strip().lower()
    if value.endswith("h"):
        hours = int(value[:-1])
        return timedelta(hours=hours)
    if value.endswith("m"):
        minutes = int(value[:-1])
        return timedelta(minutes=minutes)
    minutes = int(value)
    return timedelta(minutes=minutes)


async def send_telegram_message(
    session: aiohttp.ClientSession,
    config: ControlBotConfig,
    chat_id: int,
    text: str,
    reply_markup: dict | None = None,
) -> None:
    url = f"https://api.telegram.org/bot{config.bot_token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    async with session.post(url, json=payload) as response:
        if response.status != 200:
            body = await response.text()
            raise RuntimeError(
                f"Telegram sendMessage failed with HTTP {response.status}: {body[:200]}"
            )


async def execute_control_action(
    action: str,
    state: MonitoringState,
) -> str:
    """Execute a supported monitoring action and return the current status."""
    if action == "pause":
        state.pause()
    elif action == "resume":
        state.resume()
    elif action == "status":
        pass
    elif action == "mute_30m":
        state.mute(timedelta(minutes=30))
    elif action == "mute_1h":
        state.mute(timedelta(hours=1))
    elif action == "mute_2h":
        state.mute(timedelta(hours=2))
    elif action == "mute_8h":
        state.mute(timedelta(hours=8))
    else:
        raise ValueError("unsupported control action")
    return _status_text(state)


async def answer_callback_query(
    session: aiohttp.ClientSession,
    config: ControlBotConfig,
    callback_query_id: str,
) -> None:
    url = f"https://api.telegram.org/bot{config.bot_token}/answerCallbackQuery"
    async with session.post(
        url,
        json={"callback_query_id": callback_query_id},
    ) as response:
        if response.status != 200:
            body = await response.text()
            raise RuntimeError(
                f"Telegram answerCallbackQuery failed with HTTP {response.status}: {body[:200]}"
            )


async def handle_message(
    session: aiohttp.ClientSession,
    config: ControlBotConfig,
    state: MonitoringState,
    message: dict,
) -> None:
    chat = message.get("chat")
    sender = message.get("from")
    if not isinstance(chat, dict) or not isinstance(sender, dict):
        return

    chat_id = chat.get("id")
    chat_type = chat.get("type")
    user_id = sender.get("id")
    text = message.get("text")
    if not isinstance(chat_id, int) or not isinstance(user_id, int):
        return
    if not is_authorized(user_id, str(chat_type), config.allowed_user_id):
        return
    if not isinstance(text, str):
        return

    command = text.strip().split(maxsplit=1)[0].casefold()
    if command in ("/start", "/status", "/menu"):
        await send_telegram_message(
            session,
            config,
            chat_id,
            _status_text(state),
            reply_markup=build_control_keyboard(),
        )
    elif command == "/resume":
        status = await execute_control_action("resume", state)
        await send_telegram_message(
            session,
            config,
            chat_id,
            status,
            reply_markup=build_control_keyboard(),
        )
    elif command == "/pause":
        status = await execute_control_action("pause", state)
        await send_telegram_message(
            session,
            config,
            chat_id,
            status,
            reply_markup=build_control_keyboard(),
        )
    elif command == "/mute":
        try:
            duration = _parse_mute_duration(text)
            if duration <= timedelta(0):
                raise ValueError
            state.mute(duration)
            await send_telegram_message(
                session,
                config,
                chat_id,
                _status_text(state),
                reply_markup=build_control_keyboard(),
            )
        except (TypeError, ValueError, OverflowError):
            await send_telegram_message(
                session,
                config,
                chat_id,
                "Usage: /mute [minutes|30m|1h|2h|8h]. Default: 30 minutes.",
                reply_markup=build_control_keyboard(),
            )


async def handle_callback_query(
    session: aiohttp.ClientSession,
    config: ControlBotConfig,
    state: MonitoringState,
    callback_query: dict,
) -> None:
    callback_id = callback_query.get("id")
    sender = callback_query.get("from")
    message = callback_query.get("message")

    if not isinstance(callback_id, str):
        return
    if not isinstance(sender, dict) or not isinstance(message, dict):
        await answer_callback_query(session, config, callback_id)
        return

    chat = message.get("chat")
    user_id = sender.get("id")
    chat_id = chat.get("id") if isinstance(chat, dict) else None
    chat_type = chat.get("type") if isinstance(chat, dict) else None

    if not isinstance(user_id, int) or not isinstance(chat_id, int):
        await answer_callback_query(session, config, callback_id)
        return

    if not is_authorized(user_id, str(chat_type), config.allowed_user_id):
        await answer_callback_query(session, config, callback_id)
        return

    callback_data = callback_query.get("data")
    supported = {
        "pause",
        "resume",
        "mute_30m",
        "mute_1h",
        "mute_2h",
        "mute_8h",
        "status",
    }
    if not isinstance(callback_data, str) or callback_data not in supported:
        await answer_callback_query(session, config, callback_id)
        return

    status = await execute_control_action(callback_data, state)
    await send_telegram_message(
        session,
        config,
        chat_id,
        status,
        reply_markup=build_control_keyboard(),
    )
    await answer_callback_query(session, config, callback_id)


async def handle_control_update(
    session: aiohttp.ClientSession,
    config: ControlBotConfig,
    state: MonitoringState,
    update: dict,
) -> None:
    if not isinstance(update, dict):
        return
    if "message" in update:
        message = update.get("message")
        if isinstance(message, dict):
            await handle_message(session, config, state, message)
    elif "callback_query" in update:
        callback_query = update.get("callback_query")
        if isinstance(callback_query, dict):
            await handle_callback_query(session, config, state, callback_query)


async def _wait_before_reconnect(
    shutdown_event: asyncio.Event,
    delay: float,
) -> None:
    try:
        await asyncio.wait_for(shutdown_event.wait(), timeout=delay)
    except asyncio.TimeoutError:
        pass


async def poll_control_bot(
    config: ControlBotConfig,
    state: MonitoringState,
    shutdown_event: asyncio.Event,
) -> None:
    """Long-poll Telegram updates until shutdown; failures reconnect independently."""
    timeout = aiohttp.ClientTimeout(total=40)
    reconnect_delay = 1.0
    offset: int | None = None

    async with aiohttp.ClientSession(timeout=timeout) as session:
        while not shutdown_event.is_set():
            url = f"https://api.telegram.org/bot{config.bot_token}/getUpdates"
            params = {
                "timeout": 30,
                "allowed_updates": json.dumps(["message", "callback_query"]),
            }
            if offset is not None:
                params["offset"] = offset

            try:
                async with session.get(url, params=params) as response:
                    if response.status == 429:
                        retry_after = 5
                        try:
                            data = await response.json()
                            retry_after = int(data.get("parameters", {}).get("retry_after", 5))
                        except (
                            aiohttp.ContentTypeError,
                            json.JSONDecodeError,
                            TypeError,
                            ValueError,
                        ):
                            pass
                        await _wait_before_reconnect(shutdown_event, max(retry_after, 1))
                        continue
                    if response.status != 200:
                        body = await response.text()
                        raise RuntimeError(
                            f"Telegram getUpdates failed with HTTP {response.status}: {body[:200]}"
                        )
                    data = await response.json()

                if not isinstance(data, dict) or data.get("ok") is not True:
                    raise RuntimeError("Telegram getUpdates returned an invalid response")

                updates = data.get("result")
                if not isinstance(updates, list):
                    raise RuntimeError("Telegram getUpdates response contains no result list")

                for update in updates:
                    if not isinstance(update, dict):
                        continue
                    update_id = update.get("update_id")
                    if isinstance(update_id, int):
                        offset = update_id + 1
                    await handle_control_update(session, config, state, update)

                reconnect_delay = 1.0
            except (
                aiohttp.ClientError,
                asyncio.TimeoutError,
                RuntimeError,
                TimeoutError,
            ) as error:
                logger.warning("Telegram control bot polling failed: %s", error)
                await _wait_before_reconnect(shutdown_event, reconnect_delay)
                reconnect_delay = min(reconnect_delay * 2, 60.0)


async def main() -> None:
    config = load_control_bot_config()
    state = MonitoringState()
    shutdown_event = asyncio.Event()
    await poll_control_bot(config, state, shutdown_event)


if __name__ == "__main__":
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(message)s",
        level=logging.INFO,
    )
    try:
        asyncio.run(main())
    except Exception:
        logger.exception("Unexpected error in the main program")
