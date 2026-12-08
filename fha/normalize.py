"""Cleaning helpers for the messy legacy formats (dates, amounts, container numbers, references)."""
import re
from datetime import date, datetime

from .config import DEFAULT_YEAR

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

# ---------- reference patterns ----------
CARRIERS = ("PLCN", "ORCH", "TJMR", "MRDN")
RX_JOB = re.compile(r"\b(IM|EX)\s?-?(\d{6})\b", re.I)
RX_BL = re.compile(r"\b(PLCN|ORCH|TJMR|MRDN)\s?(\d{8})\b", re.I)
# 4 letters ending in U, 6 digits, check digit; spaces / hyphens tolerated
RX_CNTR = re.compile(r"\b([A-Z]{3}U)[\s-]?(\d{6})[\s-]?(\d)\b", re.I)
RX_INVNO = re.compile(r"\b([SE]I-\d{2}-\d{3,5})\b", re.I)
RX_FORMNO = re.compile(r"\b(K[12])/(\d{2})/([A-Z]{3})/(\d{5,8})\b", re.I)


def find_jobs(text):
    return sorted({(a + b).upper() for a, b in RX_JOB.findall(text or "")})


def find_bls(text):
    return sorted({(a + b).upper() for a, b in RX_BL.findall(text or "")})


def find_containers(text):
    return sorted({(a + b + c).upper() for a, b, c in RX_CNTR.findall(text or "")})


def norm_container(s):
    if not s:
        return None
    m = RX_CNTR.search(s.strip())
    return (m.group(1) + m.group(2) + m.group(3)).upper() if m else re.sub(r"[\s-]", "", s).upper()


def iso6346_ok(c):
    """True if the container check digit is valid (used for data-quality reporting only)."""
    if not c or len(c) != 11:
        return False
    vals = {}
    v = 10
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if v % 11 == 0:
            v += 1
        vals[ch] = v
        v += 1
    total = sum((vals[ch] if ch.isalpha() else int(ch)) * (2 ** i) for i, ch in enumerate(c[:10]))
    return total % 11 % 10 == int(c[10])


# ---------- dates ----------
def parse_date(v, default_year=DEFAULT_YEAR):
    """Accepts dd.mm.yyyy, dd.mm.yy, dd/mm/yyyy, dd-mm-yyyy, yyyymmdd, yyyy-mm-dd, dd-Mon, datetime."""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if not s or s in ("-", "·", "00000000", "0"):
        return None
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[ T].*)?", s)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", s)
    if m:
        y = int(m[3])
        y = y + 2000 if y < 100 else y
        return date(y, int(m[2]), int(m[1]))
    m = re.fullmatch(r"(\d{1,2})[./](\d{1,2})", s)            # "23/06" (cut-off column)
    if m:
        return date(default_year, int(m[2]), int(m[1]))
    m = re.fullmatch(r"(\d{1,2})[\s-]([A-Za-z]{3})[a-z]*(?:[\s-](\d{2,4}))?", s)  # 03-Jul, 3 Jul 2026
    if m and m[2].lower() in MONTHS:
        y = int(m[3]) if m[3] else default_year
        y = y + 2000 if y < 100 else y
        return date(y, MONTHS[m[2].lower()], int(m[1]))
    return None


# ---------- amounts ----------
def parse_amount(v):
    """European '1.320,00', trailing minus '100,00-', or plain '58298.71'."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "")
    if not s:
        return None
    neg = s.endswith("-") or s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    s = s.strip("-()")
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):       # 1.320,00
            s = s.replace(".", "").replace(",", ".")
        else:                                 # 1,320.00
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        s = s.replace(",", ".") if len(parts[-1]) in (1, 2) else s.replace(",", "")
    try:
        val = float(s)
    except ValueError:
        return None
    return -val if neg else val


def parse_number(s):
    """'1,857.6 KGS' -> 1857.6 ; '93 CARTONS' -> 93."""
    if s is None:
        return None
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(s))
    return float(m.group(0).replace(",", "")) if m else None
