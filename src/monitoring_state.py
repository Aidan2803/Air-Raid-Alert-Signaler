import json
import logging
import os
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class MonitoringMode(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    MUTED = "muted"


class MonitoringStateError(RuntimeError):
    """Raised when persisted monitoring state is invalid."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class MonitoringState:
    def __init__(
        self,
        path: str | Path | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._path = Path(path) if path is not None else None
        self._clock = clock
        self._mode = MonitoringMode.ACTIVE
        self._mute_deadline: datetime | None = None
        self._load()

    @property
    def effective_state(self) -> MonitoringMode:
        self._expire_mute_if_needed()
        return self._mode

    @property
    def mute_deadline(self) -> datetime | None:
        self._expire_mute_if_needed()
        return self._mute_deadline

    @property
    def notifications_enabled(self) -> bool:
        return self.effective_state is MonitoringMode.ACTIVE

    def pause(self) -> None:
        self._mode = MonitoringMode.PAUSED
        self._mute_deadline = None
        self._save()

    def resume(self) -> None:
        self._mode = MonitoringMode.ACTIVE
        self._mute_deadline = None
        self._save()

    def mute(self, duration: timedelta) -> None:
        if not isinstance(duration, timedelta):
            raise TypeError("duration must be a timedelta")
        if duration <= timedelta(0):
            raise ValueError("duration must be finite and greater than zero")

        self._mode = MonitoringMode.MUTED
        self._mute_deadline = self._now_utc() + duration
        self._save()

    def _now_utc(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware timestamp")
        return value.astimezone(timezone.utc)

    def _expire_mute_if_needed(self) -> None:
        if (
            self._mode is MonitoringMode.MUTED
            and self._mute_deadline is not None
            and self._now_utc() >= self._mute_deadline
        ):
            self._mode = MonitoringMode.ACTIVE
            self._mute_deadline = None
            self._save()

    def _load(self) -> None:
        if self._path is None:
            return
        if not self._path.exists():
            logger.warning(
                "Monitoring state file %s is missing; defaulting to active",
                self._path,
            )
            return

        try:
            data: Any = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise MonitoringStateError("Monitoring state must be a JSON object")

            mode_value = data.get("mode")
            deadline_value = data.get("mute_deadline")
            try:
                mode = MonitoringMode(mode_value)
            except (TypeError, ValueError) as error:
                raise MonitoringStateError(
                    f"Invalid monitoring mode: {mode_value!r}"
                ) from error

            if mode is MonitoringMode.MUTED:
                if not isinstance(deadline_value, str):
                    raise MonitoringStateError(
                        "Muted monitoring state requires a mute deadline"
                    )
                try:
                    deadline = datetime.fromisoformat(deadline_value)
                except ValueError as error:
                    raise MonitoringStateError("Invalid mute deadline") from error
                if deadline.tzinfo is None or deadline.utcoffset() is None:
                    raise MonitoringStateError(
                        "Mute deadline must include a timezone"
                    )
                self._mute_deadline = deadline.astimezone(timezone.utc)
            elif deadline_value is not None:
                raise MonitoringStateError(
                    "Mute deadline is only valid for muted monitoring state"
                )
            self._mode = mode
        except (OSError, json.JSONDecodeError, MonitoringStateError) as error:
            self._mode = MonitoringMode.ACTIVE
            self._mute_deadline = None
            logger.warning(
                "Could not restore monitoring state from %s (%s); defaulting to active",
                self._path,
                error,
            )
            return

        self._expire_mute_if_needed()

    def _save(self) -> None:
        if self._path is None:
            return

        data = {
            "mode": self._mode.value,
            "mute_deadline": (
                self._mute_deadline.isoformat()
                if self._mute_deadline is not None
                else None
            ),
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self._path.with_suffix(f"{self._path.suffix}.tmp")
            with temporary_path.open("w", encoding="utf-8") as state_file:
                json.dump(data, state_file, ensure_ascii=False, indent=2)
                state_file.write("\n")
                state_file.flush()
                os.fsync(state_file.fileno())
            try:
                temporary_path.chmod(0o600)
            except OSError:
                logger.warning(
                    "Could not restrict monitoring state permissions on %s",
                    temporary_path,
                )
            temporary_path.replace(self._path)
        except OSError as error:
            raise MonitoringStateError(
                f"Could not save monitoring state to {self._path}"
            ) from error
