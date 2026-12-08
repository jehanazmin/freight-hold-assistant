"""Demurrage & detention arithmetic - deterministic code only (POL-01 2.4: never estimated by an assistant).

Import (TAR-01 1.2): combined free time starts ON the day of discharge; clock stops at empty return.
Export (TAR-01 1.3): detention starts when the empty container is picked up; stops at full gate-in.
Tiers (TAR-01 3.1): applied in order, per container.
Attribution (POL-01 2.2-2.3): days caused by a hold = min(chargeable days, hold days);
amount for a cause = total amount x days caused / chargeable days.
"""
import os
from datetime import date

from ..config import TODAY

# Day-count convention. Calibrated against LEGACY_CHARGES: the carrier counts ELAPSED days (discharge day =
# day 0) for imports too; 'inclusive' over-charged every import job by exactly one day.
# Calibrated against LEGACY_CHARGES with `python -m fha.engine.report --calibrate`.
IMPORT_COUNT = os.getenv("DD_IMPORT_COUNT", "exclusive")
EXPORT_COUNT = os.getenv("DD_EXPORT_COUNT", "exclusive")


def _d(v):
    return date.fromisoformat(v) if isinstance(v, str) and v else v


def tier_amount(days, tariff_rows, size):
    """tariff_rows: [{'tier_days': 7, 'rate20':..,'rate40':..}, {'tier_days': None (thereafter), ...}]"""
    rows = sorted(tariff_rows, key=lambda r: (r["tier_days"] is None, r["tier_days"] or 0))
    key = "rate40" if str(size).startswith("4") else "rate20"
    left, total, parts = days, 0.0, []
    for r in rows:
        if left <= 0:
            break
        n = left if r["tier_days"] is None else min(left, r["tier_days"])
        total += n * r[key]
        parts.append({"days": n, "rate": r[key], "amount": n * r[key]})
        left -= n
    return round(total, 2), parts


def container_dd(direction, c, tariff_rows, today=TODAY):
    """One container -> dict with free time, chargeable days, amount, tier breakdown and assumptions."""
    free_key = "import_free" if direction == "IMPORT" else "export_free"
    free = tariff_rows[0][free_key] if tariff_rows else None
    notes = []
    if direction == "IMPORT":
        start, end = _d(c.get("disch")), _d(c.get("empty_rtn"))
        conv = IMPORT_COUNT
        label = "discharge -> empty return"
    else:
        start, end = _d(c.get("gate_out")), _d(c.get("gate_in"))
        conv = EXPORT_COUNT
        label = "empty pick-up -> full gate-in"
    if not start or free is None:
        return {"cntr_no": c["cntr_no"], "size": c.get("size"), "status": "not started" if not start else "no tariff",
                "chargeable_days": 0, "amount": 0.0, "notes": ["clock not started" if not start else "no tariff"]}
    accruing = False
    if not end:
        end, accruing = today, True
        notes.append(f"container not yet returned; counted to scenario today {today.isoformat()} (still accruing)")
    used = (end - start).days + (1 if conv == "inclusive" else 0)
    chargeable = max(0, used - free)
    amount, parts = tier_amount(chargeable, tariff_rows, c.get("size"))
    from datetime import timedelta
    free_expiry = start + timedelta(days=free - (1 if conv == "inclusive" else 0))
    return {"cntr_no": c["cntr_no"], "size": c.get("size"), "period": label, "start": start.isoformat(),
            "end": end.isoformat(), "accruing": accruing, "days_used": used, "free_days": free,
            "free_time_expiry": free_expiry.isoformat(), "chargeable_days": chargeable, "amount": amount,
            "tiers": parts, "count_convention": conv, "notes": notes}


def attribute(chargeable_days, total_amount, holds):
    """holds: list of {'cause','label','party','hold_days', 'start','end'} ordered by priority.
    Returns split per POL-01 2.2/2.3, never exceeding the chargeable days."""
    out, left = [], chargeable_days
    for h in holds:
        if left <= 0:
            break
        days = max(0, min(left, h.get("hold_days") or 0))
        if days == 0:
            continue
        amt = round(total_amount * days / chargeable_days, 2) if chargeable_days else 0.0
        out.append({**h, "days_caused": days, "amount": amt})
        left -= days
    if left > 0 and chargeable_days:
        out.append({"cause": "UNATTRIBUTED", "label": "No recorded hold covers these days",
                    "party": "To be decided by staff (no evidence)", "days_caused": left,
                    "amount": round(total_amount * left / chargeable_days, 2)})
    return out
