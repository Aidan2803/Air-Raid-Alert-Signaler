from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Config:
    city: str
    keywords_red: tuple[str, ...]
    keywords_yellow: tuple[str, ...]
    official_channels: tuple[str, ...]
    notification_provider: str
    notification_sound: str | None


def _string_list(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"{name} must be a list of non-empty strings")
    return tuple(value)


def load_config(path: str | Path) -> Config:
    with Path(path).open(encoding="utf-8") as config_file:
        data = yaml.safe_load(config_file)

    if not isinstance(data, dict):
        raise ValueError("configuration must be a YAML mapping")

    city = data.get("city")
    if not isinstance(city, str) or not city.strip():
        raise ValueError("city must be a non-empty string")

    keywords_red = _string_list(data.get("keywords-red"), "keywords-red")
    keywords_yellow = _string_list(data.get("keywords-yellow"), "keywords-yellow")
    official_channels = _string_list(data.get("official_channels"), "official_channels")

    notifications = data.get("notifications")
    if not isinstance(notifications, dict):
        raise ValueError("notifications must be a mapping")

    provider = notifications.get("provider")
    if provider != "pushover":
        raise ValueError("notifications.provider must be 'pushover'")

    sound = notifications.get("sound")
    if sound is not None and (not isinstance(sound, str) or not sound.strip()):
        raise ValueError("notifications.sound must be a non-empty string when set")

    return Config(
        city=city,
        keywords_red=keywords_red,
        keywords_yellow=keywords_yellow,
        official_channels=official_channels,
        notification_provider=provider,
        notification_sound=sound,
    )
