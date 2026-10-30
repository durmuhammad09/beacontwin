FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    LOG_FORMAT=json

WORKDIR /app

# Exact versions with hashes (requirements.lock, generated from requirements.txt): nothing unpinned or tampered.
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

COPY . .

RUN useradd --create-home appuser && mkdir -p /app/backups && chown -R appuser /app
USER appuser

EXPOSE 8000 8501

# Liveness only (no dependencies): the orchestrator restarts a hung process, a database outage does not restart it.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=4).status == 200 else 1)" || exit 1

# Default: API. docker-compose overrides the command for the dashboard.
CMD ["sh", "-c", "python -m alembic upgrade head && uvicorn main:app --host 0.0.0.0 --port 8000 --workers 2 --proxy-headers"]
