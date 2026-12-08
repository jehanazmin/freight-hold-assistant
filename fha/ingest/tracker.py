"""Ops_Tracker.xlsx: several sheets, different layouts and header rows, mixed EN/MS, blanks."""
import re

import openpyxl

from ..normalize import find_containers, parse_date

# canonical field -> header synonyms (lower-case, punctuation stripped)
COLS = {
    "job_no": ["job", "job no", "jobno"],
    "party": ["customer", "shipper", "consignee", "company"],
    "bl_no": ["bl", "b l no", "booking bl", "bl no"],
    "containers": ["container", "cntr no", "cont", "cont #", "containers"],
    "date": ["eta", "etd", "arrival", "eta pkl"],
    "cutoff": ["cut off", "cutoff"],
    "status": ["status"],
    "remarks": ["remarks", "remark", "notes", "status remarks", "status / remarks"],
    "pic": ["pic", "handler", "staff"],
    "cust_contact": ["cust contact", "customer contact", "contact"],
}


def _key(h):
    return re.sub(r"[^a-z0-9# ]+", " ", str(h or "").lower()).strip()


def _map_header(row):
    m = {}
    for i, h in enumerate(row):
        k = _key(h)
        k2 = re.sub(r"\s+", " ", k)
        for field, syns in COLS.items():
            if k2 in syns or k2.replace(" ", "") in [s.replace(" ", "") for s in syns]:
                if field == "status" and "remarks" in m.values():
                    pass
                m.setdefault(i, field)
                break
        if k2 in ("status remarks",):
            m[i] = "remarks"
    return m


def parse_tracker(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        hdr_i = next((i for i, r in enumerate(rows[:10])
                      if any(_key(c).startswith("job") for c in r if c is not None)), None)
        if hdr_i is None:
            continue
        cmap = _map_header(rows[hdr_i])
        for n, r in enumerate(rows[hdr_i + 1:], start=hdr_i + 2):
            rec = {"sheet": ws.title, "row": n}
            for i, field in cmap.items():
                rec[field] = r[i] if i < len(r) else None
            job = str(rec.get("job_no") or "").strip().upper()
            if not re.match(r"^(IM|EX)\d{6}$", job):
                continue
            rec["job_no"] = job
            rec["containers"] = find_containers(str(rec.get("containers") or ""))
            rec["date"] = parse_date(rec.get("date"))
            status, remarks = str(rec.get("status") or "").strip(), str(rec.get("remarks") or "").strip()
            # 'Status / Remarks' sheets mix both: "closed - delay - pls chase"
            if not status and remarks:
                m = re.match(r"(?i)^(closed|open|hold|released|delivered)\b\s*-?\s*(.*)$", remarks)
                if m:
                    status, remarks = m[1], m[2]
            rec["status"], rec["remarks"] = status.lower() or None, remarks or None
            out.append(rec)
    return out
