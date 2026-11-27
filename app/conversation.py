"""Per-chat orchestrator.

handle_incoming: persist the message FIRST (idempotent), then under a per-chat lock read ALL unprocessed messages
in order, build context from the DB, run the model, and commit facts + plan state + inbound status + queued reply
in one transaction. Delivery is separate (outbox.deliver_pending), so a crash never advances past an undelivered
question. recover_pending(): at startup, reprocess chats that have unprocessed inbound messages.

Known limitation: tool writes made during a turn (facts, drafts, tentative placements) are separate transactions
from the final commit. If the process dies mid-turn the message is reprocessed; facts supersede by key so repeats
are harmless, but a draft may be created twice. Business writes (Calendar/Notion) are never done inside a turn:
they go through bookings.py with idempotency keys.
"""
import re
from datetime import datetime

from app import ai
from app.db import chat_lock

OVERVIEW_WORDS = re.compile(r"\b(overview|full week|whole week|show (me )?the week|resumo|semana toda|mostre a semana)\b", re.I)


class Deps:
    def __init__(self, store, llm, cal, clients_provider, rules, tz, now_fn=None):
        self.store, self.llm, self.cal = store, llm, cal
        self.clients_provider, self.rules, self.tz = clients_provider, rules, tz
        self.now_fn = now_fn or (lambda: datetime.now(tz))


def _plan_for_turn(store, chat_id):
    plan = store.latest_plan(chat_id, ("active",))
    if plan:
        return plan
    paused = store.latest_plan(chat_id, ("paused",))
    if paused:
        return paused            # the model can resume_plan; context shows it is paused
    return store.get_plan(store.ensure_active_plan(chat_id, "Planning"))


def handle_incoming(deps: Deps, chat_id, user_id, tg_message_id, text, reply_to=None):
    store = deps.store
    mid, is_new = store.persist_inbound(chat_id, user_id, tg_message_id, text, reply_to)
    if not is_new:
        return []                                  # replayed delivery: nothing to do
    return process_chat(deps, chat_id)


def process_chat(deps: Deps, chat_id):
    store = deps.store
    with chat_lock(chat_id):
        inbound = store.unprocessed(chat_id)
        if not inbound:
            return []
        plan = _plan_for_turn(store, chat_id)
        now = deps.now_fn()
        clients = deps.clients_provider()
        turn = ai.Turn(store, chat_id, plan["id"], inbound, deps.cal, deps.clients_provider, deps.rules, deps.tz, now)
        state = ai.build_state(store, chat_id, store.get_plan(plan["id"]), now, clients)
        history = ai._history_messages(store, chat_id, inbound, n=12)
        overview = any(OVERVIEW_WORDS.search(m["text"]) for m in inbound)
        try:
            reply = ai.run_turn(deps.llm, turn, state, history, overview)
        except Exception:
            # leave the inbound messages unprocessed so they are retried; say nothing misleading
            raise
        last_id = inbound[-1]["id"]
        plan_updates = {"last_question": reply if "?" in reply else None,
                        "expected_answer": None if "?" not in reply else "answer to last_question"}
        store.commit_turn(chat_id, [m["id"] for m in inbound], reply_text=reply, reply_key=f"reply:{chat_id}:{last_id}",
                          plan_id=plan["id"], plan_updates=plan_updates)
        return [r["id"] for r in store.pending_outbound() if r["chat_id"] == str(chat_id)]


def recover_pending(deps: Deps):
    """Run at startup: finish chats interrupted mid-processing. Delivery of queued replies is handled by the sender loop."""
    for chat_id in deps.store.chats_with_unprocessed():
        process_chat(deps, chat_id)
