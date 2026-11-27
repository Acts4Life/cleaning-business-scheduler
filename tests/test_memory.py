"""Persistence-level acceptance checks (the language-level checks need the model and are manual)."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app.db import Store, now_utc

OWNER, ADMIN = "chat-owner", "chat-admin"


def iso(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "assistant.db")
        self.s = Store(self.path)

    def tearDown(self):
        self.dir.cleanup()

    def test_1_restart_recovers_question_client_range_and_draft(self):
        pid = self.s.ensure_active_plan(OWNER, "Next week", "2026-10-12", "2026-10-16")
        self.s.update_plan(pid, current_client_id="client_a", last_question="Offer her Tuesday morning?",
                           expected_answer="yes/no", draft_version=2)
        self.s.add_placement(pid, "client_a", "2026-10-13T14:00:00+00:00", "2026-10-13T17:00:00+00:00")
        reopened = Store(self.path)  # simulates a restart
        plan = reopened.latest_plan(OWNER)
        self.assertEqual(plan["last_question"], "Offer her Tuesday morning?")
        self.assertEqual(plan["current_client_id"], "client_a")
        self.assertEqual((plan["scope_start"], plan["scope_end"]), ("2026-10-12", "2026-10-16"))
        self.assertEqual(plan["draft_version"], 2)
        self.assertEqual(len(reopened.placements(plan["id"])), 1)

    def test_2_expired_availability_is_not_current(self):
        self.s.add_fact("unavailable", "Tuesday", "explicit", client_id="client_c", effective_to=iso(-3))
        self.assertEqual(self.s.active_facts("client_c"), [])
        self.assertEqual(len(self.s.expired_facts("client_c")), 1)  # remembered, but flagged expired

    def test_3_three_facts_in_one_message_all_kept(self):
        mid, _ = self.s.persist_inbound(OWNER, "v", "100", "Client B needs another look, not with Client C, Client A can do Tuesday")
        pid = self.s.ensure_active_plan(OWNER)
        self.s.commit_turn(OWNER, [mid], reply_text="Got it. Want to start with Client A?", reply_key="r-100", plan_id=pid,
                           facts=[
                               dict(key="needs_observation", value="yes", kind="explicit", client_id="client_b", source_message_id=mid),
                               dict(key="not_paired_with", value="client_c", kind="explicit", client_id="client_b", source_message_id=mid),
                               dict(key="available", value="Tuesday", kind="explicit", client_id="client_a", source_message_id=mid),
                           ])
        self.assertEqual(len(self.s.active_facts("client_b")), 2)
        self.assertEqual(len(self.s.active_facts("client_a")), 1)
        self.assertEqual(self.s.unprocessed(OWNER), [])

    def test_4_correction_supersedes_and_flags_drafts(self):
        pid = self.s.ensure_active_plan(OWNER)
        self.s.add_placement(pid, "client_a", "2026-10-13T14:00:00+00:00", "2026-10-13T17:00:00+00:00")
        self.s.add_fact("available_day", "Tuesday", "explicit", client_id="client_a")
        self.s.add_fact("available_day", "Wednesday", "explicit", client_id="client_a")
        current = [f["value"] for f in self.s.active_facts("client_a")]
        self.assertEqual(current, ["Wednesday"])
        self.assertEqual(self.s.placements(pid)[0]["state"], "needs_revalidation")

    def test_5_topic_switch_pauses_and_resumes_same_plan(self):
        pid = self.s.ensure_active_plan(OWNER, "Next week")
        self.s.update_plan(pid, current_client_id="client_c", last_question="Client C next?")
        self.s.pause_plan(pid)
        self.assertEqual(self.s.latest_plan(OWNER)["id"], pid)  # paused plan is preserved
        self.s.resume_plan(pid)
        plan = self.s.get_plan(pid)
        self.assertEqual((plan["status"], plan["current_client_id"]), ("active", "client_c"))

    def test_6_replayed_delivery_creates_no_duplicates(self):
        _, new1 = self.s.persist_inbound(OWNER, "v", "200", "Client A confirmed Tuesday at nine")
        _, new2 = self.s.persist_inbound(OWNER, "v", "200", "Client A confirmed Tuesday at nine")
        self.assertEqual((new1, new2), (True, False))
        a = self.s.queue_outbound(OWNER, "Booked.", "book-client_a-v1")
        b = self.s.queue_outbound(OWNER, "Booked.", "book-client_a-v1")
        self.assertEqual(a, b)
        self.assertEqual(len(self.s.pending_outbound()), 1)

    def test_6b_rapid_messages_are_read_in_order_together(self):
        for i, t in enumerate(["first", "second", "third"]):
            self.s.persist_inbound(OWNER, "v", str(300 + i), t)
        self.assertEqual([m["text"] for m in self.s.unprocessed(OWNER)], ["first", "second", "third"])

    def test_7_undelivered_question_is_not_treated_as_asked(self):
        pid = self.s.ensure_active_plan(OWNER)
        mid, _ = self.s.persist_inbound(OWNER, "v", "400", "help me plan")
        self.s.commit_turn(OWNER, [mid], reply_text="Who first?", reply_key="r-400", plan_id=pid,
                           plan_updates=dict(last_question="Who first?"))
        reopened = Store(self.path)  # crash before sending
        self.assertEqual(len(reopened.pending_outbound()), 1)  # will be retried
        self.assertIsNone(reopened.get_plan(pid)["last_question_out_id"])  # not marked as delivered
        ob = reopened.pending_outbound()[0]
        reopened.mark_sent(ob["id"], "tg-9001")
        self.assertIsNotNone(reopened.get_plan(pid)["last_question_out_id"])
        self.assertEqual(reopened.pending_outbound(), [])

    def test_8_chats_are_isolated(self):
        self.s.persist_inbound(ADMIN, "r", "1", "private question from the admin")
        pid_v = self.s.ensure_active_plan(OWNER)
        pid_r = self.s.ensure_active_plan(ADMIN)
        self.s.update_plan(pid_v, last_question="the owner's pending question")
        self.assertNotEqual(pid_v, pid_r)
        self.assertEqual(self.s.latest_plan(OWNER)["last_question"], "the owner's pending question")
        self.assertIsNone(self.s.latest_plan(ADMIN)["last_question"])
        self.assertEqual(self.s.unprocessed(OWNER), [])

    def test_9_summary_keeps_last_covered_marker(self):
        self.s.set_summary(OWNER, "Planning week of Oct 12; Client A tentative Tuesday.", 42)
        self.s.set_summary(OWNER, "Planning week of Oct 12; Client A confirmed.", 57)
        sm = self.s.get_summary(OWNER)
        self.assertEqual((sm["last_message_id"], "confirmed" in sm["text"]), (57, True))


if __name__ == "__main__":
    unittest.main()
