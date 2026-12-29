import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import AsyncGenerator, Callable, Protocol

from telethon import TelegramClient, events

logger = logging.getLogger(__name__)

BALLISTIC_KEYWORDS = (
    "Балі",
    "Бали",
    "Балістика",
    "Балистика",
    "Баллистика",
    "Ціль",
    "Цель",
)

BALLISTIC_DISMISS_KEYWORDS = (
    "відбій",
)

MAX_KEYWORD_MESSAGE_LENGTH = 50


class OfficialMessageType(str, Enum):
    CIVILIAN_WARNING = "civilian_warning"
    ALERT_ONSET = "alert_onset"
    ALL_CLEAR = "all_clear"
    OTHER = "other"


@dataclass(frozen=True)
class OfficialMessage:
    source: str
    timestamp: datetime
    text: str
    message_type: OfficialMessageType
    message_id: int | None = None


class OfficialMessageSource(Protocol):
    def stream(self, channels: tuple[str, ...]) -> AsyncGenerator[OfficialMessage, None]:
        """Yield new messages from the explicitly configured official channels."""


def should_notify_supplementary(
    message: OfficialMessage, keywords: tuple[str, ...]
) -> bool:
    if message.message_type is not OfficialMessageType.CIVILIAN_WARNING:
        return False
    if len(message.text) > MAX_KEYWORD_MESSAGE_LENGTH:
        return False

    text = message.text.casefold()
    return any(keyword.casefold() in text for keyword in keywords)


def classify_ballistic_message(
    text: str, keywords: tuple[str, ...] = BALLISTIC_KEYWORDS
) -> str:
    if len(text) > MAX_KEYWORD_MESSAGE_LENGTH:
        return "none"

    normalized = text.casefold()
    if any(keyword.casefold() in normalized for keyword in BALLISTIC_DISMISS_KEYWORDS):
        return "dismiss"
    if any(keyword.casefold() in normalized for keyword in keywords):
        return "ballistic"
    return "none"


class TelethonMessageSource:
    def __init__(
        self,
        client: TelegramClient,
        on_connected: Callable[[], None] | None = None,
        healthcheck_interval: float = 5.0,
    ) -> None:
        self._client = client
        self._on_connected = on_connected
        self._healthcheck_interval = healthcheck_interval

    async def stream(
        self, channels: tuple[str, ...]
    ) -> AsyncGenerator[OfficialMessage, None]:
        if not channels:
            raise ValueError("at least one official Telegram channel is required")

        messages: asyncio.Queue[OfficialMessage] = asyncio.Queue(maxsize=100)

        async def handle_message(event: events.NewMessage.Event) -> None:
            text = event.raw_text
            if not text:
                return

            chat = await event.get_chat()
            username = getattr(chat, "username", None)
            source = (
                f"@{username}"
                if username
                else getattr(chat, "title", None) or str(event.chat_id)
            )
            logger.info("Received Telegram message from %s", source)
            timestamp = event.message.date
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            else:
                timestamp = timestamp.astimezone(timezone.utc)

            await messages.put(
                OfficialMessage(
                    source=source,
                    timestamp=timestamp,
                    text=text,
                    message_type=OfficialMessageType.CIVILIAN_WARNING,
                    message_id=event.message.id,
                )
            )

        await self._client.connect()
        handler_registered = False
        try:
            if not await self._client.is_user_authorized():
                raise RuntimeError(
                    "Telegram session is not authorized; provide an authorized session file"
                )

            self._client.add_event_handler(
                handle_message,
                events.NewMessage(chats=channels),
            )
            handler_registered = True
            if self._on_connected is not None:
                self._on_connected()

            while True:
                try:
                    message = await asyncio.wait_for(
                        messages.get(),
                        timeout=self._healthcheck_interval,
                    )
                except asyncio.TimeoutError:
                    if not self._client.is_connected():
                        raise ConnectionError("Telegram client disconnected") from None
                    continue
                yield message
        finally:
            if handler_registered:
                self._client.remove_event_handler(handle_message)
            await self._client.disconnect()
            logger.info("Disconnected from Telegram")


def create_telegram_client(
    session_path: str | Path,
    api_id: int,
    api_hash: str,
) -> TelegramClient:
    return TelegramClient(
        str(session_path),
        api_id,
        api_hash,
        catch_up=False,
        auto_reconnect=False,
        connection_retries=5,
    )
