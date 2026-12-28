import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from notifier import (
    PUSHOVER_MESSAGE_URL,
    Notification,
    Notifier,
    PushoverError,
    PushoverTransientError,
    PushoverNotifier,
)
from config import Config
from main import send_test_notification
from official_messages import (
    classify_ballistic_message,
    OfficialMessage,
    OfficialMessageSource,
    OfficialMessageType,
    TelethonMessageSource,
    should_notify_supplementary,
)
from service import (
    forward_supplementary_messages,
    run_service,
    send_notification_with_retry,
    supervise_message_source,
)


@pytest.mark.asyncio
async def test_message_source_contract_preserves_official_event_details():
    message = OfficialMessage(
        source="@official_channel",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        text="Відбій повітряної тривоги",
        message_type=OfficialMessageType.ALL_CLEAR,
    )

    async def stream_messages():
        yield message

    source = Mock(spec=OfficialMessageSource)
    source.stream.return_value = stream_messages()

    received = [item async for item in source.stream(("@official_channel",))]

    assert received == [message]
    assert received[0].source == "@official_channel"
    assert received[0].timestamp == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert received[0].message_type is OfficialMessageType.ALL_CLEAR
    source.stream.assert_called_once_with(("@official_channel",))


@pytest.mark.parametrize(
    ("message_type", "text", "keywords", "expected"),
    [
        (OfficialMessageType.CIVILIAN_WARNING, "ЦІЛЬ у повідомленні", ("ціль",), True),
        (OfficialMessageType.CIVILIAN_WARNING, "AAB", ("A+B",), False),
        (OfficialMessageType.CIVILIAN_WARNING, "Без ключового слова", (), False),
        (OfficialMessageType.ALERT_ONSET, "Тривога", ("тривога",), False),
        (OfficialMessageType.ALL_CLEAR, "Відбій", ("відбій",), False),
        (OfficialMessageType.OTHER, "Ціль", ("ціль",), False),
    ],
)
def test_supplementary_filter_is_literal_and_preserves_alert_events(
    message_type, text, keywords, expected
):
    message = OfficialMessage(
        source="@official_channel",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        text=text,
        message_type=message_type,
    )

    assert should_notify_supplementary(message, keywords) is expected


@pytest.mark.asyncio
async def test_telethon_source_streams_new_authorized_channel_messages():
    client = Mock()
    client.connect = AsyncMock()
    client.is_user_authorized = AsyncMock(return_value=True)
    client.disconnect = AsyncMock()
    source = TelethonMessageSource(client)
    stream = source.stream(("@official_channel",))
    next_message = asyncio.create_task(anext(stream))

    await asyncio.sleep(0)
    handler = client.add_event_handler.call_args.args[0]
    event = Mock()
    event.raw_text = "Відбій повітряної тривоги"
    event.chat_id = 123
    event.message.date = datetime(2026, 1, 1, tzinfo=timezone.utc)
    event.get_chat = AsyncMock(return_value=Mock(username="official_channel"))
    await handler(event)

    message = await asyncio.wait_for(next_message, timeout=1)
    assert message.source == "@official_channel"
    assert message.timestamp == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert message.message_type is OfficialMessageType.CIVILIAN_WARNING
    assert client.add_event_handler.call_args.args[1].chats == ("@official_channel",)

    await stream.aclose()
    client.remove_event_handler.assert_called_once_with(handler)
    client.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_telethon_source_rejects_unauthorized_session():
    client = Mock()
    client.connect = AsyncMock()
    client.is_user_authorized = AsyncMock(return_value=False)
    client.disconnect = AsyncMock()
    source = TelethonMessageSource(client)

    with pytest.raises(RuntimeError, match="not authorized"):
        await anext(source.stream(("@official_channel",)))

    client.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_telethon_source_surfaces_lost_connection():
    client = Mock()
    client.connect = AsyncMock()
    client.is_user_authorized = AsyncMock(return_value=True)
    client.is_connected = Mock(return_value=False)
    client.disconnect = AsyncMock()
    on_connected = Mock()
    source = TelethonMessageSource(
        client,
        on_connected=on_connected,
        healthcheck_interval=0.001,
    )

    with pytest.raises(ConnectionError, match="disconnected"):
        await anext(source.stream(("@official_channel",)))

    on_connected.assert_called_once_with()
    client.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_service_notifies_only_matching_official_warning():
    config = Config(
        city="Київ",
        keywords=("Ціль",),
        official_channels=("@official_channel",),
        notification_provider="pushover",
        notification_sound="siren",
    )
    matching = OfficialMessage(
        source="@official_channel",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        text="Виявлено ЦІЛЬ",
        message_type=OfficialMessageType.CIVILIAN_WARNING,
    )
    ignored = OfficialMessage(
        source="@official_channel",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        text="Інформаційне повідомлення",
        message_type=OfficialMessageType.CIVILIAN_WARNING,
    )

    async def stream_messages(_channels):
        yield matching
        yield matching
        yield ignored

    source = Mock(spec=OfficialMessageSource)
    source.stream = Mock(return_value=stream_messages(("@official_channel",)))
    notifier = Mock(spec=Notifier)
    notifier.send = AsyncMock(return_value=None)

    await forward_supplementary_messages(config, source, notifier)

    source.stream.assert_called_once_with(("@official_channel",))
    notifier.send.assert_awaited_once()
    sent = notifier.send.await_args.args[0]
    assert sent.title.startswith("Ballistic! —")
    assert "City: Київ" in sent.message
    assert "Event: Ballistic!" in sent.message
    assert "Source: @official_channel" in sent.message
    assert "Виявлено ЦІЛЬ" in sent.message
    assert sent.sound == "siren"


