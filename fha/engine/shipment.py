"""Shipment retrieval: for a job / B/L / container -> most likely cause, timeline, evidence, D&D, mismatches.

Everything here is deterministic code over masked.db. The AI later only turns this result into words,
and may only cite evidence ids that appear in it.
"""
import json
import re
from collections import defaultdict
from datetime import date, timedelta

from .. import db as D
from ..config import TODAY
from ..normalize import find_bls, find_containers, find_jobs, norm_container
from . import dd as DD
from .rules import CAUSES, CUSTOMS_CAUSES, NOT_RELEASED, RELEASE, ROUTINE, RULES_VERSION, WEIGHTS, match_causes

ENGINE_VERSION = "engine-2026-12-08a+" + RULES_VERSION


def _d(v):
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


# ---------------------------------------------------------------- resolve
def resolve(ref, db=None):
    """Any job / B/L / container format -> job numbers (possibly several)."""
    db = db or D.masked()
    ref = ref or ""
    jobs = set()
    for j in find_jobs(ref):
        if db.execute("SELECT 1 FROM jobs WHERE job_no=?", (j,)).fetchone():
            jobs.add(j)
    for b in find_bls(ref):
        jobs |= {r[0] for r in db.execute("SELECT job_no FROM jobs WHERE bl_no=?", (b,))}
    for c in find_containers(ref):
        jobs |= {r[0] for r in db.execute("SELECT job_no FROM containers WHERE cntr_no=?", (norm_container(c),))}
    return sorted(jobs)


# ---------------------------------------------------------------- mismatches
def _close(a, b, rel=0.005, absolute=1.0):
    return abs(a - b) <= max(absolute, rel * max(abs(a), abs(b)))


def find_mismatches(job, docs, customs):
    """Compare B/L, invoice, packing list and declaration. Same party token = same party (spelling,
    case and 'Sdn Bhd' variants are cosmetic). Numbers within 0.5% (min 1 unit) are cosmetic."""
    by = defaultdict(list)
    for d in docs:
        by[d["doc_type"]].append(d)
    first = lambda t: by[t][0] if by.get(t) else None
    out, checked = [], []
    imp = job["direction"] == "IMPORT"
    decl_t = "K1" if imp else "K2"
    bl, inv, pl, decl = first("BL"), first("INV"), first("PL"), first(decl_t)

    def f(d, k):
        return (d or {}).get("fields", {}).get(k) if d else None

    # consignee (import) / shipper (export) across documents
    role = "consignee_id" if imp else "shipper_id"
    vals = {t: f(d, role) for t, d in (("BL", bl), ("INV", inv), ("PL", pl), (decl_t, decl)) if f(d, role)}
    if imp and job.get("party_id"):
        vals["job"] = job["party_id"]
    checked.append("consignee" if imp else "shipper")
    if len(set(vals.values())) > 1:
        out.append({"field": "consignee" if imp else "shipper", "values": {k: f"[PARTY_{v}]" for k, v in vals.items()},
                    "evidence": [d["doc_id"] for d in (bl, inv, pl, decl) if d and f(d, role)]})
    # packages: B/L vs packing list
    if f(bl, "packages") and f(pl, "packages"):
        checked.append("packages")
        if not _close(f(bl, "packages"), f(pl, "packages"), 0, 0):
            out.append({"field": "packages", "values": {"BL": f(bl, "packages"), "PL": f(pl, "packages")},
                        "evidence": [bl["doc_id"], pl["doc_id"]]})
    # gross weight: B/L vs packing list
    if f(bl, "gross_weight") and f(pl, "gross_weight"):
        checked.append("gross weight")
        if not _close(f(bl, "gross_weight"), f(pl, "gross_weight")):
            out.append({"field": "gross weight (kg)",
                        "values": {"BL": f(bl, "gross_weight"), "PL": f(pl, "gross_weight")},
                        "evidence": [bl["doc_id"], pl["doc_id"]]})
    # quantity: invoice vs declaration
    if f(inv, "quantity") and f(decl, "quantity"):
        checked.append("quantity")
        if not _close(f(inv, "quantity"), f(decl, "quantity"), 0, 0):
            out.append({"field": "quantity", "values": {"INV": f(inv, "quantity"), decl_t: f(decl, "quantity")},
                        "evidence": [inv["doc_id"], decl["doc_id"]]})
    # containers: B/L vs declaration vs job
    jc = set(job.get("containers") or [])
    for t, d in (("BL", bl), (decl_t, decl)):
        dc = set(f(d, "containers") or [])
        if dc and jc:
            checked.append(f"containers ({t})")
            if dc != jc:
                out.append({"field": f"containers ({t} vs job)", "values": {t: sorted(dc), "job": sorted(jc)},
                            "evidence": [d["doc_id"]]})
    # HS code: declaration vs customs record
    if f(decl, "hs_code") and customs and customs.get("hs_code"):
        checked.append("HS code")
        if f(decl, "hs_code") != customs["hs_code"]:
            out.append({"field": "HS code", "values": {decl_t: f(decl, "hs_code"), "SE16_CUSREF": customs["hs_code"]},
                        "evidence": [decl["doc_id"], "field:SE16_CUSREF.HSCODE"]})
    missing = [t for t, d in (("BL", bl), ("INV", inv), ("PL", pl), (decl_t, decl)) if not d]
    return out, checked, missing


