"""Background workers (threads). All state lives in app.db, so a restart loses nothing and sends nothing twice.

poller    : Telegram getUpdates -> tickets (UNIQUE update_id => no duplicates; offset saved after commit => no loss)
processor : New tickets -> agent (bounded thread pool, per-ticket claim => one worker per ticket)
sender    : APPROVED replies in the outbox -> sendMessage. A row left in 'sending' after a crash is NOT resent
            automatically (we cannot know if Telegram got it): it is flagged for a person to check.
reminder  : drafts waiting > REVIEW_REMINDER_MINUTES -> ONE email to reviewer + supervisors (reminder_sent_at
            persisted => survives restarts). The email holds a link only, no customer data.
"""
import json
import os
import smtplib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage

import httpx

from ..ai import agent
from ..privacy.vault import Vault
from . import store as S

API_BASE = os.getenv("TELEGRAM_API_BASE", "http://127.0.0.1:8082").rstrip("/")
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
SMTP_HOST, SMTP_PORT = os.getenv("SMTP_HOST", "127.0.0.1"), int(os.getenv("SMTP_PORT", "1026"))
APP_URL = os.getenv("APP_BASE_URL", "http://127.0.0.1:8000")
MAX_AGENT_WORKERS = int(os.getenv("AGENT_WORKERS", "3"))
STATUS = {"running": False, "last_poll": None, "poll_error": None, "processed": 0, "sent": 0, "reminders": 0}


def tg(method, **params):
    url = f"{API_BASE}/bot{TOKEN}/{method}"
    r = httpx.post(url, json=params, timeout=35)
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "telegram error"))
    return data["result"]


def poller(stop):
    db = S.connect()
    vault = Vault()
    try:
        tg("deleteWebhook")
    except Exception:
        pass
    while not stop.is_set():
        try:
            off = int((db.execute("SELECT v FROM kv WHERE k='tg_offset'").fetchone() or [0])[0])
            ups = tg("getUpdates", offset=off, timeout=20, allowed_updates=["message"])
            STATUS["last_poll"], STATUS["poll_error"] = S.now(), None
            for u in ups:
                msg = u.get("message") or {}
                text = msg.get("text")
                chat = str((msg.get("chat") or {}).get("id", ""))
                with S._lock:
                    db.execute("BEGIN IMMEDIATE")
                    if text:
                        link = db.execute("SELECT party_id FROM telegram_links WHERE chat_id=? AND active=1",
                                          (chat,)).fetchone()
                        cur = db.execute(
                            "INSERT OR IGNORE INTO tickets(update_id,chat_id,message_id,received_at,message_enc,"
                            "party_id,linked,status) VALUES(?,?,?,?,?,?,?,'New')",
                            (u["update_id"], chat, msg.get("message_id"), S.now(), vault.f.encrypt(text.encode()),
                             link[0] if link else None, 1 if link else 0))
                        if cur.rowcount:
                            S.event(db, cur.lastrowid, "system", "received", {"linked": bool(link)})
                    db.execute("INSERT OR REPLACE INTO kv VALUES('tg_offset', ?)", (str(u["update_id"] + 1),))
                    db.execute("COMMIT")
        except Exception as e:
            STATUS["poll_error"] = f"{type(e).__name__}: {e}"[:200]
            stop.wait(5)


def _process_one(tid):
    db = S.connect()
    vault = Vault()
    t = db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    try:
        text = vault.f.decrypt(t["message_enc"]).decode()
        r = agent.process(text, t["party_id"], bool(t["linked"]))
        meta = {k: r.get(k) for k in ("cited_evidence", "cited_procedures", "citations", "cases", "facts",
                                      "staff_note", "ai", "versions")}
        db.execute("UPDATE tickets SET message_masked=?, intent=?, language=?, job_no=?, status=?, manual_reason=?, "
                   "draft_ai=?, draft_meta=?, drafted_at=? WHERE id=?",
                   (r["masked_message"], r["intent"], r["language"], r["job_no"], r["status"], r.get("manual_reason"),
                    r.get("draft"), json.dumps(meta, default=str), S.now() if r.get("draft") else None, tid))
        S.event(db, tid, "agent", "draft_proposed" if r.get("draft") else "manual_handover",
                r.get("manual_reason") or (r.get("ai") or {}).get("prompt", "template"))
    except Exception as e:
        db.execute("UPDATE tickets SET status='Manual reply needed', manual_reason=? WHERE id=?",
                   (f"Automatic processing failed ({type(e).__name__}); please reply manually.", tid))
        S.event(db, tid, "agent", "error", type(e).__name__)
    STATUS["processed"] += 1


