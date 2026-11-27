PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Layer 1: message history
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  user_id TEXT,
  direction TEXT NOT NULL CHECK (direction IN ('in','out')),
  tg_message_id TEXT,
  reply_to_tg_id TEXT,
  text TEXT NOT NULL,
  tool_outcome TEXT,
  ts_utc TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'received' CHECK (status IN ('received','processing','processed','failed','sent'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_messages_dedupe
  ON messages(chat_id, direction, tg_message_id) WHERE tg_message_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_messages_chat_ts ON messages(chat_id, ts_utc);

-- Outbox: every reply is queued here with an idempotency key
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  text TEXT NOT NULL,
  plan_id INTEGER,
  idempotency_key TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  tg_message_id TEXT,
  created_utc TEXT NOT NULL,
  sent_utc TEXT
);

-- Layer 2: active planning state
CREATE TABLE IF NOT EXISTS plans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT NOT NULL,
  title TEXT,
  scope_start TEXT,
  scope_end TEXT,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','done')),
  current_client_id TEXT,
  draft_version INTEGER NOT NULL DEFAULT 0,
  last_question TEXT,
  last_question_out_id INTEGER,
  expected_answer TEXT,
  decisions_json TEXT NOT NULL DEFAULT '[]',
  unresolved_json TEXT NOT NULL DEFAULT '[]',
  created_utc TEXT NOT NULL,
  updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS draft_placements (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  plan_id INTEGER NOT NULL REFERENCES plans(id),
  client_id TEXT NOT NULL,
  start_utc TEXT,
  end_utc TEXT,
  state TEXT NOT NULL DEFAULT 'tentative'
    CHECK (state IN ('tentative','offered','client_confirmed','saved','needs_revalidation','cancelled')),
  version INTEGER NOT NULL DEFAULT 1,
  calendar_event_id TEXT,
  updated_utc TEXT NOT NULL
);

-- Layer 3: durable facts with provenance and supersede chain
CREATE TABLE IF NOT EXISTS facts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT,
  client_id TEXT,
  key TEXT NOT NULL,
  value TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('explicit','inferred')),
  source_message_id INTEGER REFERENCES messages(id),
  notion_ref TEXT,
  effective_from TEXT,
  effective_to TEXT,
  superseded_by INTEGER REFERENCES facts(id),
  deleted_utc TEXT,
  created_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_facts_client_key ON facts(client_id, key);

-- Layer 4: conversation summary
CREATE TABLE IF NOT EXISTS summaries (
  chat_id TEXT PRIMARY KEY,
  text TEXT NOT NULL,
  last_message_id INTEGER NOT NULL,
  updated_utc TEXT NOT NULL
);

-- External writes (Calendar, Notion): intent first, then execute, retry safely
CREATE TABLE IF NOT EXISTS write_intents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  payload_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','done','failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  created_utc TEXT NOT NULL,
  updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_cursors (
  name TEXT PRIMARY KEY,
  cursor TEXT,
  updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_utc TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  detail_json TEXT
);

-- Hooks for later client texting (unused in v1; the owner sends herself)
CREATE TABLE IF NOT EXISTS drafted_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id TEXT NOT NULL,
  text TEXT NOT NULL,
  placement_id INTEGER REFERENCES draft_placements(id),
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','copied','approved','sent','skipped')),
  created_utc TEXT NOT NULL,
  updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS client_threads (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id TEXT NOT NULL,
  direction TEXT NOT NULL CHECK (direction IN ('from_client','to_client')),
  text TEXT NOT NULL,
  channel TEXT NOT NULL DEFAULT 'pasted' CHECK (channel IN ('pasted','sms')),
  ts_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contact_prefs (
  client_id TEXT PRIMARY KEY,
  sms_ok INTEGER,
  preferred_hours TEXT,
  opt_out INTEGER NOT NULL DEFAULT 0,
  updated_utc TEXT NOT NULL
);
