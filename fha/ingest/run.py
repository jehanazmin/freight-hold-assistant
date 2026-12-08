"""Ingest everything into raw.db / masked.db and print a MASKED diagnostics report.

    python -m fha.ingest.run                 # full run (OCR results cached in data/ocr_cache)
    python -m fha.ingest.run --report-only   # just print diagnostics from existing DBs

The diagnostics report contains no personal data (counts, masked samples, token names only),
so it is safe to share with an AI coding assistant. Still read it before sharing.
"""
import argparse
import csv
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, timedelta

from .. import db as D
from ..config import COMPANY_DIR, EXPORTS_DIR, MASKED_DB
from ..normalize import find_bls, find_containers, find_jobs, iso6346_ok, parse_date
from ..privacy.gateway import LeakScanner, Masker
from ..privacy.vault import Vault
from . import documents as DOCS
from . import emails as EM
from . import legacy as L
from . import tracker as TR

TOKEN_PARTY = re.compile(r"\[PARTY_(P\d+)\]")


def log(*a):
    print(*a, file=sys.stderr, flush=True)


ORG_WORDS = re.compile(r"(?i)\b(agency|agent|ops|operations|terminal|promo|team|line|lines|shipping|customs|kastam|"
                       r"depot|noreply|no-reply|admin|desk|support|logistics|sdn|bhd|dept|department|unit|port|marine|"
                       r"container|services|finance|accounts|billing|sales|haulage|transport|trucking|info|enquiry|"
                       r"notification|system|portal|newsletter|hr|it|office)\b")


def protected_vocab(ex):
    """Words that must survive masking: vessel names, carriers, terminals, goods descriptions."""
    words = set()
    for name in ("LEGACY_JOB_LIST.txt",):
        for j in L.parse_job_list(ex / name)[0]:
            words.add(j["vessel"])
    for f in ("REF_carrier_free_time_and_tariff.csv", "REF_terminals.csv", "REF_hs_codes_and_permits.csv"):
        if (ex / f).exists():
            words.add(L.read_text(ex / f))
    return words


def build_masker(vault, ptymst, contacts, tracker_rows, emails, protect=()):
    m = Masker(vault)
    m.protect(protect)
    for p in ptymst:
        pid = p["PARTYID"]
        if p.get("NAME"):
            m.add_party(pid, p["NAME"])
        if p.get("CONTACT"):
            m.add_person(p["CONTACT"], "PERSON")
        for k, kind in (("ADDR", "ADDR"), ("EMAIL", "EMAIL"), ("PHONE", "PHONE"), ("NRIC", "IDNO"),
                        ("REGNO", "REGNO")):
            if p.get(k):
                m.add_literal(kind, p[k])
    for c in contacts:
        if c.get("contact_name"):
            m.add_person(c["contact_name"], "PERSON")
        if c.get("phone"):
            m.add_literal("PHONE", c["phone"])
    for r in tracker_rows:
        if r.get("pic"):
            m.add_person(str(r["pic"]), "STAFF")
        if r.get("cust_contact"):
            m.add_person(str(r["cust_contact"]), "PERSON")
    for name, dom in EM.display_names(emails):
        if not ORG_WORDS.search(name):        # "Pelican Agency", "Terminal Ops" are not people
            m.add_person(name, "STAFF" if dom == EM.INTERNAL_DOMAIN else "PERSON")
    return m


def party_for_customer(raw_name, parties):
    """Job list truncates names (~21 chars): match by prefix, case-insensitive."""
    s = re.sub(r"\s+", " ", raw_name or "").strip().upper()
    if not s:
        return None
    hits = [pid for pid, n in parties.items() if n.upper().startswith(s) or s.startswith(n.upper())]
    return hits[0] if len(hits) == 1 else None


def _warm(path):
    try:
        DOCS.read_pdf(path)
        return None
    except Exception as e:
        return f"{path.name}: {type(e).__name__}"


def prefetch_ocr(pdfs, t0):
    """OCR all PDFs in parallel (results cached in data/ocr_cache), so re-runs take seconds."""
    from concurrent.futures import ProcessPoolExecutor, as_completed
    import os
    workers = max(1, min(8, (os.cpu_count() or 2) - 1))
    log(f"reading/OCR {len(pdfs)} PDFs with {workers} workers (first run can take 10-30 min)...")
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_warm, p) for p in pdfs]
        for i, f in enumerate(as_completed(futs), 1):
            if f.result():
                log("  failed:", f.result())
            if i % 20 == 0:
                log(f"  {i}/{len(pdfs)} ({time.time() - t0:.0f}s)")


