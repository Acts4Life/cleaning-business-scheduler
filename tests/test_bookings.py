import os
import tempfile
import unittest
from datetime import date, time
from zoneinfo import ZoneInfo

from app.bookings import book_visit, retry_pending
from app.calendar_client import FakeCalendar
from app.db import Store
from app.notion_client import FakeNotion
from app.scheduler import Block, ClientSpec, Rules, add_minutes, make_dt

TZ = ZoneInfo("America/Chicago")
D = date(2026, 10, 13)  # Tuesday


def job(version=1, start_h=9):
    s = make_dt(D, time(start_h), TZ)
    return dict(job_id="job-client_a-1", version=version, title="Client A - clean", start=s,
                end=add_minutes(s, 180), location="(address kept in Notion)", notion_url="https://notion.so/x",
                visit_page_id="visit-page-1")


class BookingTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.dir.name, "a.db"))
        self.cal, self.notion = FakeCalendar(), FakeNotion()
        self.client = ClientSpec("client_a", duration_range=(150, 180))
        self.args = dict(client=self.client, clients={"client_a": self.client}, rules=Rules(), placed=[], tz=TZ)

    def tearDown(self):
        self.dir.cleanup()

    def book(self, j):
        return book_visit(self.store, self.cal, self.notion, j, **self.args)

    def test_one_booking_creates_exactly_one_event(self):
        r1, r2, r3 = self.book(job()), self.book(job()), self.book(job())
        self.assertTrue(r1.ok and r2.ok and r3.ok)
        self.assertEqual(len(self.cal.events), 1)
        self.assertEqual(r1.event_id, r2.event_id)
        self.assertEqual(r1.message(), "Booked and synced.")

    def test_revalidates_against_fresh_calendar_before_writing(self):
        self.cal.busy_blocks.append(Block(make_dt(D, time(10), TZ), make_dt(D, time(11), TZ), label="dentist"))
        r = self.book(job())
        self.assertFalse(r.ok)
        self.assertIn("overlap_busy", r.violations)
        self.assertEqual(self.cal.events, {})

    def test_calendar_outage_books_nothing_and_retry_works_once(self):
        self.cal.fail_next = 1
        r = self.book(job())
        self.assertFalse(r.ok)
        self.assertEqual(self.cal.events, {})
        r2 = self.book(job())
        self.assertTrue(r2.ok)
        self.assertEqual(len(self.cal.events), 1)

    def test_calendar_ok_notion_down_then_retry_without_second_event(self):
        self.notion.fail_next = 1
        r = self.book(job())
        self.assertTrue(r.ok and r.notion_pending)
        self.assertEqual(r.message(), "Booked. Calendar saved; Notion sync pending.")
        self.assertEqual(len(self.cal.events), 1)
        done = retry_pending(self.store, self.cal, self.notion, {"job-client_a-1": job()})
        self.assertEqual(done, 1)
        self.assertEqual(len(self.cal.events), 1)
        self.assertEqual(self.notion.mirrors["visit-page-1"][2], r.event_id)
        self.assertEqual(self.store.pending_intents(), [])

    def test_new_version_is_a_new_intent_but_reuses_existing_event_for_same_job(self):
        r1 = self.book(job(version=1))
        r2 = self.book(job(version=2))   # same job id: existing event is reused, not duplicated
        self.assertEqual(len(self.cal.events), 1)
        self.assertEqual(r1.event_id, r2.event_id)


if __name__ == "__main__":
    unittest.main()
