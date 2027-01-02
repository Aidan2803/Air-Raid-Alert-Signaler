import pytest

from control_bot import (
    ControlBotConfig,
    build_control_keyboard,
    handle_callback_query,
    handle_control_update,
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
    def __init__(self, status=200, body=""):
        self.status = status
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def text(self):
        return self._body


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


def test_inline_keyboard_structure():
    assert build_control_keyboard() == {
        "inline_keyboard": [
            [{"text": "⏸ Pause", "callback_data": "pause"}, {"text": "▶ Resume", "callback_data": "resume"}],
            [{"text": "🔕 Mute 30m", "callback_data": "mute_30m"}, {"text": "🔕 Mute 1h", "callback_data": "mute_1h"}],
            [{"text": "🔕 Mute 2h", "callback_data": "mute_2h"}, {"text": "🔕 Mute 8h", "callback_data": "mute_8h"}],
            [{"text": "🔄 Refresh status", "callback_data": "status"}],
        ]
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["/start", "/status", "/menu"])
async def test_control_panel_commands_attach_keyboard(tmp_path, command):
    from unittest.mock import Mock
    from control_bot import handle_control_update
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.return_value = _Response()
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_control_update(session, config, state, {
        "message": {
            "chat": {"id": 374594800, "type": "private"},
            "from": {"id": 374594800},
            "text": command,
        }
    })

    payload = session.post.call_args.kwargs["json"]
    assert "🟢 Notifications: active" in payload["text"]
    assert payload["reply_markup"] == build_control_keyboard()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("callback_data", "enabled", "mode"),
    [("pause", False, "paused"), ("resume", True, "active")],
)
async def test_pause_resume_callbacks(tmp_path, callback_data, enabled, mode):
    from unittest.mock import Mock
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.side_effect = [_Response(), _Response()]
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_callback_query(session, config, state, {
        "id": "callback-1",
        "from": {"id": 374594800},
        "message": {"chat": {"id": 374594800, "type": "private"}},
        "data": callback_data,
    })

    assert state.notifications_enabled is enabled
    assert state.effective_state.value == mode
    assert session.post.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("callback_data", "hours"),
    [("mute_30m", 0.5), ("mute_1h", 1), ("mute_2h", 2), ("mute_8h", 8)],
)
async def test_mute_callbacks(tmp_path, callback_data, hours):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock
    from monitoring_state import MonitoringState

    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    session = Mock()
    session.post.side_effect = [_Response(), _Response()]
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json", clock=lambda: now)

    await handle_callback_query(session, config, state, {
        "id": "callback-mute",
        "from": {"id": 374594800},
        "message": {"chat": {"id": 374594800, "type": "private"}},
        "data": callback_data,
    })

    assert state.effective_state.value == "muted"
    assert state.mute_deadline - now == timedelta(hours=hours)


@pytest.mark.asyncio
async def test_status_callback_refreshes_and_acknowledges(tmp_path):
    from unittest.mock import Mock
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.side_effect = [_Response(), _Response()]
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_callback_query(session, config, state, {
        "id": "callback-status",
        "from": {"id": 374594800},
        "message": {"chat": {"id": 374594800, "type": "private"}},
        "data": "status",
    })

    assert "🟢 Notifications: active" in session.post.call_args_list[0].kwargs["json"]["text"]
    assert session.post.call_args_list[1].kwargs["json"] == {"callback_query_id": "callback-status"}


@pytest.mark.asyncio
async def test_unauthorized_callback_is_acknowledged_without_state_change(tmp_path):
    from unittest.mock import Mock
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.return_value = _Response()
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_callback_query(session, config, state, {
        "id": "callback-unauthorized",
        "from": {"id": 123},
        "message": {"chat": {"id": 123, "type": "private"}},
        "data": "pause",
    })

    assert state.notifications_enabled is True
    assert session.post.call_count == 1


@pytest.mark.asyncio
async def test_group_callback_is_rejected_without_state_change(tmp_path):
    from unittest.mock import Mock
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.return_value = _Response()
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_callback_query(session, config, state, {
        "id": "callback-group",
        "from": {"id": 374594800},
        "message": {"chat": {"id": -100123, "type": "group"}},
        "data": "pause",
    })

    assert state.notifications_enabled is True
    assert session.post.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("callback_query", [
    {"id": "callback-malformed"},
    {
        "id": "callback-unknown",
        "from": {"id": 374594800},
        "message": {"chat": {"id": 374594800, "type": "private"}},
        "data": "unknown_action",
    },
])
async def test_malformed_or_unknown_callback_does_not_modify_state(tmp_path, callback_query):
    from unittest.mock import Mock
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.return_value = _Response()
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_callback_query(session, config, state, callback_query)

    assert state.notifications_enabled is True


@pytest.mark.asyncio
async def test_callback_api_failure_is_reported(tmp_path):
    from unittest.mock import Mock
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.return_value = _Response(status=500, body="Telegram unavailable")
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    with pytest.raises(RuntimeError, match="sendMessage failed"):
        await handle_callback_query(session, config, state, {
            "id": "callback-api-error",
            "from": {"id": 374594800},
            "message": {"chat": {"id": 374594800, "type": "private"}},
            "data": "status",
        })


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["/pause", "/resume", "/mute", "/mute 1h"])
async def test_existing_text_commands_remain_supported(tmp_path, command):
    from unittest.mock import Mock
    from control_bot import handle_control_update
    from monitoring_state import MonitoringState

    session = Mock()
    session.post.return_value = _Response()
    config = ControlBotConfig("123456:secret", 374594800)
    state = MonitoringState(tmp_path / "state.json")

    await handle_control_update(session, config, state, {
        "message": {
            "chat": {"id": 374594800, "type": "private"},
            "from": {"id": 374594800},
            "text": command,
        }
    })

    assert session.post.call_count == 1
