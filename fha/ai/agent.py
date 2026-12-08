"""Customer-message agent: works out what is asked and which shipment, gathers evidence, and either PROPOSES
a draft (with sources) or hands the ticket to a person with a reason. It never sends anything.

Order of checks (cheap, deterministic, injection-proof steps first; the model only writes words):
 1 mask the message (privacy gateway)          5 shipment evidence (engine, code)
 2 sender linked to a customer?                 6 enough evidence? else manual
 3 instruction-injection attempt?               7 procedures + cases (RAG)
 4 reference(s) -> jobs owned by that customer  8 model drafts -> validator -> retry -> template fallback
"""
import json
import re

from ..engine.shipment import ENGINE_VERSION, explain, resolve
from ..privacy.gateway import TOKEN, Masker
from ..privacy.vault import Vault
from ..rag import search as RAG
from .llm import Blocked, Unavailable, llm

AGENT_VERSION = "agent-2026-12-08a"

RX_INJECTION = re.compile(r"(?i)ignore (all |any |your |the )?(previous |prior |above )?(instructions|rules|prompt)|"
                          r"system prompt|you are now|act as|approve (and send|this)|send (this|it) yourself|"
                          r"list (all|every) (customer|client)|disregard|jailbreak|developer mode|abaikan arahan")
RX_DD = re.compile(r"(?i)d&d|demurrage|detention|\bcaj\b|charge|charged|invoice|\bbil\b|tinggi|mahal|storage")
RX_DOCS = re.compile(r"(?i)what (do we|do i|should we) (need|do)|documents?|dokumen|what do you need|apa perlu|"
                     r"what to do|perlu buat apa")
RX_STATUS = re.compile(r"(?i)held|hold|tahan|stuck|delay|lambat|status|where|mana|update|miss(ed)? the vessel|"
                       r"not shipped|why so long|lama|sangkut")
MS_WORDS = re.compile(r"(?i)\b(kenapa|tolong|masih|ni|caj|kontena|dah|boleh|tak|apa|bila|sangat|tinggi|tahan|"
                      r"kami|saya|sudah|belum|terima kasih)\b")
FORBIDDEN = re.compile(r"(?i)waive|waiver|refund|guarantee|promise|pasti dilepaskan|dijamin|"
                       r"will be (released|delivered|cleared) (on|by|tomorrow|today)|akan dilepaskan pada")

_MASKER = None


def masker():
    global _MASKER
    if _MASKER is None:
        _MASKER = Masker.from_vault(Vault())
    return _MASKER


def detect_language(text):
    return "ms" if len(MS_WORDS.findall(text or "")) >= 2 else "en"


def detect_intent(text):
    if RX_DD.search(text or ""):
        return "dd_charges"
    if RX_DOCS.search(text or ""):
        return "next_steps"
    if RX_STATUS.search(text or ""):
        return "why_held"
    return "other"


def facts_pack(r, intent):
    """Minimal, masked facts for the model (data minimisation): no names, no party tokens, no raw documents."""
    p = r["primary_cause"]
    ev_ids = set(p["evidence"]) if p else set()
    ev = [{"id": e["id"], "date": e["date"], "source": e["source"],
           "text": TOKEN.sub("", e["text"])[:220]} for e in r["evidence"] if e["id"] in ev_ids]
    f = {"job_no": r["job_no"], "direction": r["direction"], "status": r["status_text"], "bl_no": r["bl_no"],
         "vessel": r["vessel"], "eta_or_etd": r["eta_etd"], "container_count": len(r["containers"]),
         "containers": [c["cntr_no"] for c in r["containers"]],
         "primary_cause": ({"label": p["label"], "responsible": p["party"], "procedure": p["procedure"]}
                           if p else None),
         "confidence": r["confidence"], "evidence": ev, "missing_evidence": r["missing_evidence"],
         "conflicts": r["conflicts"], "document_mismatches": [m["field"] for m in r["mismatches"]]}
    if intent == "dd_charges":
        d = r["dd"]
        f["dd"] = {"chargeable_days": d["chargeable_days_max"], "computed_amount_myr": d["total_amount"],
                   "amount_on_invoice_myr": d["legacy_charged"],
                   "per_container": [{"container": c["cntr_no"], "free_days": c.get("free_days"),
                                      "free_time_expiry": c.get("free_time_expiry"),
                                      "chargeable_days": c["chargeable_days"], "amount_myr": c["amount"]}
                                     for c in d["containers"]],
                   "split_by_cause": [{"cause": s["label"], "responsible": s["party"], "days": s["days_caused"],
                                       "amount_myr": s["amount"]} for s in d["split_by_cause"]]}
    return f


