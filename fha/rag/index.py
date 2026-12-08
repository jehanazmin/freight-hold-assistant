"""Build the procedures + closed-cases index (local only; nothing leaves the machine).

    python -m fha.rag.index

- Procedures: ONLY versions marked 'Current' in PROCEDURE_REGISTER.csv. One chunk per numbered section,
  with the page of every numbered item so citations are document + section + page.
- Closed cases: masked with the privacy gateway BEFORE embedding / keyword indexing, then leak-scanned;
  a chunk that still contains personal data is not indexed. Cases flagged 'bad practice'
  ("Supervisor note: do not repeat") or 'incomplete' ("TBC", "not recorded") keep that flag.
- Embeddings: local multilingual model (fastembed, ONNX). Keyword baseline: SQLite FTS5 (BM25).
"""
import csv
import json
import re
import sqlite3
import sys
from datetime import date

import numpy as np
import pymupdf

from ..config import COMPANY_DIR, DATA_DIR
from ..privacy.gateway import LeakScanner, Masker
from ..privacy.vault import Vault
from .embed import embedder

INDEX_DB = DATA_DIR / "rag.db"
RX_HEAD = re.compile(r"^\s*(\d{1,2})\.\s+([A-Z][^\n]{2,80})$")
RX_ITEM = re.compile(r"^\s*(\d{1,2}\.\d{1,2})\s+(.+)$")
NOISE = re.compile(r"^\s*(Selat Bestari Logistics \|.*|Fictional document.*|.*Page \d+ of \d+\s*)$")
CASE_SECTIONS = {"1": "Customer question", "2": "What happened", "3": "Cause found", "4": "Action taken",
                 "5": "Outcome", "6": "Reply sent and lesson"}

SCHEMA = """
DROP TABLE IF EXISTS chunks; DROP TABLE IF EXISTS fts; DROP TABLE IF EXISTS docs;
CREATE TABLE docs(doc_code TEXT, version INT, title TEXT, effective TEXT, status TEXT, file TEXT, kind TEXT,
  PRIMARY KEY(doc_code, version));
CREATE TABLE chunks(chunk_id TEXT PRIMARY KEY, kind TEXT, doc_code TEXT, version INT, title TEXT, file TEXT,
  section TEXT, section_title TEXT, page INT, item_pages TEXT, text TEXT, meta TEXT, vec BLOB);
CREATE VIRTUAL TABLE fts USING fts5(chunk_id UNINDEXED, text, tokenize='unicode61 remove_diacritics 2');
"""


def page_lines(path):
    doc = pymupdf.open(path)
    for pno, page in enumerate(doc, 1):
        for line in page.get_text().splitlines():
            if line.strip() and not NOISE.match(line):
                yield pno, line.rstrip()


def parse_procedure(path):
    """-> list of sections {section, title, page, items:[(no, text, page)], text}"""
    secs, cur = [], None
    for pno, line in page_lines(path):
        h = RX_HEAD.match(line)
        it = RX_ITEM.match(line)
        if h and not it:
            cur = {"section": h[1], "title": h[2].strip(), "page": pno, "items": [], "lines": []}
            secs.append(cur)
        elif cur is not None:
            if it:
                cur["items"].append([it[1], it[2].strip(), pno])
            elif cur["items"] and not RX_HEAD.match(line):
                cur["items"][-1][1] += " " + line.strip()        # wrapped item text
            else:
                cur["lines"].append(line.strip())                # tables etc.
    for s in secs:
        body = "\n".join(f"{n} {t}" for n, t, _ in s["items"]) or ""
        extra = "\n".join(s["lines"])
        s["text"] = f"{s['section']}. {s['title']}\n{body}\n{extra}".strip()
    return secs


def parse_case(path):
    sections, cur, header = {}, None, []
    for pno, line in page_lines(path):
        m = re.match(r"^\s*([1-6])\.\s+(Customer question|What happened|Cause found|Action taken|Outcome|"
                     r"Reply sent and lesson)\s*$", line)
        if m:
            cur = m[1]
            sections[cur] = {"page": pno, "lines": []}
        elif cur:
            sections[cur]["lines"].append(line.strip())
        else:
            header.append(line.strip())
    return header, sections