def ingest():
    t0 = time.time()
    ex, co = EXPORTS_DIR, COMPANY_DIR
    log(f"exports: {ex}\ncompany: {co}")
    vault = Vault()
    mdb, rdb = D.masked(), D.raw()
    mdb.executescript(D.MASKED_SCHEMA)
    rdb.executescript(D.RAW_SCHEMA)

    # ---------- structured sources ----------
    ptymst = L.parse_se16(ex / "SE16_PTYMST.txt")
    contacts = list(csv.DictReader(open(co / "telegram_contacts.csv", encoding="utf-8-sig"))) \
        if (co / "telegram_contacts.csv").exists() else []
    tracker_rows = TR.parse_tracker(ex / "Ops_Tracker.xlsx")
    email_files = sorted((ex / "emails").rglob("*.eml"))
    emails = []
    for f in email_files:
        try:
            emails.append(EM.parse_eml(f))
        except Exception as e:  # unsafe / broken file: skip, record
            log("email parse failed", f.name, type(e).__name__)
    masker = build_masker(vault, ptymst, contacts, tracker_rows, emails, protected_vocab(ex))
    log(f"masker dictionary: {len(masker.entities)} patterns")

    parties = {p["PARTYID"]: p["NAME"] for p in ptymst}
    D.insert(mdb, "parties", [{"party_id": p["PARTYID"], "token": f"[PARTY_{p['PARTYID']}]",
                               "ptype": p.get("PTYPE"), "country": p.get("COUNTRY")} for p in ptymst])
    domain_party = {}
    for p in ptymst:
        if "@" in (p.get("EMAIL") or ""):
            domain_party[p["EMAIL"].split("@")[-1].lower()] = p["PARTYID"]

    jobs, skipped = L.parse_job_list(ex / "LEGACY_JOB_LIST.txt")
    cusref = {r["job_no"]: r for r in L.parse_cusref(ex / "SE16_CUSREF.txt")}
    hsref = {r["hs_code"]: r for r in L.parse_csv(ex / "REF_hs_codes_and_permits.csv")}
    for j in jobs:
        j["party_id"] = party_for_customer(j.pop("customer_raw"), parties)
        hs = (cusref.get(j["job_no"]) or {}).get("hs_code")
        j["hs_code"] = hs
        j["goods"] = (hsref.get(hs) or {}).get("description")
    D.insert(mdb, "jobs", jobs)
    conts = L.parse_container_list(ex / "LEGACY_CONTAINER_LIST.csv")
    for c in conts:
        c["check_ok"] = int(iso6346_ok(c["cntr_no"]))
    D.insert(mdb, "containers", conts)
    D.insert(mdb, "charges", L.parse_charges(ex / "LEGACY_CHARGES.csv"))
    D.insert(mdb, "customs", cusref.values())
    D.insert(mdb, "permits", L.parse_prmmst(ex / "SE16_PRMMST.txt"))
    tariff, storage = L.parse_tariff(ex / "REF_carrier_free_time_and_tariff.csv")
    D.insert(mdb, "tariff", tariff)
    D.insert(mdb, "ref_kv", [{"k": "export_port_storage", "v": json.dumps(storage)}])
    D.insert(mdb, "hs_ref", [{"hs_code": r["hs_code"], "description": r["description"], "direction": r["direction"],
                              "permit": r.get("permit_or_approval_needed") or None} for r in hsref.values()])
    D.insert(mdb, "terminals", L.parse_csv(ex / "REF_terminals.csv"))

    # ---------- indexes for linking ----------
    job_by_bl = {j["bl_no"]: j["job_no"] for j in jobs}
    job_by_cntr = {c["cntr_no"]: c["job_no"] for c in conts}
    jobs_by_vessel = defaultdict(list)
    for j in jobs:
        jobs_by_vessel[j["vessel"].upper()].append(j)
    for r in tracker_rows:
        for c in r["containers"]:
            job_by_cntr.setdefault(c, r["job_no"])
    job_set = {j["job_no"] for j in jobs}
    links = []

    def link_refs(kind, sid, text, party=None):
        found = set()
        for jn in find_jobs(text):
            if jn in job_set:
                found.add((jn, "job_no"))
        for bl in find_bls(text):
            if bl in job_by_bl:
                found.add((job_by_bl[bl], "bl_no"))
        for c in find_containers(text):
            if c in job_by_cntr:
                found.add((job_by_cntr[c], "container"))
        if not found and party:       # vessel name + customer, e.g. "D/O ready ORCHID GLORY V.36N / <customer>"
            up = text.upper()
            for v, js in jobs_by_vessel.items():
                if v in up:
                    for j in js:
                        if j["party_id"] == party:
                            found.add((j["job_no"], "vessel+party"))
        for jn, via in found:
            links.append({"kind": kind, "source_id": sid, "job_no": jn, "via": via})
        return found

    # ---------- read all documents first (OCR cached) ----------
    pdfs = sorted((ex / "documents").rglob("*.pdf"))
    prefetch_ocr(pdfs, t0)
    doc_parts, rejected = [], []
    for f in pdfs:
        try:
            pages, cache = DOCS.read_pdf(f)
        except Exception as e:
            log("pdf rejected", f.name, type(e).__name__)
            rejected.append(f)
            continue
        parts = DOCS.split_bundle(f, pages)
        withheld = {p: d["doc_type"] for d in parts if d["doc_type"] in ("ID_CARD", "UNREADABLE")
                    for p in range(d["page_from"], d["page_to"] + 1)}
        if withheld:
            DOCS.scrub_cache(cache, withheld)
        doc_parts.append((f, parts))

    # ---------- learning pass: discover names found by heuristics everywhere, THEN mask everything ----------
    for _ in range(2):
        for e in emails:
            masker.mask(e["subject"])
            masker.mask(e["body"])
        for r in tracker_rows:
            masker.mask(str(r.get("remarks") or ""))
        for f, parts in doc_parts:
            for d in parts:
                if d["doc_type"] not in ("ID_CARD", "UNREADABLE"):
                    (masker.mask_ocr if "ocr" in d["source"] else masker.mask)(d["text"])
    log(f"masker dictionary after learning: {len(masker.entities)} patterns")

    # ---------- tracker ----------
    trows, rtrows = [], []
    for r in tracker_rows:
        trows.append({"sheet": r["sheet"], "row": r["row"], "job_no": r["job_no"], "bl_no": r.get("bl_no"),
                      "containers": r["containers"], "date": r["date"], "cutoff": parse_date(r.get("cutoff")),
                      "status": r["status"], "remarks": masker.mask(r["remarks"] or ""),
                      "pic": masker.mask(str(r.get("pic") or "")) or None})
        rtrows.append({"sheet": r["sheet"], "row": r["row"], "customer": str(r.get("party") or ""),
                       "remarks": r["remarks"], "pic": str(r.get("pic") or ""),
                       "cust_contact": str(r.get("cust_contact") or "")})
        links.append({"kind": "tracker", "source_id": f"{r['sheet']}!{r['row']}", "job_no": r["job_no"],
                      "via": "job_no"})
    D.insert(mdb, "tracker", trows)
    D.insert(rdb, "raw_tracker", rtrows)
    log(f"tracker rows: {len(trows)}")

    # ---------- emails ----------
    erows, rerows = [], []
    for e in emails:
        party = domain_party.get(e["from_domain"])
        if not party:
            for n, a in e["to"]:
                party = party or domain_party.get((a or "").split("@")[-1].lower())
        subj, body = masker.mask(e["subject"]), masker.mask(e["body"])
        if not party:
            m = TOKEN_PARTY.search(subj + " " + body)
            party = m.group(1) if m else None
        cat = e["sender_cat"]
        if cat == "external":
            cat = "customer" if domain_party.get(e["from_domain"]) else "external"
        erows.append({"email_id": e["email_id"], "sent_at": e["sent_at"], "sender_cat": cat,
                      "carrier_code": e["carrier_code"], "party_id": party,
                      "from_token": masker.mask(e["from_name"] or e["from_addr"]),
                      "subject": subj, "body": body})
        rerows.append({"email_id": e["email_id"], "from_name": e["from_name"], "from_addr": e["from_addr"],
                       "subject": e["subject"], "body": e["body"]})
        link_refs("email", e["email_id"], e["subject"] + "\n" + e["body"], party)
    linked_emails = {l["source_id"] for l in links if l["kind"] == "email"}
    for e in emails:
        if e["email_id"] in linked_emails or e["sender_cat"] not in ("carrier", "terminal") or not e["sent_at"]:
            continue
        up = (e["subject"] + " " + e["body"]).upper()
        for v, js in jobs_by_vessel.items():
            if v in up:
                for j in js:
                    if j["eta_etd"] and abs((j["eta_etd"] - e["sent_at"].date()).days) <= 21:
                        links.append({"kind": "email", "source_id": e["email_id"], "job_no": j["job_no"],
                                      "via": "vessel+date"})
    D.insert(mdb, "emails", erows)
    D.insert(rdb, "raw_emails", rerows)
    log(f"emails: {len(erows)}")

    # ---------- documents ----------
    drows, rdrows, rdrows_text = [], [], {}
    for f in rejected:
        drows.append({"doc_id": f.stem, "file": f.name, "doc_type": "REJECTED", "withheld": 1, "text": ""})
    for f, parts in doc_parts:
        for d in parts:
            base = {k: d[k] for k in ("doc_id", "file", "page_from", "page_to", "doc_type", "source", "quality",
                                      "rotation")}
            if d["doc_type"] in ("ID_CARD", "UNREADABLE"):
                # never stored, never forwarded: only the fact that the page exists
                drows.append({**base, "withheld": 1, "fields": {},
                              "text": "[ID DOCUMENT WITHHELD]" if d["doc_type"] == "ID_CARD"
                              else "[UNREADABLE SCAN WITHHELD - HUMAN REVIEW]"})
                continue
            fields = DOCS.summarise_fields(d["doc_type"], d["text"])
            if fields.get("description"):
                fields["description"] = masker.mask_ocr(fields["description"])
            mtext = masker.mask_ocr(d["text"]) if "ocr" in d["source"] else masker.mask(d["text"])
            roles = DOCS.party_roles(mtext)
            toks = TOKEN_PARTY.findall(mtext)
            if toks:      # fallbacks when OCR mangled the role labels
                if d["doc_type"] in ("K1", "DO"):
                    roles.setdefault("consignee", toks[0])
                elif d["doc_type"] == "K2":
                    roles.setdefault("shipper", toks[0])
                elif d["doc_type"] in ("INV", "PL", "BL"):
                    roles.setdefault("shipper", toks[0])
                elif d["doc_type"] == "PERMIT":
                    roles.setdefault("applicant", toks[0])
            fields["consignee_id"] = roles.get("consignee") or (roles.get("applicant")
                                                                if f.name.startswith("PERMIT_IM") else None)
            fields["shipper_id"] = roles.get("shipper") or (roles.get("applicant")
                                                            if f.name.startswith("PERMIT_EX") else None)
            fields["notify_id"] = roles.get("notify")
            # Data minimisation: nothing reads document text from masked.db (the AI gets extracted fields only),
            # so it is not kept here. Full text stays in raw.db (staff only).
            drows.append({**base, "withheld": 0, "text": "[text in raw.db (staff only); AI uses extracted fields]",
                          "fields": fields})
            rdrows.append({"doc_id": d["doc_id"], "text": d["text"]})
            rdrows_text[d["doc_id"]] = d["text"]
            link_refs("document", d["doc_id"], f.stem.replace("_", " ") + "\n" + d["text"],
                      fields.get("consignee_id") or fields.get("shipper_id"))
    # OCR pass: one wrong character in a B/L or container number (e.g. 'BLNU6S12947') -> fuzzy match
    from rapidfuzz import fuzz, process
    linked_docs = {l["source_id"] for l in links if l["kind"] == "document"}
    bls, cnts = list(job_by_bl), list(job_by_cntr)
    for r in drows:
        if r["doc_id"] in linked_docs or r.get("withheld") or "ocr" not in (r.get("source") or ""):
            continue
        cand = set()
        rt = rdrows_text.get(r["doc_id"], "")
        for tok in set(re.findall(r"\b[A-Z]{4}[0-9A-Z]{7,8}\b", rt.upper().replace(" ", ""))) | \
                set(re.findall(r"\b[A-Z]{4}\s?[0-9A-Z]{6}\s?-?[0-9A-Z]\b", rt.upper())):
            t = re.sub(r"[\s-]", "", tok)
            pool = bls if len(t) == 12 else cnts if len(t) == 11 else []
            hit = process.extractOne(t, pool, scorer=fuzz.ratio, score_cutoff=90) if pool else None
            if hit:
                cand.add(job_by_bl.get(hit[0]) or job_by_cntr.get(hit[0]))
        cand.discard(None)
        if len(cand) == 1:
            links.append({"kind": "document", "source_id": r["doc_id"], "job_no": cand.pop(), "via": "fuzzy-ocr-ref"})
            linked_docs.add(r["doc_id"])
    # second pass: invoice/packing list numbers shared with a linked document
    linked_docs = {l["source_id"] for l in links if l["kind"] == "document"}
    inv_to_jobs = defaultdict(set)
    for r in drows:
        inv = (r.get("fields") or {}).get("invoice_no")
        if inv:
            for l in links:
                if l["kind"] == "document" and l["source_id"] == r["doc_id"]:
                    inv_to_jobs[inv.upper()].add(l["job_no"])
    for r in drows:
        if r["doc_id"] in linked_docs or r.get("withheld"):
            continue
        inv = ((r.get("fields") or {}).get("invoice_no") or "").upper()
        if inv and len(inv_to_jobs.get(inv, ())) == 1:
            links.append({"kind": "document", "source_id": r["doc_id"], "job_no": next(iter(inv_to_jobs[inv])),
                          "via": "invoice_no"})
            linked_docs.add(r["doc_id"])
    # third pass: invoice / packing list with no reference -> same customer + goods + date near ETA (heuristic)
    jobs_by_party = defaultdict(list)
    for j in jobs:
        jobs_by_party[j["party_id"]].append(j)
    for r in drows:
        if r["doc_id"] in linked_docs or r.get("withheld"):
            continue
        f = r.get("fields") or {}
        cands = []
        for pid in {f.get("consignee_id"), f.get("shipper_id")} - {None}:
            for j in jobs_by_party.get(pid, []):
                desc = (f.get("description") or r["text"] or "").lower()
                goods = (j.get("goods") or "").lower()
                words = [w for w in re.findall(r"[a-z]{4,}", goods)]
                if words and sum(w in desc for w in words) >= max(1, len(words) // 2):
                    cands.append(j["job_no"])
        cands = sorted(set(cands))
        if len(cands) == 1:
            links.append({"kind": "document", "source_id": r["doc_id"], "job_no": cands[0],
                          "via": "heuristic:party+goods"})
            linked_docs.add(r["doc_id"])
    D.insert(mdb, "documents", drows)
    D.insert(rdb, "raw_documents", rdrows)
    D.insert(mdb, "links", links)
    mdb.commit()
    rdb.commit()
    log(f"done in {time.time() - t0:.0f}s, skipped job lines: {skipped}")
    return masker


# ---------------- masked diagnostics ----------------
def report(masker=None):
    vault = Vault()
    if masker is None:
        masker = Masker(vault)
    mdb = D.masked()
    q = lambda s, *a: mdb.execute(s, a).fetchall()
    print("=" * 90 + "\nINGEST DIAGNOSTICS (masked, safe to share after a visual check)\n" + "=" * 90)
    for t in ("jobs", "containers", "charges", "customs", "permits", "parties", "tariff", "tracker", "emails",
              "documents", "links"):
        print(f"{t:<12} {q(f'SELECT COUNT(*) FROM {t}')[0][0]}")
    print("\njobs by direction/status:", [tuple(r) for r in q("SELECT direction,status,COUNT(*) FROM jobs GROUP BY 1,2")])
    print("jobs without party match:", [r[0] for r in q("SELECT job_no FROM jobs WHERE party_id IS NULL")])
    print("containers failing ISO check digit:", q("SELECT COUNT(*) FROM containers WHERE check_ok=0")[0][0])
    print("charge codes:", [tuple(r) for r in q("SELECT code,COUNT(*),ROUND(SUM(amount_myr)) FROM charges GROUP BY 1")])
    print("negative charge lines:", q("SELECT COUNT(*) FROM charges WHERE amount<0")[0][0])
    print("customs status:", [tuple(r) for r in q("SELECT form_type,status,COUNT(*) FROM customs GROUP BY 1,2")])
    print("permits status:", [tuple(r) for r in q("SELECT status,COUNT(*) FROM permits GROUP BY 1")])
    print("\ntracker rows by sheet:", [tuple(r) for r in q("SELECT sheet,COUNT(*) FROM tracker GROUP BY 1")])
    print("tracker remark samples:", [r[0] for r in q("SELECT DISTINCT remarks FROM tracker WHERE remarks!='' LIMIT 40")])
    print("\nemails by sender category:", [tuple(r) for r in q("SELECT sender_cat,COUNT(*) FROM emails GROUP BY 1")])
    print("emails linked to a job:", q("SELECT COUNT(DISTINCT source_id) FROM links WHERE kind='email'")[0][0])
    print("email link method:", [tuple(r) for r in q("SELECT via,COUNT(*) FROM links WHERE kind='email' GROUP BY 1")])
    subj = Counter(re.sub(r"\[[A-Z]+_[A-Z0-9_]+\]|\b(IM|EX)\d{6}\b|\b[A-Z]{4}\d{7,8}\b|\d+", "#", r[0])
                   for r in q("SELECT subject FROM emails"))
    print("subject patterns:", subj.most_common(60))
    print("unlinked email subjects (masked):",
          [r[0] for r in q("SELECT subject FROM emails WHERE email_id NOT IN "
                           "(SELECT source_id FROM links WHERE kind='email') LIMIT 25")])
    print("\ndocuments by type/source:", [tuple(r) for r in q("SELECT doc_type,source,COUNT(*) FROM documents GROUP BY 1,2")])
    print("withheld (ID cards etc):", q("SELECT COUNT(*) FROM documents WHERE withheld=1")[0][0])
    print("bundles split:", [tuple(r) for r in q("SELECT file,COUNT(*),GROUP_CONCAT(doc_type) FROM documents "
                                                  "GROUP BY file HAVING COUNT(*)>1")])
    print("OCR quality (min/avg) and rotated:", tuple(q("SELECT MIN(quality),AVG(quality),SUM(rotation!=0) "
                                                       "FROM documents WHERE source LIKE '%ocr%'")[0]))
    print("low-quality OCR docs:", [tuple(r) for r in q("SELECT doc_id,doc_type,quality FROM documents "
                                                       "WHERE source LIKE '%ocr%' AND quality<45")][:30])
    print("documents linked:", q("SELECT COUNT(DISTINCT source_id) FROM links WHERE kind='document'")[0][0],
          "| via:", [tuple(r) for r in q("SELECT via,COUNT(*) FROM links WHERE kind='document' GROUP BY 1")])
    print("unlinked documents:", [tuple(r) for r in q("SELECT doc_id,doc_type FROM documents WHERE withheld=0 AND "
                                                      "doc_id NOT IN (SELECT source_id FROM links WHERE kind='document')")][:40])
    cover = defaultdict(Counter)
    for r in q("SELECT doc_type,fields FROM documents WHERE withheld=0"):
        f = json.loads(r[1] or "{}")
        cover[r[0]]["n"] += 1
        for k, v in f.items():
            if v:
                cover[r[0]][k] += 1
    print("\nfield extraction coverage:")
    for t, c in cover.items():
        print(f"  {t:<8} {dict(c)}")
    print("\nONE MASKED SAMPLE PER DOCUMENT TYPE AND SOURCE (first 45 lines):")
    for r in q("SELECT doc_type,source,MIN(doc_id),text,fields FROM documents WHERE withheld=0 GROUP BY 1,2"):
        print(f"\n### {r[0]} / {r[1]} / {r[2]}\nfields={r[4]}")
        for l in (r[3] or "").splitlines()[:45]:
            print("| " + l)
    print("\nMASKED EMAIL SAMPLES (one per sender category):")
    for r in q("SELECT sender_cat,MIN(email_id),subject,body FROM emails GROUP BY 1"):
        print(f"\n### {r[0]} {r[1]} :: {r[2]}")
        for l in (r[3] or "").splitlines()[:20]:
            print("| " + l)
    # leak scan of everything the AI side can read
    scanner = LeakScanner(vault, masker)
    leaks, examples = Counter(), []
    for t, cols in (("tracker", "remarks,pic"), ("emails", "subject,body,from_token"), ("documents", "text,fields")):
        for r in q(f"SELECT {cols} FROM {t}"):
            for v in r:
                for kind, tok, ctx in scanner.scan_context(v or ""):
                    leaks[(t, kind)] += 1
                    if len(examples) < 40:
                        examples.append((t, kind, ctx))
    print("\nLEAK SCAN of masked.db (table, kind) -> hits:", dict(leaks) or "NONE")
    print("leak contexts (the leaked value itself is replaced by <<KIND>>):")
    for e in examples:
        print("  ", e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report-only", action="store_true")
    a = ap.parse_args()
    masker = None if a.report_only else ingest()
    report(masker)


if __name__ == "__main__":
    main()