# ---------------------------------------------------------------- main
def explain(job_no, db=None, today=TODAY):
    db = db or D.masked()
    q = lambda s, *a: [dict(r) for r in db.execute(s, a)]
    jr = q("SELECT * FROM jobs WHERE job_no=?", job_no)
    if not jr:
        return {"job_no": job_no, "found": False}
    job = jr[0]
    direction = job["direction"]
    conts = q("SELECT * FROM containers WHERE job_no=?", job_no)
    job["containers"] = [c["cntr_no"] for c in conts]
    charges = q("SELECT * FROM charges WHERE job_no=?", job_no)
    customs = (q("SELECT * FROM customs WHERE job_no=?", job_no) or [None])[0]
    permit = (q("SELECT * FROM permits WHERE job_no=?", job_no) or [None])[0]
    tracker = q("SELECT * FROM tracker WHERE job_no=?", job_no)
    emails = q("SELECT e.*, l.via FROM emails e JOIN links l ON l.source_id=e.email_id AND l.kind='email' "
               "WHERE l.job_no=? ORDER BY e.sent_at", job_no)
    docs = q("SELECT d.doc_id, d.file, d.page_from, d.doc_type, d.source, d.quality, d.fields, l.via FROM documents d "
             "JOIN links l ON l.source_id=d.doc_id AND l.kind='document' WHERE l.job_no=?", job_no)
    for d in docs:
        d["fields"] = json.loads(d["fields"] or "{}")
    tariff = q("SELECT * FROM tariff WHERE carrier_code=?", job["carrier_code"])
    hs = (q("SELECT * FROM hs_ref WHERE hs_code=?", job.get("hs_code")) or [None])[0]

    evidence, timeline, cause_ev = [], [], defaultdict(list)

    def add_ev(eid, kind, when, text, source_cat, causes=()):
        e = {"id": eid, "kind": kind, "date": when.isoformat() if when else None, "text": text,
             "source": source_cat, "causes": list(causes)}
        evidence.append(e)
        for c in causes:
            cause_ev[c].append(e)
        return e

    # ---- structured system fields
    disch = min((_d(c["disch"]) for c in conts if c.get("disch")), default=None)
    gate_out = max((_d(c["gate_out"]) for c in conts if c.get("gate_out")), default=None)
    gate_in = max((_d(c["gate_in"]) for c in conts if c.get("gate_in")), default=None)
    empty_rtn = max((_d(c["empty_rtn"]) for c in conts if c.get("empty_rtn")), default=None)
    eta = _d(job["eta_etd"])
    timeline.append({"date": job["eta_etd"], "event": f"{'ETA' if direction == 'IMPORT' else 'ETD'} {job['vessel']}",
                     "evidence": "field:LEGACY_JOB_LIST.ETA/ETD"})
    for c in conts:
        for k, lab in (("gate_out", "gate-out" if direction == "IMPORT" else "empty picked up"),
                       ("disch", "discharged"), ("gate_in", "full gate-in at port"), ("empty_rtn", "empty returned")):
            if c.get(k):
                timeline.append({"date": c[k], "event": f"{c['cntr_no']} {lab}",
                                 "evidence": f"field:LEGACY_CONTAINER_LIST.{k.upper()}"})
    if customs:
        if customs.get("submit_dt"):
            timeline.append({"date": customs["submit_dt"], "event": f"{customs['form_type']} declaration submitted",
                             "evidence": "field:SE16_CUSREF.SUBMITDT"})
        if customs.get("appr_dt"):
            timeline.append({"date": customs["appr_dt"], "event": f"{customs['form_type']} approved/released",
                             "evidence": "field:SE16_CUSREF.APPRDT"})
        if customs.get("status") == "SUB":
            add_ev("field:SE16_CUSREF.CUSSTATUS", "system", _d(customs.get("submit_dt")),
                   f"{customs['form_type']} submitted, not yet approved (status SUB)", "system")
    if permit:
        pc = "PERMIT" if direction == "IMPORT" else "EXPORT_PERMIT"
        if permit.get("appl_dt"):
            timeline.append({"date": permit["appl_dt"], "event": f"{permit['prm_type']} applied",
                             "evidence": "field:SE16_PRMMST.APPLDT"})
        if permit.get("appr_dt"):
            timeline.append({"date": permit["appr_dt"], "event": f"{permit['prm_type']} approved",
                             "evidence": "field:SE16_PRMMST.APPRDT"})
        if permit.get("status") == "PND":
            add_ev("field:SE16_PRMMST.STATUS", "system", _d(permit.get("appl_dt")),
                   f"{permit['prm_type']} status PENDING", "system", [pc])
        else:
            late = permit.get("appr_dt") and ((direction == "IMPORT" and disch and _d(permit["appr_dt"]) > disch)
                                             or (direction == "EXPORT" and eta and _d(permit["appr_dt"]) >= eta))
            if late:
                add_ev("field:SE16_PRMMST.APPRDT", "system", _d(permit["appr_dt"]),
                       f"{permit['prm_type']} approved only on {permit['appr_dt']} "
                       f"({'after discharge' if direction == 'IMPORT' else 'on/after ETD'})", "system", [pc])
    if hs and hs.get("permit") and not permit and direction == "IMPORT":
        add_ev("field:REF_hs_codes_and_permits", "system", None,
               f"HS {hs['hs_code']} needs '{hs['permit']}' but no permit record exists", "system", ["PERMIT"])

    # ---- documents: mismatches computed in code
    mism, checked, missing_docs = find_mismatches(job, docs, customs)
    for m in mism:
        add_ev("mismatch:" + m["field"], "document", None,
               f"Document mismatch on {m['field']}: {m['values']}", "document", ["DOC_MISMATCH"] if direction ==
               "IMPORT" else ["K2_QUERY" if any('K2' in str(v) for v in m['values']) else "DOC_MISMATCH"])

    # ---- emails (masked text only)
    for e in emails:
        when = _d(e["sent_at"])
        causes = [] if ROUTINE.search(e["subject"] or "") else match_causes(e["subject"] + "\n" + e["body"], direction)
        cat = e["sender_cat"] if e["sender_cat"] != "external" else "external"
        summary = e["subject"]
        add_ev(f"email:{e['email_id']}", "email", when, summary + " :: " + re.sub(r"\s+", " ", e["body"])[:300],
               cat, causes)
        timeline.append({"date": when.isoformat() if when else None, "event": f"email ({cat}): {summary}",
                         "evidence": f"email:{e['email_id']}", "causes": causes})
    # ---- tracker remarks
    for t in tracker:
        if t.get("remarks"):
            causes = match_causes(t["remarks"], direction)
            add_ev(f"tracker:{t['sheet']}!{t['row']}", "tracker", None, f"Ops tracker remark: '{t['remarks']}'",
                   "tracker", causes)
    for d in docs:
        timeline.append({"date": None, "event": f"document {d['doc_type']} ({d['source']}) on file",
                         "evidence": f"doc:{d['doc_id']}"})
    for c in charges:
        if c["code"] in ("DEM", "DET", "STO", "CRD"):
            timeline.append({"date": c["posted"], "event": f"charge {c['code']} {c['description']} "
                                                          f"{c['currency']} {c['amount']:.2f}",
                             "evidence": f"field:LEGACY_CHARGES.{c['invoice']}"})

    # ---- score causes
    scores = {}
    for code, evs in cause_ev.items():
        srcs = {e["source"] for e in evs}
        corroborated = any(e["kind"] in ("email", "tracker") for e in evs)

        def w(e):
            # A mismatch found by comparing documents proves the documents differ, not that it held the shipment:
            # full weight only when an e-mail / remark also mentions it.
            if e["kind"] == "document" and not corroborated:
                return 1.5
            # A customer stating their OWN inability to receive is reliable (statement against own interest).
            if e["source"] == "customer" and code == "CONSIGNEE_NOT_READY":
                return 2.5
            return WEIGHTS.get(e["source"], 1.0)
        s = sum(w(e) for e in evs)
        s += 1.0 * (len(srcs) - 1)                           # independent sources agree
        scores[code] = round(s, 2)
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    vague_only = not ranked
    primary = ranked[0][0] if ranked and ranked[0][1] >= 2.5 else None
    conflicts = []
    if len(ranked) >= 2 and ranked[0][1] - ranked[1][1] < 1.0 and \
            CAUSES[ranked[0][0]][2] != CAUSES[ranked[1][0]][2]:
        conflicts.append(f"Evidence points to two causes with different responsible parties: "
                         f"{ranked[0][0]} ({ranked[0][1]}) vs {ranked[1][0]} ({ranked[1][1]})")
    if primary and all(e["source"] in ("tracker", "customer") for e in cause_ev[primary]):
        conflicts.append("Primary cause rests only on an informal tracker remark / customer message")

    # ---- D&D per container
    dd_rows = [DD.container_dd(direction, c, tariff, today) for c in conts]
    chargeable = max((r["chargeable_days"] for r in dd_rows), default=0)
    total_amount = round(sum(r["amount"] for r in dd_rows), 2)
    legacy = {k: round(sum(c["amount_myr"] or 0 for c in charges if c["code"] in k), 2)
              for k in (("DEM",), ("DET",), ("STO",), ("CRD",))}
    legacy_dd = legacy[("DEM",)] if direction == "IMPORT" else legacy[("DET",)]

    # ---- hold intervals for attribution (POL-01 2.2)
    release_dates = [_d(e["date"]) for e in evidence if e["kind"] == "email" and e["date"] and RELEASE.search(e["text"])
                     and not NOT_RELEASED.search(e["text"])]
    holds = []
    for code, sc in ranked:
        label, _, party, doc, _ = CAUSES[code]
        evs = cause_ev[code]
        dated = sorted(_d(e["date"]) for e in evs if e["date"])
        start = dated[0] if dated else None
        end = None
        if code in CUSTOMS_CAUSES and customs and customs.get("appr_dt"):
            end = _d(customs["appr_dt"])
        elif code in ("PERMIT", "EXPORT_PERMIT") and permit and permit.get("appr_dt"):
            end = _d(permit["appr_dt"])
        if not end:
            later = [r for r in release_dates if start and r and r >= start]
            end = min(later) if later else (gate_out if direction == "IMPORT" else gate_in)
        if direction == "IMPORT" and disch:
            start = max(start, disch) if start else disch
        if not end and not (customs and customs.get("status") == "REL"):
            end = today
        hold_days = (end - start).days if start and end and end >= start else None
        holds.append({"cause": code, "label": label, "party": party, "procedure": doc,
                      "start": start.isoformat() if start else None, "end": end.isoformat() if end else None,
                      "hold_days": hold_days if hold_days is not None else 0,
                      "hold_days_known": hold_days is not None})
    # only causes that can create D&D after the clock starts
    dd_holds = [h for h in holds if h["cause"] != "VESSEL_DELAY"]
    split = DD.attribute(chargeable, total_amount, dd_holds) if chargeable else []

    missing = []
    if not ranked:
        missing.append("No email, remark, document or system field states a reason for the hold/delay.")
    if missing_docs:
        missing.append("Documents not on file for this job: " + ", ".join(missing_docs))
    vague = [e for e in evidence if e["kind"] == "tracker" and not e["causes"]]
    if vague:
        missing.append("Tracker remarks are vague and give no reason: " + "; ".join(e["text"] for e in vague))

    timeline = sorted([t for t in timeline if t.get("date")], key=lambda t: t["date"]) + \
        [t for t in timeline if not t.get("date")]
    status_text = {"HLD": "on hold", "OPN": "open", "REL": "released", "CLS": "closed", "BKD": "booked"}
    return {
        "found": True, "engine_version": ENGINE_VERSION, "job_no": job_no, "direction": direction,
        "status": job["status"], "status_text": status_text.get(job["status"], job["status"]),
        "customer": f"[PARTY_{job['party_id']}]" if job.get("party_id") else None, "party_id": job.get("party_id"),
        "bl_no": job["bl_no"], "vessel": job["vessel"], "carrier": job["carrier_code"], "eta_etd": job["eta_etd"],
        "goods": job.get("goods"), "hs_code": job.get("hs_code"), "containers": conts,
        "customs": customs, "permit": permit,
        "primary_cause": ({"code": primary, "label": CAUSES[primary][0], "party": CAUSES[primary][2],
                           "procedure": CAUSES[primary][3], "score": scores[primary],
                           "evidence": [e["id"] for e in cause_ev[primary]]} if primary else None),
        "other_causes": [{"code": c, "label": CAUSES[c][0], "party": CAUSES[c][2], "score": s,
                          "evidence": [e["id"] for e in cause_ev[c]]} for c, s in ranked if c != primary],
        "confidence": ("none" if not primary else "high" if scores[primary] >= 5 and not conflicts
                       else "medium" if scores[primary] >= 3 else "low"),
        "conflicts": conflicts, "missing_evidence": missing,
        "timeline": timeline, "evidence": evidence,
        "mismatches": mism, "mismatch_fields_checked": checked,
        "dd": {"containers": dd_rows, "chargeable_days_max": chargeable, "total_amount": total_amount,
               "currency": "MYR", "legacy_charged": legacy_dd, "legacy_storage": legacy[("STO",)],
               "legacy_credit": legacy[("CRD",)], "split_by_cause": split,
               "tariff_source": "TAR-01 v3 / REF_carrier_free_time_and_tariff.csv",
               "rule": "POL-01 2.2-2.3: days caused = min(chargeable, hold days); amount = total x days / chargeable"},
        "holds": holds,
    }


def resolve_and_explain(ref):
    jobs = resolve(ref)
    return [explain(j) for j in jobs]
