"""SQLite schema and connection. One file, one writer at a time; WAL lets the API read while the worker writes."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
  id            INTEGER PRIMARY KEY,
  name          TEXT NOT NULL UNIQUE,
  short_name    TEXT,
  company_type  TEXT,                        -- 模型公司 / 大厂研究院 / AI 应用
  company_size  TEXT,                        -- e.g. 0-20人, 100-499人
  careers_url   TEXT,
  ats           TEXT,                        -- greenhouse / lever / ashby / generic
  ats_slug      TEXT,
  origin        TEXT NOT NULL DEFAULT 'list', -- list = your target list, discovered = found via a post
  active        INTEGER NOT NULL DEFAULT 1,
  created_at    TEXT NOT NULL,
  checked_at    TEXT                         -- when its careers site was last looked for, for one on the list (following.py)
);

-- Raw snapshots, kept only when the content changes, for debugging collectors.
CREATE TABLE IF NOT EXISTS postings (
  id            INTEGER PRIMARY KEY,
  company_id    INTEGER NOT NULL REFERENCES companies(id),
  source        TEXT NOT NULL,
  external_id   TEXT NOT NULL,
  url           TEXT,
  title         TEXT NOT NULL,
  location_raw  TEXT,
  description   TEXT,
  salary_raw    TEXT,
  posted_at     TEXT,
  fetched_at    TEXT NOT NULL,
  content_hash  TEXT NOT NULL,
  UNIQUE (source, external_id, content_hash)
);

-- One row per real-world job after de-duplication.
CREATE TABLE IF NOT EXISTS jobs (
  id            INTEGER PRIMARY KEY,
  dedupe_key    TEXT NOT NULL UNIQUE,
  company_id    INTEGER NOT NULL REFERENCES companies(id),
  source        TEXT NOT NULL,
  external_id   TEXT,
  title         TEXT NOT NULL,
  city          TEXT,                        -- 北京 / 新加坡 / 香港, or NULL when elsewhere
  location_raw  TEXT,
  remote        INTEGER NOT NULL DEFAULT 0,
  apply_url     TEXT,
  description   TEXT,
  salary_raw    TEXT,
  posted_at     TEXT,
  first_seen_at TEXT NOT NULL,
  last_seen_at  TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'open', -- open / closed
  content_hash  TEXT NOT NULL,
  scored_hash   TEXT,                        -- content_hash at the last successful scoring
  filter_reason TEXT                         -- why preferences fold it away, NULL when visible
);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_source_external ON jobs (source, external_id);

CREATE TABLE IF NOT EXISTS resumes (
  id            TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  lang          TEXT NOT NULL,
  text          TEXT NOT NULL,
  placeholder   INTEGER NOT NULL DEFAULT 0,
  updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scores (
  job_id         INTEGER NOT NULL REFERENCES jobs(id),
  resume_id      TEXT NOT NULL REFERENCES resumes(id),
  dims           TEXT NOT NULL,              -- JSON, the model's scores (prefs.DIM_KEYS; one companyWlb until 2026-12-23)
  total          INTEGER NOT NULL,
  model          TEXT NOT NULL,
  rubric_version TEXT NOT NULL,
  scored_at      TEXT NOT NULL,
  PRIMARY KEY (job_id, resume_id)
);

-- Per-job model output shared by both resumes.
CREATE TABLE IF NOT EXISTS job_insights (
  job_id         INTEGER PRIMARY KEY REFERENCES jobs(id),
  directions     TEXT NOT NULL,              -- JSON list, values from prefs.DIRECTIONS
  level          TEXT,
  visa           TEXT,                       -- yes / no / unknown
  one_line       TEXT,
  fit_summary    TEXT,
  reasons        TEXT,                       -- JSON list
  best_resume_id TEXT,
  verdict        TEXT,                       -- 主投 / 可试 / 观望
  model          TEXT NOT NULL,
  scored_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS actions (
  job_id         INTEGER NOT NULL REFERENCES jobs(id),
  kind           TEXT NOT NULL,              -- bookmark / hide / like / pushed
  created_at     TEXT NOT NULL,
  PRIMARY KEY (job_id, kind)
);

CREATE TABLE IF NOT EXISTS preferences (
  version        INTEGER PRIMARY KEY,
  settings       TEXT NOT NULL,              -- JSON, same shape as the prototype's settings
  note           TEXT,
  created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_calls (
  id                INTEGER PRIMARY KEY,
  purpose           TEXT NOT NULL,
  model             TEXT NOT NULL,
  ok                INTEGER NOT NULL,
  error             TEXT,
  prompt_tokens     INTEGER,
  cached_tokens     INTEGER,
  completion_tokens INTEGER,
  reasoning_tokens  INTEGER,
  cost_cny          REAL,
  latency_ms        INTEGER,
  created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
  id           INTEGER PRIMARY KEY,
  kind         TEXT NOT NULL,
  started_at   TEXT NOT NULL,
  finished_at  TEXT,
  ok           INTEGER,
  summary      TEXT                          -- JSON
);

-- Jobs deleted for being older than three weeks. Kept so the daily collection doesn't add them back;
-- a posting the site re-publishes with a fresh date comes back.
CREATE TABLE IF NOT EXISTS expired_jobs (
  source        TEXT NOT NULL,
  external_id   TEXT NOT NULL,
  posted_at     TEXT,
  deleted_at    TEXT NOT NULL,
  PRIMARY KEY (source, external_id)
);

-- The agent on sites you log in to (BOSS直聘, 脉脉, LinkedIn), one row per site.
CREATE TABLE IF NOT EXISTS agent_state (
  site          TEXT PRIMARY KEY,
  logged_in_at  TEXT,                        -- when you last logged in through the board
  risk          TEXT,                        -- login / verify: the agent waits until you deal with it
  risk_url      TEXT,                        -- the page that showed the verification
  running       INTEGER NOT NULL DEFAULT 0,
  stop          INTEGER NOT NULL DEFAULT 0,  -- you asked it to stop
  phase         TEXT,
  done          INTEGER NOT NULL DEFAULT 0,
  total         INTEGER NOT NULL DEFAULT 0,
  updated_at    TEXT
);

-- X searches: the newest post id seen per query, so each day fetches only newer posts.
CREATE TABLE IF NOT EXISTS x_state (
  label         TEXT PRIMARY KEY,
  newest_id     TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);

-- What is personal to each account. Jobs, companies and runs are shared; how a job fits someone is not.
CREATE TABLE IF NOT EXISTS insights (         -- the model's read of a job for one account (was job_insights)
  job_id         INTEGER NOT NULL REFERENCES jobs(id),
  user_id        INTEGER NOT NULL,
  directions     TEXT NOT NULL,
  level          TEXT,
  visa           TEXT,
  one_line       TEXT,
  fit_summary    TEXT,
  reasons        TEXT,
  best_resume_id TEXT,
  verdict        TEXT,
  model          TEXT NOT NULL,
  scored_at      TEXT NOT NULL,
  PRIMARY KEY (job_id, user_id)
);

CREATE TABLE IF NOT EXISTS user_jobs (        -- per account: why a job is folded away, and what was scored
  user_id        INTEGER NOT NULL,
  job_id         INTEGER NOT NULL REFERENCES jobs(id),
  filter_reason  TEXT,
  scored_hash    TEXT,
  PRIMARY KEY (user_id, job_id)
);

CREATE TABLE IF NOT EXISTS user_actions (     -- per account: bookmark / hide / like / pushed (was actions)
  user_id        INTEGER NOT NULL,
  job_id         INTEGER NOT NULL REFERENCES jobs(id),
  kind           TEXT NOT NULL,
  created_at     TEXT NOT NULL,
  PRIMARY KEY (user_id, job_id, kind)
);

CREATE TABLE IF NOT EXISTS profiles (         -- per account: what the interview found out
  user_id        INTEGER PRIMARY KEY,
  summary        TEXT,                        -- the 求职画像, a short paragraph
  keywords       TEXT NOT NULL DEFAULT '[]',  -- JSON list: words to search jobs by
  concerns       TEXT NOT NULL DEFAULT '[]',  -- JSON list: what they care about
  interview      TEXT,                        -- JSON {step, answers} while the interview runs
  onboarded_at   TEXT                         -- when they confirmed the interview's result
);

-- The chat: conversations (each a Claude Code session) and their messages, as shown on the main page.
CREATE TABLE IF NOT EXISTS conversations (
  id             INTEGER PRIMARY KEY,
  user_id        INTEGER NOT NULL,
  kind           TEXT NOT NULL DEFAULT 'chat',  -- interview / chat
  title          TEXT,
  session_id     TEXT,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
  id              INTEGER PRIMARY KEY,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  role            TEXT NOT NULL,               -- user / agent
  text            TEXT NOT NULL DEFAULT '',
  extra           TEXT,                        -- JSON: choices, proposal, job cards, attached files
  created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_files (       -- files you uploaded in the chat, as text
  id             INTEGER PRIMARY KEY,
  user_id        INTEGER NOT NULL,
  name           TEXT NOT NULL,
  kind           TEXT NOT NULL,               -- pdf / docx / md / txt / image; text is masked (reader.py)
  size           INTEGER NOT NULL,
  text           TEXT NOT NULL,
  created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversation_compactions (
  conversation_id            INTEGER PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
  summary_json               TEXT,
  summarized_up_to_message_id INTEGER NOT NULL DEFAULT 0,
  rotated_up_to_message_id   INTEGER NOT NULL DEFAULT 0,
  summarized_doc_keys        TEXT NOT NULL DEFAULT '[]',
  rotated_doc_keys           TEXT NOT NULL DEFAULT '[]',
  source_chars               INTEGER NOT NULL DEFAULT 0,
  model                      TEXT,
  version                    INTEGER NOT NULL DEFAULT 1,
  status                     TEXT NOT NULL DEFAULT 'idle',
  lease_token                TEXT,
  lease_until                TEXT,
  cooldown_until             TEXT,
  failed_signature           TEXT,
  updated_at                 TEXT NOT NULL,
  error_note                 TEXT
);

CREATE TABLE IF NOT EXISTS conversation_old_sessions (
  session_id      TEXT PRIMARY KEY,
  conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  user_id         INTEGER NOT NULL,
  created_at      TEXT NOT NULL,
  deleted_at      TEXT
);

CREATE INDEX IF NOT EXISTS messages_conv_id ON messages (conversation_id);
CREATE INDEX IF NOT EXISTS conversations_user_updated ON conversations (user_id, updated_at);
CREATE INDEX IF NOT EXISTS user_files_user ON user_files (user_id);
CREATE INDEX IF NOT EXISTS old_sessions_conv ON conversation_old_sessions (conversation_id);
CREATE INDEX IF NOT EXISTS old_sessions_user ON conversation_old_sessions (user_id);
CREATE INDEX IF NOT EXISTS old_sessions_pending ON conversation_old_sessions (deleted_at) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS site_logins (       -- per account: its own login on BOSS直聘 / 脉脉 / LinkedIn
  user_id        INTEGER NOT NULL,
  site           TEXT NOT NULL,               -- boss / maimai / linkedin
  enabled        INTEGER NOT NULL DEFAULT 0,  -- its 数据源 switch
  cookies        TEXT,                        -- the site's cookies after login, encrypted (logins.py)
  saved_at       TEXT,
  PRIMARY KEY (user_id, site)
);

CREATE TABLE IF NOT EXISTS site_wishes (       -- job sites people asked Ask Me for, which the board doesn't read yet
  id             INTEGER PRIMARY KEY,
  user_id        INTEGER NOT NULL,
  site           TEXT NOT NULL,
  note           TEXT,
  created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_companies (    -- per account: companies it follows (关注的公司), named in the interview,
  user_id        INTEGER NOT NULL,            -- 设置 or Ask Me; the board reads their careers sites for everyone
  name           TEXT NOT NULL,               -- as the person wrote it
  company_id     INTEGER,                     -- the companies row once its careers site is found
  status         TEXT NOT NULL DEFAULT 'new', -- new / reading (collected) / unsupported (no careers site the board reads)
  note           TEXT,                        -- what was found, for the 数据源 page
  created_at     TEXT NOT NULL,
  checked_at     TEXT,
  PRIMARY KEY (user_id, name)
);

CREATE TABLE IF NOT EXISTS user_bloggers (     -- per account: X accounts it follows for job recommendations (X 博主)
  user_id        INTEGER NOT NULL,
  username       TEXT NOT NULL,               -- lower case, without @
  x_user_id      TEXT NOT NULL,               -- X's id for the account (its posts are read by id)
  name           TEXT,
  description    TEXT,
  created_at     TEXT NOT NULL,
  PRIMARY KEY (user_id, username)
);

CREATE TABLE IF NOT EXISTS blogger_suggestions ( -- X 博主 the board suggests to one account
  id             INTEGER PRIMARY KEY,
  user_id        INTEGER NOT NULL,
  username       TEXT NOT NULL,
  x_user_id      TEXT NOT NULL,
  name           TEXT,
  description    TEXT,
  followers      INTEGER,
  why            TEXT,
  sample_url     TEXT,                        -- one of its posts that recommends a job
  status         TEXT NOT NULL DEFAULT 'new', -- new / followed / dismissed
  created_at     TEXT NOT NULL,
  decided_at     TEXT,
  UNIQUE (user_id, username)
);

CREATE TABLE IF NOT EXISTS blogger_batches (   -- each time X 博主 were looked for, for one account
  id             INTEGER PRIMARY KEY,
  user_id        INTEGER NOT NULL,
  created_at     TEXT NOT NULL,
  finished_at    TEXT
);

CREATE TABLE IF NOT EXISTS feedback (          -- 意见与建议: what people tell the admins, and the admins' replies
  id             INTEGER PRIMARY KEY,
  user_id        INTEGER NOT NULL,
  text           TEXT NOT NULL,
  source         TEXT NOT NULL DEFAULT 'form', -- form: 设置 → 意见与建议; askme: noted by Ask Me in a chat
  context        TEXT,                        -- where it was written (the page, or the chat's subject)
  status         TEXT NOT NULL DEFAULT 'new', -- new / read / done
  reply          TEXT,
  replied_at     TEXT,
  reply_seen     INTEGER NOT NULL DEFAULT 0,  -- the writer has seen the reply
  created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS company_facts (     -- what the web says about a company (research.py), kept for everyone
  company_id     INTEGER PRIMARY KEY,
  site           TEXT,                        -- its official home page, checked to be its own
  about          TEXT,                        -- JSON {news, names, linkedin, github, blind}: where else to look
  site_at        TEXT,                        -- when each part was last looked for
  logo           BLOB,                        -- 公司图标
  logo_type      TEXT,                        -- image/png or image/svg+xml
  logo_at        TEXT,
  moves          TEXT,                        -- 公司动态: JSON [{date, text, url, source}]
  moves_at       TEXT,
  reputation     TEXT,                        -- 公司风评: JSON {score, summary, points: [{text, from: [{name, url}]}]}
  freedom        TEXT,                        -- 自由度: the same
  reviews_at     TEXT,
  heard          TEXT                         -- JSON {maimai, linkedin}: read there in someone's own login (agent_run.py)
);

CREATE TABLE IF NOT EXISTS job_facts (         -- 薪资与面试 of a job (research.py), kept for everyone who has it
  job_id         INTEGER PRIMARY KEY,
  content_hash   TEXT,                        -- the posting they were looked up for
  pay            TEXT,                        -- JSON [{company, title, city, pay, year, about, why, url, source}]: comparable
  interview      TEXT,                        -- JSON {summary, points: [{text, from}]}
  checked_at     TEXT
);

CREATE TABLE IF NOT EXISTS pay_refs (          -- postings that say what they pay, from the job lists people's looks open
  source         TEXT NOT NULL,
  external_id    TEXT NOT NULL,
  title          TEXT NOT NULL,
  company        TEXT,
  about          TEXT,                        -- the rest of the card: experience, degree, field, size
  city           TEXT,
  country        TEXT,
  pay            TEXT NOT NULL,
  url            TEXT NOT NULL,
  seen_at        TEXT NOT NULL,
  PRIMARY KEY (source, external_id)
);

CREATE TABLE IF NOT EXISTS events (            -- 平台流水: sign-ups, sign-ins, approvals, uploads, pushes, feedback
  id             INTEGER PRIMARY KEY,
  user_id        INTEGER,
  kind           TEXT NOT NULL,
  detail         TEXT,
  created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_time ON events (created_at);

CREATE TABLE IF NOT EXISTS login_codes (       -- 邮箱验证码: one live code per address; only its hash is kept
  email          TEXT PRIMARY KEY,
  code_hash      TEXT NOT NULL,
  sent_at        TEXT NOT NULL,
  expires_at     TEXT NOT NULL,
  attempts       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS signup_tickets (    -- a checked email or GitHub account that still needs a 昵称 to sign up
  token_hash     TEXT PRIMARY KEY,
  kind           TEXT NOT NULL,               -- email / github
  email          TEXT,
  github_id      TEXT,
  github_login   TEXT,
  name           TEXT,                        -- the name to suggest as 昵称
  link_user_id   INTEGER,                     -- set when a signed-in account is binding this email or GitHub
  expires_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
  key            TEXT PRIMARY KEY,
  value          TEXT
);

-- Accounts that may open the board, and their sign-in sessions (only a hash of each session token is kept).
CREATE TABLE IF NOT EXISTS users (
  id            INTEGER PRIMARY KEY,
  username      TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role          TEXT NOT NULL DEFAULT 'member', -- admin: also runs the board (sources, accounts, 平台); member: own board
  status        TEXT NOT NULL DEFAULT 'active', -- pending: signed up on the login page, waiting for an admin
  created_at    TEXT NOT NULL,
  last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
  token_hash    TEXT PRIMARY KEY,
  user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at    TEXT NOT NULL,
  expires_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS company_tastes (    -- per account: what the companies on its list have in common (taste.py)
  user_id        INTEGER PRIMARY KEY,
  traits         TEXT NOT NULL,               -- JSON: a few short phrases
  groups         TEXT NOT NULL,               -- JSON [{name, members, alike}]: the kinds of companies on it
  based_on       TEXT NOT NULL,               -- JSON: the names they were drawn from
  next_group     INTEGER NOT NULL DEFAULT 0,  -- not used any more: company_batches.theme tells whose turn it is
  created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS company_batches (   -- each time new companies were looked for, for one account
  id             INTEGER PRIMARY KEY,
  user_id        INTEGER NOT NULL,
  created_at     TEXT NOT NULL,
  finished_at    TEXT,                        -- NULL: still going on, or cut off (taste.resume)
  theme          TEXT                         -- the kind of company it looked for, once that is over (taste.group_for)
);

-- What an account hid, and why (memory.py): jobs on the board, recommended companies, companies named to Ask Me. Kept
-- after the job itself is deleted.
CREATE TABLE IF NOT EXISTS hides (
  id             INTEGER PRIMARY KEY,
  user_id        INTEGER NOT NULL,
  kind           TEXT NOT NULL,               -- job / company (推荐新公司) / name (told to Ask Me)
  ref            INTEGER NOT NULL DEFAULT 0,  -- jobs.id / company_suggestions.id / 0
  company        TEXT NOT NULL,               -- as the page called it
  company_id     INTEGER,                     -- companies.id, for its icon
  title          TEXT NOT NULL DEFAULT '',    -- the job's
  about          TEXT NOT NULL DEFAULT '',    -- what was known of it then, in a line
  whole          INTEGER NOT NULL DEFAULT 0,  -- 1 = not this company at all: none of its jobs show
  reasons        TEXT NOT NULL DEFAULT '[]',  -- JSON: what the person ticked,
  words          TEXT NOT NULL DEFAULT '',    -- and wrote
  guess          TEXT NOT NULL DEFAULT '',    -- what it most likely was, where they didn't say; '?' = no telling
  created_at     TEXT NOT NULL,
  UNIQUE (user_id, kind, ref, company)
);
CREATE TABLE IF NOT EXISTS hide_lessons (     -- per account: what the things it hid have in common
  user_id        INTEGER PRIMARY KEY,
  avoid          TEXT NOT NULL DEFAULT '[]',  -- JSON: a few short phrases
  refused        TEXT NOT NULL DEFAULT '[]',  -- JSON: the ones the person took out
  based_on       TEXT NOT NULL DEFAULT '',    -- the hides they were drawn from
  version        INTEGER NOT NULL DEFAULT 1,  -- memory.GUESS_VERSION they were drawn by
  created_at     TEXT NOT NULL
);

-- Companies outside your list that discovery thinks you should look at (日报「推荐新公司」).
CREATE TABLE IF NOT EXISTS company_suggestions (
  id            INTEGER PRIMARY KEY,
  user_id       INTEGER,                     -- whose suggestion it is
  name          TEXT NOT NULL,
  name_key      TEXT NOT NULL,
  regions       TEXT NOT NULL,               -- JSON list of target regions
  company_type  TEXT,
  why           TEXT,
  evidence      TEXT NOT NULL,               -- JSON list of {title, url}: open roles found, or the source page
  verified      INTEGER NOT NULL DEFAULT 0,  -- 1 = we fetched its board and found relevant open roles
  careers_url   TEXT,
  ats           TEXT,
  ats_slug      TEXT,
  source        TEXT NOT NULL,               -- web_search / model
  status        TEXT NOT NULL DEFAULT 'new', -- new / added / dismissed / passed (left over at 换一批)
  created_at    TEXT NOT NULL,
  decided_at     TEXT,
  batch          INTEGER,                     -- company_batches.id: shown together
  theme          TEXT,                        -- the kind of company the batch is about, and
  alike          TEXT,                        -- JSON: companies of that kind on the list
  logo           BLOB,                        -- its icon, from its own site
  logo_type      TEXT,                        -- image/png or image/svg+xml
  logo_at        TEXT                         -- when it was looked for
);

-- Chinese translations of non-Chinese JDs, shared across accounts and invalidated when description changes.
CREATE TABLE IF NOT EXISTS job_translations (
  job_id         INTEGER PRIMARY KEY,
  content_hash   TEXT NOT NULL,
  src_lang       TEXT NOT NULL,
  text_zh        TEXT NOT NULL,
  model          TEXT,
  translated_at  TEXT NOT NULL
);

-- Per-source configuration: user_id = 0 for shared sources (web / x), user_id = account id for login sites.
CREATE TABLE IF NOT EXISTS source_configs (
  user_id        INTEGER NOT NULL,
  source_key     TEXT NOT NULL,
  config_json    TEXT NOT NULL,
  updated_at     TEXT NOT NULL,
  PRIMARY KEY (user_id, source_key)
);

-- User-defined custom job sources (careers page URL, RSS/Atom feed, or JSON API), isolated per account.
CREATE TABLE IF NOT EXISTS custom_sources (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id        INTEGER NOT NULL,
  name           TEXT NOT NULL,
  kind           TEXT NOT NULL,                -- url / rss / api
  url            TEXT NOT NULL,
  company_name   TEXT NOT NULL DEFAULT '',
  city           TEXT NOT NULL DEFAULT '',
  config_json    TEXT NOT NULL DEFAULT '{}',
  interval_hours INTEGER NOT NULL DEFAULT 6,
  enabled        INTEGER NOT NULL DEFAULT 1,
  last_run_at    TEXT,
  last_status    TEXT,
  last_error     TEXT,
  last_count     INTEGER NOT NULL DEFAULT 0,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

-- Per-account soft memory switches and safe filename binding (body lives in <db_dir>/memories/<memory_file>).
CREATE TABLE IF NOT EXISTS memory_settings (
  user_id         INTEGER PRIMARY KEY,
  use_memory      INTEGER NOT NULL DEFAULT 1,
  generate_memory INTEGER NOT NULL DEFAULT 1,
  memory_file     TEXT NOT NULL UNIQUE,
  updated_at      TEXT NOT NULL
);

-- Incremental per-conversation summaries and extraction watermarks for Ask Me / interview dialogues.
CREATE TABLE IF NOT EXISTS memory_rollouts (
  conversation_id   INTEGER PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
  user_id           INTEGER NOT NULL,
  kind              TEXT NOT NULL,
  last_message_id   INTEGER NOT NULL DEFAULT 0,
  summary           TEXT NOT NULL DEFAULT '',
  candidates        TEXT NOT NULL DEFAULT '[]',
  contains_external INTEGER NOT NULL DEFAULT 0,
  status            TEXT NOT NULL DEFAULT 'pending',
  lease_until       TEXT,
  error_note        TEXT,
  extracted_at      TEXT,
  consolidated_at   TEXT,
  fail_count        INTEGER NOT NULL DEFAULT 0,
  next_retry_at     TEXT,
  failed_msg_id     INTEGER
);
CREATE INDEX IF NOT EXISTS memory_rollouts_user_status ON memory_rollouts (user_id, status, extracted_at);

-- Pending and resolved conflicts between soft preferences and hard settings (including direction/companyType weights).
CREATE TABLE IF NOT EXISTS memory_conflicts (
  id                     INTEGER PRIMARY KEY,
  user_id                INTEGER NOT NULL,
  fingerprint            TEXT NOT NULL,
  setting_key            TEXT NOT NULL,
  target_name            TEXT NOT NULL DEFAULT '',
  current_value          TEXT NOT NULL,
  suggested_value        TEXT NOT NULL,
  summary                TEXT NOT NULL,
  impact_note            TEXT NOT NULL DEFAULT '',
  evidence_quote         TEXT NOT NULL DEFAULT '',
  source_conversation_id INTEGER,
  status                 TEXT NOT NULL DEFAULT 'pending',
  created_at             TEXT NOT NULL,
  resolved_at            TEXT,
  source                 TEXT NOT NULL DEFAULT 'dialogue',
  evidence_meta          TEXT NOT NULL DEFAULT '{}',
  snoozed_until          TEXT,
  UNIQUE (user_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS memory_conflicts_user_status ON memory_conflicts (user_id, status, created_at);

-- Deleted or promoted preference fingerprints so consolidation never re-adds them.
CREATE TABLE IF NOT EXISTS memory_suppressed (
  user_id    INTEGER NOT NULL,
  norm_key   TEXT NOT NULL,
  content    TEXT NOT NULL,
  reason     TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, norm_key)
);

-- Append-only per-account behavior event ledger for Phase 2 cross-validation.
CREATE TABLE IF NOT EXISTS user_behavior_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id      INTEGER NOT NULL,
  event_type   TEXT NOT NULL,
  entity_kind  TEXT NOT NULL,
  job_id       INTEGER,
  company_id   INTEGER,
  company_name TEXT,
  title        TEXT,
  meta_json    TEXT NOT NULL DEFAULT '{}',
  created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS user_behavior_events_user_created ON user_behavior_events (user_id, created_at);
CREATE INDEX IF NOT EXISTS user_behavior_events_user_type_created ON user_behavior_events (user_id, event_type, created_at);
CREATE INDEX IF NOT EXISTS user_behavior_events_user_job ON user_behavior_events (user_id, job_id);

-- Per-account behavior aggregation watermarks, clear watermarks, and cooldowns.
CREATE TABLE IF NOT EXISTS memory_behavior_state (
  user_id                INTEGER PRIMARY KEY,
  last_event_id          INTEGER NOT NULL DEFAULT 0,
  last_rule_run_at       TEXT,
  last_llm_run_at        TEXT,
  cleared_before_at      TEXT,
  cleared_max_message_id INTEGER NOT NULL DEFAULT 0,
  stats_json             TEXT NOT NULL DEFAULT '{}',
  cooldowns_json         TEXT NOT NULL DEFAULT '{}',
  updated_at             TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # The API opens a connection per request, and FastAPI may open, use and close it on different worker threads.
    # Each connection is still used by one request at a time, so the same-thread check only gets in the way.
    # The 3-hourly collection, the agent and the API can all be writing at once: wait for the lock, don't fail.
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    _add_missing_columns(conn)
    _add_later_indexes(conn)
    _move_personal_data(conn)
    _move_site_switches(conn)
    _drop_unscored_insights(conn)
    _recompute_verdicts_v2(conn)
    _place_jobs(conn)
    _suggestions_per_account(conn)
    return conn


# Data from before there were accounts belongs to the first account (the admin who set the board up).
OWNER_ID = 1


# Columns added to tables after they were first created: (table, column, definition).
_LATER_COLUMNS = [
    ("users", "role", "TEXT NOT NULL DEFAULT 'member'"),
    ("users", "status", "TEXT NOT NULL DEFAULT 'active'"),
    ("jobs", "direct_url", "TEXT"),   # X: the post a job came from
    ("jobs", "direct_kind", "TEXT"),  # X: 团队直招 or 招聘专员
    ("jobs", "owner_id", "INTEGER"),  # 添加: only the account that added a job sees it
    ("preferences", "user_id", "INTEGER NOT NULL DEFAULT 1"),
    ("resumes", "user_id", "INTEGER NOT NULL DEFAULT 1"),
    ("users", "nickname", "TEXT"),      # 昵称, chosen at sign-up; shown instead of the account name
    ("users", "email", "TEXT"),         # 邮箱 sign-in (lower case)
    ("users", "github_id", "TEXT"),     # GitHub sign-in: the account's numeric id
    ("users", "github_login", "TEXT"),
    ("llm_calls", "user_id", "INTEGER"),  # whose work the call was for; NULL = the board's own (collection, X)
    ("jobs", "country", "TEXT"),        # the country or region of jobs.city (places.py); jobs.city is the most specific place
    ("insights", "company_type", "TEXT"),  # the kind of company this job is, in this account's own company types
    ("company_suggestions", "user_id", "INTEGER"),  # whose 推荐新公司 it is
    ("jobs", "via", "TEXT"),            # X 博主推荐: the blogger's account (lower case); only its followers see the job
    ("conversations", "deleted_at", "TEXT"),  # deleted by its owner: what was said is gone, only the counts stay
    ("company_batches", "finished_at", "TEXT"),
    ("company_batches", "theme", "TEXT"),
    ("companies", "checked_at", "TEXT"),
    ("agent_state", "page", "INTEGER"),
    ("conversations", "titled", "INTEGER NOT NULL DEFAULT 0"),  # its title is a summary (askme.name_conversations)
    ("company_suggestions", "batch", "INTEGER"),
    ("company_suggestions", "theme", "TEXT"),
    ("company_suggestions", "alike", "TEXT"),
    ("blogger_suggestions", "batch", "INTEGER"),
    ("company_suggestions", "logo", "BLOB"),
    ("company_suggestions", "logo_type", "TEXT"),
    ("company_suggestions", "logo_at", "TEXT"),
    ("hide_lessons", "version", "INTEGER NOT NULL DEFAULT 1"),
    ("users", "tour_seen", "INTEGER NOT NULL DEFAULT 0"),
    ("blogger_suggestions", "kind", "TEXT NOT NULL DEFAULT 'curator'"),
    ("user_bloggers", "kind", "TEXT NOT NULL DEFAULT 'curator'"),
    ("memory_rollouts", "fail_count", "INTEGER NOT NULL DEFAULT 0"),
    ("memory_rollouts", "next_retry_at", "TEXT"),
    ("memory_rollouts", "failed_msg_id", "INTEGER"),
    ("memory_conflicts", "source", "TEXT NOT NULL DEFAULT 'dialogue'"),
    ("memory_conflicts", "evidence_meta", "TEXT NOT NULL DEFAULT '{}'"),
    ("memory_conflicts", "snoozed_until", "TEXT"),
]

# Indexes on columns from _LATER_COLUMNS, made once those exist.
_LATER_INDEXES = [
    "CREATE UNIQUE INDEX IF NOT EXISTS users_email ON users (email) WHERE email IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS users_github ON users (github_id) WHERE github_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS llm_calls_time ON llm_calls (created_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS suggestions_user_name ON company_suggestions (user_id, name_key)",
]


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    for table, column, definition in _LATER_COLUMNS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    conn.commit()


def _add_later_indexes(conn: sqlite3.Connection) -> None:
    for sql in _LATER_INDEXES:
        conn.execute(sql)
    conn.commit()


def log_event(conn: sqlite3.Connection, user_id: int | None, kind: str, detail: str = "") -> None:
    """One line of the 平台流水 the admins see. Never raises: the action it records matters more."""
    try:
        conn.execute("INSERT INTO events (user_id, kind, detail, created_at) VALUES (?, ?, ?, ?)",
                     (user_id, kind, detail[:300], now_iso()))
        conn.commit()
    except sqlite3.Error:
        pass


def _move_personal_data(conn: sqlite3.Connection) -> None:
    """Once: copy the single-board tables (job_insights, jobs.filter_reason/scored_hash, actions) to the per-account
    ones, for the first account."""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'personal_v1'").fetchone():
        return
    conn.execute("""INSERT OR IGNORE INTO insights (job_id, user_id, directions, level, visa, one_line, fit_summary, reasons,
                                                    best_resume_id, verdict, model, scored_at)
                    SELECT job_id, ?, directions, level, visa, one_line, fit_summary, reasons, best_resume_id, verdict,
                           model, scored_at FROM job_insights""", (OWNER_ID,))
    conn.execute("""INSERT OR IGNORE INTO user_jobs (user_id, job_id, filter_reason, scored_hash)
                    SELECT ?, id, filter_reason, scored_hash FROM jobs
                    WHERE filter_reason IS NOT NULL OR scored_hash IS NOT NULL""", (OWNER_ID,))
    conn.execute("""INSERT OR IGNORE INTO user_actions (user_id, job_id, kind, created_at)
                    SELECT ?, job_id, kind, created_at FROM actions""", (OWNER_ID,))
    conn.execute("INSERT INTO meta (key, value) VALUES ('personal_v1', ?)", (now_iso(),))
    conn.commit()


def _move_site_switches(conn: sqlite3.Connection) -> None:
    """Once: the BOSS直聘 / 脉脉 / LinkedIn switches were the board's; they become the first account's own."""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'site_logins_v1'").fetchone():
        return
    row = conn.execute("SELECT value FROM meta WHERE key = 'sources'").fetchone()
    sources = json.loads(row["value"]) if row else (latest_preferences(conn, OWNER_ID) or {}).get("sources") or {}
    owner = conn.execute("SELECT 1 FROM users WHERE id = ?", (OWNER_ID,)).fetchone()
    for name, site in (("BOSS直聘", "boss"), ("脉脉", "maimai"), ("LinkedIn", "linkedin")):
        if owner and sources.get(name) is True:
            conn.execute("INSERT OR IGNORE INTO site_logins (user_id, site, enabled) VALUES (?, ?, 1)", (OWNER_ID, site))
    conn.execute("INSERT INTO meta (key, value) VALUES ('site_logins_v1', ?)", (now_iso(),))
    conn.commit()


def _drop_unscored_insights(conn: sqlite3.Connection) -> None:
    """Once: a resume change used to drop an account's scores but keep the model's read of each job, so those jobs sat on
    the board with no score. Reads without a score of the account's are dropped; scoring writes them again."""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'insights_scored_v1'").fetchone():
        return
    conn.execute("""DELETE FROM insights WHERE NOT EXISTS (
                        SELECT 1 FROM scores s JOIN resumes r ON r.id = s.resume_id
                        WHERE s.job_id = insights.job_id AND r.user_id = insights.user_id)""")
    conn.execute("INSERT INTO meta (key, value) VALUES ('insights_scored_v1', ?)", (now_iso(),))
    conn.commit()


