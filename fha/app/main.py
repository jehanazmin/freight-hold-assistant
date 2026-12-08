"""Staff web app.  Run:  uvicorn fha.app.main:app --port 8000   (then open http://127.0.0.1:8000)

Every route checks the user's role ON THE SERVER via require(...). Hiding a button is only cosmetics."""
import difflib
import json
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from .. import db as D
from ..config import COMPANY_DIR
from ..engine.shipment import explain, resolve
from ..privacy.vault import Vault
from . import store as S
from . import workers as W

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
TEMPLATES.env.filters["fromjson"] = lambda s: json.loads(s) if s else {}
SECRET = os.getenv("SESSION_SECRET", "")
if not SECRET or SECRET.startswith("change-me"):
    SECRET = secrets.token_hex(32)          # sessions reset on restart rather than run with a known secret
_STOP = None


@asynccontextmanager
async def lifespan(app):
    global _STOP
    if os.getenv("FHA_NO_WORKERS") != "1":
        _STOP = W.start()
    yield
    if _STOP:
        _STOP.set()


app = FastAPI(title="Freight Hold Assistant", lifespan=lifespan, docs_url=None, redoc_url=None)
# Cookies are per host, not per port: two copies on 127.0.0.1 (main 8000, demo 8001) must not share a cookie name.
import hashlib as _h
from ..config import DATA_DIR as _DD
COOKIE = os.getenv("SESSION_COOKIE") or "fha_" + _h.sha256(str(_DD).encode()).hexdigest()[:8]
app.add_middleware(SessionMiddleware, secret_key=SECRET, same_site="strict", max_age=8 * 3600, session_cookie=COOKIE)
class _ThreadDB:
    """One SQLite connection per worker thread (a shared connection is not safe under concurrent requests)."""
    _local = threading.local()

    def execute(self, *a):
        c = getattr(self._local, "c", None)
        if c is None:
            c = self._local.c = S.connect()
        return c.execute(*a)


DB = _ThreadDB()
VAULT = Vault()
_login_hits = defaultdict(deque)


# ------------------------------------------------------------------ auth helpers
class NeedLogin(Exception):
    pass


@app.exception_handler(NeedLogin)
async def _need_login(request, exc):
    return RedirectResponse("/login", status_code=303)


def current_user(request: Request):
    uid = request.session.get("uid")
    if not uid:
        raise NeedLogin()
    u = DB.execute("SELECT id,username,full_name,email,role FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    if not u:
        request.session.clear()
        raise NeedLogin()
    return dict(u)


def require(*perms):
    def dep(request: Request, user=Depends(current_user)):
        if not any(p in S.PERMS[user["role"]] for p in perms):
            S.audit(DB, user["username"], "DENIED", request.url.path, ",".join(perms), _ip(request))
            raise HTTPException(403, "Your role is not allowed to do this.")
        return user
    return dep


def csrf_ok(request: Request, token: str):
    if not token or token != request.session.get("csrf"):
        raise HTTPException(400, "Invalid form token; reload the page.")


def _ip(request):
    return request.client.host if request.client else ""


def render(request, name, user=None, **ctx):
    request.session.setdefault("csrf", secrets.token_hex(16))
    flash = request.session.pop("flash", None)
    badge = pending_count(user) if user and "tickets.decide" in S.PERMS[user["role"]] else None
    return TEMPLATES.TemplateResponse(request, name, {"user": user, "csrf": request.session["csrf"], "flash": flash,
                                                      "badge": badge, "perms": S.PERMS[user["role"]] if user else set(),
                                                      **ctx})


def flash(request, msg, kind="success"):
    request.session["flash"] = {"msg": msg, "kind": kind}


def pending_count(user):
    where, args = S.ticket_scope_sql(user)
    return DB.execute(f"SELECT COUNT(*) FROM tickets WHERE status='Pending review' AND {where}", args).fetchone()[0]


def get_ticket(user, tid):
    where, args = S.ticket_scope_sql(user)
    t = DB.execute(f"SELECT * FROM tickets WHERE id=? AND {where}", (tid, *args)).fetchone()
    if not t:
        raise HTTPException(404, "Ticket not found or not visible to your role.")
    return dict(t)


# ------------------------------------------------------------------ login
@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), csrf: str = Form("")):
    if not csrf or csrf != request.session.get("csrf"):
        flash(request, "Your session expired. Please sign in again.", "warning")   # friendly, not a raw error
        return RedirectResponse("/login", 303)
    q = _login_hits[_ip(request)]
    while q and q[0] < time.time() - 300:
        q.popleft()
    if len(q) >= 10:
        raise HTTPException(429, "Too many sign-in attempts. Wait 5 minutes.")
    q.append(time.time())
    u = S.check_login(DB, username.strip(), password)
    if not u:
        S.audit(DB, username[:40], "LOGIN_FAILED", "", "", _ip(request))
        flash(request, "Wrong username or password.", "danger")
        return RedirectResponse("/login", 303)
    request.session.clear()
    request.session.update(uid=u["id"], csrf=secrets.token_hex(16))
    S.audit(DB, u["username"], "LOGIN", "", "", _ip(request))
    return RedirectResponse("/", 303)


