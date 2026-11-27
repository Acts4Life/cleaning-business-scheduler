"""Confirmed bookings: validate fresh, write Calendar once, mirror to Notion, survive partial failure.

Rules (from the build plan):
- Fresh read of Calendar busy time and a full re-validation immediately before writing.
- Every external write is a durable intent with an idempotency key (job id + version): a retry or replay never
  creates a second event. If an event with the job id already exists on the Calendar, it is reused.
- Calendar success + Notion failure is reported as "Calendar saved; Notion sync pending" and only the Notion write retries.
- Success is reported only after the provider confirms. Never equate "no exception" with a finished business action.
"""
from dataclasses import dataclass, field
from datetime import timedelta

from app.calendar_client import CalendarError
from app.notion_client import NotionError
from app.scheduler import Block, validate


@dataclass
class BookResult:
    ok: bool
    event_id: str = None
    violations: list = field(default_factory=list)
    notion_pending: bool = False
    error: str = None

    def message(self):
        if not self.ok and self.violations:
            return "That time no longer fits: " + ", ".join(self.violations)
        if not self.ok:
            return "Calendar did not save it yet; I'll retry. Nothing is booked."
        return "Booked. Calendar saved; Notion sync pending." if self.notion_pending else "Booked and synced."


def _apply_notion(store, notion, job, event_id):
    key = f"notion-mirror:{job['job_id']}:v{job['version']}"
    store.ensure_intent("notion_mirror", key, {"job_id": job["job_id"], "event_id": event_id})
    try:
        notion.mirror_schedule(job["visit_page_id"], job["start"], job["end"], event_id)
        store.finish_intent(key, True)
        return True
    except NotionError as e:
        store.finish_intent(key, False, error=str(e))
        return False


def book_visit(store, cal, notion, job, client, clients, rules, placed, tz):
    """job: dict(job_id, version, title, start, end, location, notion_url, visit_page_id). Returns BookResult."""
    cand = Block(job["start"], job["end"], client_id=client.id)
    busy = cal.busy(job["start"] - timedelta(days=1), job["end"] + timedelta(days=1))
    # the visit's own existing event (a retry) must not conflict with itself
    own = cal.find_by_job(job["job_id"])
    busy = [b for b in busy if not (own and b.label == job["title"] and b.start == job["start"])]
    violations = validate(cand, client, busy, placed, rules, clients, tz)
    if violations:
        return BookResult(False, violations=violations)

    key = f"calendar-create:{job['job_id']}:v{job['version']}"
    intent = store.ensure_intent("calendar_create", key, {"job_id": job["job_id"]})
    event_id = None
    if intent["status"] == "done":
        import json
        event_id = json.loads(intent["payload_json"]).get("event_id")
    if not event_id:
        try:
            event_id = own or cal.create_event(job["job_id"], job["title"], job["start"], job["end"],
                                               job.get("location"), job.get("notion_url"))
            store.finish_intent(key, True, payload={"event_id": event_id})
        except CalendarError as e:
            store.finish_intent(key, False, error=str(e))
            return BookResult(False, error=str(e))
    ok_notion = _apply_notion(store, notion, job, event_id)
    return BookResult(True, event_id=event_id, notion_pending=not ok_notion)


def retry_pending(store, cal, notion, jobs_by_id):
    """Retry only the pending Notion mirrors (never re-create a Calendar event). Returns number completed."""
    import json
    done = 0
    for it in store.pending_intents():
        if it["kind"] != "notion_mirror":
            continue
        payload = json.loads(it["payload_json"])
        job = jobs_by_id.get(payload["job_id"])
        if job and _apply_notion(store, notion, job, payload["event_id"]):
            done += 1
    return done
