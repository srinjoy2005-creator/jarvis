"""Local SQLite store for everything Jarvis learns and keeps. Lives in runtime/jarvis.db, never leaves the PC."""
from __future__ import annotations

import copy
import json
import sqlite3
import threading
import time
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS facts (
  id TEXT PRIMARY KEY, category TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL,
  confidence REAL DEFAULT 1.0, created REAL, updated REAL, pinned INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS activity (
  minute INTEGER NOT NULL, app TEXT NOT NULL, title TEXT NOT NULL, category TEXT NOT NULL,
  seconds INTEGER NOT NULL, PRIMARY KEY (minute, app, title));
CREATE INDEX IF NOT EXISTS activity_minute ON activity(minute);
CREATE TABLE IF NOT EXISTS suggestions (
  id TEXT PRIMARY KEY, created REAL, category TEXT, title TEXT, body TEXT, action TEXT,
  source TEXT, priority INTEGER DEFAULT 1, status TEXT DEFAULT 'new', feedback TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS routines (
  id TEXT PRIMARY KEY, name TEXT, enabled INTEGER DEFAULT 1, trigger TEXT, action TEXT,
  last_run REAL DEFAULT 0, created REAL);
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, title TEXT, start REAL, end REAL, all_day INTEGER DEFAULT 0, location TEXT,
  notes TEXT, source TEXT, remind_minutes INTEGER DEFAULT 15, reminded INTEGER DEFAULT 0, external_id TEXT);
CREATE INDEX IF NOT EXISTS events_start ON events(start);
CREATE TABLE IF NOT EXISTS inbox (
  id TEXT PRIMARY KEY, kind TEXT, app TEXT, sender TEXT, title TEXT, text TEXT, ts REAL,
  importance TEXT DEFAULT '', summary TEXT DEFAULT '', status TEXT DEFAULT 'new', ref TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS inbox_ts ON inbox(ts);
"""

# Settings you can change live from the Command Center (stored in the db, not jarvis.toml).
LIVE_DEFAULTS: dict = {
    "proactivity": "balanced",          # off | gentle | balanced | proactive
    "quiet_hours": ["23:00", "07:00"],
    "categories": {"music": True, "studies": True, "shopping": True, "health": True,
                   "productivity": True, "news": True, "entertainment": True},
    "speak_suggestions": True,
    "activity_tracking": True,
    "learn_from_activity": True,
    "briefing_time": "08:00",
    "recap_time": "21:30",
    "location": "",
    "news_region": "IN",
    "news_language": "en",
    "news_topics": ["World", "India", "Technology", "Science"],
    "deep_search_engine": "claude",     # claude | chatgpt | perplexity | google
    "inbox_alerts": True,
    "important_people": [],
    "phone_calendar_write": False,
    "mail": {"enabled": False, "address": "", "imap_host": "", "imap_port": 993,
             "smtp_host": "", "smtp_port": 465},
    "onboarded": False,
    "sites": [
        {"name": "Gmail", "url": "https://mail.google.com"},
        {"name": "WhatsApp Web", "url": "https://web.whatsapp.com"},
        {"name": "YouTube", "url": "https://www.youtube.com"},
        {"name": "YouTube Music", "url": "https://music.youtube.com"},
        {"name": "Spotify Web", "url": "https://open.spotify.com"},
        {"name": "Google Calendar", "url": "https://calendar.google.com"},
        {"name": "Google Drive", "url": "https://drive.google.com"},
        {"name": "Amazon", "url": "https://www.amazon.in"},
        {"name": "Flipkart", "url": "https://www.flipkart.com"},
        {"name": "Instagram", "url": "https://www.instagram.com"},
        {"name": "LinkedIn", "url": "https://www.linkedin.com"},
        {"name": "Netflix", "url": "https://www.netflix.com"},
        {"name": "ChatGPT", "url": "https://chatgpt.com"},
        {"name": "Claude", "url": "https://claude.ai"},
    ],
}


def new_id() -> str:
    return uuid.uuid4().hex[:10]


class DB:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            return self.conn.execute(sql, args).rowcount

    # ── key/value ──
    def get(self, key: str, default=None):
        r = self.one("SELECT v FROM kv WHERE k=?", (key,))
        return json.loads(r["v"]) if r else default

    def put(self, key: str, value) -> None:
        self.x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, json.dumps(value)))

    # ── live settings ──
    def settings(self) -> dict:
        s = copy.deepcopy(LIVE_DEFAULTS)
        stored = self.get("settings", {}) or {}
        for k, v in stored.items():
            if isinstance(v, dict) and isinstance(s.get(k), dict):
                s[k].update(v)
            else:
                s[k] = v
        return s

    def update_settings(self, patch: dict) -> dict:
        stored = self.get("settings", {}) or {}
        for k, v in patch.items():
            if k not in LIVE_DEFAULTS:
                continue
            if isinstance(v, dict) and isinstance(stored.get(k), dict):
                stored[k].update(v)
            else:
                stored[k] = v
        self.put("settings", stored)
        return self.settings()

    def cleanup(self, keep_days: int = 30) -> None:
        cutoff = time.time() - keep_days * 86400
        self.x("DELETE FROM activity WHERE minute < ?", (int(cutoff // 60),))
        self.x("DELETE FROM inbox WHERE ts < ?", (cutoff,))
        self.x("DELETE FROM suggestions WHERE created < ?", (cutoff,))
        self.x("DELETE FROM events WHERE end < ? AND source != 'jarvis'", (cutoff,))
