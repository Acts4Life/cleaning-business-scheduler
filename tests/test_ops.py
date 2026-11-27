import json
import os
import tempfile
import unittest
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from app import backup, config, peers
from app.api import create_app
from app.calendar_client import CalendarError, NullCalendar
from app.db import Store
from app.rules import load_rules

TZ = ZoneInfo("America/Chicago")


class OpsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "assistant.db")
        self.store = Store(self.path)

    def tearDown(self):
        self.dir.cleanup()

    def test_backup_is_consistent_and_restorable(self):
        self.store.persist_inbound("c", "u", "1", "hello")
        self.store.add_fact("k", "v", "explicit", client_id="x")
        out = backup.backup(self.path, os.path.join(self.dir.name, "bk"))
        ok, counts = backup.verify(out)
        self.assertTrue(ok)
        self.assertEqual((counts["messages"], counts["facts"]), (1, 1))
        restored = Store(out)                       # restore proof: open the backup as the live DB
        self.assertEqual(restored.recent_messages("c")[0]["text"], "hello")
        self.assertEqual(backup.prune(os.path.join(self.dir.name, "bk"), 1), 1)

    def test_peer_schedule_event_has_no_client_data_and_is_idempotent(self):
        s, e = datetime(2026, 10, 13, 9, tzinfo=TZ), datetime(2026, 10, 13, 15, tzinfo=TZ)
        ev = peers.build_schedule_event("2026-10-13", 1, s, e)
        self.assertFalse(peers.FORBIDDEN_KEYS & set(ev))
        sent = []
        post = lambda url, body: sent.append(body) or True
        self.assertEqual(peers.publish(self.store, None, ev, post), "disabled")
        self.assertEqual(peers.publish(self.store, "http://n8n/x", ev, post), "sent")
        self.assertEqual(peers.publish(self.store, "http://n8n/x", ev, post), "duplicate")
        self.assertEqual(len(sent), 1)
        ev2 = peers.build_schedule_event("2026-10-13", 2, s, e)           # new version replaces the old one
        self.assertEqual(peers.publish(self.store, "http://n8n/x", ev2, post), "sent")

    def test_peer_publish_failure_stays_pending(self):
        ev = peers.build_completion_event("visit-1")
        def boom(url, body):
            raise ConnectionError("down")
        self.assertEqual(peers.publish(self.store, "http://n8n/x", ev, boom), "pending")
        self.assertEqual(len(self.store.pending_intents()), 1)

    def test_health_endpoint_reports_pending_work(self):
        self.store.queue_outbound("c", "hi", "k1")
        client = create_app(self.store).test_client()
        r = client.get("/health")
        body = r.get_json()
        self.assertEqual((r.status_code, body["pending_outbox"], body["db"]), (200, 1, True))

    def test_fail_closed_without_required_secret(self):
        os.environ.pop("ANTHROPIC_API_KEY", None)
        with self.assertRaises(RuntimeError):
            config.require("ANTHROPIC_API_KEY")

    def test_null_calendar_refuses_to_plan_instead_of_ignoring_busy_time(self):
        with self.assertRaises(CalendarError):
            NullCalendar().busy(datetime.now(timezone.utc), datetime.now(timezone.utc))

    def test_rules_defaults_and_file(self):
        self.assertEqual(load_rules(os.path.join(self.dir.name, "none.json")).max_daily_minutes, 360)
        p = os.path.join(self.dir.name, "rules.json")
        json.dump({"workdays": ["tue", "wed"], "day_start": "09:30", "day_end": "14:00", "max_daily_minutes": 240}, open(p, "w"))
        r = load_rules(p)
        self.assertEqual((r.workdays, r.day_start, r.day_end, r.max_daily_minutes), ((1, 2), time(9, 30), time(14, 0), 240))

    def test_transcript_retention_purges_only_old_processed_messages(self):
        mid, _ = self.store.persist_inbound("c", "u", "1", "old", ts="2020-01-01T00:00:00+00:00")
        self.store.commit_turn("c", [mid])
        self.store.persist_inbound("c", "u", "2", "old but unprocessed", ts="2020-01-01T00:00:00+00:00")
        self.assertEqual(self.store.purge_old_transcripts(365), 1)
        self.assertEqual(len(self.store.unprocessed("c")), 1)


if __name__ == "__main__":
    unittest.main()
