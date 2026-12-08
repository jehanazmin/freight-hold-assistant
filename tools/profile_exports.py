r"""
profile_exports.py - Phase 1 data profiler (runs LOCALLY, never uploads anything).

Prints the STRUCTURE of the legacy exports with personal data masked, so the
parsers can be designed from real layouts without sharing raw personal data
with any AI assistant.

Usage (PowerShell, from the folder that contains exports\ and company_files\):
    pip install openpyxl pymupdf
    python profile_exports.py --exports .\exports --company .\company_files > profile_report.txt

Then OPEN profile_report.txt AND CHECK IT BY EYE before sharing it.
"""
import argparse, csv, email, email.utils, io, os, re, sys, random
from collections import Counter
from email import policy
from pathlib import Path

random.seed(7)
SENSITIVE = set()          # exact strings collected from the party master / contacts
NAME_HINT_COLS = re.compile(r"NAME|NAM|CONTACT|PERSON|ADDR|STR|STREET|CITY|TEL|PHON|MAIL|FAX|IC|NRIC|PASSP|ID_?NO|SIGN|MOBILE|HP", re.I)

RX = [
    (re.compile(r"\b\d{6}-\d{2}-\d{4}\b"), "<IC>"),
    (re.compile(r"\b\d{12}\b"), "<IC12>"),
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "<EMAIL>"),
    (re.compile(r"(\+?6?0)?[\s-]?1\d[\s-]?\d{3,4}[\s-]?\d{4}"), "<PHONE>"),
    (re.compile(r"\+?\d[\d\s-]{8,}\d"), "<NUM>"),
    (re.compile(r"\b(bin|binti|bt|a/l|a/p|anak)\s+[A-Z][\w'-]+(\s+[A-Z][\w'-]+)*", re.I), "<bin NAME>"),
    (re.compile(r"\b(Mr|Mrs|Ms|Miss|Dr|Encik|En|Puan|Pn|Cik|Tuan|Dato'?|Datin)\.?\s+[A-Z][\w'-]+(\s+[A-Z][\w'-]+){0,3}"), "<TITLE NAME>"),
]

def mask(s):
    if s is None:
        return ""
    s = str(s)
    for v in sorted(SENSITIVE, key=len, reverse=True):
        if v and v in s:
            s = s.replace(v, "<PII>")
    for rx, rep in RX:
        s = rx.sub(rep, s)
    return s

def shape(v):
    """Describe a value without revealing it: Aaaa 999 etc."""
    v = str(v)
    out = re.sub(r"[A-Z]", "A", v)
    out = re.sub(r"[a-z]", "a", out)
    out = re.sub(r"\d", "9", out)
    return out[:40]

def h(title):
    print("\n" + "=" * 100 + f"\n{title}\n" + "=" * 100)

def sniff_encoding(b):
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            b.decode(enc); return enc
        except UnicodeDecodeError:
            continue
    return "unknown"

def collect_sensitive(exports, company):
    p = exports / "SE16_PTYMST.txt"
    if p.exists():
        raw = p.read_bytes(); txt = raw.decode(sniff_encoding(raw), errors="replace")
        rows = list(csv.reader(io.StringIO(txt), delimiter="\t"))
        hdr_i = next((i for i, r in enumerate(rows) if len(r) > 2), None)
        if hdr_i is not None:
            hdr = rows[hdr_i]
            idx = [i for i, c in enumerate(hdr) if NAME_HINT_COLS.search(c or "")]
            for r in rows[hdr_i + 1:]:
                for i in idx:
                    if i < len(r) and len(r[i].strip()) >= 3:
                        SENSITIVE.add(r[i].strip())
                        for part in re.split(r"\s+(?:bin|binti|bt|a/l|a/p)\s+", r[i].strip(), flags=re.I):
                            if len(part) >= 4: SENSITIVE.add(part)
    c = company / "telegram_contacts.csv" if company else None
    if c and c.exists():
        for r in csv.DictReader(open(c, encoding="utf-8-sig")):
            for k in ("contact_name", "company", "phone", "chat_id"):
                if r.get(k): SENSITIVE.add(r[k].strip())

