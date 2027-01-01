import asyncio
import json
import logging
import os
from dataclasses import dataclass
from collections.abc import Mapping
from datetime import timedelta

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


def _status_text(state: MonitoringState) -> str:
    mode = state.effective_state
    if mode is MonitoringMode.MUTED and state.mute_deadline is not None:
        return f"Monitoring: muted until {state.mute_deadline.isoformat()}"
    return f"Monitoring: {mode.value}"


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
) -> None:
    url = f"https://api.telegram.org/bot{config.bot_token}/sendMessage"
    async with session.post(url, json={"chat_id": chat_id, "text": text}) as response:
        if response.status != 200:
            body = await response.text()
            raise RuntimeError(
                f"Telegram sendMessage failed with HTTP {response.status}: {body[:200]}"
            )


async def handle_control_update(
    session: aiohttp.ClientSession,
    config: ControlBotConfig,
    state: MonitoringState,
    update: dict,
) -> None:
    message = update.get("message")
    if not isinstance(message, dict):
        return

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
    if command == "/status":
        await send_telegram_message(session, config, chat_id, _status_text(state))
    elif command == "/resume":
        state.resume()
        await send_telegram_message(session, config, chat_id, _status_text(state))
    elif command == "/pause":
        state.pause()
        await send_telegram_message(session, config, chat_id, _status_text(state))
    elif command == "/mute":
        try:
            duration = _parse_mute_duration(text)
            if duration <= timedelta(0):
                raise ValueError
            state.mute(duration)
            await send_telegram_message(session, config, chat_id, _status_text(state))
        except (TypeError, ValueError, OverflowError):
            await send_telegram_message(
                session,
                config,
                chat_id,
                "Usage: /mute [minutes|30m|2h]. Default: 30 minutes.",
            )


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
            params = {"timeout": 30}
            if offset is not None:
                params["offset"] = offset

            try:
                async with session.get(url, params=params) as response:
                    if response.status == 429:
                        retry_after = 5
                        try:
                            data = await response.json()
                            retry_after = int(data.get("parameters", {}).get("retry_after", 5))
                        except (aiohttp.ContentTypeError, json.JSONDecodeError, TypeError, ValueError):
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
                logger.warning(
                    "Telegram control bot polling failed: %s",
                    error,
                )
                await _wait_before_reconnect(shutdown_event, reconnect_delay)
                reconnect_delay = min(reconnect_delay * 2, 60.0)


async def _wait_before_reconnect(
    shutdown_event: asyncio.Event,
    delay: float,
) -> None:
    try:
        await asyncio.wait_for(shutdown_event.wait(), timeout=delay)
    except asyncio.TimeoutError:
        pass
