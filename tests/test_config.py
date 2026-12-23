import pytest

from config import Config, load_config


def test_loads_valid_configuration(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        'city: "Київ"\n'
        'keywords: ["Ціль"]\n'
        'official_channels: ["@official_channel"]\n'
        "notifications:\n"
        "  provider: pushover\n"
        "  sound: siren\n",
        encoding="utf-8",
    )

    assert load_config(config_file) == Config(
        city="Київ",
        keywords=("Ціль",),
        official_channels=("@official_channel",),
        notification_provider="pushover",
        notification_sound="siren",
    )


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        ("keywords: []\nofficial_channels: []\nnotifications:\n  provider: pushover\n", "city"),
        (
            'city: "Київ"\nkeywords: [7]\nofficial_channels: []\n'
            "notifications:\n  provider: pushover\n",
            "keywords",
        ),
        (
            'city: "Київ"\nkeywords: []\nofficial_channels: []\n'
            "notifications:\n  provider: other\n",
            "notifications.provider",
        ),
        (
            'city: "Київ"\nkeywords: []\nofficial_channels: []\n'
            "notifications:\n  provider: pushover\n  sound: []\n",
            "notifications.sound",
        ),
        ("- invalid\n", "YAML mapping"),
    ],
)
def test_rejects_invalid_configuration(tmp_path, contents, message):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(contents, encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        load_config(config_file)
