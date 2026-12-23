FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml .
COPY src ./src
RUN pip install --no-cache-dir .

RUN useradd --uid 10001 --create-home app
USER app

CMD ["air-alerts", "--config", "/app/config.yaml"]
