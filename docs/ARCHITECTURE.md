# The assistant architecture

Status: design plus a working persistence layer. Nothing here is deployed. 

## 1. What the assistant is
A cleaning-business operations agent for the owner. One independent Python service with its own Telegram bot, its own SQLite store, its own Anthropic key and narrow integrations. It helps the owner remember client constraints, negotiate times, and assemble a workable week. The owner texts clients herself in v1; the assistant drafts the message.

Out of scope for v1: sending client texts, payments/payroll (the finance agent owns), house control (the home agent owns), host ops (the infra agent owns).

## 2. Principles
1. **The model proposes, code validates.** All time math, overlap, capacity, pairing bans and writes are deterministic code.
2. **Memory is application state.** Four SQLite layers; no reliance on an in-memory history or a long prompt.
3. **Persist before processing.** Inbound message is stored first; replies go through a durable outbox with idempotency keys.
4. **Notion and Calendar are authoritative** for client facts and confirmed times. The assistant caches and records provenance; it never silently overrides them.
5. **One narrow send path.** Every outgoing message goes through `outbox.queue_*`; client-text sending later plugs in there.
6. **Short answers.** Target 1-3 sentences, one question per turn.

## 3. Components
```
Telegram (the owner, the admin)            Google Calendar            Notion (the owner workspace)
        |                               |                              |
   telegram_bot.py                calendar_client.py             notion_client.py
        |                               |                              |
        +--------------> conversation.py (orchestrator) <--------------+
                              |        |         |
                           ai.py   scheduler.py  outbox.py ---> peers.py (home agent / finance agent events, later)
                              \        |        /
                                    db.py (SQLite, WAL)
```
| Module | Responsibility | State |
|---|---|---|
| `db.py` + `schema.sql` | Durable store, idempotent inbound/outbound, plan state, facts with supersede, summaries, write intents | **Built, tested** |
| `config.py` | Env config, America/Chicago, feature flags | Built |
| `conversation.py` | Per-chat serialized loop: load context -> model -> validate -> save state -> queue reply | **Built, tested** (fake model) |
| `ai.py` | Claude tool-calling loop; builds bounded context from DB; short-reply prompt and style guard | **Built, tested** (fake model); real model unverified |
| `scheduler.py` | Deterministic validator, slot finder, week proposer | **Built, tested** (breaks beyond the travel buffer need the owner's rules) |
| `calendar_client.py` | Read busy/events, create/update confirmed visits, incremental sync tokens | Built (Google adapter unverified live) + Fake + NullCalendar |
| `notion_client.py` | Read/extend existing client, visit, operating-rule data; preserve IDs | Built (needs real schema map; unverified live) + Fake |
| `outbox.py` | The single send path; idempotency; delivery confirmation; v1 client drafts for the owner | **Built, tested** |
| `peers.py` | Versioned schedule events to the home agent, completion hand-off to the finance agent | Built, tested, disabled until a webhook URL is set |
| `api.py`, `telegram_bot.py`, `main.py` | Health endpoint, Telegram interface, fail-closed startup | Built; Telegram unverified live |
| `bookings.py` | Fresh validation, one event per job, partial-failure retry | **Built, tested** (fakes) |
| `backup.py`, `preflight.py`, `cli_chat.py` | Backup and restore proof, go-live checks, terminal chat | Built |

## 4. Message lifecycle
1. Telegram update arrives -> `db.persist_inbound` (dedupe on chat + message id) -> status `received`.
2. Per-chat lock; read in order. If several unprocessed messages exist, process them together before replying.
3. Load: active plan, last unanswered question, recent turns, relevant facts, summary, and needed older excerpts (bounded budget).
4. Model interprets; tools propose facts, placements or drafts.
5. Validator checks any placement or write. Explicit instructions are stored as `explicit` facts; guesses as `inferred`.
6. In one transaction: save facts and plan state, mark inbound `processed`, queue the reply in the outbox with an idempotency key.
7. Sender delivers pending outbox rows and records the Telegram message id. A row never marked sent is retried, so a question that was never delivered is never treated as asked.

## 5. Memory layers (all in the assistant SQLite)
| Layer | Tables | Rule |
|---|---|---|
| Message history | `messages` | Stores in/out, ids, reply refs, timestamps, tool outcomes. |
| Active planning state | `plans`, `draft_placements` | Per chat and task. Paused plans survive topic changes. Time alone never closes a plan. |
| Durable facts | `facts` | Explicit vs inferred, source message or Notion ref, effective dates, supersede chain. A correction supersedes and flags affected drafts for revalidation. "Cannot do Tuesday this week" is a dated fact, not a permanent rule. |
| Conversation summary | `summaries` | Brief summary with last-covered-message marker; originals retained. |

State is separated by `chat_id`. The admin's private chat never replaces the owner's pending question. Retention policy is explicit config (`TRANSCRIPT_RETENTION_DAYS`, default 365); inactivity timeout is not retention.

## 6. Data ownership
| Information | Authoritative home |
|---|---|
| Client profile, availability, service rules, visit notes | the owner's Notion workspace |
| Confirmed appointment time | Google Calendar "Cleaning Jobs" |
| Draft placements, alternatives | the assistant SQLite |
| Completed visit details | Existing Notion business log (the finance agent mirrors it; the assistant does not insert into the finance agent) |
| Payments and financial conclusions | the finance agent |
| IDs, versions, cursors, retries, audit | the assistant SQLite |

## 7. Writes and reliability
- Every external write first becomes a `write_intents` row with a unique idempotency key (job id + target + version).
- Retry with backoff; Calendar success followed by Notion failure shows "Calendar saved; Notion sync pending" and retries only the Notion write.
- Never treat HTTP 200 as success; check the application result (some APIs report errors inside a 200 response).
- Fresh read of Calendar and Notion before any booking. Polling first; webhooks later.
- Time: store UTC instants, preserve local zone America/Chicago, resolve relative dates against the original message time.

## 8. Security and credentials
- Dedicated Anthropic key, Telegram bot token, Notion integration token (created in the owner's workspace) and a Google service account shared only on the dedicated calendar. All in one `.env` on the host, never in git, never in chat.
- No client data in git. Container runs as non-root with one data volume.
- Telegram allowlist: The admin and the owner ids from env.
- Fail closed: if the API key env var is missing, refuse to start (never fall back to a built-in default).

## 9. Deployment target
Container `booking-assistant` on app-server, own network alias, data volume `/data`, restart policy, `/health`. Gate before live use: working nightly backup of the SQLite file to the NAS and one proven restore. Recreate (do not just restart) after any env change.

## 10. Future hooks already in the schema
`drafted_messages` (per-client draft records with status draft/copied/approved/sent), `client_threads`, `contact_prefs` (sms_ok, preferred hours, opt_out), and the single send path in `outbox.py`, so client texting with the owner's approval can be added later without redesign.

## 11. Build order
Phase 0 map the real workflow and Notion schema -> 1 capture and recall (this layer) -> 2 draft planner -> 3 confirmed bookings -> 4 the home agent/the finance agent coordination -> 5 voice, recurrence, routing, client texting.

## 12. Acceptance tests
Persistence, scheduling, booking and conversation-flow checks are automated (47 tests across `tests/`); persistence checks are in `tests/test_memory.py` (restart recovery, three facts in one message, correction supersedes, replay dedupe, chat isolation, unsent outbox survives restart, expired availability not treated as current). Language-level checks (short replies, one question, ambiguous "yes") need the model and are manual until `ai.py` exists.
