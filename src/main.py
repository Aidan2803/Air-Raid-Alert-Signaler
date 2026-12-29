import argparse
import asyncio
import logging
import os
import signal
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp

from alerts_api import AlertsInUaClient
from config import Config, load_config
from notifier import Notification, Notifier, PushoverNotifier
from service import run_service


async def send_test_notification(config: Config, notifier: Notifier) -> None:
    timestamp = datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Kyiv"))
    await notifier.send(
        Notification(
            title="Air Alerts test",
            message=(
                f"City: {config.city}\n"
                f"Event: test notification\n"
                f"Time: {timestamp.isoformat()}"
            ),
            sound=config.notification_sound,
        )
    )


def _required_environment_variable(name: str) -> str:
    value = os.environ.get(name)
    if value is None or not value.strip():
        raise ValueError(f"Required environment variable {name} is not set")
    return value.strip()


async def _send_test_notification(config: Config) -> None:
    user_key = _required_environment_variable("PUSHOVER_USER_KEY")
    api_token = _required_environment_variable("PUSHOVER_API_TOKEN")
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        notifier = PushoverNotifier(session, user_key, api_token)
        await send_test_notification(config, notifier)


async def _test_alert_api(config: Config, test_level: str | None = None) -> None:
    test_level = test_level or os.environ.get("ALERTS_IN_UA_TEST_LEVEL")
    alerts_token = os.environ.get("ALERTS_IN_UA_TOKEN", "").strip()
    if test_level is None:
        alerts_token = _required_environment_variable("ALERTS_IN_UA_TOKEN")
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        level = await AlertsInUaClient(
            session, alerts_token, test_level
        ).get_alert_level(config.city)
        print(f"City: {config.city}")
        print(f"Alert level: {level or 'none'}")


async def _run_service(config: Config, test_level: str | None = None) -> None:
    test_level = test_level or os.environ.get("ALERTS_IN_UA_TEST_LEVEL")
    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_handlers = []
    previous_handlers = {}

    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, shutdown_event.set)
            installed_handlers.append(signum)
        except NotImplementedError:
            previous_handlers[signum] = signal.signal(
                signum,
                lambda _signum, _frame: loop.call_soon_threadsafe(
                    shutdown_event.set
                ),
            )

    try:
        await run_service(config, shutdown_event, test_level=test_level)
    finally:
        for signum in installed_handlers:
            loop.remove_signal_handler(signum)
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Civil air alert notifier")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--alert-level", choices=("none", "yellow", "red"))
    parser.add_argument(
        "command",
        nargs="?",
        choices=("run", "test-notification", "test-alert-api"),
        default="run",
    )
    args = parser.parse_args()

    config = load_config(args.config)
    logging.basicConfig(level=logging.INFO)
    if args.command == "test-notification":
        asyncio.run(_send_test_notification(config))
        logging.getLogger(__name__).info("Test notification sent")
    elif args.command == "test-alert-api":
        asyncio.run(_test_alert_api(config, args.alert_level))
    else:
        asyncio.run(_run_service(config, args.alert_level))


if __name__ == "__main__":
    main()