def show_text(path, n=40):
    raw = path.read_bytes(); enc = sniff_encoding(raw)
    lines = raw.decode(enc, errors="replace").splitlines()
    print(f"encoding={enc} lines={len(lines)} bytes={len(raw)}")
    print("--- first lines (masked) ---")
    for l in lines[:n]: print("| " + mask(l))
    mid = len(lines) // 2
    print(f"--- lines {mid}..{mid+15} (masked) ---")
    for l in lines[mid:mid + 15]: print("| " + mask(l))
    print("--- last 8 lines (masked) ---")
    for l in lines[-8:]: print("| " + mask(l))

def show_se16(path):
    raw = path.read_bytes(); enc = sniff_encoding(raw)
    rows = list(csv.reader(io.StringIO(raw.decode(enc, errors="replace")), delimiter="\t"))
    print(f"encoding={enc} rows={len(rows)}")
    for r in rows[:4]:
        print("| RAW-SHAPE:", [shape(x) for x in r])
    hdr_i = next((i for i, r in enumerate(rows) if len(r) > 2), 0)
    hdr = rows[hdr_i]
    print("HEADER:", hdr)
    body = rows[hdr_i + 1:]
    for ci, col in enumerate(hdr):
        vals = [r[ci] for r in body if ci < len(r)]
        nonblank = [v for v in vals if v.strip()]
        distinct = len(set(nonblank))
        if NAME_HINT_COLS.search(col):
            ex = [shape(v) for v in nonblank[:3]]
            print(f"  {col:<22} nonblank={len(nonblank):>5} distinct={distinct:>5} PERSONAL? shapes={ex}")
        else:
            ex = [mask(v) for v in list(dict.fromkeys(nonblank))[:6]]
            print(f"  {col:<22} nonblank={len(nonblank):>5} distinct={distinct:>5} examples={ex}")

def show_xlsx(path):
    try:
        import openpyxl
    except ImportError:
        print("pip install openpyxl"); return
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        print(f"\n--- sheet '{ws.title}' rows={len(rows)} cols={max((len(r) for r in rows), default=0)} ---")
        for r in rows[:12]:
            print("| " + " ¦ ".join(mask(c) if c is not None else "·" for c in r))
        if len(rows) > 20:
            print("| ... sample of later rows:")
            for r in random.sample(rows[12:], min(8, len(rows) - 12)):
                print("| " + " ¦ ".join(mask(c) if c is not None else "·" for c in r))

def show_emails(folder):
    files = sorted(folder.rglob("*.eml"))
    print(f"eml files={len(files)}")
    hdrs, frm_dom, subj_words = Counter(), Counter(), Counter()
    msgs = []
    for f in files:
        try:
            m = email.message_from_bytes(f.read_bytes(), policy=policy.default)
        except Exception as e:
            print("PARSE FAIL", f.name, e); continue
        hdrs.update(m.keys())
        d = re.findall(r"@([\w.-]+)", str(m.get("From", "")))
        frm_dom.update(d)
        msgs.append((f, m))
    print("header fields:", hdrs.most_common(25))
    print("sender domains:", frm_dom.most_common(30))
    print("filename examples:", [f.name for f, _ in msgs[:8]])
    print("\n--- 10 random subjects (masked) ---")
    for f, m in random.sample(msgs, min(10, len(msgs))):
        print("|", f.name, "::", mask(m.get("Subject", "")), "::", mask(m.get("Date", "")))
    print("\n--- 5 random bodies (masked, first 30 lines) ---")
    for f, m in random.sample(msgs, min(5, len(msgs))):
        body = m.get_body(preferencelist=("plain",))
        txt = body.get_content() if body else ""
        print(f"\n### {f.name}  attachments={[p.get_filename() for p in m.iter_attachments()]}")
        for k in ("From", "To", "Cc"):
            if m.get(k):
                addrs = email.utils.getaddresses([str(m.get(k))])
                print(f"{k}: " + ", ".join(("<NAME> " if n else "") + "<user>@" + a.split("@")[-1] for n, a in addrs))
        for k in ("Subject", "Date", "Message-ID", "In-Reply-To"):
            if m.get(k): print(f"{k}: {mask(m.get(k))}")
        sig = 0
        for l in txt.splitlines()[:30]:
            if sig > 0:
                print("| <SIGNATURE LINE>"); sig -= 1; continue
            print("| " + mask(l))
            if re.match(r"\s*(regards|best|thanks|thank you|terima kasih|sincerely|cheers|salam)", l, re.I): sig = 4

