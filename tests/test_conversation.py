import os
import tempfile
import unittest
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from app import ai, outbox
from app.ai import FakeLLM, check_reply_style
from app.calendar_client import FakeCalendar
from app.conversation import Deps, handle_incoming, process_chat, recover_pending
from app.db import Store
from app.scheduler import ClientSpec, Rules

TZ = ZoneInfo("America/Chicago")
V = "chat-owner"
NOW = datetime(2026, 10, 12, 9, 0, tzinfo=TZ)   # Monday


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "assistant.db")
        self.cal = FakeCalendar()
        self.clients = [ClientSpec("client_a", name="Client A", allowed_days=(1, 2), duration_range=(150, 180)),
                        ClientSpec("client_b", name="Client B", needs_observation=True)]

    def tearDown(self):
        self.dir.cleanup()

    def deps(self, script, store=None):
        store = store or Store(self.path)
        return Deps(store, FakeLLM(script), self.cal, lambda: self.clients, Rules(), TZ, now_fn=lambda: NOW)

    def test_three_facts_one_question_and_replay_is_ignored(self):
        d = self.deps([
            {"tools": [("save_fact", dict(key="not_paired_with", value="client_c", kind="explicit", client_id="client_b")),
                       ("save_fact", dict(key="available_day", value="Tuesday", kind="explicit", client_id="client_a")),
                       ("set_current_client", dict(client_id="client_a"))]},
            {"text": "Got it. Offer Client A Tuesday morning?"}])
        out = handle_incoming(d, V, "v", "10", "Client B not with Client C. Client A can do Tuesday.")
        self.assertEqual(len(out), 1)
        self.assertEqual(len(d.store.active_facts("client_b")), 1)
        self.assertEqual(len(d.store.active_facts("client_a")), 1)
        calls_before = len(d.llm.calls)
        self.assertEqual(handle_incoming(d, V, "v", "10", "Client B not with Client C. Client A can do Tuesday."), [])  # replay
        self.assertEqual(len(d.llm.calls), calls_before)
        self.assertEqual(len(d.store.pending_outbound()), 1)
        plan = d.store.latest_plan(V)
        self.assertEqual((plan["current_client_id"], plan["last_question"]), ("client_a", "Got it. Offer Client A Tuesday morning?"))

    def test_restart_after_gap_context_contains_question_and_facts(self):
        d1 = self.deps([{"tools": [("save_fact", dict(key="available_day", value="Tuesday", kind="explicit", client_id="client_a")),
                                   ("set_current_client", dict(client_id="client_a"))]},
                        {"text": "Offer Client A Tuesday morning?"}])
        handle_incoming(d1, V, "v", "20", "Client A can do Tuesday")
        d2 = self.deps([{"text": "We left Client A tentative. Still waiting on her reply?"}], store=Store(self.path))  # restart
        handle_incoming(d2, V, "v", "21", "any news?")
        system = d2.llm.calls[0]["system"]
        self.assertIn("last_question='Offer Client A Tuesday morning?'", system)
        self.assertIn("available_day=Tuesday", system)
        self.assertIn("current_client=client_a", system)

    def test_rapid_messages_are_read_together_in_order_with_one_reply(self):
        d = self.deps([{"text": "Got all three. Who first?"}])
        d.store.persist_inbound(V, "v", "30", "first")
        d.store.persist_inbound(V, "v", "31", "second")
        out = handle_incoming(d, V, "v", "32", "third")
        self.assertEqual(len(d.llm.calls), 1)
        last_user = d.llm.calls[0]["messages"][-1]["content"]
        self.assertTrue(last_user.index("first") < last_user.index("second") < last_user.index("third"))
        self.assertEqual(len(out), 1)

    def test_crash_mid_turn_is_recovered_without_losing_the_message(self):
        class Boom(FakeLLM):
            def complete(self, *a, **k):
                raise RuntimeError("model outage")
        d = self.deps([])
        d.llm = Boom([])
        d.store.persist_inbound(V, "v", "40", "help me plan")
        with self.assertRaises(RuntimeError):
            process_chat(d, V)
        self.assertEqual(len(d.store.unprocessed(V)), 1)       # still there
        d2 = self.deps([{"text": "Who first?"}], store=Store(self.path))
        recover_pending(d2)
        self.assertEqual(d2.store.unprocessed(V), [])
        self.assertEqual(len(d2.store.pending_outbound()), 1)

    def test_long_reply_gets_one_corrective_retry(self):
        long = "word " * 120 + "?"
        d = self.deps([{"text": long}, {"text": "Client A Tuesday morning?"}])
        handle_incoming(d, V, "v", "50", "plan")
        self.assertEqual(d.store.pending_outbound()[0]["text"], "Client A Tuesday morning?")
        self.assertEqual(check_reply_style(long), ["too_long"])
        self.assertEqual(check_reply_style("a? b?"), ["multiple_questions"])
        self.assertEqual(check_reply_style(long, overview_requested=True), [])

    def test_propose_week_never_invents_times_and_flags_observation(self):
        d = self.deps([{"tools": [("propose_week", dict(first_day="2026-10-13", last_day="2026-10-14"))]},
                       {"text": "Client A fits Tuesday morning. Client B needs another observation first."}])
        handle_incoming(d, V, "v", "60", "help me plan next week")
        plan = d.store.latest_plan(V)
        pls = d.store.placements(plan["id"])
        self.assertEqual([p["client_id"] for p in pls], ["client_a"])
        self.assertEqual(pls[0]["state"], "tentative")
        self.assertEqual(plan["draft_version"], 1)
        tool_result = d.llm.calls[1]["messages"][-1]["content"][0]["content"]
        self.assertIn("needs_observation", tool_result)
        self.assertIn("not offered to clients", tool_result)

    def test_tool_error_does_not_crash_the_turn(self):
        d = self.deps([{"tools": [("save_fact", dict(key="x"))]}, {"text": "Okay. Which client?"}])
        out = handle_incoming(d, V, "v", "70", "something")
        self.assertEqual(len(out), 1)

    def test_draft_goes_to_owner_never_to_client_and_what_do_you_remember(self):
        d = self.deps([{"tools": [("save_fact", dict(key="prefers", value="mornings", kind="explicit", client_id="client_a")),
                                  ("draft_client_message", dict(client_id="client_a", text="Hi Client A, does Tuesday at 9 work?")),
                                  ("what_do_you_remember", dict(client_id="client_a"))]},
                       {"text": "Draft is ready for you to send."}])
        handle_incoming(d, V, "v", "80", "text Client A about Tuesday")
        texts = [r["text"] for r in d.store.pending_outbound()]
        self.assertTrue(any(t.startswith("Draft for the client") for t in texts))
        with d.store._conn() as c:
            row = c.execute("SELECT status FROM drafted_messages").fetchone()
        self.assertEqual(row["status"], "draft")
        result = d.llm.calls[1]["messages"][-1]["content"][2]["content"]
        self.assertIn("mornings", result)

    def test_forget_affects_conversation_memory_only(self):
        d = self.deps([{"tools": [("save_fact", dict(key="prefers", value="mornings", kind="explicit", client_id="client_a"))]},
                       {"text": "Saved. Anything else?"}])
        handle_incoming(d, V, "v", "90", "Client A likes mornings")
        fid = d.store.active_facts("client_a")[0]["id"]
        d.store.forget_fact(fid)
        self.assertEqual(d.store.active_facts("client_a"), [])
        self.assertEqual(d.store.list_memory(V, "client_a"), [])

    def test_delivery_failure_keeps_row_pending_and_success_records_question(self):
        d = self.deps([{"text": "Who first?"}])
        handle_incoming(d, V, "v", "100", "plan")
        def bad(chat, text):
            raise ConnectionError("telegram down")
        self.assertEqual(outbox.deliver_pending(d.store, bad), 0)
        self.assertEqual(len(d.store.pending_outbound()), 1)
        self.assertEqual(outbox.deliver_pending(d.store, lambda c, t: "tg-1"), 1)
        self.assertEqual(d.store.pending_outbound(), [])
        self.assertIsNotNone(d.store.latest_plan(V)["last_question_out_id"])

    def test_tentative_state_is_visible_to_the_model(self):
        d = self.deps([{"tools": [("propose_week", dict(first_day="2026-10-13", last_day="2026-10-13"))]}, {"text": "Offer Tuesday?"},
                       ])
        handle_incoming(d, V, "v", "110", "plan")
        d2 = self.deps([{"text": "ok"}], store=Store(self.path))
        handle_incoming(d2, V, "v", "111", "yes")
        self.assertIn("state=tentative", d2.llm.calls[0]["system"])


if __name__ == "__main__":
    unittest.main()
