"""SQLite store: ledger of every call, budgets alerts, topic queue, videos, approvals, metrics, sales."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL, day TEXT NOT NULL, month TEXT NOT NULL,
  kind TEXT NOT NULL,              -- llm | image | video | tts
  channel TEXT, agent TEXT, provider TEXT, model TEXT, tier TEXT,
  tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
  units REAL DEFAULT 0,            -- images, seconds of video, or 1k chars
  cost_usd REAL DEFAULT 0,
  video_id TEXT,
  status TEXT NOT NULL,            -- ok | cache_hit | blocked | error | downgraded
  mock INTEGER DEFAULT 0,
  price_source TEXT, note TEXT,
  billing TEXT,                    -- free | paid | local
  candidate TEXT, route TEXT,      -- catalog key (config/prices.yaml) and route (config/providers.yaml)
  shadow_usd REAL DEFAULT 0,       -- what the call WOULD cost at the paid price (savings of free tiers)
  calibrated INTEGER,              -- validator calls: 1 = Decision 1 (calibrated), 0 = Claude fallback
  independent INTEGER              -- validator calls: 0 = same manufacturer as the writer
);
CREATE TABLE IF NOT EXISTS cooldowns (candidate TEXT PRIMARY KEY, until_ts TEXT, reason TEXT);
CREATE INDEX IF NOT EXISTS ix_ledger_day ON ledger(day);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, scope TEXT, key TEXT, period TEXT,
  level TEXT, ratio REAL, message TEXT, UNIQUE(scope, key, period, level)
);
CREATE TABLE IF NOT EXISTS topics (
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT UNIQUE, pillar TEXT, future_product TEXT,
  angle TEXT, status TEXT DEFAULT 'queued', source TEXT, created_ts TEXT
);
CREATE TABLE IF NOT EXISTS videos (
  id TEXT PRIMARY KEY, topic_id INTEGER, channel TEXT, status TEXT,
  script_json TEXT, review_json TEXT, frames_json TEXT, files_json TEXT,
  est_cost_usd REAL DEFAULT 0, post_title TEXT, created_ts TEXT, updated_ts TEXT, notes TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, video_id TEXT, gate TEXT, decision TEXT, note TEXT, ts TEXT
);
CREATE TABLE IF NOT EXISTS metrics (
  id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT, video_id TEXT, post_title TEXT, posted_date TEXT,
  views INTEGER, likes INTEGER, comments INTEGER, shares INTEGER, saves INTEGER, new_followers INTEGER,
  profile_visits INTEGER, avg_watch_s REAL, completion_rate REAL, retention_2s REAL,
  imported_ts TEXT, source_file TEXT, UNIQUE(channel, post_title, posted_date)
);
CREATE TABLE IF NOT EXISTS followers (channel TEXT, date TEXT, count INTEGER, PRIMARY KEY(channel, date));
CREATE TABLE IF NOT EXISTS sales (
  id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT, video_id TEXT, order_id TEXT UNIQUE, date TEXT,
  product TEXT, gmv_brl REAL, commission_brl REAL, status TEXT, source_file TEXT
);
CREATE TABLE IF NOT EXISTS platform_spend (
  id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, agent TEXT, usd REAL, note TEXT, source TEXT
);
CREATE TABLE IF NOT EXISTS llm_cache (
  key TEXT PRIMARY KEY, model TEXT, response TEXT, tokens_in INTEGER, tokens_out INTEGER, ts TEXT
);
"""


def now() -> datetime:
    return datetime.now()


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(ledger)")}
    for col, typ in [("billing", "TEXT"), ("candidate", "TEXT"), ("route", "TEXT"), ("shadow_usd", "REAL DEFAULT 0"),
                     ("calibrated", "INTEGER"), ("independent", "INTEGER")]:
        if col not in cols:  # migrate databases created by v0.1
            con.execute(f"ALTER TABLE ledger ADD COLUMN {col} {typ}")
    con.commit()
    return con


def rows(con: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, params).fetchall()]


def one(con: sqlite3.Connection, sql: str, params: tuple = ()):
    r = con.execute(sql, params).fetchone()
    return None if r is None else r[0]


def jdump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def jload(s: str | None, default=None):
    return json.loads(s) if s else default
