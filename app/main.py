"""The assistant entry point: python -m app.main

Fails closed: refuses to start without its API key, bot token and allowlist. Runs the health endpoint in a thread
and Telegram polling in the main thread. Calendar is NullCalendar (refuses to plan) until Google credentials are set,
so planning can never silently ignore real busy time.
"""
import logging
import os
import threading
import time

from app import config
from app.ai import AnthropicLLM
from app.api import create_app
from app.calendar_client import GoogleCalendar, NullCalendar
from app.conversation import Deps
from app.db import Store
from app.rules import load_rules


def make_clients_provider():
    token = os.environ.get("NOTION_TOKEN")
    map_path = os.path.join(os.path.dirname(__file__), "..", "notion_map.json")
    if not token or not os.path.exists(map_path):
        logging.warning("Notion not configured: client list is empty (capture-only mode)")
        return lambda: []
    from app.notion_client import NotionClient, load_map
    notion, cache = NotionClient(token, load_map(map_path)), {"at": 0, "data": []}

    def provider():
        if time.time() - cache["at"] > 300:
            try:
                cache["data"], cache["at"] = notion.clients(), time.time()
            except Exception:
                logging.exception("Notion read failed; using last known client list")
        return cache["data"]
    return provider


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    api_key = config.require("ANTHROPIC_API_KEY")
    model = config.require("ANTHROPIC_MODEL")
    token = config.require("TELEGRAM_BOT_TOKEN")
    allowed = config.ALLOWED_TELEGRAM_IDS
    if not allowed:
        raise RuntimeError("ALLOWED_TELEGRAM_IDS is not set")
    store = Store(config.DB_PATH)
    sa_path, cal_id = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON_PATH"), os.environ.get("APP_CALENDAR_ID")
    personal = [c for c in os.environ.get("APP_PERSONAL_CALENDAR_IDS", "").split(",") if c]
    cal = GoogleCalendar(sa_path, cal_id, personal) if sa_path and cal_id else NullCalendar()
    deps = Deps(store, AnthropicLLM(api_key, model), cal, make_clients_provider(), load_rules(), config.TZ)
    app = create_app(store)
    threading.Thread(target=lambda: app.run(host="0.0.0.0", port=int(os.environ.get("APP_PORT", "8095"))),
                     daemon=True, name="assistant-health").start()
    from app import telegram_bot
    telegram_bot.run(token, allowed, deps)


if __name__ == "__main__":
    main()
