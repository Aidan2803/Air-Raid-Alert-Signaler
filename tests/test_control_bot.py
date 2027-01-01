import pytest

from control_bot import (
    ControlBotConfig,
    is_authorized,
    load_control_bot_config,
)


def test_load_control_bot_config():
    config = load_control_bot_config(
        {
            "TELEGRAM_BOT_TOKEN": "123456:secret",
            "TELEGRAM_ALLOWED_USER_ID": "374594800",
        }
    )

    assert config == ControlBotConfig(
        bot_token="123456:secret",
        allowed_user_id=374594800,
    )


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        ({"TELEGRAM_ALLOWED_USER_ID": "374594800"}, "TELEGRAM_BOT_TOKEN"),
        ({"TELEGRAM_BOT_TOKEN": "123456:secret"}, "TELEGRAM_ALLOWED_USER_ID"),
        (
            {
                "TELEGRAM_BOT_TOKEN": "123456:secret",
                "TELEGRAM_ALLOWED_USER_ID": "not-an-id",
            },
            "TELEGRAM_ALLOWED_USER_ID must be an integer",
        ),
        (
            {
                "TELEGRAM_BOT_TOKEN": "123456:secret",
                "TELEGRAM_ALLOWED_USER_ID": "0",
            },
            "TELEGRAM_ALLOWED_USER_ID must be positive",
        ),
    ],
)
def test_load_control_bot_config_rejects_invalid_environment(environment, message):
    with pytest.raises(ValueError, match=message):
        load_control_bot_config(environment)


@pytest.mark.parametrize(
    ("user_id", "chat_type", "allowed_user_id", "expected"),
    [
        (374594800, "private", 374594800, True),
        (123, "private", 374594800, False),
        (374594800, "group", 374594800, False),
        (374594800, "supergroup", 374594800, False),
    ],
)
def test_is_authorized(user_id, chat_type, allowed_user_id, expected):
    assert is_authorized(user_id, chat_type, allowed_user_id) is expected


class _Response:
    def __init__(self, status=200):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_handle_status_update_sends_private_chat_state(tmp_path):
    from unittest.mock import Mock

    from control_bot import handle_control_update
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.return_value = _Response()
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_control_update(
        session,
        config,
        state,
        {
            "message": {
                "chat": {"id": 374594800, "type": "private"},
                "from": {"id": 374594800},
                "text": "/status",
            }
        },
    )

    assert session.post.call_count == 1
    assert state.notifications_enabled is True


@pytest.mark.asyncio
async def test_handle_pause_update_changes_shared_state(tmp_path):
    from unittest.mock import Mock

    from control_bot import handle_control_update
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.return_value = _Response()
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_control_update(
        session,
        config,
        state,
        {
            "message": {
                "chat": {"id": 374594800, "type": "private"},
                "from": {"id": 374594800},
                "text": "/pause",
            }
        },
    )

    assert state.notifications_enabled is False


@pytest.mark.asyncio
async def test_handle_group_update_is_ignored(tmp_path):
    from unittest.mock import Mock

    from control_bot import handle_control_update
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.return_value = _Response()
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_control_update(
        session,
        config,
        state,
        {
            "message": {
                "chat": {"id": -100123, "type": "group"},
                "from": {"id": 374594800},
                "text": "/pause",
            }
        },
    )

    session.post.assert_not_called()
    assert state.notifications_enabled is True
