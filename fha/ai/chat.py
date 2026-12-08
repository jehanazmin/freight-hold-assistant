"""Staff chatbot (read-only). Ticket questions are answered by code from the database, filtered by the
signed-in user's role; procedure/case questions by RAG + model, with validated citations."""
import re

from ..rag import search as RAG
from .llm import Blocked, Unavailable, llm

RX_TICKET = re.compile(r"(?i)\bticket|overdue|pending (review|approval)|who is handling|assigned|my queue|"
                       r"how many (drafts|tickets)|status of #?\d+|\bT-?\d+\b")


def ticket_answer(question, user, appdb):
    """Role-scoped: ops see unassigned + their own; supervisors see all; admins see none."""
    from ..app.store import ticket_scope_sql, overdue_cutoff
    if user["role"] == "admin":
        return {"answered": True, "answer": "Admins do not have access to customer tickets.", "citations": []}
    where, args = ticket_scope_sql(user)
    m = re.search(r"#?T?-?(\d{1,6})\b", question)
    if m and re.search(r"(?i)ticket|status|#|\bT-?\d", question):
        row = appdb.execute(f"SELECT id,status,assigned_to,job_no,created_at FROM tickets WHERE id=? AND {where}",
                            (int(m.group(1)), *args)).fetchone()
        if not row:
            return {"answered": True, "answer": f"Ticket {m.group(1)} is not visible to you or does not exist.",
                    "citations": []}
        return {"answered": True, "citations": [],
                "answer": f"Ticket #{row['id']} ({row['job_no'] or 'no job'}): status {row['status']}, "
                          f"handled by {row['assigned_to'] or 'unassigned'}, created {row['created_at'][:16]}."}
    if re.search(r"(?i)overdue", question):
        rows = appdb.execute(f"SELECT id,assigned_to,drafted_at FROM tickets WHERE status='Pending review' AND "
                             f"drafted_at < ? AND {where} ORDER BY drafted_at", (overdue_cutoff(), *args)).fetchall()
        return {"answered": True, "citations": [],
                "answer": (f"{len(rows)} overdue draft(s): " + ", ".join(
                    f"#{r['id']} ({r['assigned_to'] or 'unassigned'})" for r in rows)) if rows
                else "No overdue drafts in your view."}
    rows = appdb.execute(f"SELECT status, COUNT(*) n FROM tickets WHERE {where} GROUP BY status", args).fetchall()
    return {"answered": True, "citations": [],
            "answer": "Tickets in your view: " + (", ".join(f"{r['status']}: {r['n']}" for r in rows) or "none")}


def answer(question, user, appdb):
    if RX_TICKET.search(question):
        return ticket_answer(question, user, appdb)
    ret = RAG.retrieve_for_answer(question, k_proc=4, k_case=3)
    hits = ret["procedures"] + ret["cases"]
    if ret["no_match"]:
        return {"answered": False, "answer": "No matching procedure or case.", "citations": []}
    passages = [{"chunk_id": h["chunk_id"], "kind": h["kind"], "flags": h["meta"].get("flags", []),
                 "citation": h["citation"]["label"], "text": h["text"][:1000]} for h in hits]
    by_id = {h["chunk_id"]: h["citation"] for h in hits}
    try:
        out, meta = llm().json_call("staff_chat", {"question": question, "procedures":
                                                   [p for p in passages if p["kind"] == "procedure"],
                                                   "cases": [p for p in passages if p["kind"] == "case"]},
                                    purpose="staff_chat")
        cites = [c for c in out.get("citations", []) if c in by_id]
        bad = [c for c in out.get("citations", []) if c not in by_id]
        if out.get("answered") and (bad or not cites):
            raise Unavailable(f"citations failed validation: {bad or 'none given'}")
        if not out.get("answered"):
            return {"answered": False, "answer": "No matching procedure or case.", "citations": [], "ai": meta}
        return {"answered": True, "answer": out["answer"], "citations": [by_id[c] for c in cites], "ai": meta,
                "cases_flags": {h["chunk_id"]: h["meta"].get("flags", []) for h in ret["cases"]}}
    except (Blocked, Unavailable) as e:
        # degraded mode: still useful - show the best passages with their citations
        return {"answered": True, "degraded": str(e), "citations": [h["citation"] for h in hits[:4]],
                "answer": "AI is unavailable, so here are the most relevant passages:\n" + "\n".join(
                    f"- {h['citation']['label']}: {h['text'][:220]}" for h in hits[:4])}
