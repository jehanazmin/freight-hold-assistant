"""Retention and deletion (PDPA retention principle). Run daily (or from Task Scheduler):

    python -m fha.app.retention            # apply the policy
    python -m fha.app.retention --dry-run  # show what would be deleted

Policy (assumption, documented in docs/privacy.md):
- original customer message (encrypted) ..... deleted 90 days after the ticket is closed/sent/rejected
- approved reply text in outbox (encrypted) .. deleted 90 days after sending
- LLM trace lines (masked) ................... 180 days
- OCR cache of scans ........................ deleted after ingest when --purge-ocr is given (raw.db keeps text)
- vault token of a party ..................... on request (right to erasure) via --forget-token
"""
import argparse
import json
import os
import time
from datetime import datetime, timedelta, timezone

from ..config import DATA_DIR, ROOT
from ..privacy.vault import Vault
from . import store as S

MSG_DAYS = int(os.getenv("RETENTION_MESSAGE_DAYS", "90"))
TRACE_DAYS = int(os.getenv("RETENTION_TRACE_DAYS", "180"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--purge-ocr", action="store_true")
    ap.add_argument("--forget-token")
    a = ap.parse_args()
    db = S.connect()
    cut = (datetime.now(timezone.utc) - timedelta(days=MSG_DAYS)).isoformat(timespec="seconds")
    q = ("SELECT id FROM tickets WHERE status IN ('Sent','Closed','Rejected') AND message_enc IS NOT NULL AND "
         "COALESCE(sent_at, decided_at, received_at) < ?")
    ids = [r[0] for r in db.execute(q, (cut,))]
    print(f"original messages to delete: {len(ids)}")
    if not a.dry_run:
        for i in ids:
            db.execute("UPDATE tickets SET message_enc=NULL WHERE id=?", (i,))
            db.execute("DELETE FROM outbox WHERE ticket_id=? AND status='sent'", (i,))
            S.event(db, i, "retention", "original_message_deleted")
    tr = ROOT / "logs" / "llm_trace.jsonl"
    if tr.exists():
        keep, drop = [], 0
        lim = time.time() - TRACE_DAYS * 86400
        for line in tr.read_text(encoding="utf-8").splitlines():
            if json.loads(line).get("ts", 0) >= lim:
                keep.append(line)
            else:
                drop += 1
        print(f"trace lines to delete: {drop}")
        if not a.dry_run:
            tr.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
    if a.purge_ocr:
        files = list((DATA_DIR / "ocr_cache").glob("*.json"))
        print(f"OCR cache files to delete: {len(files)}")
        if not a.dry_run:
            [f.unlink() for f in files]
    if a.forget_token:
        print(f"forgetting {a.forget_token}: re-identification becomes impossible")
        if not a.dry_run:
            Vault().delete_token(a.forget_token)
    S.audit(db, "retention", "RETENTION_RUN", "", f"dry={a.dry_run} msgs={len(ids)}")


if __name__ == "__main__":
    main()
