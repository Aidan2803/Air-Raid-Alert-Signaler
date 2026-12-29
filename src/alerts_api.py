import json
from dataclasses import dataclass
from typing import Literal

import aiohttp

ALERTS_ACTIVE_URL = "https://api.alerts.in.ua/v1/alerts/active.json"
AlertLevel = Literal["yellow", "red"]


class AlertsApiError(RuntimeError):
    """Raised when alerts.in.ua cannot provide a valid active-alert response."""


def _normalize_location(value: str) -> str:
    normalized = " ".join(value.casefold().split())
    for prefix in ("м. ", "м ", "місто "):
        if normalized.startswith(prefix):
            return normalized[len(prefix) :]
    return normalized


@dataclass
class AlertLevelState:
    level: AlertLevel | None = None


class AlertsInUaClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str,
        test_level: AlertLevel | Literal["none"] | None = None,
    ) -> None:
        if test_level not in (None, "none", "yellow", "red"):
            raise ValueError("test_level must be one of: none, yellow, red")
        self._session = session
        self._token = token
        self._test_level = test_level

    async def get_alert_level(self, city: str) -> AlertLevel | None:
        if self._test_level is not None:
            return None if self._test_level == "none" else self._test_level

        async with self._session.get(
            ALERTS_ACTIVE_URL,
            headers={"Authorization": f"Bearer {self._token}"},
        ) as response:
            if response.status != 200:
                raise AlertsApiError(
                    f"alerts.in.ua request failed with HTTP {response.status}"
                )
            try:
                result = await response.json()
            except (aiohttp.ContentTypeError, json.JSONDecodeError) as error:
                raise AlertsApiError(
                    "alerts.in.ua returned an invalid response"
                ) from error

        if not isinstance(result, dict) or not isinstance(result.get("alerts"), list):
            raise AlertsApiError("alerts.in.ua response does not contain an alerts list")

        target = _normalize_location(city)
        levels: list[AlertLevel] = []
        for alert in result["alerts"]:
            if not isinstance(alert, dict):
                continue
            title = alert.get("location_title")
            level = alert.get("alert_level")
            if (
                isinstance(title, str)
                and _normalize_location(title) == target
                and level in ("yellow", "red")
            ):
                levels.append(level)

        if "red" in levels:
            return "red"
        if "yellow" in levels:
            return "yellow"
        return None


async def refresh_alert_level(
    client: AlertsInUaClient,
    city: str,
    state: AlertLevelState,
) -> AlertLevel | None:
    level = await client.get_alert_level(city)
    state.level = level
    return level