@pytest.mark.asyncio
async def test_notification_retries_transient_failures_with_bounded_backoff():
    notifier = Mock(spec=Notifier)
    notifier.send = AsyncMock(
        side_effect=[
            PushoverTransientError("temporary"),
            PushoverTransientError("temporary"),
            None,
        ]
    )
    delays = []

    async def record_delay(delay):
        delays.append(delay)

    await send_notification_with_retry(
        notifier,
        Notification("Test", "Hello"),
        sleep=record_delay,
    )

    assert notifier.send.await_count == 3
    assert delays == [1, 2]


@pytest.mark.asyncio
async def test_notification_retry_stops_after_maximum_attempts():
    notifier = Mock(spec=Notifier)
    notifier.send = AsyncMock(side_effect=PushoverTransientError("temporary"))
    delays = []

    async def record_delay(delay):
        delays.append(delay)

    with pytest.raises(PushoverTransientError):
        await send_notification_with_retry(
            notifier
            sleep=record_delay,
        )

    assert notifier.send.await_count == 4
    assert delays == [1, 2, 4]


@pytest.mark.asyncio
async def test_supervisor_reconnects_after_source_failure():
    config = Config(
        city="Київ",
        keywords=("Ціль",),
        official_channels=("@official_channel",),
        notification_provider="pushover",
        notification_sound=None,
    )
    shutdown_event = asyncio.Event()
    notifier = Mock(spec=Notifier)
    notifier.send = AsyncMock(return_value=None)
    message = OfficialMessage(
        source="@official_channel",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        text="Ціль",
        message_type=OfficialMessageType.CIVILIAN_WARNING,
        message_id=42,
    )
    attempts = 0

    class Source:
        def __init__(self, fail):
            self.fail = fail

        def stream(self, _channels):
            async def messages():
                if self.fail:
                    raise ConnectionError("temporary disconnect")
                yield message
                shutdown_event.set()

            return messages()

    def source_factory(on_connected):
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            on_connected()
        return Source(fail=attempts == 1)

    await supervise_message_source(
        config,
        source_factory,
        notifier,
        shutdown_event,
        outage_threshold=60,
    )

    assert attempts == 2
    notifier.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_supervisor_notifies_after_sustained_source_loss():
    config = Config(
        city="Київ",
        keywords=("Ціль",),
        official_channels=("@official_channel",),
        notification_provider="pushover",
        notification_sound=None,
    )
    shutdown_event = asyncio.Event()
    notifier = Mock(spec=Notifier)

    async def notify_and_stop(notification):
        assert notification.title.startswith("Telegram connection lost")
        shutdown_event.set()

    notifier.send = AsyncMock(side_effect=notify_and_stop)

    class DisconnectedSource:
        def stream(self, _channels):
            async def messages():
                yield OfficialMessage(
                    source="@official_channel",
                    timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    text="Unclassified",
                    message_type=OfficialMessageType.OTHER,
                )
                raise ConnectionError("temporary disconnect")

            return messages()

    await supervise_message_source(
        config,
        lambda _on_connected: DisconnectedSource(),
        notifier,
        shutdown_event,
        outage_threshold=0,
    )

    notifier.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_service_with_empty_channel_list_needs_no_credentials(monkeypatch):
    for name in (
        "PUSHOVER_USER_KEY",
        "PUSHOVER_API_TOKEN",
        "TELEGRAM_API_ID",
        "TELEGRAM_API_HASH",
    ):
        monkeypatch.delenv(name, raising=False)

    shutdown_event = asyncio.Event()
    shutdown_event.set()
    await run_service(
        Config(
            city="Київ",
            keywords=("Ціль",),
            official_channels=(),
            notification_provider="pushover",
            notification_sound="siren",
        ),
        shutdown_event,
    )


