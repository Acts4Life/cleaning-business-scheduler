"""The assistant's durable store. SQLite (WAL). All conversation memory lives here, not in the model prompt.

Key guarantees:
- persist_inbound is idempotent per (chat, telegram message id): a replayed delivery creates no second row.
- commit_turn saves facts, plan state, inbound status and the reply in ONE transaction, so a crash
  never leaves a reply queued without its state (or state saved without its reply).
- queue_outbound is idempotent per key; a reply never marked sent stays pending and is retried, so a
  question that was never delivered is never treated as asked.
- add_fact supersedes older values for the same client+key and flags affected placements for revalidation.
"""
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")
_chat_locks = {}
_chat_locks_guard = threading.Lock()


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def chat_lock(chat_id):
    """Serialize processing per conversation (in-process; the assistant runs as a single container)."""
    with _chat_locks_guard:
        return _chat_locks.setdefault(str(chat_id), threading.Lock())


class Store:
    def __init__(self, path):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(SCHEMA_PATH, encoding="utf-8") as f:
            schema = f.read()
        with self._conn() as c:
            c.executescript(schema)

    @contextmanager
    def _conn(self):
        c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA foreign_keys = ON")
            yield c
        finally:
            c.close()

    @contextmanager
    def tx(self):
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise

    # ---- messages -------------------------------------------------------
    def persist_inbound(self, chat_id, user_id, tg_message_id, text, reply_to=None, ts=None):
        """Store before processing. Returns (message_id, is_new)."""
        with self.tx() as c:
            row = c.execute(
                "SELECT id FROM messages WHERE chat_id=? AND direction='in' AND tg_message_id=?",
                (str(chat_id), str(tg_message_id))).fetchone()
            if row:
                return row["id"], False
            cur = c.execute(
                "INSERT INTO messages(chat_id,user_id,direction,tg_message_id,reply_to_tg_id,text,ts_utc,status)"
                " VALUES(?,?,?,?,?,?,?, 'received')",
                (str(chat_id), str(user_id), "in", str(tg_message_id),
                 str(reply_to) if reply_to else None, text, ts or now_utc()))
            return cur.lastrowid, True

    def unprocessed(self, chat_id):
        """Inbound messages not yet handled, oldest first, so rapid messages are read in order together."""
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM messages WHERE chat_id=? AND direction='in' AND status IN ('received','processing')"
                " ORDER BY id", (str(chat_id),))]

    def recent_messages(self, chat_id, n=12):
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?", (str(chat_id), n)).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ---- outbox ---------------------------------------------------------
    def queue_outbound(self, chat_id, text, key, plan_id=None, conn=None):
        def run(c):
            row = c.execute("SELECT id FROM outbox WHERE idempotency_key=?", (key,)).fetchone()
            if row:
                return row["id"]
            return c.execute(
                "INSERT INTO outbox(chat_id,text,plan_id,idempotency_key,created_utc) VALUES(?,?,?,?,?)",
                (str(chat_id), text, plan_id, key, now_utc())).lastrowid
        if conn is not None:
            return run(conn)
        with self.tx() as c:
            return run(c)

    def pending_outbound(self):
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM outbox WHERE status='pending' ORDER BY id")]

    def mark_sent(self, outbox_id, tg_message_id):
        """Call only after the provider confirms delivery."""
        with self.tx() as c:
            ob = c.execute("SELECT * FROM outbox WHERE id=?", (outbox_id,)).fetchone()
            if not ob or ob["status"] == "sent":
                return
            c.execute("UPDATE outbox SET status='sent', tg_message_id=?, sent_utc=? WHERE id=?",
                      (str(tg_message_id), now_utc(), outbox_id))
            c.execute(
                "INSERT OR IGNORE INTO messages(chat_id,direction,tg_message_id,text,ts_utc,status)"
                " VALUES(?,?,?,?,?, 'sent')",
                (ob["chat_id"], "out", str(tg_message_id), ob["text"], now_utc()))
            c.execute("UPDATE plans SET last_question_out_id="
                      "(SELECT id FROM messages WHERE chat_id=? AND direction='out' AND tg_message_id=?)"
                      " WHERE id=? AND last_question IS NOT NULL AND last_question=?",
                      (ob["chat_id"], str(tg_message_id), ob["plan_id"], ob["text"]))

    # ---- plans ----------------------------------------------------------
    def ensure_active_plan(self, chat_id, title=None, scope_start=None, scope_end=None):
        with self.tx() as c:
            row = c.execute("SELECT id FROM plans WHERE chat_id=? AND status='active' ORDER BY id DESC LIMIT 1",
                            (str(chat_id),)).fetchone()
            if row:
                return row["id"]
            t = now_utc()
            return c.execute(
                "INSERT INTO plans(chat_id,title,scope_start,scope_end,created_utc,updated_utc) VALUES(?,?,?,?,?,?)",
                (str(chat_id), title, scope_start, scope_end, t, t)).lastrowid

    def get_plan(self, plan_id):
        with self._conn() as c:
            r = c.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
            return dict(r) if r else None

    def latest_plan(self, chat_id, statuses=("active", "paused")):
        q = ",".join("?" * len(statuses))
        with self._conn() as c:
            r = c.execute(f"SELECT * FROM plans WHERE chat_id=? AND status IN ({q}) ORDER BY updated_utc DESC, id DESC LIMIT 1",
                          (str(chat_id), *statuses)).fetchone()
            return dict(r) if r else None

    def update_plan(self, plan_id, conn=None, **fields):
        allowed = {"title", "scope_start", "scope_end", "status", "current_client_id", "draft_version",
                   "last_question", "expected_answer", "decisions_json", "unresolved_json"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown plan fields: {bad}")
        for k in ("decisions_json", "unresolved_json"):
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k])
        sets = ",".join(f"{k}=?" for k in fields) + ",updated_utc=?"
        args = (*fields.values(), now_utc(), plan_id)

        def run(c):
            c.execute(f"UPDATE plans SET {sets} WHERE id=?", args)
        if conn is not None:
            run(conn)
        else:
            with self.tx() as c:
                run(c)

    def pause_plan(self, plan_id):
        self.update_plan(plan_id, status="paused")

    def resume_plan(self, plan_id):
        self.update_plan(plan_id, status="active")

    # ---- facts ----------------------------------------------------------
    def add_fact(self, key, value, kind, client_id=None, chat_id=None, source_message_id=None,
                 notion_ref=None, effective_from=None, effective_to=None, conn=None):
        """New value supersedes the current one for the same client+key. Corrections also flag the client's
        placements in active/paused plans for revalidation."""
        if kind not in ("explicit", "inferred"):
            raise ValueError("kind must be 'explicit' or 'inferred'")

        def run(c):
            new_id = c.execute(
                "INSERT INTO facts(chat_id,client_id,key,value,kind,source_message_id,notion_ref,"
                "effective_from,effective_to,created_utc) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (chat_id, client_id, key, value, kind, source_message_id, notion_ref,
                 effective_from, effective_to, now_utc())).lastrowid
            old = c.execute(
                "SELECT id FROM facts WHERE id<>? AND key=? AND superseded_by IS NULL AND "
                "((client_id IS NULL AND ? IS NULL) OR client_id=?)",
                (new_id, key, client_id, client_id)).fetchall()
            for o in old:
                c.execute("UPDATE facts SET superseded_by=? WHERE id=?", (new_id, o["id"]))
            if old and client_id:
                c.execute(
                    "UPDATE draft_placements SET state='needs_revalidation', updated_utc=? "
                    "WHERE client_id=? AND state IN ('tentative','offered') AND plan_id IN "
                    "(SELECT id FROM plans WHERE status IN ('active','paused'))",
                    (now_utc(), client_id))
            return new_id
        if conn is not None:
            return run(conn)
        with self.tx() as c:
            return run(c)

    def active_facts(self, client_id=None, as_of=None):
        """Current, non-superseded facts. Dated facts past effective_to are NOT current."""
        as_of = as_of or now_utc()
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM facts WHERE superseded_by IS NULL AND deleted_utc IS NULL AND "
                "((client_id IS NULL AND ? IS NULL) OR client_id=?) AND "
                "(effective_to IS NULL OR effective_to>=?) ORDER BY id", (client_id, client_id, as_of))]

    def expired_facts(self, client_id=None, as_of=None):
        as_of = as_of or now_utc()
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM facts WHERE superseded_by IS NULL AND deleted_utc IS NULL AND effective_to IS NOT NULL AND effective_to<? AND "
                "((client_id IS NULL AND ? IS NULL) OR client_id=?) ORDER BY id", (as_of, client_id, client_id))]

    # ---- placements -----------------------------------------------------
    def add_placement(self, plan_id, client_id, start_utc, end_utc, state="tentative"):
        with self.tx() as c:
            return c.execute(
                "INSERT INTO draft_placements(plan_id,client_id,start_utc,end_utc,state,updated_utc) VALUES(?,?,?,?,?,?)",
                (plan_id, client_id, start_utc, end_utc, state, now_utc())).lastrowid

    def placements(self, plan_id):
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM draft_placements WHERE plan_id=? ORDER BY id", (plan_id,))]

    # ---- summaries ------------------------------------------------------
    def set_summary(self, chat_id, text, last_message_id):
        with self.tx() as c:
            c.execute("INSERT INTO summaries(chat_id,text,last_message_id,updated_utc) VALUES(?,?,?,?) "
                      "ON CONFLICT(chat_id) DO UPDATE SET text=excluded.text,last_message_id=excluded.last_message_id,"
                      "updated_utc=excluded.updated_utc", (str(chat_id), text, last_message_id, now_utc()))

    def get_summary(self, chat_id):
        with self._conn() as c:
            r = c.execute("SELECT * FROM summaries WHERE chat_id=?", (str(chat_id),)).fetchone()
            return dict(r) if r else None

    # ---- one atomic turn ------------------------------------------------
    def commit_turn(self, chat_id, inbound_ids, reply_text=None, reply_key=None, plan_id=None,
                    facts=(), plan_updates=None):
        """Save facts + plan state + inbound status + queued reply atomically."""
        with self.tx() as c:
            for f in facts:
                self.add_fact(conn=c, chat_id=str(chat_id), **f)
            if plan_id and plan_updates:
                self.update_plan(plan_id, conn=c, **plan_updates)
            if reply_text:
                if not reply_key:
                    raise ValueError("reply_key required (idempotency)")
                self.queue_outbound(chat_id, reply_text, reply_key, plan_id=plan_id, conn=c)
            for mid in inbound_ids:
                c.execute("UPDATE messages SET status='processed' WHERE id=?", (mid,))

    def audit(self, actor, action, detail=None):
        with self.tx() as c:
            c.execute("INSERT INTO audit_log(ts_utc,actor,action,detail_json) VALUES(?,?,?,?)",
                      (now_utc(), actor, action, json.dumps(detail) if detail is not None else None))

    # ---- write intents (Calendar / Notion) -----------------------------
    def ensure_intent(self, kind, key, payload):
        """Idempotent: the same key returns the existing intent (and its status/result) instead of a new one."""
        with self.tx() as c:
            row = c.execute("SELECT * FROM write_intents WHERE idempotency_key=?", (key,)).fetchone()
            if row:
                return dict(row)
            t = now_utc()
            c.execute("INSERT INTO write_intents(kind,idempotency_key,payload_json,created_utc,updated_utc) VALUES(?,?,?,?,?)",
                      (kind, key, json.dumps(payload), t, t))
            return dict(c.execute("SELECT * FROM write_intents WHERE idempotency_key=?", (key,)).fetchone())

    def finish_intent(self, key, ok, payload=None, error=None):
        with self.tx() as c:
            row = c.execute("SELECT * FROM write_intents WHERE idempotency_key=?", (key,)).fetchone()
            merged = json.loads(row["payload_json"])
            if payload:
                merged.update(payload)
            c.execute("UPDATE write_intents SET status=?, payload_json=?, attempts=attempts+1, last_error=?, updated_utc=? "
                      "WHERE idempotency_key=?",
                      ("done" if ok else "pending", json.dumps(merged), error, now_utc(), key))

    def pending_intents(self):
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM write_intents WHERE status='pending' ORDER BY id")]

    # ---- "what do you remember" / forget / retention --------------------
    def list_memory(self, chat_id=None, client_id=None):
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT id,client_id,key,value,kind,effective_to FROM facts WHERE superseded_by IS NULL AND deleted_utc IS NULL "
                "AND (? IS NULL OR chat_id=? OR chat_id IS NULL) AND (? IS NULL OR client_id=?) ORDER BY id",
                (chat_id, chat_id, client_id, client_id))]

    def forget_fact(self, fact_id):
        """Removes a CONVERSATIONAL memory only. Official Notion/Calendar records are untouched."""
        with self.tx() as c:
            c.execute("UPDATE facts SET deleted_utc=? WHERE id=?", (now_utc(), fact_id))

    def purge_old_transcripts(self, days):
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self.tx() as c:
            return c.execute("DELETE FROM messages WHERE ts_utc<? AND status IN ('processed','sent')", (cutoff,)).rowcount

    # ---- outbox failures ------------------------------------------------
    def bump_outbound_attempt(self, outbox_id, max_attempts=5):
        with self.tx() as c:
            c.execute("UPDATE outbox SET attempts=attempts+1, status=CASE WHEN attempts+1>=? THEN 'failed' ELSE 'pending' END "
                      "WHERE id=?", (max_attempts, outbox_id))

    # ---- per-client drafts and threads (v1: The owner sends; hooks for later texting) ----
    def add_draft(self, client_id, text, placement_id=None):
        with self.tx() as c:
            t = now_utc()
            return c.execute("INSERT INTO drafted_messages(client_id,text,placement_id,created_utc,updated_utc) VALUES(?,?,?,?,?)",
                             (client_id, text, placement_id, t, t)).lastrowid

    def set_draft_status(self, draft_id, status):
        with self.tx() as c:
            c.execute("UPDATE drafted_messages SET status=?, updated_utc=? WHERE id=?", (status, now_utc(), draft_id))

    def add_client_thread(self, client_id, direction, text, channel="pasted"):
        with self.tx() as c:
            return c.execute("INSERT INTO client_threads(client_id,direction,text,channel,ts_utc) VALUES(?,?,?,?,?)",
                             (client_id, direction, text, channel, now_utc())).lastrowid

    def client_thread(self, client_id, n=20):
        with self._conn() as c:
            rows = c.execute("SELECT * FROM client_threads WHERE client_id=? ORDER BY id DESC LIMIT ?", (client_id, n)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def chats_with_unprocessed(self):
        with self._conn() as c:
            return [r["chat_id"] for r in c.execute(
                "SELECT DISTINCT chat_id FROM messages WHERE direction='in' AND status IN ('received','processing')")]