@app.post("/logout")
def logout(request: Request, user=Depends(current_user), csrf: str = Form("")):
    csrf_ok(request, csrf)
    S.audit(DB, user["username"], "LOGOUT")
    request.session.clear()
    return RedirectResponse("/login", 303)


# ------------------------------------------------------------------ dashboard
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, user=Depends(current_user)):
    if user["role"] == "admin":
        return RedirectResponse("/admin/users", 303)
    where, args = S.ticket_scope_sql(user)
    counts = {r["status"]: r["n"] for r in DB.execute(
        f"SELECT status, COUNT(*) n FROM tickets WHERE {where} GROUP BY status", args)}
    pending = DB.execute(f"SELECT * FROM tickets WHERE status='Pending review' AND {where} ORDER BY drafted_at LIMIT 10",
                         args).fetchall()
    overdue = DB.execute(f"SELECT * FROM tickets WHERE status='Pending review' AND drafted_at < ? AND {where} "
                         f"ORDER BY drafted_at", (S.overdue_cutoff(), *args)).fetchall()
    manual = DB.execute(f"SELECT * FROM tickets WHERE status='Manual reply needed' AND {where} ORDER BY id LIMIT 10",
                        args).fetchall()
    stats = supervisor_stats() if "stats.view" in S.PERMS[user["role"]] else None
    return render(request, "dashboard.html", user, counts=counts, pending=pending, overdue=overdue, manual=manual,
                  stats=stats, workers=W.STATUS, reminder_min=S.REMINDER_MIN)


