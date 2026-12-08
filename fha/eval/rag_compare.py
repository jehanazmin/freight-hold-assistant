"""RAG vs keyword search on our own questions (eval/rag_questions.json).

    python -m fha.eval.rag_compare > docs/eval_rag.txt
Metrics: hit@1, hit@3, MRR on answerable questions; correct "no match" on unanswerable ones;
and a check that no superseded procedure version is ever returned."""
import json
import sqlite3

from ..config import ROOT
from ..rag import search as R
from ..rag.index import INDEX_DB


def main():
    qs = json.load(open(ROOT / "eval" / "rag_questions.json", encoding="utf-8"))
    sup = {(r[0], r[1]) for r in sqlite3.connect(INDEX_DB).execute(
        "SELECT doc_code, version FROM docs WHERE status!='Current'")}
    print(f"## Threshold calibration (MIN_SIM = {R.MIN_SIM})\n| question | top semantic score | answerable |\n|---|---|---|")
    for q in qs:
        top = R.semantic(q["q"], 1, "procedure")
        print(f"| {q['q'][:55]} | {top[0]['score']:.3f} | {'yes' if q['expect'] else 'NO'} |" if top else "")
    res = {}
    for name, fn in (("keyword (BM25)", R.keyword), ("semantic (embeddings)", R.semantic), ("hybrid (RRF)", R.hybrid)):
        h1 = h3 = mrr = nm_ok = nm_n = n = superseded = 0
        rows = []
        for q in qs:
            hits = [h for h in fn(q["q"], 5, "procedure")]
            if name.startswith("semantic"):
                hits = [h for h in hits if h["score"] >= R.MIN_SIM]
            ids = [h["chunk_id"] for h in hits]
            superseded += sum(1 for h in hits if (h["doc_code"], h["version"]) in sup)
            if not q["expect"]:
                nm_n += 1
                nm_ok += not ids
                rows.append((q["q"][:60], "no-match expected", "OK" if not ids else f"returned {ids[:1]}"))
                continue
            n += 1
            rank = next((i + 1 for i, c in enumerate(ids) if c in q["expect"]), None)
            h1 += rank == 1
            h3 += bool(rank and rank <= 3)
            mrr += 1 / rank if rank else 0
            rows.append((q["q"][:60], q["expect"][0], f"rank {rank}" if rank else f"MISS top={ids[:2]}"))
        res[name] = dict(hit1=h1 / n, hit3=h3 / n, mrr=mrr / n, no_match=f"{nm_ok}/{nm_n}", superseded=superseded)
        print(f"\n## {name}")
        for r in rows:
            print(" | ".join(r))
    print("\n## Summary (answerable questions: hit@1, hit@3, MRR; unanswerable: correct 'no match')")
    print("| method | hit@1 | hit@3 | MRR | no-match correct | superseded returned |\n|---|---|---|---|---|---|")
    for k, v in res.items():
        print(f"| {k} | {v['hit1']:.2f} | {v['hit3']:.2f} | {v['mrr']:.2f} | {v['no_match']} | {v['superseded']} |")


if __name__ == "__main__":
    main()
