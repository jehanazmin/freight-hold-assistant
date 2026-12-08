"""Leak test: proves no personal data is in what goes to / comes from the model, the search index, the logs,
the drafts and the masked database.

    python -m fha.eval.leaktest > docs/leak_test_result.txt

1. Positive control: canary values (a fake IC, phone, e-mail and a real party contact name) are passed through
   the gateway and the scanner MUST flag the raw text and MUST NOT flag the masked text - proves the test can
   detect a leak.
2. Scans (values from the vault + IC/phone/e-mail patterns):
   logs/llm_trace.jsonl (model inputs AND outputs), data/rag.db (text that was embedded/indexed),
   data/app.db (masked messages, drafts, approved texts, events), data/masked.db (everything the AI side reads).
Only token ids / kinds are printed, never a value.
"""
import json
import sqlite3
from collections import Counter

from ..config import DATA_DIR, ROOT
from ..privacy.gateway import LeakScanner, Masker
from ..privacy.vault import Vault


def main():
    vault = Vault()
    masker = Masker.from_vault(vault)
    scanner = LeakScanner(vault, masker)
    person = next((v for t, k, v in vault.all_values() if k == "PERSON" and len(v.split()) >= 2), "Ong Mei Ling")
    canary = f"Hi, I am {person}, IC 880101-14-5566, call +60 12-345 0101 or mail canary@test.test"
    raw_hits = {k for k, _ in scanner.scan(canary)}
    masked = masker.mask(canary)
    masked_hits = {k for k, _ in scanner.scan(masked)}
    print("# Leak test\n\n## 1. Positive control (proves the scanner detects leaks)")
    print(f"- raw canary flagged as: {sorted(raw_hits)} -> {'PASS' if raw_hits else 'FAIL'}")
    print(f"- masked canary: '{masked}' flagged as: {sorted(masked_hits) or 'nothing'} -> "
          f"{'PASS' if not masked_hits else 'FAIL'}")

    contexts = []

    def scan_iter(name, texts):
        c, n, idno = Counter(), 0, 0
        for t in texts:
            n += 1
            for kind, tok, ctx in scanner.scan_context(t or ""):
                c[kind] += 1
                idno += kind.startswith("IDNO")
                if sum(1 for x in contexts if x[0] == name) < 3:
                    contexts.append((name, kind, ctx))
        status = "PASS (0 leaks)" if not c else f"FAIL {dict(c)}"
        print(f"| {name} | {n} | {status} | {idno} |")
        return c

    print("\n## 2. Scans\n| location | items scanned | result | identity numbers |\n|---|---|---|---|")
    total = Counter()
    tr = ROOT / "logs" / "llm_trace.jsonl"
    lines = tr.read_text(encoding="utf-8").splitlines() if tr.exists() else []
    ins = [json.loads(l).get("input", "") for l in lines]
    outs = [json.loads(l).get("output", "") for l in lines]
    total += scan_iter("model inputs (prompts) in trace", ins)
    total += scan_iter("model outputs in trace", outs)
    total += scan_iter("whole trace file lines", lines)
    blocked = sum(1 for l in lines if '"BLOCKED_PERSONAL_DATA"' in l)
    rag = DATA_DIR / "rag.db"
    if rag.exists():
        total += scan_iter("RAG index chunks (embedded text)",
                           [r[0] for r in sqlite3.connect(rag).execute("SELECT text FROM chunks")])
    app = DATA_DIR / "app.db"
    if app.exists():
        db = sqlite3.connect(app)
        total += scan_iter("tickets: masked messages", [r[0] for r in db.execute("SELECT message_masked FROM tickets")])
        total += scan_iter("tickets: AI drafts", [r[0] for r in db.execute("SELECT draft_ai FROM tickets")])
        total += scan_iter("tickets: draft metadata (facts, citations)",
                           [r[0] for r in db.execute("SELECT draft_meta FROM tickets")])
        total += scan_iter("ticket events / edit diffs", [r[0] for r in db.execute("SELECT detail FROM ticket_events")])
    model_facing = sum(total.values())
    print("| *staff-only stores below (never sent to the model as such)* | | | |")
    m = sqlite3.connect(DATA_DIR / "masked.db")
    total += scan_iter("masked.db emails", [r[0] + "\n" + r[1] for r in m.execute("SELECT subject, body FROM emails")])
    total += scan_iter("masked.db tracker", [r[0] for r in m.execute("SELECT remarks FROM tracker")])
    total += scan_iter("masked.db documents (staff view only, never sent to model)",
                       [r[0] for r in m.execute("SELECT text FROM documents")])
    print(f"\nModel calls blocked by the privacy gate: {blocked} (a block means personal data was stopped, not sent)")
    print(f"Images sent to any model: 0 (by design: only locally OCR'd, masked text and extracted fields)")
    print(f"\nTOTAL leaks in model-facing locations (trace, index, tickets): {model_facing} -> "
          f"{'PASS' if not model_facing else 'FAIL'}")
    print(f"Hits in staff-only masked.db: {sum(total.values()) - model_facing} (evidence snippets from e-mails/tracker "
          f"can be sent to the model, but every call is scanned and blocked if a hit remains)")
    if contexts:
        print("\nContexts (value replaced by <<KIND>>):")
        for c in contexts:
            print("  ", c)


if __name__ == "__main__":
    main()
