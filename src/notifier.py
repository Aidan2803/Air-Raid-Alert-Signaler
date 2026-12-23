import json
from dataclasses import dataclass
from typing import Protocol

import aiohttp


PUSHOVER_MESSAGE_URL = "https://api.pushover.net/1/messages.json"


@dataclass(frozen=True)
class Notification:
    title: str
    message: str
    sound: str | None = None


class Notifier(Protocol):
    async def send(self, notification: Notification) -> None:
        """Deliver a notification through the configured provider."""


class PushoverError(RuntimeError):
    """Raised when Pushover rejects a message or returns an invalid response."""


class PushoverTransientError(PushoverError):
    """Raised when Pushover returns a retryable HTTP status."""


class PushoverNotifier:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        user_key: str,
        api_token: str,
    ) -> None:
        self._session = session
        self._user_key = user_key
        self._api_token = api_token

    async def send(self, notification: Notification) -> None:
        data = {
            "token": self._api_token,
            "user": self._user_key,
            "title": notification.title,
            "message": notification.message,
        }
        if notification.sound is not None:
            data["sound"] = notification.sound

        async with self._session.post(PUSHOVER_MESSAGE_URL, data=data) as response:
            if response.status < 200 or response.status >= 300:
                error = f"Pushover request failed with HTTP {response.status}"
                if response.status in (408, 425, 429) or response.status >= 500:
                    raise PushoverTransientError(error)
                raise PushoverError(error)
            try:
                result = await response.json()
            except (aiohttp.ContentTypeError, json.JSONDecodeError) as error:
                raise PushoverError("Pushover returned an invalid response") from error

        if not isinstance(result, dict) or result.get("status") != 1:
            raise PushoverError("Pushover rejected the notification")
