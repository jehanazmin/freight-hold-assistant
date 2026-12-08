"""Cost per run from MEASURED tokens (logs/llm_trace.jsonl).

    python -m fha.eval.cost --price-in 0.00 --price-out 0.00 --msgs-per-day 60 --chats-per-day 40
Prices are USD per 1M tokens; put the model's published price (with source and date) in docs/cost.md.
Embeddings are computed locally (fastembed) -> no per-token cost."""
import argparse
import json
import statistics

from ..config import ROOT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--price-in", type=float, required=True)
    ap.add_argument("--price-out", type=float, required=True)
    ap.add_argument("--usd-myr", type=float, default=4.45)
    ap.add_argument("--msgs-per-day", type=int, default=60)
    ap.add_argument("--chats-per-day", type=int, default=40)
    a = ap.parse_args()
    recs = [json.loads(l) for l in open(ROOT / "logs" / "llm_trace.jsonl", encoding="utf-8")]
    ok = [r for r in recs if r.get("outcome") == "OK"]
    out = {}
    for purpose in ("draft_reply", "staff_chat"):
        rs = [r for r in ok if r["purpose"] == purpose]
        if not rs:
            continue
        ti = statistics.mean(r["tokens_in"] for r in rs)
        to = statistics.mean(r["tokens_out"] for r in rs)
        usd = ti / 1e6 * a.price_in + to / 1e6 * a.price_out
        out[purpose] = (len(rs), ti, to, usd)
        print(f"{purpose}: {len(rs)} calls | mean tokens in {ti:.0f} out {to:.0f} | USD {usd:.5f} per call "
              f"(MYR {usd * a.usd_myr:.4f})")
    calls = [r for r in recs if r.get("purpose") == "draft_reply"]
    retry = sum(1 for r in calls if r.get("attempt", 1) > 1) / max(1, len(calls))
    hits = sum(1 for r in recs if r.get("outcome") == "CACHE_HIT")
    print(f"retry share: {retry:.0%} | cache hits: {hits} | blocked by privacy gate: "
          f"{sum(1 for r in recs if r.get('outcome') == 'BLOCKED_PERSONAL_DATA')}")
    d = out.get("draft_reply", (0, 0, 0, 0))[3] * (1 + retry)
    c = out.get("staff_chat", (0, 0, 0, 0))[3]
    day = d * a.msgs_per_day + c * a.chats_per_day
    print(f"\nper customer message (draft incl. retries): USD {d:.5f} | per staff question: USD {c:.5f}")
    print(f"per day ({a.msgs_per_day} messages, {a.chats_per_day} staff questions): USD {day:.3f} "
          f"(MYR {day * a.usd_myr:.2f}); per 22-day month: MYR {day * a.usd_myr * 22:.2f}")
    print("embeddings: local model, MYR 0 per call (one-off index build)")


if __name__ == "__main__":
    main()
