"""Application database (users, Telegram links, tickets, outbox, audit). Local SQLite, WAL mode."""
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import bcrypt

from ..config import DATA_DIR

APP_DB = os.getenv("APP_DB") or (DATA_DIR / "app.db")
REMINDER_MIN = int(os.getenv("REVIEW_REMINDER_MINUTES", "120"))
ROLES = ("ops", "supervisor", "admin")
PERMS = {   # enforced on the server for every route (see main.require)
    "ops": {"tickets.view_own", "tickets.decide", "evidence.view", "chat.use", "shipment.lookup", "pii.reveal"},
    "supervisor": {"tickets.view_own", "tickets.view_all", "tickets.decide", "tickets.reassign", "evidence.view",
                   "chat.use", "shipment.lookup", "pii.reveal", "audit.view", "stats.view"},
    "admin": {"users.manage", "chats.link", "procedures.manage", "audit.view"},   # cannot approve replies
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, full_name TEXT, email TEXT,
  pw_hash TEXT, role TEXT, active INT DEFAULT 1, created_at TEXT);
CREATE TABLE IF NOT EXISTS telegram_links(chat_id TEXT PRIMARY KEY, party_id TEXT, verified_how TEXT,
  linked_by TEXT, linked_at TEXT, active INT DEFAULT 1);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY, update_id INTEGER UNIQUE, chat_id TEXT, message_id INTEGER,
  received_at TEXT, message_masked TEXT, message_enc BLOB, party_id TEXT, linked INT, intent TEXT, language TEXT,
  job_no TEXT, status TEXT, manual_reason TEXT, assigned_to TEXT, draft_ai TEXT, draft_meta TEXT, drafted_at TEXT,
  final_text TEXT, edited INT DEFAULT 0, decided_by TEXT, decided_at TEXT, sent_at TEXT, telegram_reply_id INTEGER,
  reminder_sent_at TEXT, processing_started_at TEXT);
CREATE INDEX IF NOT EXISTS ix_t_status ON tickets(status);
CREATE TABLE IF NOT EXISTS ticket_events(id INTEGER PRIMARY KEY, ticket_id INT, at TEXT, actor TEXT, action TEXT,
  detail TEXT);
CREATE TABLE IF NOT EXISTS outbox(ticket_id INTEGER PRIMARY KEY, text_enc BLOB, status TEXT, attempts INT DEFAULT 0,
  last_error TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at TEXT, actor TEXT, action TEXT, target TEXT, detail TEXT,
  ip TEXT);
"""
_lock = threading.Lock()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    db = sqlite3.connect(APP_DB, check_same_thread=False, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=30000")
    db.executescript(SCHEMA)
    return db


def overdue_cutoff():
    return (datetime.now(timezone.utc) - timedelta(minutes=REMINDER_MIN)).isoformat(timespec="seconds")


def ticket_scope_sql(user):
    if user["role"] == "supervisor":
        return "1=1", ()
    if user["role"] == "ops":
        return "(assigned_to IS NULL OR assigned_to=?)", (user["username"],)
    return "0=1", ()


def audit(db, actor, action, target="", detail="", ip=""):
    db.execute("INSERT INTO audit(at,actor,action,target,detail,ip) VALUES(?,?,?,?,?,?)",
               (now(), actor, action, str(target), detail if isinstance(detail, str) else json.dumps(detail), ip))


def event(db, ticket_id, actor, action, detail=""):
    db.execute("INSERT INTO ticket_events(ticket_id,at,actor,action,detail) VALUES(?,?,?,?,?)",
               (ticket_id, now(), actor, action, detail if isinstance(detail, str) else json.dumps(detail)))


def create_user(db, username, password, role, full_name="", email=""):
    if role not in ROLES:
        raise ValueError("bad role")
    if len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    h = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    db.execute("INSERT INTO users(username,full_name,email,pw_hash,role,created_at) VALUES(?,?,?,?,?,?)",
               (username, full_name, email, h, role, now()))


def check_login(db, username, password):
    u = db.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
    if u and bcrypt.checkpw(password.encode(), u["pw_hash"].encode()):
        return dict(u)
    bcrypt.checkpw(b"x", bcrypt.hashpw(b"y", bcrypt.gensalt(4)))   # similar timing for unknown users
    return None
