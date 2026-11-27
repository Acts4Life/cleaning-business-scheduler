# Cleaning Business Scheduler

**An AI scheduling assistant for a one-person cleaning business. The owner chats with it, it remembers every client's rules, and it builds a workable week without double-booking.**

## The problem

A solo cleaner runs the business from her phone. Clients text to book, and each one has rules: "only Tuesdays", "mornings only", "never the same day as that other big house", "away next Thursday". All of it lives in her head and in old text threads. Planning a week means juggling all of that around school pickups and appointments, and one missed detail means a double-booking or a wasted drive.

## The solution

A chat assistant (Telegram) that she talks to in plain language, in English or Portuguese:

> **Owner:** Client A can only do Tuesday or Wednesday now. Client C is away next Thursday.
> **Assistant:** Saved both. Want me to plan next week?

It writes every fact down as it hears it, keeps track of the week being planned, and asks one short question at a time. When she asks for a plan, it proposes a week that fits her calendar and every client's rules. Client records stay in her Notion workspace, and confirmed jobs go on her Google Calendar.

The key design choice: **the AI proposes, plain code decides.** The language model understands messages and drafts replies, but every time, overlap, travel buffer and daily limit is checked by ordinary, tested Python. The AI can't invent a time slot, a job length or a booking.

```mermaid
flowchart LR
    O[Owner on Telegram] --> C[Conversation loop]
    C --> AI[Claude: understand and draft]
    C --> S[Scheduler: hard rules in code]
    S --> CAL[(Google Calendar)]
    C --> N[(Notion: clients and visits)]
    C --> DB[(SQLite memory)]
    C --> OUT[Outbox: the only way out]
    OUT --> O
```

## What it changes

- **Nothing gets forgotten.** Client rules are saved the moment she says them, with the date they expire ("away next Thursday" stops applying after Thursday).
- **No double-bookings.** Every slot is re-checked against the live calendar right before it is saved.
- **Planning a week becomes a short conversation** instead of an evening with a paper calendar.
- **She stays in control.** The assistant drafts client texts, and she sends them herself.

**Status:** built and tested (48 automated tests) with fake calendars and a fake AI. The live Telegram, Google and Notion connections are written but not yet proven against real accounts; `python -m app.preflight` checks them once you add yours.

## See it work in 1 minute (no accounts, no API key)

```bash
pip install -r requirements.txt
python -m app.demo
```

It plans a fictional week for six sample clients:

```
Proposed week 2026-03-09 to 2026-03-13 (tentative, nothing booked):

  Mon Mar 09  08:00-10:30  Client D (mornings only)
  Mon Mar 09  11:00-13:00  Client F (away Thursday)
  Tue Mar 10  09:30-12:30  Client A (weekly, Tue/Wed only)
  Tue Mar 10  13:00-15:00  Client E (never the same day as Client C)
  Thu Mar 12  08:00-12:00  Client C (big house)

Could not place:
  Client B (new house, needs a first visit): needs a first visit to learn how long it takes
```

Change `sample-data/clients.json`, `sample-data/calendar.json` or `rules.example.json` and run it again.

Run the tests:

```bash
python -m unittest discover -s tests
```

Chat with the real model in a terminal (needs an Anthropic API key, still no Telegram or calendar):

```bash
export ANTHROPIC_API_KEY=...   ANTHROPIC_MODEL=...
python -m app.cli_chat
```

## Run it for real

1. Copy `.env.example` to `.env` and fill it in: Anthropic key and model, Telegram bot token (from BotFather), the Telegram user ids allowed to talk to it.
2. Copy `rules.example.json` to `rules.json` and set the real working days, hours, travel buffer and daily limits. Only the business owner should set these.
3. Optional, Google Calendar: create a service account, share one "Cleaning Jobs" calendar with it, and set `GOOGLE_SERVICE_ACCOUNT_JSON_PATH` and `APP_CALENDAR_ID`. Until then the assistant refuses to plan rather than ignore real busy time.
4. Optional, Notion: create an internal integration in the owner's workspace, share the client and visit databases with it, copy `notion_map.example.json` to `notion_map.json` and map the property names.
5. `python -m app.preflight` checks every connection without writing anything.
6. Start it: `python -m app.main`, or with Docker: `./deploy.sh`. Back up nightly with `./backup.sh`.

## Safety rules built in

- Refuses to start without its key, bot token and allowlist. Anyone not on the allowlist is ignored.
- Never contacts clients. It drafts the message, and the owner sends it.
- Never invents a job length. Unknown means "needs a first visit".
- Every outgoing message and every calendar or Notion write has an idempotency key, so a crash or retry never sends twice or books twice.
- Messages are saved before they are processed, so nothing is lost if it restarts mid-conversation.
- Notion and Google Calendar stay the source of truth. "Forget that" only clears the assistant's own memory.

## Project layout

```
app/
  conversation.py   per-chat loop: save message, build context, run model, commit atomically
  ai.py             system prompt, tools, short-reply style guard
  scheduler.py      hard rules, slot finder, week planner (no AI here)
  bookings.py       re-check and book: one calendar event per job, Notion mirror with retry
  db.py, schema.sql four memory layers: messages, active plan, facts, summaries
  outbox.py         the single send path
  calendar_client.py, notion_client.py   real adapters plus fakes for tests
  telegram_bot.py, main.py, api.py       chat interface, startup, /health
  backup.py, preflight.py, cli_chat.py, demo.py
docs/ARCHITECTURE.md   design, data ownership, message lifecycle
sample-data/           fictional clients and calendar for the demo
tests/                 48 tests
```

## Build your own

Want this for a different business (lawn care, dog walking, tutoring)? Hand [BUILD-WITH-AI.md](BUILD-WITH-AI.md) to an AI coding assistant, or follow it yourself.

## License

MIT. All names and data in this repo are fictional.