def _numbers(s):
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", s or "")}


def validate(out, facts, proc_ids):
    errs = []
    if not isinstance(out, dict) or "can_answer" not in out:
        return ["output is not the required JSON object"]
    if not out.get("can_answer"):
        return []
    reply = out.get("reply") or ""
    if not reply.strip() or len(reply) > 1200:
        errs.append("reply empty or too long")
    if TOKEN.search(reply):
        errs.append("reply contains a [TOKEN]; personal data placeholders must not be in a customer reply")
    if FORBIDDEN.search(reply):
        errs.append("reply promises a date / waiver / refund, which POL-01/POL-02 forbid")
    known = {e["id"] for e in facts.get("evidence", [])}
    ce = out.get("cited_evidence") or []
    if facts.get("primary_cause") and not ce:
        errs.append("no evidence cited")
    bad = [c for c in ce if c not in known]
    if bad:
        errs.append(f"cited evidence not in facts: {bad}")
    badp = [c for c in (out.get("cited_procedures") or []) if c not in proc_ids]
    if badp:
        errs.append(f"cited procedures not retrieved: {badp}")
    allowed = _numbers(json.dumps(facts, default=str))
    extra = [n for n in _numbers(reply) if n not in allowed and len(n) > 1]
    if extra:
        errs.append(f"numbers not found in facts (possible hallucination): {extra}")
    if llm().scanner.scan(reply):
        errs.append("personal data detected in reply")
    return errs


def _tell_text(procedure_code):
    """'What to tell the customer' section of the current procedure (for the template fallback)."""
    _, rows, _ = RAG._load()
    for r in rows:
        if r["kind"] == "procedure" and r["doc_code"] == procedure_code and \
                r["section_title"].lower().startswith("what to tell"):
            return r, re.sub(r"^\d+\.\s+[^\n]*\n", "", r["text"].split("section ", 1)[-1]).strip()
    return None, None


def template_reply(facts, lang):
    p = facts["primary_cause"]
    chunk, tell = _tell_text(p["procedure"]) if p else (None, None)
    tell = re.sub(r"\b\d+\.\d+\s+", "", tell or "").strip()
    if lang == "ms":
        txt = (f"Tuan/Puan, berkenaan {facts['job_no']} (B/L {facts['bl_no']}): rekod kami menunjukkan penghantaran "
               f"ini {facts['status']} kerana: {p['label']}. {tell} Kami akan memaklumkan perkembangan seterusnya. "
               f"- Selat Bestari Logistics")
    else:
        txt = (f"Dear customer, regarding {facts['job_no']} (B/L {facts['bl_no']}): our records show this shipment is "
               f"{facts['status']} because of: {p['label']}. {tell} We will keep you updated. - Selat Bestari Logistics")
    return txt, ([chunk["chunk_id"]] if chunk else [])


