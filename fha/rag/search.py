"""Retrieval over procedures and closed cases.

semantic(q)  - cosine similarity on local embeddings (the RAG retriever)
keyword(q)   - SQLite FTS5 BM25 (the baseline the README asks us to compare against)
hybrid(q)    - reciprocal-rank fusion of both (used by the assistant)
Every hit carries a citation: document, version, section, page and a link that opens that page.
"""
import json
import re
import sqlite3
from functools import lru_cache

import numpy as np

import os

from .embed import E5, embedder
from .index import INDEX_DB

# Below this a semantic hit is "no matching procedure or case". e5 scores are compressed into ~0.7-0.9.
# Calibrated on our 23 questions with e5-large: answerable top scores >= 0.802, off-topic <= 0.784.
MIN_SIM = float(os.getenv("RAG_MIN_SIM") or (0.795 if E5 else 0.35))
STOP = set("the and for are was were what when where which who whom why how does did can could should would will "
           "with from this that these those there their they them our your you have has had not but any all about "
           "into than then also its it's is of to in on at by be or an a my me we us please pls tell know need "
           "yang dan untuk ini itu ada tak tidak dengan kenapa apa bila mana boleh".split())     # below this a semantic hit is "no matching procedure or case" (tuned in the evaluation)


@lru_cache(maxsize=1)
def _load():
    db = sqlite3.connect(INDEX_DB, check_same_thread=False)
    db.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in db.execute("SELECT * FROM chunks")]
    except sqlite3.OperationalError:
        rows = []     # index not built yet: every search returns "no match" (run python -m fha.rag.index)
    mat = np.vstack([np.frombuffer(r["vec"], dtype=np.float32) for r in rows]) if rows else np.zeros((0, 1))
    for r in rows:
        r.pop("vec")
        r["meta"] = json.loads(r["meta"] or "{}")
        r["item_pages"] = json.loads(r["item_pages"] or "{}")
    return db, rows, mat


def reload():
    _load.cache_clear()


def citation(r, item=None):
    """Document + section + page, and a link that opens the PDF at that page (served by the staff app)."""
    if r["kind"] == "procedure":
        page = r["item_pages"].get(item, r["page"]) if item else r["page"]
        sec = item or r["section"]
        label = f"{r['doc_code']} v{r['version']} '{r['title']}', section {sec}, page {page}"
    else:
        sec = item or "3"
        page = r["item_pages"].get(sec, r["page"])
        label = f"{r['doc_code']} (closed case, history only), section {sec}, page {page}"
    return {"chunk_id": r["chunk_id"], "label": label, "doc": r["doc_code"], "section": sec, "page": page,
            "url": f"/files/{r['file']}#page={page}"}


def _filter(rows, kind):
    return [i for i, r in enumerate(rows) if kind in (None, r["kind"])]


def semantic(q, k=5, kind=None):
    db, rows, mat = _load()
    if not rows:
        return []
    qv = embedder().embed_query(q)
    sims = mat @ qv
    idx = [i for i in np.argsort(-sims) if i in set(_filter(rows, kind))][:k]
    return [{**rows[i], "score": float(sims[i]), "citation": citation(rows[i])} for i in idx]


def keyword(q, k=5, kind=None):
    db, rows, _ = _load()
    by_id = {r["chunk_id"]: r for r in rows}
    terms = [t for t in re.findall(r"[A-Za-z0-9]{3,}", q.lower()) if t not in STOP]
    if not terms:
        return []
    expr = " OR ".join(f'"{t}"' for t in terms)
    out = []
    for cid, score in db.execute("SELECT chunk_id, bm25(fts) FROM fts WHERE fts MATCH ? ORDER BY bm25(fts) LIMIT 50",
                                 (expr,)):
        r = by_id.get(cid)
        if r and kind in (None, r["kind"]):
            out.append({**r, "score": float(-score), "citation": citation(r)})
        if len(out) >= k:
            break
    return out


def hybrid(q, k=5, kind=None):
    """Semantic search decides WHAT is relevant (it was clearly best: hit@1 0.80 vs keyword 0.50); BM25 only
    re-orders hits that also pass the semantic threshold (helps exact terms like carrier names)."""
    sem = [h for h in semantic(q, 20, kind) if h["score"] >= MIN_SIM]
    kw_rank = {h["chunk_id"]: i for i, h in enumerate(keyword(q, 20, kind))}
    for i, h in enumerate(sem):
        h["sim"] = h["score"]
        h["rrf"] = 2.0 / (60 + i) + (1.0 / (60 + kw_rank[h["chunk_id"]]) if h["chunk_id"] in kw_rank else 0)
    return sorted(sem, key=lambda h: -h["rrf"])[:k]


def retrieve_for_answer(q, k_proc=4, k_case=3):
    """Procedures (rules) and cases (history) are retrieved separately and labelled differently."""
    procs = hybrid(q, k_proc, "procedure")
    cases = [c for c in hybrid(q, k_case + 3, "case")][:k_case]
    return {"procedures": procs, "cases": cases,
            "no_match": not procs and not cases}
