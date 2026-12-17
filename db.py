"""SQLite persistence: calls, transcript lines, bookings, leads.

One small file so the app has zero external database dependencies; the same
schema works locally and on Railway (mount a volume and set DB_PATH).
"""
import json
import os
import sqlite3
import threading
import time
import uuid

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE, "mobtech_voice.db"))
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
  call_sid TEXT PRIMARY KEY,
  session_id TEXT,
  direction TEXT,
  from_number TEXT,
  to_number TEXT,
  started_at REAL,
  ended_at REAL,
  status TEXT DEFAULT 'in_progress',
  turns INTEGER DEFAULT 0,
  summary TEXT,
  outcome TEXT
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  call_sid TEXT,
  role TEXT,
  text TEXT,
  ts REAL
);
CREATE TABLE IF NOT EXISTS bookings (
  token TEXT PRIMARY KEY,
  call_sid TEXT,
  event_id TEXT,
  caller_name TEXT,
  callback_number TEXT,
  service TEXT,
  address TEXT,
  summary TEXT,
  start_time TEXT,
  label TEXT,
  duration_minutes INTEGER,
  status TEXT DEFAULT 'pending',
  created_at REAL,
  decided_at REAL,
  sms_status TEXT
);
CREATE TABLE IF NOT EXISTS leads (
  id TEXT PRIMARY KEY,
  call_sid TEXT,
  caller_name TEXT,
  callback_number TEXT,
  service TEXT,
  address TEXT,
  urgency TEXT,
  appointment TEXT,
  email TEXT,
  summary TEXT,
  created_at REAL
);
"""


def _conn():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, _conn() as c:
        c.executescript(SCHEMA)


def create_call(call_sid, session_id="", direction="inbound", from_number="", to_number=""):
    with _lock, _conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO calls (call_sid, session_id, direction, from_number, to_number, started_at, status) "
            "VALUES (?,?,?,?,?,?,?)",
            (call_sid, session_id, direction, from_number, to_number, time.time(), "in_progress"),
        )


def update_call(call_sid, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with _lock, _conn() as c:
        c.execute(f"UPDATE calls SET {cols} WHERE call_sid=?", list(fields.values()) + [call_sid])


def get_call(call_sid):
    with _conn() as c:
        row = c.execute("SELECT * FROM calls WHERE call_sid=?", (call_sid,)).fetchone()
        return dict(row) if row else None


def add_message(call_sid, role, text):
    with _lock, _conn() as c:
        c.execute("INSERT INTO messages (call_sid, role, text, ts) VALUES (?,?,?,?)", (call_sid, role, text, time.time()))


def get_messages(call_sid):
    with _conn() as c:
        rows = c.execute("SELECT role, text, ts FROM messages WHERE call_sid=? ORDER BY id", (call_sid,)).fetchall()
        return [dict(r) for r in rows]


def add_booking(**kw):
    token = kw.pop("token", None) or uuid.uuid4().hex[:12]
    kw["token"] = token
    kw.setdefault("created_at", time.time())
    cols = ", ".join(kw.keys())
    qs = ", ".join("?" * len(kw))
    with _lock, _conn() as c:
        c.execute(f"INSERT INTO bookings ({cols}) VALUES ({qs})", list(kw.values()))
    return token


def set_booking_status(token, status):
    with _lock, _conn() as c:
        c.execute("UPDATE bookings SET status=?, decided_at=? WHERE token=?", (status, time.time(), token))


def get_bookings(limit=25):
    with _conn() as c:
        rows = c.execute("SELECT * FROM bookings ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def add_lead(**kw):
    kw["id"] = kw.get("id") or uuid.uuid4().hex[:12]
    kw.setdefault("created_at", time.time())
    cols = ", ".join(kw.keys())
    qs = ", ".join("?" * len(kw))
    with _lock, _conn() as c:
        c.execute(f"INSERT INTO leads ({cols}) VALUES ({qs})", list(kw.values()))
    return kw["id"]


def get_leads(limit=25):
    with _conn() as c:
        rows = c.execute("SELECT * FROM leads ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def recent_calls(limit=25):
    with _conn() as c:
        rows = c.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.call_sid=c.call_sid) AS messages "
            "FROM calls c ORDER BY started_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def caller_memory(number, limit=3):
    """Past bookings + call summaries for a phone number, newest first."""
    if not number:
        return {"bookings": [], "calls": []}
    with _conn() as c:
        bookings = [
            dict(r)
            for r in c.execute(
                "SELECT service, address, label, start_time, status, summary FROM bookings "
                "WHERE callback_number=? ORDER BY created_at DESC LIMIT ?",
                (number, limit),
            ).fetchall()
        ]
        calls = [
            dict(r)
            for r in c.execute(
                "SELECT summary, outcome, started_at FROM calls WHERE from_number=? AND summary IS NOT NULL "
                "ORDER BY started_at DESC LIMIT ?",
                (number, limit),
            ).fetchall()
        ]
    return {"bookings": bookings, "calls": calls}


def bookings_on(date_str):
    """Bookings whose start_time (ISO, Sydney) begins with date_str (YYYY-MM-DD)."""
    with _conn() as c:
        rows = c.execute(
            "SELECT caller_name, callback_number, service, address, label, start_time, status FROM bookings "
            "WHERE start_time LIKE ? ORDER BY start_time",
            (date_str + "%",),
        ).fetchall()
        return [dict(r) for r in rows]


def stats():
    with _conn() as c:
        calls = c.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
        live = c.execute("SELECT COUNT(*) FROM calls WHERE status='in_progress'").fetchone()[0]
        bookings = c.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
        leads = c.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    return {"calls": calls, "live_calls": live, "bookings": bookings, "leads": leads}
