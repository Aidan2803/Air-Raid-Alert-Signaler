# Civil Air Alert Notifier

A single-user service that sends supplementary Pushover notifications for
keyword-matching messages from explicitly configured official Telegram
civil-warning channels. It uses the alerts.in.ua API to distinguish yellow and
red alert levels. Keyword matches in messages longer than 50 characters are
ignored to reduce notifications from longer informational posts.

## Setup

### Native local setup on Windows

1. Install Python 3.12 or later and create a virtual environment.
2. Install the project and test dependencies:

   ```powershell
   py -m pip install -e ".[test]"
   ```

3. Copy `config.example.yaml` to `config.yaml`.
4. Copy `.env.example` to `.env` and set the Pushover, Telegram, and alerts.in.ua
   values.

### Native local setup on Linux

Use Python 3.12 or newer. Ubuntu 22.04 may provide an older Python as
`python3.10` or `python3.11`; Docker is an alternative if Python 3.12 cannot be
installed on the host.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[test]"
cp config.example.yaml config.yaml
cp .env.example .env
chmod 600 .env
```

Edit `config.yaml` and add only authorized official channel handles under
`official_channels`. The example deliberately leaves this list empty.

Put the Pushover and Telegram credentials in `.env`:

```dotenv
PUSHOVER_USER_KEY=your-pushover-user-key
PUSHOVER_API_TOKEN=your-pushover-application-token
TELEGRAM_API_ID=your-api-id
TELEGRAM_API_HASH=your-api-hash
TELEGRAM_SESSION=telegram_session
ALERTS_IN_UA_TOKEN=your-alerts-in-ua-token
MONITORING_STATE_FILE=monitoring_state.json
```

Do not commit `.env` or Telegram session files.

Runtime notification control is stored separately from static configuration in
`MONITORING_STATE_FILE`. It defaults to active, supports an indefinite pause or
a temporary mute, and automatically becomes active again after a mute expires.
Mute deadlines are stored as timezone-aware UTC timestamps.
State is saved atomically as JSON. The local default is
`monitoring_state.json` in the working directory; the process should own its
parent directory. The file is written with mode `0600` where POSIX permissions
are supported. Missing or invalid state logs a warning and falls back to active
rather than preventing startup.
The Telegram source keeps receiving and deduplicating messages in every mode;
suppressed messages are not replayed after resume. During an indefinite pause,
both supplementary and Telegram outage notifications are suppressed. Temporary
mute suppresses supplementary pushes but still permits source outage
notifications.

The service polls alerts.in.ua for the configured `city`. Messages matching
`keywords-yellow` send a `Shahed` notification only during a yellow alert.
Messages matching `keywords-red` continue to send a `Ballistic!` notification
during yellow, red, or no active alert.

Local Python does not automatically load `.env`. Export it before running
commands:

```sh
set -a
source .env
set +a
```

Send a Pushover notification independently of Telegram:

```sh
python -m main --config config.yaml test-notification
```

Check the current alerts.in.ua level for the configured `city` without waiting
for a real alert or posting a Telegram message:

```sh
python -m main --config config.yaml test-alert-api
```

The result is `none`, `yellow`, or `red`. The Docker equivalent is:

```sh
docker compose run --rm air-alerts air-alerts --config /app/config.yaml test-alert-api
```

Create an authorized Telethon session for the Telegram account permitted to
read the configured channels:

```sh
python -c "import os; from telethon.sync import TelegramClient; client = TelegramClient(os.getenv('TELEGRAM_SESSION', 'telegram_session'), int(os.environ['TELEGRAM_API_ID']), os.environ['TELEGRAM_API_HASH']); client.start(); client.disconnect()"
```

Complete Telegram's interactive login and any two-factor prompt. Protect the
resulting `telegram_session.session` file, for example with
`chmod 600 telegram_session.session`.

Run the listener:

```sh
python -m main --config config.yaml
```

Stop it with `Ctrl+C`. An empty `official_channels` list makes the process wait
without connecting to Telegram or requiring Telegram credentials.

For Telegram control-bot commands, set `TELEGRAM_BOT_TOKEN` and
`TELEGRAM_ALLOWED_USER_ID` in `.env`. The bot uses Telegram long polling, so no
public inbound port is required. Only the configured user in a private chat is
authorized:

```text
/status
/pause
/resume
/mute
/mute 30m
/mute 2h
```

`/status` reports the active, paused, or muted monitoring state. `/mute` defaults
to 30 minutes; `30m` and `2h` set a temporary mute. The Telegram bot and
notification listener share the persisted monitoring state.

### Docker Compose local deployment

Docker Compose is suitable for a persistent local deployment or a Linux VPS.
Docker's Python 3.12 image means the host does not need Python 3.12.

1. Copy the configuration and environment files:

   ```sh
   cp config.example.yaml config.yaml
   cp .env.example .env
   chmod 600 .env
   nano config.yaml
   nano .env
   ```

2. Create and configure the persistent Telegram session directory:

   ```sh
   mkdir -p telegram-session
   sudo chown 10001:10001 telegram-session
   sudo chmod 700 telegram-session
   ```

   The container runs as UID/GID 10001, so this directory must remain writable
   by that user.

Compose also creates a dedicated `monitoring-state` named volume mounted at
`/var/lib/air-alerts`. The container persists notification state at
`/var/lib/air-alerts/monitoring_state.json`, separate from `config.yaml` and
the Telegram session. The volume directory is owned by UID/GID 10001 with mode
`0700`; do not mount the state file read-only.

3. Test Pushover without starting the listener:

   ```sh
   docker compose run --rm air-alerts air-alerts --config /app/config.yaml test-notification
   ```

4. If Pushover succeeds, create an authorized Telegram session in the mounted
   directory:

   ```sh
   docker compose run --rm --entrypoint python air-alerts -c "import os; from telethon.sync import TelegramClient; client = TelegramClient('/data/telegram_session', int(os.environ['TELEGRAM_API_ID']), os.environ['TELEGRAM_API_HASH']); client.start(); client.disconnect()"
   ```

   Complete Telegram's interactive login and any two-factor prompt.

5. Build and start the service:

   ```sh
   docker compose up --build -d
   docker compose logs -f air-alerts
   ```

Compose uses the `unless-stopped` restart policy. It will therefore restart the
container after a Docker daemon restart or an unexpected container exit.

Useful operations:

```sh
docker compose restart air-alerts
docker compose stop
docker compose start
docker compose logs -f air-alerts
docker compose down
```

After changing `config.yaml`, restart the container:

```sh
docker compose restart air-alerts
```

## Docker Compose on a Linux VPS

The Docker Compose steps in the previous section can also be used on a Linux
VPS. Copy `config.example.yaml` to `config.yaml` and `.env.example` to `.env`,
then fill in the environment values and official channel handles. Create the
Telegram session with:

```sh
docker compose run --rm --entrypoint python air-alerts -c "import os; from telethon.sync import TelegramClient; client = TelegramClient('/data/telegram_session', int(os.environ['TELEGRAM_API_ID']), os.environ['TELEGRAM_API_HASH']); client.start(); client.disconnect()"
```

Start the service:

```sh
docker compose up --build -d
docker compose logs -f air-alerts
```

Update channel handles in `config.yaml` and restart with
`docker compose restart air-alerts`.

## Running behavior

With an empty channel list, the process waits without connecting to Telegram or
requiring credentials. Add channels to `config.yaml` and restart the process
when ready. Supplementary notifications are sent only when a configured keyword
appears in an official message's text; matching is Unicode case-insensitive and
literal.

To force a local test level without waiting for a real alert:

```sh
python -m main --config config.yaml test-alert-api --alert-level yellow
python -m main --config config.yaml test-alert-api --alert-level red
python -m main --config config.yaml test-alert-api --alert-level none
```

For a live Telegram/Pushover shakeout, set `ALERTS_IN_UA_TEST_LEVEL=yellow` or
`red` in `.env`, rebuild/restart the container, post a Telegram test message,
then remove the override and restart again:

```dotenv
ALERTS_IN_UA_TEST_LEVEL=yellow
```

```sh
docker compose up -d --force-recreate air-alerts
docker compose logs -f air-alerts
```

## Scope and limitations

- Alert-onset and all-clear classification is deferred. This service currently
  forwards only keyword-matching supplementary civilian-warning messages and
  does not infer status from silence or missing messages.
- This is a supplementary notification path, not an official alert service.
  Messages can be delayed or missed because of Telegram, network, provider,
  device, or configuration failures. Keep official alert applications and
  channels enabled.
- Pushover notification sound and delivery behavior depend on provider and
  device settings. This project does not claim to bypass iOS Focus or silent
  mode; verify behavior on the actual iPhone.
- Do not use this service to decide whether shelter is necessary. Follow
  official civil-protection guidance.

Run the mocked test suite:

```sh
python -m pytest
```

On Windows, the corresponding command is:

```powershell
py -m pytest
```
