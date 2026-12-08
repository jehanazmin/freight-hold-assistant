"""Export a MASKED run log for the repository: model calls (prompt version, tokens, outcome, masked I/O)
and ticket events. Leak-scanned before writing; anything that fails the scan is left out.

    python -m fha.eval.runlog > logs/run_log_masked.md
"""
import json
import sqlite3

from ..app.store import APP_DB
from ..config import ROOT
from ..privacy.gateway import LeakScanner, Masker
from ..privacy.vault import Vault


def main():
    v = Vault()
    sc = LeakScanner(v, Masker.from_vault(v))
    print("# Masked run log\n\n## Model calls (logs/llm_trace.jsonl)\n")
    dropped = 0
    for line in (ROOT / "logs" / "llm_trace.jsonl").read_text(encoding="utf-8").splitlines()[-40:]:
        r = json.loads(line)
        if sc.scan(line):
            dropped += 1
            continue
        print(f"- `{r['run_id']}` {r['purpose']} prompt `{r['prompt']}` model `{r.get('model')}` -> **{r['outcome']}** "
              f"tokens {r.get('tokens_in', 0)}/{r.get('tokens_out', 0)} latency {r.get('latency_s', '-')}s")
        if r.get("output"):
            print(f"  - output (masked): `{r['output'][:400]}`")
    print(f"\n(lines withheld by leak scanner: {dropped})\n\n## Ticket events\n")
    db = sqlite3.connect(APP_DB)
    for t in db.execute("SELECT ticket_id, at, actor, action, detail FROM ticket_events ORDER BY id DESC LIMIT 60"):
        s = " | ".join(str(x) for x in t)
        print("- " + (s if not sc.scan(s) else "[withheld by leak scanner]"))


if __name__ == "__main__":
    main()