def processor(stop):
    db = S.connect()
    pool = ThreadPoolExecutor(max_workers=MAX_AGENT_WORKERS)
    while not stop.is_set():
        stale = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 600))
        rows = db.execute("SELECT id FROM tickets WHERE status='New' OR (status='Processing' AND "
                          "processing_started_at < ?) ORDER BY id LIMIT 10", (stale,)).fetchall()
        futs = []
        for (tid,) in rows:
            cur = db.execute("UPDATE tickets SET status='Processing', processing_started_at=? WHERE id=? AND "
                             "(status='New' OR (status='Processing' AND processing_started_at < ?))",
                             (S.now(), tid, stale))
            if cur.rowcount:
                futs.append(pool.submit(_process_one, tid))
        for f in futs:
            f.result()
        stop.wait(1 if rows else 2)


def sender(stop):
    db = S.connect()
    vault = Vault()
    # crash safety: a message that may or may not have reached Telegram is never resent automatically
    db.execute("UPDATE outbox SET status='check', last_error='interrupted during send - verify before resending' "
               "WHERE status='sending'")
    while not stop.is_set():
        row = db.execute("SELECT o.*, t.chat_id FROM outbox o JOIN tickets t ON t.id=o.ticket_id WHERE "
                         "o.status='queued' AND t.status='Approved' ORDER BY o.updated_at LIMIT 1").fetchone()
        if not row:
            stop.wait(1)
            continue
        if db.execute("UPDATE outbox SET status='sending', updated_at=? WHERE ticket_id=? AND status='queued'",
                      (S.now(), row["ticket_id"])).rowcount == 0:
            continue
        try:
            res = tg("sendMessage", chat_id=row["chat_id"], text=vault.f.decrypt(row["text_enc"]).decode())
            db.execute("UPDATE outbox SET status='sent', updated_at=? WHERE ticket_id=?", (S.now(), row["ticket_id"]))
            db.execute("UPDATE tickets SET status='Sent', sent_at=?, telegram_reply_id=? WHERE id=?",
                       (S.now(), res.get("message_id"), row["ticket_id"]))
            S.event(db, row["ticket_id"], "system", "sent", {"telegram_message_id": res.get("message_id")})
            STATUS["sent"] += 1
        except Exception as e:
            att = row["attempts"] + 1
            st = "failed" if att >= 5 else "queued"
            db.execute("UPDATE outbox SET status=?, attempts=?, last_error=?, updated_at=? WHERE ticket_id=?",
                       (st, att, type(e).__name__, S.now(), row["ticket_id"]))
            S.event(db, row["ticket_id"], "system", "send_failed", f"attempt {att}: {type(e).__name__}")
            stop.wait(min(30, 2 ** att))


def send_mail(to, subject, body):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "freight-hold-assistant@selatbestari.test", ", ".join(to), subject
    msg.set_content(body)
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as s:
        s.send_message(msg)


def reminder(stop):
    db = S.connect()
    while not stop.is_set():
        rows = db.execute("SELECT id, assigned_to FROM tickets WHERE status='Pending review' AND reminder_sent_at IS "
                          "NULL AND drafted_at < ?", (S.overdue_cutoff(),)).fetchall()
        for r in rows:
            sup = [u["email"] for u in db.execute("SELECT email FROM users WHERE role='supervisor' AND active=1")]
            rev = [u["email"] for u in db.execute(
                "SELECT email FROM users WHERE active=1 AND role='ops' AND (username=? OR ? IS NULL)",
                (r["assigned_to"], r["assigned_to"]))]
            to = sorted({e for e in sup + rev if e})
            if not to:
                continue
            # claim first so a crash between claim and send cannot produce a second email
            if db.execute("UPDATE tickets SET reminder_sent_at=? WHERE id=? AND reminder_sent_at IS NULL",
                          (S.now(), r["id"])).rowcount == 0:
                continue
            try:
                send_mail(to, f"[Reminder] Draft reply #{r['id']} waiting for approval",
                          f"A drafted customer reply has waited more than {S.REMINDER_MIN} minutes for review.\n\n"
                          f"Open ticket: {APP_URL}/tickets/{r['id']}\n\n(No customer data is included in this "
                          f"email. Sign in to view the ticket.)")
                S.event(db, r["id"], "system", "reminder_emailed", {"recipients": len(to)})
                STATUS["reminders"] += 1
            except Exception as e:
                db.execute("UPDATE tickets SET reminder_sent_at=NULL WHERE id=?", (r["id"],))   # retry later
                S.event(db, r["id"], "system", "reminder_failed", type(e).__name__)
        stop.wait(20)


_STARTED = threading.Lock()


def start():
    if not _STARTED.acquire(blocking=False):     # one set of workers per process
        return None
    stop = threading.Event()
    for fn in (poller, processor, sender, reminder):
        threading.Thread(target=fn, args=(stop,), daemon=True, name=fn.__name__).start()
    STATUS["running"] = True
    return stop