def _recompute_verdicts_v2(conn: sqlite3.Connection) -> None:
    """Once: recompute stored insights.verdict for the >= 85 主投 threshold."""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'verdict_ge85_v1'").fetchone():
        return
    from .prefs import verdict_for

    for row in conn.execute("""SELECT i.job_id, i.user_id, MAX(s.total) AS best
                               FROM insights i
                               JOIN scores s ON s.job_id = i.job_id
                               JOIN resumes r ON r.id = s.resume_id AND r.user_id = i.user_id
                               GROUP BY i.job_id, i.user_id""").fetchall():
        if row["best"] is not None:
            conn.execute("UPDATE insights SET verdict = ? WHERE job_id = ? AND user_id = ?",
                         (verdict_for(row["best"]), row["job_id"], row["user_id"]))
    conn.execute("INSERT INTO meta (key, value) VALUES ('verdict_ge85_v1', ?)", (now_iso(),))
    conn.commit()


def everyone_regions(conn: sqlite3.Connection) -> set[str]:
    """Where the board reads jobs: every region its people picked (active accounts' saved preferences). Someone who
    picked none ("哪里都行") counts their home country, so the board still reads somewhere for them without reading
    the whole world. Nothing is fixed: a place nobody wants any more is no longer read."""
    wanted: set[str] = set()
    for row in conn.execute("""SELECT p.settings FROM preferences p JOIN users u ON u.id = p.user_id AND u.status = 'active'
                               WHERE p.version = (SELECT MAX(version) FROM preferences q WHERE q.user_id = p.user_id)"""):
        settings = json.loads(row["settings"]) or {}
        mine = {label for label, on in (settings.get("cities") or {}).items() if on}
        wanted |= mine or {settings.get("homeCountry") or "中国"}
    return wanted


