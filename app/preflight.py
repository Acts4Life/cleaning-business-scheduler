"""Go-live checklist runner: python -m app.preflight

Prints PASS / FAIL / SKIP per item and never prints a secret. Run it on the host after filling app.env.
Checks are read-only (no Calendar writes, no Notion writes, no client contact).
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone


def _result(name, status, detail=""):
    print(f"[{status}] {name}" + (f": {detail}" if detail else ""))
    return status != "FAIL"


def main():
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    ok = True
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "TELEGRAM_BOT_TOKEN", "ALLOWED_TELEGRAM_IDS"):
        ok &= _result(f"env {var} set", "PASS" if os.environ.get(var) else "FAIL")

    # Anthropic: one tiny call
    try:
        import anthropic
        anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"]).messages.create(
            model=os.environ["ANTHROPIC_MODEL"], max_tokens=5, messages=[{"role": "user", "content": "ping"}])
        ok &= _result("Anthropic key + model respond", "PASS")
    except Exception as e:
        ok &= _result("Anthropic key + model respond", "FAIL", type(e).__name__)

    # Telegram: getMe (does not message anyone)
    try:
        url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/getMe"
        data = json.load(urllib.request.urlopen(url, timeout=15))
        ok &= _result("Telegram bot token valid", "PASS" if data.get("ok") else "FAIL")
    except Exception as e:
        ok &= _result("Telegram bot token valid", "FAIL", type(e).__name__)

    # Calendar: free/busy read on the business calendar
    sa, cal_id = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON_PATH"), os.environ.get("APP_CALENDAR_ID")
    if sa and cal_id:
        try:
            from app.calendar_client import GoogleCalendar
            cal = GoogleCalendar(sa, cal_id, [c for c in os.environ.get("APP_PERSONAL_CALENDAR_IDS", "").split(",") if c])
            now = datetime.now(timezone.utc)
            cal.busy(now, now + timedelta(days=7))
            ok &= _result("Google Calendar free/busy readable", "PASS")
        except Exception as e:
            ok &= _result("Google Calendar free/busy readable", "FAIL", type(e).__name__)
    else:
        _result("Google Calendar", "SKIP", "not configured yet (the assistant will refuse to plan until it is)")

    # Notion: map file present and databases queryable
    map_path = os.path.join(os.path.dirname(__file__), "..", "notion_map.json")
    if os.environ.get("NOTION_TOKEN") and os.path.exists(map_path):
        try:
            from app.notion_client import NotionClient, load_map
            n = NotionClient(os.environ["NOTION_TOKEN"], load_map(map_path))
            clients = n.clients()
            ok &= _result("Notion clients database readable", "PASS", f"{len(clients)} clients mapped")
        except Exception as e:
            ok &= _result("Notion clients database readable", "FAIL", type(e).__name__)
    else:
        _result("Notion", "SKIP", "NOTION_TOKEN or notion_map.json missing (capture-only mode)")

    # Storage: DB path writable, backup works
    try:
        from app import backup
        from app.db import Store
        path = os.environ.get("APP_DB_PATH", "/data/assistant.db")
        Store(path)
        out = backup.backup(path, os.path.join(os.path.dirname(path), "backups"))
        good, _ = backup.verify(out)
        ok &= _result("SQLite store writable and backup verifies", "PASS" if good else "FAIL")
    except Exception as e:
        ok &= _result("SQLite store writable and backup verifies", "FAIL", type(e).__name__)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
