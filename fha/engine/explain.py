"""CLI:  python -m fha.engine.explain IM260036      (also a B/L or container number in any format)"""
import json
import sys

from .shipment import resolve_and_explain


def show(r):
    if not r.get("found"):
        print("not found")
        return
    print(f"\n=== {r['job_no']} {r['direction']} {r['status_text']}  B/L {r['bl_no']}  {r['vessel']}  "
          f"ETA/ETD {r['eta_etd']}  customer {r['customer']}  goods {r['goods']}")
    p = r["primary_cause"]
    print("PRIMARY CAUSE:", f"{p['label']} | party: {p['party']} | {p['procedure']} | score {p['score']} | "
          f"confidence {r['confidence']}" if p else "NOT ENOUGH EVIDENCE")
    if p:
        print("  evidence:", ", ".join(p["evidence"]))
    for o in r["other_causes"]:
        print(f"  other: {o['label']} ({o['score']}) {o['evidence']}")
    for c in r["conflicts"]:
        print("  CONFLICT:", c)
    for m in r["missing_evidence"]:
        print("  MISSING:", m)
    print("TIMELINE:")
    for t in r["timeline"]:
        print(f"  {t.get('date') or '          '}  {t['event'][:110]}  [{t['evidence']}]")
    print("MISMATCHES:", r["mismatches"] or "none", "| checked:", r["mismatch_fields_checked"])
    d = r["dd"]
    print(f"D&D: chargeable days (max) {d['chargeable_days_max']}, computed MYR {d['total_amount']}, "
          f"legacy charged MYR {d['legacy_charged']}")
    for c in d["containers"]:
        print(f"  {c['cntr_no']} {c.get('size')}' {c.get('start')}->{c.get('end')} used {c.get('days_used')} "
              f"free {c.get('free_days')} chargeable {c['chargeable_days']} MYR {c['amount']} {c.get('notes')}")
    for s in d["split_by_cause"]:
        print(f"  -> {s['days_caused']} day(s) MYR {s['amount']}: {s['label']} [{s['party']}]")


if __name__ == "__main__":
    for ref in sys.argv[1:]:
        if ref == "--json":
            continue
        for r in resolve_and_explain(ref):
            print(json.dumps(r, indent=1, default=str)) if "--json" in sys.argv else show(r)
