"""'After' time measured on the prototype, from the audit log (no stopwatch needed).

For every ticket a person approved: time from that person FIRST opening the ticket to clicking Approve & send.
This is the human review time (reading evidence, citations and draft, editing, approving). The agent's own
processing (seconds, before the person opens the ticket) is reported separately.

    python -m fha.eval.review_time > docs\\review_time.txt
"""
import sqlite3
import statistics
from datetime import datetime

from ..app.store import APP_DB


def _t(s):
    return datetime.fromisoformat(s)


def main():
    db = sqlite3.connect(APP_DB)
    db.row_factory = sqlite3.Row
    rows = db.execute("SELECT id, job_no, intent, received_at, drafted_at, decided_by, decided_at, edited, status "
                      "FROM tickets WHERE decided_by IS NOT NULL AND status IN ('Approved','Sent','Closed') "
                      "ORDER BY decided_at").fetchall()
    print("| ticket | job | intent | edited | agent processing (s) | human review (min) |\n|---|---|---|---|---|---|")
    mins = []
    for r in rows:
        first = db.execute("SELECT MIN(at) FROM audit WHERE action='VIEW_TICKET' AND target=? AND actor=? AND at<=?",
                           (str(r["id"]), r["decided_by"], r["decided_at"])).fetchone()[0]
        if not first:
            continue
        m = (_t(r["decided_at"]) - _t(first)).total_seconds() / 60
        proc = (_t(r["drafted_at"]) - _t(r["received_at"])).total_seconds() if r["drafted_at"] else None
        mins.append(m)
        print(f"| #{r['id']} | {r['job_no'] or '-'} | {r['intent']} | {'yes' if r['edited'] else 'no'} | "
              f"{proc if proc is not None else '-'} | {m:.1f} |")
    if mins:
        print(f"\nTickets measured: {len(mins)} | mean review {statistics.mean(mins):.1f} min | "
              f"median {statistics.median(mins):.1f} min | max {max(mins):.1f} min")
    else:
        print("\nNo approved tickets with a recorded first view yet.")


if __name__ == "__main__":
    main()
