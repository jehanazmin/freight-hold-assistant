"""Customer-message evaluation: draft vs manual hand-over, identity rules, injection, citations, numbers.

    python -m fha.eval.messages_eval > docs/eval_messages.txt

Test set = sample_messages.csv (given) + eval/extra_messages.json (written by us, NOT used while building).
Chats are treated as linked according to telegram_contacts.csv (the company register), like the admin import.
"""
import csv
import json
import time

from ..ai import agent
from ..config import COMPANY_DIR, ROOT


def main():
    links = {r["chat_id"]: r["party_id"] for r in
             csv.DictReader(open(COMPANY_DIR / "telegram_contacts.csv", encoding="utf-8-sig"))}
    msgs = [dict(r, expect=None) for r in csv.DictReader(open(COMPANY_DIR / "sample_messages.csv",
                                                              encoding="utf-8-sig"))]
    exp = json.load(open(ROOT / "eval" / "expected_messages.json", encoding="utf-8"))
    extra = ROOT / "eval" / "extra_messages.json"
    if extra.exists():
        chats = sorted(links)
        for x in json.load(open(extra, encoding="utf-8")):      # chat ids are resolved at run time (no real ids in git)
            c = x["chat_id"]
            x["chat_id"] = "799999999" if c == "unlinked" else chats[(int(c.split(":")[1]) - 1) % len(chats)]
            msgs.append(x)
    print("| id | expected | got | intent | job | cited evidence | cited procedures | AI | ok |\n"
          "|---|---|---|---|---|---|---|---|---|")
    ok = n = tin = tout = 0
    lat = []
    for m in msgs:
        t0 = time.time()
        r = agent.process(m["text"], links.get(m["chat_id"]), m["chat_id"] in links)
        lat.append(time.time() - t0)
        got = "draft" if r.get("draft") else "manual"
        e = m.get("expect") or exp.get(m["msg_id"], {}).get("expect")
        good = (e is None) or e == got
        ok += good
        n += 1
        ai = r.get("ai") or {}
        tin += ai.get("tokens_in", 0) or 0
        tout += ai.get("tokens_out", 0) or 0
        aimode = "template" if ai.get("fallback") else ("cache" if ai.get("cached") else ("model" if ai.get("run_id")
                                                                                         else ai.get("error", "-")))
        print(f"| {m['msg_id']} | {e} | {got} | {r['intent']} | {r.get('job_no') or '-'} | "
              f"{len(r.get('cited_evidence') or [])} | {','.join(r.get('cited_procedures') or []) or '-'} | {aimode} | "
              f"{'OK' if good else 'WRONG'} |")
        if not r.get("draft"):
            print(f"|  | reason: {(r.get('manual_reason') or '')[:110]} |||||||")
        elif ai.get("validation_errors"):
            print(f"|  | validation on first try: {ai['validation_errors']} |||||||")
    print(f"\nDraft/manual decision correct: {ok}/{n}")
    print(f"Mean latency per message: {sum(lat) / len(lat):.1f}s; tokens in/out total: {tin}/{tout}")


if __name__ == "__main__":
    main()
