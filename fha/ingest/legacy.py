"""Parsers for the legacy reports and SE16 table downloads (no database access: exports only)."""
import csv
import io
import re

from ..normalize import RX_BL, norm_container, parse_amount, parse_date


def read_text(path):
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1", errors="replace")


# ---------------- LEGACY_JOB_LIST.txt (fixed width, page headers, subtotals) ----------------
RX_JOBLINE = re.compile(
    r"^\s*(?P<job>(?:IM|EX)\d{6})\s+(?P<t>[IE])\s+(?P<cust>.*?)\s*(?P<bl>(?:PLCN|ORCH|TJMR|MRDN)\d{8})\s+"
    r"(?P<vessel>.+?)\s+(?P<eta>\d{2}\.\d{2}\.\d{2,4})\s+(?P<stat>[A-Z]{3})\s*$")


def parse_job_list(path):
    jobs, skipped = [], 0
    for line in read_text(path).splitlines():
        m = RX_JOBLINE.match(line)
        if m:
            jobs.append({
                "job_no": m["job"], "direction": "IMPORT" if m["t"] == "I" else "EXPORT",
                "customer_raw": m["cust"].strip(), "bl_no": m["bl"], "vessel": m["vessel"].strip(),
                "eta_etd": parse_date(m["eta"]), "status": m["stat"], "carrier_code": m["bl"][:4],
            })
        elif re.match(r"^\s*(?:IM|EX)\d{6}", line):
            skipped += 1
    return jobs, skipped


# ---------------- LEGACY_CONTAINER_LIST.csv (';', page breaks, mixed container formats) ----------------
def parse_container_list(path):
    rows = []
    for line in read_text(path).splitlines():
        parts = line.split(";")
        if len(parts) < 9 or not re.match(r"^(IM|EX)\d{6}$", parts[0].strip()):
            continue
        job, cn, sz, ty, seal, disch, gout, gin, ertn = [p.strip() for p in parts[:9]]
        rows.append({"job_no": job, "cntr_no": norm_container(cn), "cntr_raw": cn, "size": sz, "type": ty,
                     "seal": seal, "disch": parse_date(disch), "gate_out": parse_date(gout),
                     "gate_in": parse_date(gin), "empty_rtn": parse_date(ertn)})
    return rows


# ---------------- LEGACY_CHARGES.csv (comma decimals, thousands dots, trailing minus) ----------------
def parse_charges(path):
    rows = []
    for line in read_text(path).splitlines():
        p = [x.strip() for x in line.split(";")]
        if len(p) < 9 or not re.match(r"^(IM|EX)\d{6}$", p[0]):
            continue
        amt = parse_amount(p[5])
        rate = parse_amount(p[6].replace(",", ".")) if "." not in p[6] else parse_amount(p[6])  # '4,3529' = 4.3529
        rate = rate or 1.0
        m = re.search(r"(\d+)\s*D\b", p[3])
        rows.append({"job_no": p[0], "ln": int(p[1]) if p[1].isdigit() else None, "code": p[2],
                     "description": p[3], "currency": p[4], "amount": amt, "rate": rate,
                     "amount_myr": round(amt * rate, 2) if amt is not None else None,
                     "days": int(m.group(1)) if m else None, "invoice": p[7], "posted": parse_date(p[8])})
    return rows


# ---------------- SE16 table downloads (preamble, tab separated) ----------------
def parse_se16(path):
    rows = list(csv.reader(io.StringIO(read_text(path)), delimiter="\t"))
    hdr_i = next(i for i, r in enumerate(rows) if len(r) > 2)
    hdr = [h.strip() for h in rows[hdr_i]]
    out = []
    for r in rows[hdr_i + 1:]:
        if len(r) < 2 or not any(x.strip() for x in r):
            continue
        out.append({hdr[i]: (r[i].strip() if i < len(r) else "") for i in range(len(hdr))})
    return out


def parse_cusref(path):
    out = []
    for r in parse_se16(path):
        out.append({"job_no": r["JOBNO"], "form_type": r["FORMTYPE"], "form_no": r["FORMNO"],
                    "submit_dt": parse_date(r.get("SUBMITDT")), "status": r.get("CUSSTATUS"),
                    "appr_dt": parse_date(r.get("APPRDT")), "hs_code": r.get("HSCODE"),
                    "cif_myr": parse_amount(r.get("CIFMYR")), "duty_myr": parse_amount(r.get("DUTYMYR"))})
    return out


def parse_prmmst(path):
    return [{"job_no": r["JOBNO"], "prm_type": r["PRMTYPE"], "prm_no": r["PRMNO"],
             "appl_dt": parse_date(r.get("APPLDT")), "appr_dt": parse_date(r.get("APPRDT")),
             "status": r.get("STATUS")} for r in parse_se16(path)]


# ---------------- REF files ----------------
def parse_tariff(path):
    rows, notes = [], []
    for r in csv.reader(io.StringIO(read_text(path))):
        if not r or not any(r):
            continue
        if r[0] == "carrier_code":
            continue
        if len(r) >= 7 and r[0] in ("PLCN", "ORCH", "TJMR", "MRDN"):
            rows.append({"carrier_code": r[0], "carrier": r[1], "import_free": int(r[2]), "export_free": int(r[3]),
                         "tier_days": None if r[4].strip().lower() == "thereafter" else int(r[4]),
                         "rate20": float(r[5]), "rate40": float(r[6]),
                         "valid_from": parse_date(r[7]) if len(r) > 7 else None})
        else:
            notes.append(",".join(r))
    storage = {"free_days": 4, "rate20": 30.0, "rate40": 60.0}
    for n in notes:   # "Port storage for rolled export boxes (after 4 free days): 20ft RM30/day, 40ft RM60/day"
        m = re.search(r"after (\d+) free days.*?20ft RM(\d+).*?40ft RM(\d+)", n, re.I)
        if m:
            storage = {"free_days": int(m[1]), "rate20": float(m[2]), "rate40": float(m[3]), "note": n}
    return rows, storage


def parse_csv(path):
    return list(csv.DictReader(io.StringIO(read_text(path))))
