"""The assistant's model layer: builds a bounded context from the DB, runs a short tool loop, enforces reply style.

The model PROPOSES (facts, next question, a week plan, a draft client text). Code validates and writes.
Time math is never done by the model: propose_week calls scheduler.py.

LLM interface (so tests need no API): llm.complete(system, messages, tools) ->
    {"text": str, "tool_calls": [{"id","name","input"}], "assistant_content": [blocks]}
`AnthropicLLM` adapts the Anthropic SDK; `FakeLLM` scripts responses for tests.
"""
import json
import re
from datetime import date, datetime, timedelta

from app import outbox
from app.scheduler import propose_week

MAX_TOOL_ROUNDS = 5
MAX_WORDS = 90

SYSTEM_PROMPT = """You are the scheduling assistant for a one-person cleaning business. The owner speaks Portuguese or English: always reply in her language.

STYLE (strict): 1-3 short sentences, usually under 60 words, at most ONE question per turn. Acknowledge the useful new info briefly, then ask only the next missing question that moves the current decision. Do not send questionnaires. Never re-ask something already in saved facts or the active plan. If she gives several answers at once, save them all and skip those questions. Let her choose the order (a client, a day, or the whole week). Accept "I don't know" and "later" without pressing. Show a week view only if she asks or you reach a review point.

TRUTH RULES: Use tools to save facts (save_fact) as soon as she states them: kind 'explicit' for what she said, 'inferred' only for your own guesses. A one-time exception ("cannot do Tuesday this week") needs effective_to; never turn it into a permanent rule. A correction replaces the old fact. Offering a time to a client is not client confirmation. Say booked/saved only if a tool result says so. Never invent a time, a duration or an availability: times come ONLY from propose_week. If a duration is unknown, say it needs an observation. The owner texts clients herself: when she needs a message, call draft_client_message and tell her it is ready; you never contact clients.

CONTEXT: Saved state and facts are provided under [STATE]. Dates are in the America/Chicago timezone; resolve relative dates ("Tuesday", "tomorrow") against the message time shown. If a reply like "yes" could refer to more than one thing, ask one short clarifying question. If she asks what you remember, call what_do_you_remember; she may ask you to forget a conversational memory (forget_fact); this never changes Notion or Calendar records."""

