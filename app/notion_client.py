"""Notion access for the assistant (the owner's workspace).

Uses a Notion INTERNAL integration token created in the owner's workspace and shared with the specific business
databases only. The property names below are NOT known yet: copy notion_map.example.json to notion_map.json and
fill it in after inspecting her real schema (see the setup steps in the README). The assistant extends compatible databases and keeps
page ids; it never creates a second client list.

`FakeNotion` implements the same interface for tests.
"""
import json
import os
import urllib.request
from datetime import date, time

from app.scheduler import ClientSpec

API = "https://api.notion.com/v1"
NOTION_VERSION = os.environ.get("NOTION_VERSION", "2022-06-28")   # verify the current version during setup


class NotionError(Exception):
    pass


def load_map(path=None):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "notion_map.json")
    if not os.path.exists(path):
        raise NotionError("notion_map.json missing: copy notion_map.example.json and fill in the real property names")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _text(prop):
    if not prop:
        return ""
    t = prop.get("type")
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in prop.get(t, []))
    if t == "select":
        return (prop["select"] or {}).get("name", "")
    if t == "multi_select":
        return ",".join(x["name"] for x in prop["multi_select"])
    if t == "number":
        return prop["number"]
    if t == "checkbox":
        return prop["checkbox"]
    if t == "date":
        return (prop["date"] or {}).get("start")
    return ""


_DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def client_from_page(page, m):
    """Map a Notion page to a ClientSpec using notion_map.json. Unknown stays unknown."""
    p = page["properties"]
    days = [_DAYS[d.strip()[:3].lower()] for d in str(_text(p.get(m["allowed_days"]))).split(",") if d.strip()[:3].lower() in _DAYS]
    lo, hi = _text(p.get(m["duration_low_min"])), _text(p.get(m["duration_high_min"]))
    return ClientSpec(
        id=page["id"], name=_text(p.get(m["name"])),
        allowed_days=tuple(days) or None,
        duration_range=(int(lo), int(hi)) if lo and hi else None,
        heavy=bool(_text(p.get(m.get("heavy", "")))) if m.get("heavy") else False,
        needs_observation=bool(_text(p.get(m.get("needs_observation", "")))) if m.get("needs_observation") else False,
    )


class NotionClient:
    def __init__(self, token, mapping):
        self.token, self.map = token, mapping

    def _req(self, method, path, body=None):
        req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": f"Bearer {self.token}", "Notion-Version": NOTION_VERSION,
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:                       # never leak the token in errors
            raise NotionError(f"notion request failed: {type(e).__name__}")

    def query_database(self, database_id, filter_=None):
        out, cursor = [], None
        while True:
            body = {"page_size": 100}
            if filter_:
                body["filter"] = filter_
            if cursor:
                body["start_cursor"] = cursor
            res = self._req("POST", f"/databases/{database_id}/query", body)
            out += res["results"]
            cursor = res.get("next_cursor")
            if not res.get("has_more"):
                return out

    def clients(self):
        return [client_from_page(p, self.map["clients"]) for p in self.query_database(self.map["clients_database_id"])]

    def mirror_schedule(self, visit_page_id, start, end, calendar_event_id, status="scheduled"):
        v = self.map["visits"]
        props = {v["scheduled_time"]: {"date": {"start": start.isoformat(), "end": end.isoformat()}},
                 v["calendar_event_id"]: {"rich_text": [{"text": {"content": calendar_event_id}}]},
                 v["status"]: {"select": {"name": status}}}
        self._req("PATCH", f"/pages/{visit_page_id}", {"properties": props})


class FakeNotion:
    def __init__(self):
        self.mirrors = {}
        self.fail_next = 0

    def mirror_schedule(self, visit_page_id, start, end, calendar_event_id, status="scheduled"):
        if self.fail_next:
            self.fail_next -= 1
            raise NotionError("simulated notion outage")
        self.mirrors[visit_page_id] = (start, end, calendar_event_id, status)
