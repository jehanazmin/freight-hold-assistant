"""Masked summary of every job (safe to share): cause, confidence, D&D computed vs legacy charged.

    python -m fha.engine.report > engine_report.txt
"""
from collections import Counter

from .. import db as D
from . import dd as DD
from .shipment import explain


def main():
    db = D.masked()
    jobs = [r[0] for r in db.execute("SELECT job_no FROM jobs ORDER BY job_no")]
    causes, ddok, ddbad, rows = Counter(), 0, [], []
    print(f"import day count: {DD.IMPORT_COUNT} | export: {DD.EXPORT_COUNT}")
    print(f"{'job':<9} {'st':<3} {'primary cause':<22} {'conf':<6} {'score':>5} {'chg':>4} "
          f"{'computed':>9} {'legacy':>9} {'mism':>4}  other / missing")
    for j in jobs:
        r = explain(j, db)
        p = r["primary_cause"]
        causes[p["code"] if p else "NONE"] += 1
        d = r["dd"]
        ok = abs(d["total_amount"] - d["legacy_charged"]) < 1
        if any(c.get("accruing") for c in d["containers"]):
            ok = True
        ddok += ok
        if not ok:
            ddbad.append((j, d["total_amount"], d["legacy_charged"],
                          [(c["cntr_no"][-4:], c.get("size"), c.get("days_used"), c["chargeable_days"])
                           for c in d["containers"]]))
        other = ",".join(f"{o['code']}:{o['score']}" for o in r["other_causes"][:3])
        print(f"{j:<9} {r['status']:<3} {(p['code'] if p else '-'):<22} {r['confidence']:<6} "
              f"{(p['score'] if p else 0):>5} {d['chargeable_days_max']:>4} {d['total_amount']:>9.2f} "
              f"{d['legacy_charged']:>9.2f} {len(r['mismatches']):>4}  {other} "
              f"{'| CONFLICT' if r['conflicts'] else ''}")
    print("\nprimary cause distribution:", causes.most_common())
    print(f"D&D computed == legacy (or still accruing): {ddok}/{len(jobs)}")
    print("D&D differences (job, computed, legacy, [(cntr, size, days_used, chargeable)]):")
    for b in ddbad:
        print("  ", b)


if __name__ == "__main__":
    main()