def show_pdfs(folder):
    try:
        import pymupdf as fitz
    except ImportError:
        print("pip install pymupdf"); return
    files = sorted(folder.rglob("*.pdf"))
    print(f"pdf files={len(files)}")
    prefixes = Counter(re.sub(r"[\d]+", "9", f.stem)[:25] for f in files)
    print("filename patterns:", prefixes.most_common(30))
    stats = []
    for f in files:
        try:
            d = fitz.open(f)
            chars = [len(p.get_text().strip()) for p in d]
            imgs = [len(p.get_images()) for p in d]
            rots = [p.rotation for p in d]
            stats.append((f, len(d), chars, imgs, rots))
        except Exception as e:
            print("OPEN FAIL", f.name, e)
    scanned = [s for s in stats if sum(s[2]) < 50 * s[1]]
    mixed = [s for s in stats if s not in scanned and any(c < 50 for c in s[2])]
    print(f"text-like={len(stats)-len(scanned)-len(mixed)} scanned-like={len(scanned)} mixed={len(mixed)}")
    print("page count distribution:", Counter(s[1] for s in stats).most_common())
    print("non-zero /Rotate pages:", sum(1 for s in stats for r in s[4] if r))
    print("\nscanned examples:", [(s[0].name, s[1]) for s in scanned[:12]])
    print("multi-page (possible bundles):", [(s[0].name, s[1]) for s in stats if s[1] >= 3][:15])
    texty = [s for s in stats if s not in scanned]
    for s in random.sample(texty, min(4, len(texty))):
        d = fitz.open(s[0])
        print(f"\n### {s[0].name} pages={s[1]} chars/page={s[2]}")
        for i, p in enumerate(d):
            if i > 1: break
            print(f"--- page {i+1} (masked, first 35 lines) ---")
            for l in p.get_text().splitlines()[:35]: print("| " + mask(l))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exports", required=True)
    ap.add_argument("--company", default=None)
    a = ap.parse_args()
    ex = Path(a.exports); co = Path(a.company) if a.company else None
    collect_sensitive(ex, co)
    print(f"Masking {len(SENSITIVE)} known personal values + regex patterns. CHECK THIS REPORT BY EYE BEFORE SHARING.")
    h("FILE TREE")
    for p in sorted(ex.rglob("*")):
        if p.is_file() and p.suffix.lower() not in (".eml", ".pdf"):
            print(f"{p.relative_to(ex)}  {p.stat().st_size} bytes")
    for sub in sorted({p.parent for p in ex.rglob("*") if p.is_file()}):
        n = Counter(p.suffix.lower() for p in sub.iterdir() if p.is_file())
        print(f"[dir] {sub.relative_to(ex) if sub != ex else '.'}: {dict(n)}")
    for name in ("LEGACY_JOB_LIST.txt", "LEGACY_CONTAINER_LIST.csv", "LEGACY_CHARGES.csv"):
        p = ex / name
        if p.exists(): h(name); show_text(p)
    for name in ("SE16_PTYMST.txt", "SE16_CUSREF.txt", "SE16_PRMMST.txt"):
        p = ex / name
        if p.exists(): h(name); show_se16(p)
    for p in sorted(ex.glob("REF_*.csv")):
        h(p.name); show_text(p, n=60)
    for p in sorted(ex.glob("*.xlsx")):
        h(p.name); show_xlsx(p)
    if (ex / "emails").exists():
        h("emails/"); show_emails(ex / "emails")
    if (ex / "documents").exists():
        h("documents/"); show_pdfs(ex / "documents")

if __name__ == "__main__":
    main()