def build(argv=()):
    vault = Vault()
    masker = Masker.from_vault(vault)
    scanner = LeakScanner(vault, masker)
    emb = embedder()
    db = sqlite3.connect(INDEX_DB)
    db.executescript(SCHEMA)
    rows, dropped = [], 0

    # ---------------- procedures: current versions only ----------------
    pdir = COMPANY_DIR / "procedures"
    reg = list(csv.DictReader(open(pdir / "PROCEDURE_REGISTER.csv", encoding="utf-8-sig")))
    for r in reg:
        db.execute("INSERT INTO docs VALUES(?,?,?,?,?,?,?)", (r["doc_code"], int(r["version"]), r["title"],
                   r["effective_date"], r["status"], r["file"], "procedure"))
        if r["status"].strip().lower() != "current":
            continue
        for s in parse_procedure(pdir / r["file"]):
            text = masker.mask(s["text"])            # procedures hold no personal data, but mask anyway
            cid = f"{r['doc_code']}#v{r['version']}#s{s['section']}"
            rows.append({"chunk_id": cid, "kind": "procedure", "doc_code": r["doc_code"], "version": int(r["version"]),
                         "title": r["title"], "file": f"procedures/{r['file']}", "section": s["section"],
                         "section_title": s["title"], "page": s["page"],
                         "item_pages": json.dumps({n: p for n, _, p in s["items"]}),
                         "text": f"{r['doc_code']} v{r['version']} {r['title']} - section {text}",
                         "meta": json.dumps({"effective": r["effective_date"]})})

    # ---------------- closed cases: masked, leak-checked, flagged ----------------
    cdir = COMPANY_DIR / "closed_cases"
    index = {r["case_id"]: r for r in csv.DictReader(open(cdir / "CASE_INDEX.csv", encoding="utf-8-sig"))} \
        if (cdir / "CASE_INDEX.csv").exists() else {}       # demo instance (made-up data) has no closed cases
    for cid, meta in sorted(index.items()):
        header, secs = parse_case(cdir / meta["file"])
        body = []
        for n in sorted(secs):
            body.append(f"{n}. {CASE_SECTIONS[n]}: " + " ".join(secs[n]["lines"]))
        raw = "\n".join(body)
        flags = []
        if re.search(r"(?i)do not repeat|bad practice", raw):
            flags.append("BAD_PRACTICE")
        if re.search(r"(?i)\bTBC\b|not recorded|handler left", raw) or len(secs) < 6:
            flags.append("INCOMPLETE")
        text = masker.mask(raw)
        hits = scanner.scan(text)
        if hits:   # never index personal data: drop the offending lines
            keep = [l for l in text.split("\n") if not scanner.scan(l)]
            dropped += len(text.split("\n")) - len(keep)
            text = "\n".join(keep)
        rows.append({"chunk_id": cid, "kind": "case", "doc_code": cid, "version": 0,
                     "title": f"Closed case {cid} ({meta['direction']}, {meta['carrier']}, closed {meta['closed_date']})",
                     "file": f"closed_cases/{meta['file']}", "section": "1-6", "section_title": "case",
                     "page": 1, "item_pages": json.dumps({n: s["page"] for n, s in secs.items()}),
                     "text": text, "meta": json.dumps({**{k: meta[k] for k in ("direction", "carrier", "job_no",
                                                                                "closed_date")}, "flags": flags})})

    print(f"embedding {len(rows)} chunks with {emb.name} ...", file=sys.stderr)
    vecs = emb.embed_passages([r["text"] for r in rows])
    for r, v in zip(rows, vecs):
        r["vec"] = np.asarray(v, dtype=np.float32).tobytes()
        db.execute("INSERT INTO chunks VALUES(:chunk_id,:kind,:doc_code,:version,:title,:file,:section,:section_title,"
                   ":page,:item_pages,:text,:meta,:vec)", r)
        db.execute("INSERT INTO fts VALUES(?,?)", (r["chunk_id"], r["text"]))
    db.execute("CREATE TABLE IF NOT EXISTS info(k TEXT PRIMARY KEY, v TEXT)")
    db.execute("INSERT OR REPLACE INTO info VALUES('built', ?)", (date.today().isoformat(),))
    db.execute("INSERT OR REPLACE INTO info VALUES('embedder', ?)", (emb.name,))
    db.commit()
    # final leak scan over everything indexed
    leaks = 0
    for cid, t in db.execute("SELECT chunk_id, text FROM chunks"):
        found = scanner.scan_context(t)
        if found:
            leaks += 1
            for kind, tok, ctx in found[:2]:
                print(f"  leak? {cid}: {kind} {tok or ''} ... {ctx}", file=sys.stderr)
    print(f"indexed procedures={sum(r['kind'] == 'procedure' for r in rows)} cases={sum(r['kind'] == 'case' for r in rows)}"
          f" | lines dropped for privacy={dropped} | chunks with leaks after masking={leaks}")


if __name__ == "__main__":
    build(sys.argv[1:])
