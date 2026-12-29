from unittest.mock import AsyncMock, Mock

import pytest

from alerts_api import ALERTS_ACTIVE_URL, AlertsApiError, AlertsInUaClient


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("alerts", "expected"),
    [
        ([], None),
        (
            [
                {
                    "location_title": "м. Київ",
                    "alert_level": "yellow",
                }
            ],
            "yellow",
        ),
        (
            [
                {
                    "location_title": "Київ",
                    "alert_level": "yellow",
                },
                {
                    "location_title": "м. Київ",
                    "alert_level": "red",
                },
            ],
            "red",
        ),
        (
            [
                {
                    "location_title": "Київська область",
                    "alert_level": "red",
                }
            ],
            None,
        ),
    ],
)
async def test_get_alert_level_matches_configured_city(alerts, expected):
    response = Mock()
    response.status = 200
    response.json = AsyncMock(return_value={"alerts": alerts})
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=None)
    session = Mock()
    session.get.return_value = response

    level = await AlertsInUaClient(session, "secret").get_alert_level("Київ")

    assert level == expected
    session.get.assert_called_once_with(
        ALERTS_ACTIVE_URL,
        headers={"Authorization": "Bearer secret"},
    )


@pytest.mark.asyncio
async def test_get_alert_level_rejects_invalid_response():
    response = Mock()
    response.status = 200
    response.json = AsyncMock(return_value={"unexpected": []})
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=None)
    session = Mock()
    session.get.return_value = response

    with pytest.raises(AlertsApiError, match="alerts list"):
        await AlertsInUaClient(session, "secret").get_alert_level("Київ")