def _place_jobs(conn: sqlite3.Connection) -> None:
    """Once: jobs were placed in one of eight fixed regions; now each gets its most specific place and its country. A
    job in several places stays in the one it was in ("成都; 北京; 上海" was 北京: it stays 北京, not 成都), whatever
    people's settings are when this runs."""
    from .places import country_of, locate

    if conn.execute("SELECT 1 FROM meta WHERE key = 'places_v1'").fetchone():
        return
    for row in conn.execute("SELECT id, city, location_raw FROM jobs").fetchall():
        city, country = locate(row["location_raw"], {row["city"]} if row["city"] else None)
        if not city and row["city"]:  # added by hand with only a city picked
            city, country = row["city"], country_of(row["city"]) or row["city"]
        conn.execute("UPDATE jobs SET city = ?, country = ? WHERE id = ?", (city, country, row["id"]))
    conn.execute("INSERT INTO meta (key, value) VALUES ('places_v1', ?)", (now_iso(),))
    conn.commit()


def _suggestions_per_account(conn: sqlite3.Connection) -> None:
    """Once: 推荐新公司 were the board's, with each name suggested once; now each account gets its own, so a name is
    unique within one account's suggestions. The old ones are the first account's."""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'suggestions_v2'").fetchone():
        return
    columns = [r[1] for r in conn.execute("PRAGMA table_info(company_suggestions)")]
    keep = [c for c in columns if c != "user_id"]
    create = re.search(r"CREATE TABLE IF NOT EXISTS company_suggestions \(.*?\n\);", SCHEMA, re.S).group(0)
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")  # one transaction: a run cut off half-way leaves the old table as it was
    try:
        conn.execute("ALTER TABLE company_suggestions RENAME TO company_suggestions_old")
        conn.execute(create)
        conn.execute(f"""INSERT INTO company_suggestions ({", ".join(keep)}, user_id)
                         SELECT {", ".join(keep)}, COALESCE(user_id, {OWNER_ID}) FROM company_suggestions_old""")
        conn.execute("DROP TABLE company_suggestions_old")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS suggestions_user_name ON company_suggestions (user_id, name_key)")
        conn.execute("INSERT INTO meta (key, value) VALUES ('suggestions_v2', ?)", (now_iso(),))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def latest_preferences(conn: sqlite3.Connection, user_id: int = OWNER_ID) -> dict | None:
    row = conn.execute("SELECT settings FROM preferences WHERE user_id = ? ORDER BY version DESC LIMIT 1", (user_id,)).fetchone()
    return json.loads(row["settings"]) if row else None


def save_preferences(conn: sqlite3.Connection, settings: dict, note: str, user_id: int = OWNER_ID) -> int:
    row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM preferences").fetchone()
    version = row["v"] + 1
    conn.execute(
        "INSERT INTO preferences (version, user_id, settings, note, created_at) VALUES (?, ?, ?, ?, ?)",
        (version, user_id, json.dumps(settings, ensure_ascii=False), note, now_iso()),
    )
    conn.commit()
    return version
