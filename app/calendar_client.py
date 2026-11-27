"""Google Calendar access for the assistant.

Auth: a service account that has been SHARED on the dedicated "Cleaning Jobs" calendar (and, read-only /
free-busy, on any personal calendars the owner chooses). No OAuth refresh token, so no weekly expiry.
Every business event carries the job id in private extended properties; private client notes stay out of events.

`FakeCalendar` implements the same interface for tests and local runs.
"""
import json
from datetime import datetime, timedelta, timezone

from app.scheduler import Block


class CalendarError(Exception):
    pass


class SyncTokenInvalid(CalendarError):
    """Calendar rejected the incremental sync token (HTTP 410): do a full resync."""


class FakeCalendar:
    def __init__(self):
        self.events = {}          # event_id -> dict
        self.busy_blocks = []     # personal busy time
        self.fail_next = 0
        self._n = 0

    def busy(self, start, end):
        return [b for b in self.busy_blocks if b.start < end and start < b.end] + \
               [Block(e["start"], e["end"], label=e["title"]) for e in self.events.values()
                if e["start"] < end and start < e["end"]]

    def find_by_job(self, job_id):
        for eid, e in self.events.items():
            if e["job_id"] == job_id:
                return eid
        return None

    def create_event(self, job_id, title, start, end, location=None, notion_url=None):
        if self.fail_next:
            self.fail_next -= 1
            raise CalendarError("simulated calendar outage")
        self._n += 1
        eid = f"evt{self._n}"
        self.events[eid] = dict(job_id=job_id, title=title, start=start, end=end, location=location, notion_url=notion_url)
        return eid

    def update_event(self, event_id, **fields):
        self.events[event_id].update(fields)

    def list_changes(self, sync_token=None):
        return list(self.events.items()), "token-" + str(self._n)


class GoogleCalendar:
    """Thin wrapper over the Calendar v3 API (lazy imports so tests need no Google libraries)."""

    def __init__(self, service_account_json_path, business_calendar_id, personal_calendar_ids=()):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        creds = service_account.Credentials.from_service_account_file(
            service_account_json_path, scopes=["https://www.googleapis.com/auth/calendar"])
        self.svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
        self.cal_id = business_calendar_id
        self.personal = list(personal_calendar_ids)

    def _call(self, req):
        from googleapiclient.errors import HttpError
        try:
            return req.execute()
        except HttpError as e:
            if e.resp.status == 410:
                raise SyncTokenInvalid(str(e))
            raise CalendarError(f"calendar API error {e.resp.status}")

    def busy(self, start, end):
        ids = [self.cal_id, *self.personal]
        body = {"timeMin": start.isoformat(), "timeMax": end.isoformat(), "items": [{"id": i} for i in ids]}
        res = self._call(self.svc.freebusy().query(body=body))
        out = []
        for cid, data in res.get("calendars", {}).items():
            for b in data.get("busy", []):
                out.append(Block(datetime.fromisoformat(b["start"].replace("Z", "+00:00")),
                                 datetime.fromisoformat(b["end"].replace("Z", "+00:00")), label=cid))
        return out

    def find_by_job(self, job_id):
        res = self._call(self.svc.events().list(calendarId=self.cal_id, privateExtendedProperty=f"booking_job_id={job_id}",
                                                showDeleted=False, maxResults=5))
        items = res.get("items", [])
        return items[0]["id"] if items else None

    def create_event(self, job_id, title, start, end, location=None, notion_url=None):
        body = {"summary": title,
                "start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()},
                "extendedProperties": {"private": {"booking_job_id": job_id}}}
        if location:
            body["location"] = location
        if notion_url:
            body["description"] = notion_url          # link only; no private client notes
        return self._call(self.svc.events().insert(calendarId=self.cal_id, body=body))["id"]

    def update_event(self, event_id, **fields):
        body = {}
        if "title" in fields:
            body["summary"] = fields["title"]
        if "start" in fields:
            body["start"] = {"dateTime": fields["start"].isoformat()}
        if "end" in fields:
            body["end"] = {"dateTime": fields["end"].isoformat()}
        self._call(self.svc.events().patch(calendarId=self.cal_id, eventId=event_id, body=body))

    def list_changes(self, sync_token=None):
        """Incremental sync. On an invalid token raise SyncTokenInvalid; caller does a full resync and keeps its own job history."""
        events, page = [], None
        while True:
            kw = dict(calendarId=self.cal_id, showDeleted=True, pageToken=page)
            if sync_token:
                kw["syncToken"] = sync_token
            else:
                kw["timeMin"] = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
            res = self._call(self.svc.events().list(**kw))
            events += res.get("items", [])
            page = res.get("nextPageToken")
            if not page:
                return [(e["id"], e) for e in events], res.get("nextSyncToken")


class NullCalendar:
    """Used until Calendar access is set up. Refuses to answer, so planning never ignores real busy time."""

    def busy(self, start, end):
        raise CalendarError("Calendar is not connected yet")

    def find_by_job(self, job_id):
        return None

    def create_event(self, *a, **k):
        raise CalendarError("Calendar is not connected yet")

    def update_event(self, *a, **k):
        raise CalendarError("Calendar is not connected yet")

    def list_changes(self, sync_token=None):
        raise CalendarError("Calendar is not connected yet")