@pytest.mark.asyncio
async def test_notifier_contract_sends_notification():
    notifier = Mock(spec=Notifier)
    notifier.send = AsyncMock(return_value=None)
    notification = Notification(
        title="Повітряна тривога",
        message="Офіційне сповіщення для Києва",
        sound="siren",
    )

    await notifier.send(notification)

    notifier.send.assert_awaited_once_with(notification)


@pytest.mark.asyncio
async def test_pushover_notifier_posts_credentials_and_notification():
    response = MagicMock()
    response.status = 200
    response.json = AsyncMock(return_value={"status": 1})
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=None)
    session = Mock()
    session.post.return_value = response
    notification = Notification("Test", "Hello", "siren")

    await PushoverNotifier(session, "user-key", "app-token").send(notification)

    session.post.assert_called_once_with(
        PUSHOVER_MESSAGE_URL,
        data={
            "token": "app-token",
            "user": "user-key",
            "title": "Test",
            "message": "Hello",
            "sound": "siren",
        },
    )


@pytest.mark.asyncio
async def test_pushover_notifier_omits_sound_to_use_account_default():
    response = MagicMock()
    response.status = 200
    response.json = AsyncMock(return_value={"status": 1})
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=None)
    session = Mock()
    session.post.return_value = response

    await PushoverNotifier(session, "user-key", "app-token").send(
        Notification("Test", "Hello")
    )

    assert "sound" not in session.post.call_args.kwargs["data"]


@pytest.mark.asyncio
async def test_pushover_notifier_surfaces_api_rejection():
    response = MagicMock()
    response.status = 200
    response.json = AsyncMock(return_value={"status": 0, "errors": ["invalid token"]})
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=None)
    session = Mock()
    session.post.return_value = response

    with pytest.raises(PushoverError, match="rejected"):
        await PushoverNotifier(session, "user-key", "app-token").send(
            Notification("Test", "Hello")
        )


@pytest.mark.asyncio
async def test_pushover_notifier_marks_rate_limit_as_transient():
    response = MagicMock()
    response.status = 429
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=None)
    session = Mock()
    session.post.return_value = response

    with pytest.raises(PushoverTransientError):
        await PushoverNotifier(session, "user-key", "app-token").send(
            Notification("Test", "Hello")
        )


@pytest.mark.asyncio
async def test_test_notification_is_independent_of_message_source():
    config = Config(
        city="Київ",
        keywords=("Ціль",),
        official_channels=(),
        notification_provider="pushover",
        notification_sound="siren",
    )
    notifier = Mock(spec=Notifier)
    notifier.send = AsyncMock(return_value=None)

    await send_test_notification(config, notifier)

    sent = notifier.send.await_args.args[0]
    assert sent.title.startswith("Air Alerts test")
    assert "City: Київ" in sent.message
    assert "Event: test notification" in sent.message
    assert sent.sound == "siren"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Відбій", "dismiss"),
        ("Відбій по балістиці", "dismiss"),
        ("Відбій балістичної загрози", "dismiss"),
        ("Виявлено ЦІЛЬ", "ballistic"),
        ("Повідомлення про балистику", "ballistic"),
        ("Інформаційне повідомлення", "none"),
    ],
)
def test_classifies_ballistic_dismissals_before_threats(text, expected):
    assert classify_ballistic_message(text) == expected


@pytest.mark.asyncio
async def test_service_sends_dismiss_notification_for_ballistic_all_clear():
    config = Config(
        city="Київ",
        keywords=("Ціль",),
        official_channels=("@official_channel",),
        notification_provider="pushover",
        notification_sound="siren",
    )
    dismissal = OfficialMessage(
        source="@official_channel",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        text="Відбій по балістиці",
        message_type=OfficialMessageType.CIVILIAN_WARNING,
    )

    async def stream_messages(_channels):
        yield dismissal

    source = Mock(spec=OfficialMessageSource)
    source.stream = Mock(return_value=stream_messages(("@official_channel",)))
    notifier = Mock(spec=Notifier)
    notifier.send = AsyncMock(return_value=None)

    await forward_supplementary_messages(config, source, notifier)

    notifier.send.assert_awaited_once()
    sent = notifier.send.await_args.args[0]
    assert sent.title.startswith("Dismiss —")
    assert "Event: Dismiss: Ballistic threat" in sent.message
