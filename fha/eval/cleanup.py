"""Remove stale data left by earlier versions (found by the leak test).

    python -m fha.eval.cleanup            # shows what it would change
    python -m fha.eval.cleanup --apply    # changes it

1. Old prompt ids 'draft_reply@1.0#..' in tickets/events (read as e-mail addresses) -> 'draft_reply:v1.0#..'.
2. Vault ADDR tokens that are not addresses: junk created by an earlier, too-broad address rule (whole business
   sentences). Kept: every address from the party master and anything the current address rule recognises.
Prints the folders it works on, so it cannot silently change the demo copy instead of the main one.
"""
import re
import sqlite3
import sys

from ..app.store import APP_DB
from ..config import DATA_DIR, EXPORTS_DIR, VAULT_DIR
from ..ingest.legacy import parse_se16
from ..privacy.gateway import RX_ADDR_LINE
from ..privacy.vault import Vault


def main():
    apply = "--apply" in sys.argv
    print(f"DATA_DIR  = {DATA_DIR}\nVAULT_DIR = {VAULT_DIR}\nAPP_DB    = {APP_DB}\nmode      = "
          f"{'APPLY' if apply else 'dry run (add --apply to change)'}\n")
    db = sqlite3.connect(APP_DB)
    n1 = db.execute("SELECT COUNT(*) FROM tickets WHERE draft_meta LIKE '%draft_reply@%'").fetchone()[0]
    n2 = db.execute("SELECT COUNT(*) FROM ticket_events WHERE detail LIKE '%draft_reply@%'").fetchone()[0]
    print(f"1. old prompt ids: {n1} ticket(s), {n2} event(s)")
    if apply:
        db.execute("UPDATE tickets SET draft_meta=replace(draft_meta,'draft_reply@','draft_reply:v')")
        db.execute("UPDATE ticket_events SET detail=replace(detail,'draft_reply@','draft_reply:v')")
        db.execute("UPDATE tickets SET draft_meta=replace(draft_meta,'staff_chat@','staff_chat:v')")
        db.commit()
    v = Vault()
    master = {re.sub(r"\s+", " ", p["ADDR"]).strip().lower() for p in parse_se16(EXPORTS_DIR / "SE16_PTYMST.txt")
              if p.get("ADDR")}
    junk = []
    for tok, kind, value in v.all_values():
        if kind != "ADDR":
            continue
        norm = re.sub(r"\s+", " ", value).strip().lower()
        if norm in master or any(norm in m or m in norm for m in master):
            continue
        if RX_ADDR_LINE.fullmatch(value.strip()) or RX_ADDR_LINE.search(value):
            continue
        junk.append(tok)
    print(f"2. vault ADDR tokens that are not addresses: {len(junk)} (values not shown)")
    if apply:
        for t in junk:
            v.delete_token(t)
    print("\ndone" if apply else "\nnothing changed (dry run)")


if __name__ == "__main__":
    main()
