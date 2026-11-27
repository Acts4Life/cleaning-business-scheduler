"""The assistant configuration. Values come from the environment (.env on the host); never commit real values."""
import os
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("APP_TIMEZONE", "America/Chicago"))
DB_PATH = os.environ.get("APP_DB_PATH", "/data/assistant.db")
TRANSCRIPT_RETENTION_DAYS = int(os.environ.get("TRANSCRIPT_RETENTION_DAYS", "365"))
CONTEXT_RECENT_MESSAGES = int(os.environ.get("CONTEXT_RECENT_MESSAGES", "12"))
ALLOWED_TELEGRAM_IDS = {i.strip() for i in os.environ.get("ALLOWED_TELEGRAM_IDS", "").split(",") if i.strip()}


def require(name):
    """Fail closed: refuse to start without a required secret (no hardcoded defaults)."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value
