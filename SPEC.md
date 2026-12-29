# Civil Air Alert Notifier — MVP Specification

## 1. Purpose

A lightweight, single-user background service that delivers supplementary audible notifications to an iPhone based on official civil air-raid warnings. It must not infer the location, direction, trajectory, or arrival time of airborne objects from unofficial reports. It is not a replacement for official air-raid alerts.

## 2. Technology stack

- Python 3.12+
- asyncio for asynchronous I/O
- aiohttp for notification requests
- Telethon for receiving messages from authorized official civil-warning Telegram channels, subject to Telegram terms
- PyYAML for configuration
- Standard Python logging
- pytest and pytest-asyncio for testing
- Docker and Docker Compose for deployment on a Linux VPS
- Pushover for audible mobile push notifications

Do not introduce a database, web interface, message broker, Kubernetes, or REST server for the MVP.

## 3. Configuration

Provide `config.example.yaml`:

```yaml
city: "Київ"
keywords-red:
  - "Ціль"
keywords-yellow:
  - "Шахед"
official_channels: []
notifications:
  provider: pushover
```

- Kyiv is the default monitored city; changing it must not require code changes.
- Keywords must be editable in YAML. The initial list contains `Ціль`.
- Keyword matching applies only to the text of official civilian warning messages, as an optional supplementary notification filter. Official air-raid onset and all-clear messages must not be suppressed by keyword filtering or be used to infer whether a particular object threatens a city.
- Validate configuration at startup. Reject missing or invalid required values.
- Store credentials in environment variables or protected local session files; never commit secrets.
- Provide `.env.example` and `.gitignore`.

## 4. Functional requirements

### 4.1 Continuous operation

- Run continuously and poll alerts.in.ua to determine the configured city's
  yellow or red alert level.
- Forward official civil air-raid onset and all-clear messages independently of keyword matching when explicitly identified by the official source.
- Never infer an all-clear from silence or missing messages.

### 4.2 Official warning messages

- Receive published civilian safety messages from explicitly configured official Telegram channels using authorized access.
- Preserve source attribution and the original message timestamp.
- Send `Shahed` notifications for `keywords-yellow` matches only while the
  configured city has a yellow alert.
- Send ballistic notifications for `keywords-red` matches regardless of the
  current alert level.
- Use case-insensitive Unicode matching. Treat keywords as literal text, not regular expressions.
- Do not analyze unofficial target reports, estimate trajectories, or generate target-specific threat assessments.
- Do not replay historical messages as new warnings after a restart.

### 4.3 Notifications

- Use Pushover to send an audible notification to the user's phone.
- Include the configured city, event type, timestamp and source attribution where applicable.
- Provide a CLI test-notification command.
- Make the sound configurable using supported provider options.
- Do not claim that notifications bypass iOS Focus or silent mode; verify behavior on the actual device.
- Retry transient failures with bounded exponential backoff and avoid duplicate notifications where possible.

### 4.4 Reliability

- Automatically reconnect after network interruptions.
- Log provider errors and notification delivery failures.
- Notify the user of sustained loss of the Telegram connection when the notification provider remains reachable.
- Use Docker restart policy `unless-stopped`.
- Support graceful shutdown and avoid unbounded queues or retry loops.
- Use UTC internally and Europe/Kyiv for displayed timestamps.
- Do not log credentials or Telegram session data.

## 5. Suggested project structure

```text
src/
  main.py
  config.py
  official_messages.py
  notifier.py
  service.py
tests/
config.example.yaml
.env.example
.gitignore
Dockerfile
compose.yaml
pyproject.toml
README.md
SPEC.md
```

Keep modules small and independently testable. Use dependency injection for external clients so tests do not require live services.

## 6. Acceptance criteria

- The service starts using a valid configuration and rejects invalid configuration.
- An official alert onset produces a notification even when no keyword matches.
- An official all-clear produces an informational notification.
- A disconnected source never produces a false all-clear.
- Keyword configuration can be changed without editing Python code.
- Official supplementary messages can be filtered case-insensitively.
- Repeated events do not produce repeated notifications during normal operation.
- Temporary network failures do not terminate the service.
- A test notification can be sent independently of Telegram connectivity.
- Docker deployment and setup are documented in README.md.
- Automated tests use mocked external services and cover configuration, official warning handling, keyword matching, deduplication and failures.

## 7. Implementation instructions for GitHub Copilot

1. Scaffold the project and configuration validation.
2. Implement notification and message-source interfaces and mocked tests.
3. Implement Pushover notifications and the test command.
4. Implement authorized official message ingestion and supplementary filtering.
5. Add reliability handling, Docker deployment and documentation.
6. Run tests and report unresolved integration requirements.

Do not hardcode credentials or fabricate provider contracts. Ask for missing provider details before implementing live integrations. Document limitations, including possible delays, missed notifications, and the fact that the service must not be used to decide whether shelter is necessary.

## 8. Future improvements (out of MVP scope)

- Optional Ukraine Alarm API integration, subject to approved access and documented provider requirements.
- Include official alert status as supplementary context in notifications, not as a prerequisite for delivery.
- Keep official alert applications independent of this service.
