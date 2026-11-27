"""Peer events to other household agents (late phase; disabled unless a webhook URL is configured).

Privacy: events carry ONLY what the receiver needs. Schedule events for the home agent never include client names, addresses,
notes or money. Events are versioned and keyed so receivers (and this sender) ignore duplicates. A newer version
replaces the older one; stale timers should be cancelled by the receiver.
"""
import json

FORBIDDEN_KEYS = {"client", "client_id", "client_name", "name", "address", "notes", "amount", "payment", "price", "phone"}


def build_schedule_event(day_iso, version, work_start, work_end, departure_range=None, return_range=None,
                         tz="America/Chicago", effort_flag=None):
    ev = {"type": "work_schedule", "event_id": f"sched:{day_iso}", "version": version, "person": "owner",
          "work_start": work_start.isoformat(), "work_end": work_end.isoformat(), "timezone": tz}
    if departure_range:
        ev["departure_range"] = [t.isoformat() for t in departure_range]
    if return_range:
        ev["return_range"] = [t.isoformat() for t in return_range]
    if effort_flag:
        ev["effort_flag"] = effort_flag
    assert not (FORBIDDEN_KEYS & set(ev)), "peer event must not carry client data"
    return ev


def build_completion_event(notion_visit_page_id, version=1):
    """The finance agent already mirrors the Notion business log; this only nudges her that a record is ready."""
    return {"type": "visit_completed", "event_id": f"done:{notion_visit_page_id}", "version": version,
            "notion_page_id": notion_visit_page_id}


def publish(store, url, event, post):
    """post(url, json_str) -> bool. Idempotent per event_id+version. Returns 'disabled', 'duplicate', 'sent' or 'pending'."""
    if not url:
        return "disabled"
    key = f"peer:{event['event_id']}:v{event['version']}"
    intent = store.ensure_intent("peer_event", key, event)
    if intent["status"] == "done":
        return "duplicate"
    try:
        ok = bool(post(url, json.dumps(event)))
    except Exception as e:
        store.finish_intent(key, False, error=type(e).__name__)
        return "pending"
    store.finish_intent(key, ok, error=None if ok else "receiver rejected")
    return "sent" if ok else "pending"