TOOLS = [
    {"name": "save_fact", "description": "Save a client or business fact the owner stated.",
     "input_schema": {"type": "object", "properties": {
         "key": {"type": "string"}, "value": {"type": "string"},
         "kind": {"type": "string", "enum": ["explicit", "inferred"]},
         "client_id": {"type": "string"}, "effective_to": {"type": "string", "description": "ISO date when a one-time fact expires"}},
         "required": ["key", "value", "kind"]}},
    {"name": "set_current_client", "description": "Set the client currently being discussed.",
     "input_schema": {"type": "object", "properties": {"client_id": {"type": "string"}}, "required": ["client_id"]}},
    {"name": "propose_week", "description": "Ask the scheduler for valid tentative placements for due clients in a date range.",
     "input_schema": {"type": "object", "properties": {
         "first_day": {"type": "string"}, "last_day": {"type": "string"},
         "client_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["first_day", "last_day"]}},
    {"name": "draft_client_message", "description": "Draft a text for the owner to send to a client herself.",
     "input_schema": {"type": "object", "properties": {"client_id": {"type": "string"}, "text": {"type": "string"}},
                      "required": ["client_id", "text"]}},
    {"name": "pause_plan", "description": "Pause the current planning thread (topic change).",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "resume_plan", "description": "Resume the paused planning thread.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "what_do_you_remember", "description": "List saved conversational memories.",
     "input_schema": {"type": "object", "properties": {"client_id": {"type": "string"}}}},
    {"name": "forget_fact", "description": "Delete a conversational memory by id.",
     "input_schema": {"type": "object", "properties": {"fact_id": {"type": "integer"}}, "required": ["fact_id"]}},
]


def check_reply_style(text, overview_requested=False):
    issues = []
    if not overview_requested and len(text.split()) > MAX_WORDS:
        issues.append("too_long")
    if not overview_requested and text.count("?") > 1:
        issues.append("multiple_questions")
    return issues


def build_state(store, chat_id, plan, now, clients=()):
    facts = store.active_facts()
    cur = plan.get("current_client_id") if plan else None
    for c in clients:
        facts += store.active_facts(c.id)
    expired = store.expired_facts(cur) if cur else []
    summary = store.get_summary(chat_id)
    lines = [f"[STATE] now={now.isoformat()} weekday={now.strftime('%A')}"]
    if plan:
        lines.append(f"plan: id={plan['id']} status={plan['status']} range={plan['scope_start']}..{plan['scope_end']} "
                     f"current_client={plan['current_client_id']} draft_v={plan['draft_version']}")
        lines.append(f"last_question={plan['last_question']!r} expected_answer={plan['expected_answer']!r}")
        for pl in store.placements(plan["id"]):
            lines.append(f"placement: client={pl['client_id']} {pl['start_utc']}..{pl['end_utc']} state={pl['state']}")
    if summary:
        lines.append(f"summary: {summary['text']}")
    for f in facts[:60]:
        lines.append(f"fact#{f['id']} client={f['client_id']} {f['key']}={f['value']} ({f['kind']}"
                     f"{', until ' + f['effective_to'] if f['effective_to'] else ''})")
    for f in expired:
        lines.append(f"EXPIRED fact#{f['id']} client={f['client_id']} {f['key']}={f['value']} (ended {f['effective_to']}; do not treat as current)")
    return "\n".join(lines)


def _history_messages(store, chat_id, inbound, n):
    """Recent turns before the new inbound messages, then the new messages merged into one user turn."""
    ids = {m["id"] for m in inbound}
    prior = [m for m in store.recent_messages(chat_id, n + len(inbound)) if m["id"] not in ids][-n:]
    msgs = []

    def add(role, text):
        if msgs and msgs[-1]["role"] == role:
            msgs[-1]["content"] += "\n" + text
        else:
            msgs.append({"role": role, "content": text})
    for m in prior:
        add("user" if m["direction"] == "in" else "assistant", f"[{m['ts_utc'][:16]}] {m['text']}" if m["direction"] == "in" else m["text"])
    for m in inbound:
        add("user", f"[{m['ts_utc'][:16]}] {m['text']}")
    if msgs and msgs[0]["role"] == "assistant":
        msgs.insert(0, {"role": "user", "content": "(earlier conversation)"})
    return msgs


class Turn:
    """Everything one model turn needs; tool handlers write through the store/scheduler."""

    def __init__(self, store, chat_id, plan_id, inbound, cal, clients_provider, rules, tz, now):
        self.store, self.chat_id, self.plan_id, self.inbound = store, chat_id, plan_id, inbound
        self.cal, self.clients_provider, self.rules, self.tz, self.now = cal, clients_provider, rules, tz, now
        self.source_id = inbound[-1]["id"] if inbound else None

    def run_tool(self, name, a):
        s = self.store
        if name == "save_fact":
            fid = s.add_fact(a["key"], a["value"], a["kind"], client_id=a.get("client_id"), chat_id=self.chat_id,
                             source_message_id=self.source_id, effective_to=a.get("effective_to"))
            return {"saved": True, "fact_id": fid}
        if name == "set_current_client":
            s.update_plan(self.plan_id, current_client_id=a["client_id"])
            return {"ok": True}
        if name == "pause_plan":
            s.pause_plan(self.plan_id)
            return {"ok": True}
        if name == "resume_plan":
            s.resume_plan(self.plan_id)
            return {"ok": True}
        if name == "what_do_you_remember":
            return {"memories": s.list_memory(self.chat_id, a.get("client_id"))}
        if name == "forget_fact":
            s.forget_fact(a["fact_id"])
            return {"forgot": a["fact_id"], "note": "conversation memory only; Notion/Calendar records unchanged"}
        if name == "draft_client_message":
            did = outbox.draft_client_message(s, self.chat_id, a["client_id"], a["text"])
            return {"draft_id": did, "status": "draft shown to the owner; she sends it herself"}
        if name == "propose_week":
            return self._propose(a)
        return {"error": f"unknown tool {name}"}

    def _propose(self, a):
        first, last = date.fromisoformat(a["first_day"]), date.fromisoformat(a["last_day"])
        due = [c for c in self.clients_provider() if not a.get("client_ids") or c.id in a["client_ids"]]
        from app.scheduler import make_dt
        from datetime import time
        start, end = make_dt(first, time(0), self.tz), make_dt(last, time(23, 59), self.tz)
        busy = self.cal.busy(start, end)
        fixed = []
        new, uns = propose_week(due, first, last, busy, fixed, self.rules, self.tz)
        plan = self.store.get_plan(self.plan_id)
        self.store.update_plan(self.plan_id, scope_start=a["first_day"], scope_end=a["last_day"],
                               draft_version=plan["draft_version"] + 1)
        for b in new:
            self.store.add_placement(self.plan_id, b.client_id, b.start.isoformat(), b.end.isoformat())
        return {"placements": [{"client_id": b.client_id, "start": b.start.isoformat(), "end": b.end.isoformat()} for b in new],
                "unscheduled": [{"client_id": cid, "reasons": r} for cid, r in uns],
                "note": "tentative only; not offered to clients and not on the Calendar"}


def run_turn(llm, turn: Turn, system_extra_state: str, history, overview_requested=False):
    """Tool loop. Returns the final reply text."""
    system = SYSTEM_PROMPT + "\n\n" + system_extra_state
    messages = list(history)
    text = ""
    for _ in range(MAX_TOOL_ROUNDS):
        resp = llm.complete(system, messages, TOOLS)
        if not resp["tool_calls"]:
            text = resp["text"].strip()
            break
        messages.append({"role": "assistant", "content": resp["assistant_content"]})
        results = []
        for call in resp["tool_calls"]:
            try:
                out = turn.run_tool(call["name"], call["input"])
            except Exception as e:
                out = {"error": f"{type(e).__name__}: {e}"}
            results.append({"type": "tool_result", "tool_use_id": call["id"], "content": json.dumps(out)})
        messages.append({"role": "user", "content": results})
    else:
        text = "Sorry, I got tangled. Can you say that once more?"
    issues = check_reply_style(text, overview_requested)
    if issues:   # one corrective retry, then accept
        messages.append({"role": "assistant", "content": text})
        messages.append({"role": "user", "content": "(system) Too long or too many questions. Rewrite in 1-3 short sentences with at most one question."})
        retry = llm.complete(system, messages, TOOLS)
        if retry["text"].strip() and not retry["tool_calls"]:
            text = retry["text"].strip()
    return text


class AnthropicLLM:
    def __init__(self, api_key, model, max_tokens=700):
        import anthropic
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model, self.max_tokens = model, max_tokens

    def complete(self, system, messages, tools):
        r = self.client.messages.create(model=self.model, max_tokens=self.max_tokens, system=system,
                                        messages=messages, tools=tools)
        text = "".join(b.text for b in r.content if b.type == "text")
        calls = [{"id": b.id, "name": b.name, "input": b.input} for b in r.content if b.type == "tool_use"]
        blocks = [b.model_dump() if hasattr(b, "model_dump") else dict(b) for b in r.content]
        return {"text": text, "tool_calls": calls, "assistant_content": blocks}


class FakeLLM:
    """Scripted responses: each item is {'text': str, 'tools': [(name, input), ...]}."""

    def __init__(self, script):
        self.script, self.calls = list(script), []

    def complete(self, system, messages, tools):
        self.calls.append({"system": system, "messages": [dict(m) for m in messages]})
        step = self.script.pop(0) if self.script else {"text": "Okay."}
        tool_calls = [{"id": f"t{len(self.calls)}_{i}", "name": n, "input": inp} for i, (n, inp) in enumerate(step.get("tools", []))]
        blocks = ([{"type": "text", "text": step["text"]}] if step.get("text") else []) + \
                 [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["input"]} for c in tool_calls]
        return {"text": step.get("text", "") if not tool_calls else "", "tool_calls": tool_calls, "assistant_content": blocks}
