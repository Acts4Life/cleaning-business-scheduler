# Build this with an AI assistant

Paste this file, or the repo link, into Claude, ChatGPT or Codex and say: "Build this for my business, step by step." It is also a checklist if you build by hand.

## 1. What you are building

A chat assistant for a small service business that books visits (cleaning, lawn care, pet care, tutoring). The owner talks to it on Telegram. It remembers client rules, plans a week that respects them, books confirmed visits on Google Calendar and mirrors them to Notion. It never contacts clients itself.

**Core rule: the model proposes, code validates.** The AI reads messages and drafts replies. All scheduling math lives in plain, tested code the AI calls as a tool.

## 2. Stack

- Python 3.12, standard library plus: `anthropic`, `pytelegrambotapi`, `flask`, `google-api-python-client`, `google-auth`, `python-dotenv`, `tzdata`
- SQLite (WAL mode) for memory. No other database.
- Docker, optional

## 3. Accounts the owner will need (only for the live version)

| What | Where | Used for |
|---|---|---|
| Anthropic API key | console.anthropic.com | The conversation model. Set a monthly spend cap. |
| Telegram bot | Message @BotFather, `/newbot` | The chat interface |
| Google service account | Google Cloud console, Calendar API enabled | Reading busy time and saving visits on one shared calendar |
| Notion internal integration | Notion settings, Connections | Reading the client list and updating visit records |

The demo and the tests need none of these.

## 4. Build order (each step ends with passing tests)

1. **Scheduler** (`app/scheduler.py`): `Rules`, `ClientSpec`, `Block`; `validate()` returns violation codes (outside_hours, client_day, client_window, overlap_busy, travel_buffer, daily_cap, heavy_limit, banned_pair, ...). `find_slots()` and `propose_week()` place the most constrained client first. Add durations in UTC so daylight saving never changes a job's length. Unknown duration returns no slot, never a guess. *Done when `tests/test_scheduler.py` passes.*
2. **Memory store** (`app/schema.sql`, `app/db.py`): messages (deduplicated by chat and message id), outbox with idempotency keys, plans and draft placements, facts with explicit/inferred kind, expiry date and a supersede chain, summaries, write intents. `commit_turn()` saves facts, plan, inbound status and reply in one transaction. *Done when `tests/test_memory.py` passes.*
3. **Outbox** (`app/outbox.py`): the only send path. Mark a row sent only after the provider returns a message id.
4. **AI layer** (`app/ai.py`, `app/conversation.py`): a system prompt with style rules (1 to 3 sentences, at most one question) and truth rules (save facts with tools, times come only from the scheduler, never claim a booking a tool did not confirm). Tools: save_fact, set_current_client, propose_week, draft_client_message, pause_plan, resume_plan, what_do_you_remember, forget_fact. Add a style check with one corrective retry. Use a `FakeLLM` for tests. *Done when `tests/test_conversation.py` passes.*
5. **Bookings** (`app/bookings.py`, `app/calendar_client.py`, `app/notion_client.py`): fresh re-validation right before writing; one calendar event per job id, stored in private extended properties; if the calendar write works but Notion fails, report "Calendar saved; Notion sync pending" and retry only Notion. Write fakes for both services. *Done when `tests/test_bookings.py` passes.*
6. **Ops** (`app/main.py`, `app/telegram_bot.py`, `app/api.py`, `app/backup.py`, `app/preflight.py`): fail closed on missing secrets; Telegram allowlist; `/health` reports pending work; SQLite online backup plus a verify command; a preflight that checks each connection read-only. *Done when `tests/test_ops.py` passes.*
7. **Demo** (`app/demo.py`, `sample-data/`): runs the scheduler on fictional clients with no keys. *Done when `python -m app.demo` prints a week and `tests/test_demo.py` passes.*

## 5. Adapting it to another business

- Different rules (for example "max 3 lawns a day", "no dogs together"): add a field to `ClientSpec` or `Rules` and one check in `validate()`, plus a test.
- Different chat app: replace `telegram_bot.py`; keep the outbox as the only send path.
- No Notion: leave `NOTION_TOKEN` empty and it runs on its own memory, or swap `notion_client.py` for a Google Sheets or Airtable adapter with the same two methods.
- Different language: change the language line in the system prompt in `app/ai.py`.

## 6. Rules to keep

- Never let the model pick times; it must call the scheduler.
- Never send to a client automatically in the first version.
- Persist every message before processing it; queue every reply before sending it.
- Keep secrets in `.env` only. Never commit them.
