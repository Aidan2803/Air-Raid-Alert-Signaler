import json
import logging
import os
from datetime import datetime, timedelta, timezone

import pytest

from monitoring_state import MonitoringMode, MonitoringState


class Clock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value


def test_defaults_to_active_without_saved_state(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    state = MonitoringState(tmp_path / "missing.json")

    assert state.effective_state is MonitoringMode.ACTIVE
    assert state.mute_deadline is None
    assert state.notifications_enabled is True
    assert "missing; defaulting to active" in caplog.text


def test_pauses_indefinitely_and_resumes(tmp_path):
    state = MonitoringState(tmp_path / "state.json")

    state.pause()
    assert state.effective_state is MonitoringMode.PAUSED
    assert state.mute_deadline is None
    assert state.notifications_enabled is False

    reloaded = MonitoringState(tmp_path / "state.json")
    assert reloaded.effective_state is MonitoringMode.PAUSED

    reloaded.resume()
    assert reloaded.effective_state is MonitoringMode.ACTIVE
    assert MonitoringState(tmp_path / "state.json").effective_state is MonitoringMode.ACTIVE


def test_mute_expires_automatically_and_exposes_utc_deadline(tmp_path):
    now = datetime(2026, 1, 1, 10, 0, tzinfo=timezone(timedelta(hours=2)))
    clock = Clock(now)
    state = MonitoringState(tmp_path / "state.json", clock)

    state.mute(timedelta(minutes=15))

    assert state.effective_state is MonitoringMode.MUTED
    assert state.mute_deadline == datetime(2026, 1, 1, 8, 15, tzinfo=timezone.utc)
    assert state.notifications_enabled is False

    clock.value = datetime(2026, 1, 1, 8, 15, tzinfo=timezone.utc)
    assert state.effective_state is MonitoringMode.ACTIVE
    assert state.mute_deadline is None
    assert MonitoringState(tmp_path / "state.json", clock).effective_state is MonitoringMode.ACTIVE


def test_restores_unexpired_mute_from_saved_state(tmp_path):
    clock = Clock(datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc))
    state = MonitoringState(tmp_path / "state.json", clock)
    state.mute(timedelta(minutes=15))

    reloaded = MonitoringState(
        tmp_path / "state.json",
        Clock(datetime(2026, 1, 1, 8, 5, tzinfo=timezone.utc)),
    )

    assert reloaded.effective_state is MonitoringMode.MUTED
    assert reloaded.mute_deadline == datetime(
        2026, 1, 1, 8, 15, tzinfo=timezone.utc
    )


def test_expired_saved_mute_is_replaced_with_active_state(tmp_path):
    clock = Clock(datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc))
    state = MonitoringState(tmp_path / "state.json", clock)
    state.mute(timedelta(minutes=5))

    later = Clock(datetime(2026, 1, 1, 8, 6, tzinfo=timezone.utc))
    reloaded = MonitoringState(tmp_path / "state.json", later)

    assert reloaded.effective_state is MonitoringMode.ACTIVE
    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert saved == {"mode": "active", "mute_deadline": None}


@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode assertion")
def test_saves_state_atomically_with_restricted_permissions(tmp_path):
    state_path = tmp_path / "state.json"
    state = MonitoringState(state_path)

    state.pause()

    assert state_path.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "state.json.tmp").exists()


@pytest.mark.parametrize(
    "duration",
    [timedelta(0), timedelta(microseconds=-1)],
)
def test_rejects_non_positive_mute_duration(tmp_path, duration):
    state = MonitoringState(tmp_path / "state.json")

    with pytest.raises(ValueError, match="greater than zero"):
        state.mute(duration)


def test_rejects_naive_clock_timestamp(tmp_path):
    state = MonitoringState(
        tmp_path / "state.json",
        lambda: datetime(2026, 1, 1, 10, 0),
    )

    with pytest.raises(ValueError, match="timezone-aware"):
        state.mute(timedelta(minutes=1))


@pytest.mark.parametrize(
    "saved",
    [
        {"mode": "unknown", "mute_deadline": None},
        {"mode": "muted", "mute_deadline": None},
        {
            "mode": "muted",
            "mute_deadline": "2026-01-01T10:00:00",
        },
        {
            "mode": "paused",
            "mute_deadline": "2026-01-01T10:00:00+00:00",
        },
    ],
)
def test_invalid_saved_state_warns_and_defaults_to_active(tmp_path, saved, caplog):
    caplog.set_level(logging.WARNING)
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps(saved), encoding="utf-8")

    state = MonitoringState(state_path)

    assert state.effective_state is MonitoringMode.ACTIVE
    assert "defaulting to active" in caplog.text
