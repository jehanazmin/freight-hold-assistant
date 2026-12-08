"""Cause / evidence / party / D&D / mismatch evaluation against labels written by a person.

    python -m fha.eval.cause_eval --make-template   # writes eval/cause_labels.csv for jobs you choose to label
    python -m fha.eval.cause_eval > docs/eval_causes.txt

Label honestly from the evidence in the staff UI WITHOUT looking at the engine's answer (the template hides it).
D&D is also checked automatically against the carrier amounts on the legacy invoice (LEGACY_CHARGES DEM/DET)."""
import argparse
import csv
import random

from .. import db as D
from ..config import ROOT
from ..engine.rules import CAUSES
from ..engine.shipment import explain

LABELS = ROOT / "eval" / "cause_labels.csv"


def make_template(n_dev=0):
    db = D.masked()
    jobs = [r[0] for r in db.execute("SELECT job_no FROM jobs ORDER BY job_no")]
    random.seed(2026)
    pick = sorted(random.sample(jobs, 25) + [r[0] for r in db.execute(
        "SELECT job_no FROM jobs WHERE status IN ('HLD','OPN','REL','BKD')")])
    with open(LABELS, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["job_no", "true_cause", "true_party", "key_evidence_id", "has_real_mismatch(y/n)", "notes"])
        for j in dict.fromkeys(pick):
            w.writerow([j, "", "", "", "", ""])
    print(f"wrote {LABELS}. true_cause must be one of: NONE, " + ", ".join(CAUSES))


def evaluate():
    rows = [r for r in csv.DictReader(open(LABELS, encoding="utf-8")) if r["true_cause"].strip()]
    ok_c = ok_e = ok_p = ok_m = n_m = 0
    conf = []
    print("| job | true | predicted | confidence | evidence hit | mismatch (true/pred) |\n|---|---|---|---|---|---|")
    for r in rows:
        x = explain(r["job_no"])
        pred = x["primary_cause"]["code"] if x["primary_cause"] else "NONE"
        t = r["true_cause"].strip().upper()
        ok_c += pred == t
        ev = set(x["primary_cause"]["evidence"]) if x["primary_cause"] else set()
        hit = (r["key_evidence_id"].strip() in ev) if r["key_evidence_id"].strip() else (t == "NONE" and not ev)
        ok_e += hit
        if r["true_party"].strip() and x["primary_cause"]:
            ok_p += r["true_party"].strip().lower() in x["primary_cause"]["party"].lower()
        if r["has_real_mismatch(y/n)"].strip():
            n_m += 1
            ok_m += (r["has_real_mismatch(y/n)"].strip().lower() == "y") == bool(x["mismatches"])
        conf.append((x["confidence"], pred == t))
        print(f"| {r['job_no']} | {t} | {pred} | {x['confidence']} | {'yes' if hit else 'no'} | "
              f"{r['has_real_mismatch(y/n)']}/{'y' if x['mismatches'] else 'n'} |")
    n = len(rows) or 1
    print(f"\ncause accuracy {ok_c}/{len(rows)} = {ok_c / n:.0%} | key evidence cited {ok_e}/{len(rows)} | "
          f"party correct {ok_p} | mismatch detection {ok_m}/{n_m}")
    for c in ("high", "medium", "low", "none"):
        s = [g for cc, g in conf if cc == c]
        if s:
            print(f"  confidence {c}: {sum(s)}/{len(s)} correct")
    # D&D vs carrier invoice: automatic ground truth
    db = D.masked()
    good = tot = 0
    diffs = []
    for (j,) in db.execute("SELECT job_no FROM jobs WHERE status='CLS'"):
        x = explain(j)
        d = x["dd"]
        if d["legacy_charged"] or d["total_amount"]:
            tot += 1
            if abs(d["legacy_charged"] - d["total_amount"]) < 1:
                good += 1
            else:
                diffs.append((j, d["total_amount"], d["legacy_charged"]))
    print(f"\nD&D amount equals carrier invoice (closed jobs with D&D): {good}/{tot}")
    for dd in diffs[:20]:
        print("  differs:", dd)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--make-template", action="store_true")
    a = ap.parse_args()
    make_template() if a.make_template else evaluate()