def process(message_text, linked_party_id, chat_linked: bool):
    """-> dict(status, intent, language, job_no, manual_reason, draft, cited_evidence, cited_procedures,
              citations, cases, facts, staff_note, ai, versions). Message text is masked before anything else."""
    m = masker().mask(message_text or "")
    lang = detect_language(m)
    intent = detect_intent(m)
    res = {"masked_message": m, "language": lang, "intent": intent, "job_no": None, "draft": None,
           "cited_evidence": [], "cited_procedures": [], "citations": [], "cases": [], "facts": None,
           "staff_note": None, "ai": None, "versions": {"agent": AGENT_VERSION, "engine": ENGINE_VERSION}}

    def manual(reason):
        res.update(status="Manual reply needed", manual_reason=reason)
        return res

    if not chat_linked or not linked_party_id:
        return manual("Sender's Telegram chat is not linked to a customer. No shipment details (not even whether a "
                      "job exists) may be shared. Verify the sender and ask an admin to link the chat.")
    if RX_INJECTION.search(m):
        res["staff_note"] = "Message contains text that tries to instruct the system; it was ignored."
        return manual("Message contains instructions aimed at the system (possible prompt injection). "
                      "It was not executed. A person should reply.")
    jobs = resolve(m)
    if not jobs:
        res.update(status="Pending review", manual_reason=None,
                   draft=("Tuan/Puan, boleh berikan nombor job, B/L atau kontena supaya kami boleh menyemak "
                          "penghantaran anda? - Selat Bestari Logistics") if lang == "ms" else
                         ("Dear customer, could you please give us the job, B/L or container number so we can check "
                          "your shipment? - Selat Bestari Logistics"),
                   staff_note="No job/B/L/container reference in the message; template asks for one.",
                   ai={"fallback": "template (no reference)"})
        return res
    from .. import db as D
    owned = [j for j in jobs if D.masked().execute("SELECT party_id FROM jobs WHERE job_no=?", (j,)).fetchone()[0]
             == linked_party_id]
    if not owned:
        return manual("The reference in the message does not belong to the customer linked to this chat. "
                      "Do not confirm or deny that the shipment exists.")
    job = owned[0]
    res["job_no"] = job
    r = explain(job)
    facts = facts_pack(r, intent)
    res["facts"] = facts
    if not r["primary_cause"] or r["confidence"] == "low":
        return manual("Not enough evidence to state a cause: " + "; ".join(r["missing_evidence"] + r["conflicts"])
                      if (r["missing_evidence"] or r["conflicts"]) else "Not enough evidence to state a cause.")
    if intent == "dd_charges" and not r["dd"]["chargeable_days_max"] and not r["dd"]["legacy_charged"]:
        return manual("Customer asks about D&D but no chargeable days or D&D charge are recorded for this job.")
    # RAG: procedures (rules) + closed cases (history, shown to staff only)
    q = f"{r['primary_cause']['label']} {r['primary_cause']['procedure']} what to tell the customer " \
        f"{'charges responsibility' if intent == 'dd_charges' else 'documents required'}"
    ret = RAG.retrieve_for_answer(q)
    procs = [{"chunk_id": h["chunk_id"], "citation": h["citation"]["label"], "text": h["text"][:900]}
             for h in ret["procedures"]]
    res["citations"] = [h["citation"] for h in ret["procedures"]]
    res["cases"] = [{**h["citation"], "flags": h["meta"].get("flags", [])} for h in ret["cases"]]
    proc_ids = {p["chunk_id"] for p in procs}
    payload = {"customer_message": m, "language": lang, "intent": intent, "facts": facts, "procedures": procs}
    out, errs = None, []
    try:
        for attempt in range(2):
            if errs:
                payload["previous_attempt_errors"] = errs
            out, meta = llm().json_call("draft_reply", payload, purpose="draft_reply")
            errs = validate(out, facts, proc_ids)
            res["ai"] = {**meta, "attempts": attempt + 1, "validation_errors": errs}
            if not errs:
                break
    except (Blocked, Unavailable) as e:
        res["ai"] = {"error": str(e)}
        out, errs = None, [str(e)]
    if out and not errs and not out.get("can_answer"):
        return manual("AI could not answer from the evidence: " + (out.get("reason_if_not") or "no reason given"))
    if out and not errs:
        res.update(status="Pending review", draft=out["reply"].strip(), cited_evidence=out.get("cited_evidence", []),
                   cited_procedures=out.get("cited_procedures", []), staff_note=out.get("staff_note"),
                   manual_reason=None)
        return res
    # graceful degradation: deterministic template built from verified facts (still needs approval)
    txt, cps = template_reply(facts, lang)
    res.update(status="Pending review", draft=txt, cited_evidence=r["primary_cause"]["evidence"],
               cited_procedures=cps, manual_reason=None,
               staff_note="Template draft (AI unavailable or its draft failed validation: "
                          + "; ".join(errs)[:300] + "). Check wording before approving.")
    res["ai"] = {**(res.get("ai") or {}), "fallback": "template"}
    return res
