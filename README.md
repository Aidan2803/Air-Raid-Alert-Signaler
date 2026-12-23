# Civil Air Alert Notifier

A single-user service that sends supplementary Pushover notifications for
keyword-matching messages from explicitly configured official Telegram
civil-warning channels. It does not use an air-raid status API or maintain an
alert state.

## Setup

1. Install Python 3.12 or later and create a virtual environment.
2. Install the project and test dependencies:

   ```powershell
   py -m pip install -e ".[test]"
   ```

3. Copy `config.example.yaml` to `config.yaml`. Add or remove authorized
   official channel handles under `official_channels`; no source changes are
   needed when the list changes. The example deliberately leaves this list
   empty.
4. Copy `.env.example` to `.env` and set your Pushover user key, application
   token, Telegram API ID, and Telegram API hash. Do not commit `.env` or
   Telegram session files.
5. Create an authorized Telethon session for the Telegram account that is
   permitted to read those channels. For a local Python environment, run:

   ```powershell
   py -c "import os; from telethon.sync import TelegramClient; client = TelegramClient(os.getenv('TELEGRAM_SESSION', 'telegram_session'), int(os.environ['TELEGRAM_API_ID']), os.environ['TELEGRAM_API_HASH']); client.start(); client.disconnect()"
   ```

   Complete Telegram's interactive login and any two-factor prompt. The
   resulting session file is sensitive and must remain protected.

Set the environment variables in the shell before running locally. To send a
test notification independently of Telegram:

```powershell
py -m main --config config.yaml test-notification
```

Run the listener with:

```powershell
py -m main --config config.yaml
```

With an empty channel list, the process waits without connecting to Telegram or
requiring credentials. Add channels to `config.yaml` and restart the process
when ready. Supplementary notifications are sent only when a configured
keyword appears in an official message's text; matching is Unicode
case-insensitive and literal.

## Docker Compose on a Linux VPS

Copy `config.example.yaml` to `config.yaml` and `.env.example` to `.env`, then
fill in the environment values and official channel handles. Create a
`telegram-session` directory and make it writable by container UID 10001 (for
example, `sudo chown 10001:10001 telegram-session`). Create the authorized
session in the mounted directory:

```sh
docker compose run --rm --entrypoint python air-alerts -c "import os; from telethon.sync import TelegramClient; client = TelegramClient('/data/telegram_session', int(os.environ['TELEGRAM_API_ID']), os.environ['TELEGRAM_API_HASH']); client.start(); client.disconnect()"
```

Start the service:

```sh
docker compose up --build -d
docker compose logs -f
```

Compose uses the `unless-stopped` restart policy. Update channel handles in
`config.yaml` and restart with `docker compose restart air-alerts`.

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

Run the mocked test suite with:

```powershell
py -m pytest
```