def supervisor_stats():
    rows = DB.execute("SELECT received_at, drafted_at, decided_at, sent_at, draft_meta, status FROM tickets").fetchall()
    from datetime import datetime
    mins, causes = [], defaultdict(int)
    for r in rows:
        if r["sent_at"] and r["received_at"]:
            mins.append((datetime.fromisoformat(r["sent_at"]) - datetime.fromisoformat(r["received_at"]))
                        .total_seconds() / 60)
        m = json.loads(r["draft_meta"] or "{}")
        pc = ((m.get("facts") or {}).get("primary_cause") or {}).get("label")
        if pc:
            causes[pc] += 1
    mins.sort()
    return {"answered": len(mins), "median_min": round(mins[len(mins) // 2], 1) if mins else None,
            "p90_min": round(mins[int(len(mins) * 0.9)], 1) if mins else None,
            "causes": sorted(causes.items(), key=lambda kv: -kv[1])[:8],
            "drafted": sum(1 for r in rows if r["drafted_at"]),
            "manual": sum(1 for r in rows if r["status"] == "Manual reply needed")}


@app.get("/api/badge")
def badge(user=Depends(current_user)):
    return JSONResponse({"pending": pending_count(user) if "tickets.decide" in S.PERMS[user["role"]] else 0})


@app.get("/health")
def health():
    from ..ai.llm import llm
    L = llm()
    return {"workers": W.STATUS, "model_configured": bool(L.client),
            "model_circuit_open": time.time() < L.open_until}


# ------------------------------------------------------------------ tickets
@app.get("/tickets", response_class=HTMLResponse)
def tickets(request: Request, status: str = "", q: str = "", user=Depends(require("tickets.view_own"))):
    where, args = S.ticket_scope_sql(user)
    sql, a = f"SELECT * FROM tickets WHERE {where}", list(args)
    if status:
        sql += " AND status=?"
        a.append(status)
    if q:
        sql += " AND (job_no LIKE ? OR message_masked LIKE ? OR CAST(id AS TEXT)=?)"
        a += [f"%{q}%", f"%{q}%", q.strip("#")]
    rows = DB.execute(sql + " ORDER BY id DESC LIMIT 200", a).fetchall()
    return render(request, "tickets.html", user, rows=rows, status=status, q=q, cutoff=S.overdue_cutoff(),
                  statuses=["New", "Processing", "Pending review", "Manual reply needed", "Approved", "Sent",
                            "Rejected", "Closed"])


@app.get("/tickets/{tid}", response_class=HTMLResponse)
def ticket_detail(request: Request, tid: int, user=Depends(require("tickets.view_own"))):
    t = get_ticket(user, tid)
    meta = json.loads(t["draft_meta"] or "{}")
    shipment = explain(t["job_no"]) if t["job_no"] else None
    events = DB.execute("SELECT * FROM ticket_events WHERE ticket_id=? ORDER BY id", (tid,)).fetchall()
    ops = DB.execute("SELECT username, full_name FROM users WHERE role IN ('ops','supervisor') AND active=1").fetchall()
    outbox = DB.execute("SELECT status, last_error, attempts FROM outbox WHERE ticket_id=?", (tid,)).fetchone()
    S.audit(DB, user["username"], "VIEW_TICKET", tid)
    return render(request, "ticket.html", user, t=t, meta=meta, s=shipment, events=events, ops=ops, outbox=outbox,
                  overdue=t["status"] == "Pending review" and (t["drafted_at"] or "9") < S.overdue_cutoff())


@app.post("/tickets/{tid}/reveal", response_class=HTMLResponse)
def reveal(request: Request, tid: int, csrf: str = Form(""), user=Depends(require("pii.reveal"))):
    """Re-identification for authorised staff only. The AI never calls this. Every use is audited."""
    csrf_ok(request, csrf)
    t = get_ticket(user, tid)
    S.audit(DB, user["username"], "REVEAL_PERSONAL_DATA", tid, "customer message", _ip(request))
    S.event(DB, tid, user["username"], "revealed_message")
    txt = VAULT.f.decrypt(t["message_enc"]).decode()
    from html import escape
    return HTMLResponse(f'<div class="alert alert-warning mb-0"><b>Original message (personal data, '
                        f'access logged):</b><br>{escape(txt)}</div>')


@app.post("/tickets/{tid}/claim")
def claim(request: Request, tid: int, csrf: str = Form(""), user=Depends(require("tickets.decide"))):
    csrf_ok(request, csrf)
    get_ticket(user, tid)
    DB.execute("UPDATE tickets SET assigned_to=? WHERE id=? AND assigned_to IS NULL", (user["username"], tid))
    S.event(DB, tid, user["username"], "claimed")
    return RedirectResponse(f"/tickets/{tid}", 303)


@app.post("/tickets/{tid}/approve")
def approve(request: Request, tid: int, final_text: str = Form(...), csrf: str = Form(""),
            user=Depends(require("tickets.decide"))):
    """Nothing reaches a customer without this human step. Records who, when and what was changed."""
    csrf_ok(request, csrf)
    t = get_ticket(user, tid)
    if t["status"] not in ("Pending review", "Manual reply needed"):
        raise HTTPException(409, f"Ticket is '{t['status']}', it cannot be approved now.")
    if not t["linked"]:
        raise HTTPException(409, "This chat is not linked to a customer. Link it (admin) before replying.")
    final = final_text.strip()
    if not final or len(final) > 3500:
        raise HTTPException(400, "Reply must be 1-3500 characters.")
    if re.search(r"\[[A-Z]+_[A-Z0-9_]+\]", final):
        raise HTTPException(400, "Reply still contains a [TOKEN] placeholder. Replace it before approving.")
    from ..ai.agent import masker
    edited = (t["draft_ai"] or "").strip() != final
    diff = list(difflib.unified_diff((t["draft_ai"] or "").splitlines(), final.splitlines(), lineterm="", n=0))
    masked_final = masker().mask(final)
    with S._lock:
        cur = DB.execute("UPDATE tickets SET status='Approved', final_text=?, edited=?, decided_by=?, decided_at=?, "
                         "assigned_to=COALESCE(assigned_to, ?) WHERE id=? AND status IN ('Pending review',"
                         "'Manual reply needed')", (masked_final, int(edited), user["username"], S.now(),
                                                    user["username"], tid))
        if cur.rowcount == 0:
            raise HTTPException(409, "Someone else decided this ticket first.")
        DB.execute("INSERT OR IGNORE INTO outbox(ticket_id,text_enc,status,updated_at) VALUES(?,?,'queued',?)",
                   (tid, VAULT.f.encrypt(final.encode()), S.now()))
    S.event(DB, tid, user["username"], "approved_edited" if edited else "approved",
            {"edited": edited, "diff_masked": [masker().mask(x) for x in diff][:60],
             "was_manual": t["status"] == "Manual reply needed"})
    S.audit(DB, user["username"], "APPROVE", tid, "edited" if edited else "unchanged", _ip(request))
    flash(request, f"Reply #{tid} approved and queued for sending.")
    return RedirectResponse(f"/tickets/{tid}", 303)


@app.post("/tickets/{tid}/reject")
def reject(request: Request, tid: int, reason: str = Form(""), csrf: str = Form(""),
           user=Depends(require("tickets.decide"))):
    csrf_ok(request, csrf)
    t = get_ticket(user, tid)
    if t["status"] not in ("Pending review", "Manual reply needed"):
        raise HTTPException(409, "Ticket cannot be rejected now.")
    DB.execute("UPDATE tickets SET status='Rejected', decided_by=?, decided_at=? WHERE id=?",
               (user["username"], S.now(), tid))
    from ..ai.agent import masker
    S.event(DB, tid, user["username"], "rejected", masker().mask(reason)[:500])
    S.audit(DB, user["username"], "REJECT", tid, "", _ip(request))
    flash(request, f"Draft #{tid} rejected.", "warning")
    return RedirectResponse(f"/tickets/{tid}", 303)


@app.post("/tickets/{tid}/status")
def set_status(request: Request, tid: int, status: str = Form(...), csrf: str = Form(""),
               user=Depends(require("tickets.decide"))):
    csrf_ok(request, csrf)
    t = get_ticket(user, tid)
    allowed = {"Rejected": "Manual reply needed", "Sent": "Closed", "Manual reply needed": "Closed"}
    if allowed.get(t["status"]) != status:
        raise HTTPException(409, "Status change not allowed.")
    DB.execute("UPDATE tickets SET status=? WHERE id=?", (status, tid))
    S.event(DB, tid, user["username"], f"status:{status}")
    return RedirectResponse(f"/tickets/{tid}", 303)


@app.post("/tickets/{tid}/reassign")
def reassign(request: Request, tid: int, to: str = Form(...), csrf: str = Form(""),
             user=Depends(require("tickets.reassign"))):
    csrf_ok(request, csrf)
    get_ticket(user, tid)
    if not DB.execute("SELECT 1 FROM users WHERE username=? AND role IN ('ops','supervisor')", (to,)).fetchone():
        raise HTTPException(400, "Unknown staff member.")
    DB.execute("UPDATE tickets SET assigned_to=?, reminder_sent_at=NULL WHERE id=?", (to, tid))
    S.event(DB, tid, user["username"], "reassigned", to)
    S.audit(DB, user["username"], "REASSIGN", tid, to, _ip(request))
    flash(request, f"Ticket #{tid} reassigned to {to}.")
    return RedirectResponse(f"/tickets/{tid}", 303)


# ------------------------------------------------------------------ shipment lookup (staff)
@app.get("/shipments", response_class=HTMLResponse)
def shipments(request: Request, ref: str = "", blind: int = 0, user=Depends(require("shipment.lookup"))):
    results = [explain(j) for j in resolve(ref)] if ref else []
    if ref:
        S.audit(DB, user["username"], "SHIPMENT_LOOKUP", ref[:40])
    return render(request, "shipments.html", user, ref=ref, results=results, blind=bool(blind))


# ------------------------------------------------------------------ staff chatbot (read-only)
@app.get("/chat", response_class=HTMLResponse)
def chat_page(request: Request, user=Depends(require("chat.use"))):
    return render(request, "chat.html", user, history=request.session.get("chat", [])[-12:])


@app.post("/chat", response_class=HTMLResponse)
def chat_ask(request: Request, question: str = Form(...), csrf: str = Form(""), user=Depends(require("chat.use"))):
    csrf_ok(request, csrf)
    from ..ai.agent import masker
    from ..ai.chat import answer
    q = masker().mask(question.strip()[:800])         # staff can type names too: masked before any model call
    res = answer(q, user, DB)
    S.audit(DB, user["username"], "CHAT", "", q[:200])
    return render(request, "_chat_answer.html", user, q=q, r=res)


# ------------------------------------------------------------------ admin
@app.get("/admin/users", response_class=HTMLResponse)
def users_page(request: Request, user=Depends(require("users.manage"))):
    return render(request, "admin_users.html", user, users=DB.execute("SELECT * FROM users ORDER BY role, username")
                  .fetchall(), roles=S.ROLES)


@app.post("/admin/users")
def users_add(request: Request, username: str = Form(...), full_name: str = Form(""), email: str = Form(""),
              role: str = Form(...), password: str = Form(...), csrf: str = Form(""),
              user=Depends(require("users.manage"))):
    csrf_ok(request, csrf)
    try:
        S.create_user(DB, username.strip(), password, role, full_name.strip(), email.strip())
        S.audit(DB, user["username"], "USER_CREATE", username, role, _ip(request))
        flash(request, f"User {username} created.")
    except Exception as e:
        flash(request, f"Could not create user: {e}", "danger")
    return RedirectResponse("/admin/users", 303)


@app.post("/admin/users/{uid}/toggle")
def users_toggle(request: Request, uid: int, csrf: str = Form(""), user=Depends(require("users.manage"))):
    csrf_ok(request, csrf)
    if uid == user["id"]:
        raise HTTPException(400, "You cannot deactivate yourself.")
    DB.execute("UPDATE users SET active=1-active WHERE id=?", (uid,))
    S.audit(DB, user["username"], "USER_TOGGLE", uid, "", _ip(request))
    return RedirectResponse("/admin/users", 303)


@app.get("/admin/links", response_class=HTMLResponse)
def links_page(request: Request, user=Depends(require("chats.link"))):
    links = DB.execute("SELECT * FROM telegram_links ORDER BY linked_at DESC").fetchall()
    parties = [dict(r) for r in D.masked().execute("SELECT party_id, token, ptype FROM parties ORDER BY party_id")]
    for p in parties:
        p["name"] = VAULT.reveal(p["token"]) or p["party_id"]      # admin needs real names to link correctly
    unlinked = DB.execute("SELECT chat_id, COUNT(*) n, MAX(received_at) last FROM tickets WHERE linked=0 "
                          "GROUP BY chat_id ORDER BY last DESC LIMIT 30").fetchall()
    return render(request, "admin_links.html", user, links=links, parties=parties, unlinked=unlinked)


@app.post("/admin/links")
def links_add(request: Request, chat_id: str = Form(...), party_id: str = Form(...), verified_how: str = Form(...),
              csrf: str = Form(""), user=Depends(require("chats.link"))):
    csrf_ok(request, csrf)
    if not re.fullmatch(r"-?\d{3,20}", chat_id.strip()):
        raise HTTPException(400, "Chat id must be numeric.")
    if not D.masked().execute("SELECT 1 FROM parties WHERE party_id=?", (party_id,)).fetchone():
        raise HTTPException(400, "Unknown customer.")
    DB.execute("INSERT OR REPLACE INTO telegram_links VALUES(?,?,?,?,?,1)",
               (chat_id.strip(), party_id, verified_how[:200], user["username"], S.now()))
    # earlier tickets from this chat stay as they are (they were handled as unlinked)
    S.audit(DB, user["username"], "CHAT_LINK", chat_id, f"{party_id} via {verified_how[:80]}", _ip(request))
    flash(request, f"Chat {chat_id} linked to {party_id}.")
    return RedirectResponse("/admin/links", 303)


@app.post("/admin/links/{chat_id}/deactivate")
def links_off(request: Request, chat_id: str, csrf: str = Form(""), user=Depends(require("chats.link"))):
    csrf_ok(request, csrf)
    DB.execute("UPDATE telegram_links SET active=0 WHERE chat_id=?", (chat_id,))
    S.audit(DB, user["username"], "CHAT_UNLINK", chat_id, "", _ip(request))
    return RedirectResponse("/admin/links", 303)


@app.post("/admin/links/import")
def links_import(request: Request, csrf: str = Form(""), user=Depends(require("chats.link"))):
    """Import the company's own contact register (telegram_contacts.csv): verified_how is recorded."""
    csrf_ok(request, csrf)
    import csv
    n = 0
    for r in csv.DictReader(open(COMPANY_DIR / "telegram_contacts.csv", encoding="utf-8-sig")):
        DB.execute("INSERT OR IGNORE INTO telegram_links VALUES(?,?,?,?,?,1)",
                   (r["chat_id"], r["party_id"], "company contact register (telegram_contacts.csv)",
                    user["username"], S.now()))
        n += 1
    S.audit(DB, user["username"], "CHAT_LINK_IMPORT", "", f"{n} rows", _ip(request))
    flash(request, f"Imported {n} chat links from the company contact register.")
    return RedirectResponse("/admin/links", 303)


_reindex = {"running": False, "last": None}


@app.get("/admin/procedures", response_class=HTMLResponse)
def procs_page(request: Request, user=Depends(require("procedures.manage"))):
    import csv
    reg = list(csv.DictReader(open(COMPANY_DIR / "procedures" / "PROCEDURE_REGISTER.csv", encoding="utf-8-sig")))
    return render(request, "admin_procedures.html", user, reg=reg, reindex=_reindex)


@app.post("/admin/procedures/upload")
async def procs_upload(request: Request, user=Depends(require("procedures.manage"))):
    """Safe file handling: PDF magic bytes, size limit, sanitised name, register row; old version -> Superseded."""
    form = await request.form()
    csrf_ok(request, form.get("csrf"))
    f, code, ver, title = form.get("file"), form.get("doc_code", ""), form.get("version", ""), form.get("title", "")
    data = await f.read()
    if not re.fullmatch(r"[A-Z]{2,4}-[A-Z]{0,4}-?\d{2}", code) or not ver.isdigit():
        raise HTTPException(400, "Bad document code or version.")
    if len(data) > 15 * 1024 * 1024 or not data.startswith(b"%PDF-"):
        raise HTTPException(400, "Only PDF files up to 15 MB are accepted.")
    import csv
    import pymupdf
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
        if doc.needs_pass or doc.page_count > 50:
            raise ValueError
    except Exception:
        raise HTTPException(400, "PDF could not be opened safely.")
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{code}_v{ver}_{title[:30]}") + ".pdf"
    pdir = COMPANY_DIR / "procedures"
    (pdir / safe).write_bytes(data)
    regp = pdir / "PROCEDURE_REGISTER.csv"
    rows = list(csv.DictReader(open(regp, encoding="utf-8-sig")))
    for r in rows:
        if r["doc_code"] == code and r["status"] == "Current":
            r["status"] = "Superseded"
    from datetime import date
    rows.append({"doc_code": code, "version": ver, "title": title, "effective_date": date.today().strftime("%d/%m/%Y"),
                 "status": "Current", "file": safe})
    with open(regp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    S.audit(DB, user["username"], "PROCEDURE_UPLOAD", code, f"v{ver} {safe}", _ip(request))
    _start_reindex(user)
    flash(request, f"{code} v{ver} uploaded as Current; re-indexing started.")
    return RedirectResponse("/admin/procedures", 303)


def _start_reindex(user):
    def run():
        _reindex["running"] = True
        try:
            from ..rag import index, search
            index.build()
            search.reload()
            _reindex["last"] = S.now() + " OK"
        except Exception as e:
            _reindex["last"] = f"{S.now()} FAILED {type(e).__name__}"
        _reindex["running"] = False
    if not _reindex["running"]:
        threading.Thread(target=run, daemon=True).start()


@app.post("/admin/procedures/reindex")
def procs_reindex(request: Request, csrf: str = Form(""), user=Depends(require("procedures.manage"))):
    csrf_ok(request, csrf)
    _start_reindex(user)
    S.audit(DB, user["username"], "REINDEX", "", "", _ip(request))
    flash(request, "Re-indexing started.")
    return RedirectResponse("/admin/procedures", 303)


@app.get("/audit", response_class=HTMLResponse)
def audit_page(request: Request, user=Depends(require("audit.view"))):
    rows = DB.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 300").fetchall()
    decisions = DB.execute("SELECT id, job_no, status, decided_by, decided_at, edited FROM tickets WHERE decided_by "
                           "IS NOT NULL ORDER BY decided_at DESC LIMIT 100").fetchall() \
        if "tickets.view_all" in S.PERMS[user["role"]] else []
    return render(request, "audit.html", user, rows=rows, decisions=decisions)


# ------------------------------------------------------------------ files (citations open at the page)
@app.get("/files/{kind}/{name}")
def files(request: Request, kind: str, name: str, user=Depends(current_user)):
    if kind not in ("procedures", "closed_cases"):
        raise HTTPException(404)
    if kind == "closed_cases" and "evidence.view" not in S.PERMS[user["role"]]:
        raise HTTPException(403)
    if kind == "procedures" and not ({"evidence.view", "procedures.manage"} & S.PERMS[user["role"]]):
        raise HTTPException(403)
    base = (COMPANY_DIR / kind).resolve()
    p = (base / name).resolve()
    if base not in p.parents or p.suffix.lower() != ".pdf" or not p.exists():
        raise HTTPException(404)
    S.audit(DB, user["username"], "OPEN_FILE", f"{kind}/{name}")
    return FileResponse(p, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{p.name}"'})
