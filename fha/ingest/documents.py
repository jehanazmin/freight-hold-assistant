"""PDF documents: text PDFs, scanned PDFs (OCR, rotation, poor quality), bundles, ID-card detection,
field extraction for mismatch checks.

Files are treated as untrusted: opened read-only with PyMuPDF, size/page limits, no scripts executed,
no images ever sent to a model (only locally OCR'd, then masked, text).
"""
import hashlib
import io
import json
import re

import numpy as np
import pymupdf
from PIL import Image, ImageFilter, ImageOps

from ..config import DATA_DIR, OCR_DPI, OCR_LANG, TESSERACT_CMD
from ..normalize import RX_INVNO, find_bls, find_containers, find_jobs, parse_number

MAX_BYTES = 25 * 1024 * 1024
MAX_PAGES = 30
OCR_CACHE = DATA_DIR / "ocr_cache"
OCR_CACHE.mkdir(parents=True, exist_ok=True)

try:
    import pytesseract
    if TESSERACT_CMD:
        pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD
except ImportError:  # pragma: no cover
    pytesseract = None

# ---------------- classification (scored, tolerant of OCR errors) ----------------
OCR_VERSION = "v2"   # bump to force re-OCR (cache key)
SIGS = {   # regexes on UPPER-case text with spaces/punctuation removed (keep '/')
    "BL": [r"BILLOFLAD", r"NONNEGOTIABLE", r"SHIPPERSLOAD", r"SAIDTOCONTAIN", r"PORTOFLOADING", r"NOTIFYPARTY",
           r"FREIGHTTERMS", r"SIGNEDFORTHECARRIER"],
    "INV": [r"COMMERCIALINV", r"INCOTERM", r"SELLER", r"UNITUSD", r"AMOUNTUSD", r"COUNTRYOFORIGIN", r"PAYMENTT/T"],
    "PL": [r"PACKINGLIST", r"NETKG", r"GROSSKG", r"INVOICEREF", r"CARTONS.{0,6}NET"],
    "K1": [r"FORMK[1IL]\b|FORMK[1IL]C", r"K[1IL]/\d\d/", r"IMPORTER", r"DUTY/?TAX", r"DECLARANT", r"CUSTOMSPORTAL"],
    "K2": [r"FORMK2", r"K2/\d\d/", r"EXPORTER", r"DECLARANT", r"CUSTOMSPORTAL"],
    "DO": [r"DELIVERYORDER", r"D/?ONO", r"DELIVERTO", r"HAULIER", r"DRIVER"],
    "PERMIT": [r"PERMITAPPLICATION", r"APPLICATIONNO", r"APPLICANT", r"APPROVALLETTER", r"CERTIFICATE", r"PERMIT/"],
    "NOTICE": [r"NOTICE", r"NOTIS", r"EXAMINATION", r"PEMERIKSAAN", r"QUERY"],
}
HEADLINE = {"BL": r"BILLOFLAD", "INV": r"COMMERCIALINV", "PL": r"PACKINGLIST", "K1": r"FORMK[1IL]",
            "K2": r"FORMK2", "DO": r"DELIVERYORDER", "PERMIT": r"PERMITAPPLICATION|APPROVAL|LICEN[CS]E|CERTIFICATE"}
ID_WORDS = [r"MYKAD", r"KADPENGENALAN", r"PENGENALAN", r"IDENTITYCARD", r"WARGANEGARA", r"LELAKI", r"PEREMPUAN",
            r"MALAYSIA", r"IDENTITI", r"ALAMAT"]
FILENAME_TYPES = [(r"^BL_", "BL"), (r"^INV_", "INV"), (r"^PL_", "PL"), (r"^K1_", "K1"), (r"^K2_", "K2"),
                  (r"^PERMIT_", "PERMIT"), (r"^DO_", "DO")]
RX_IC_SHAPE = re.compile(r"\d{6}\s?[-–~]\s?\d{2}\s?[-–~]\s?\d{4}")


def _squash(text):
    return re.sub(r"[^A-Z0-9/]", "", (text or "").upper())


def classify(text, filename=""):
    for rx, t in FILENAME_TYPES:            # text PDFs from the system have reliable names
        if re.search(rx, filename):
            return t
    sq = _squash(text)
    id_score = sum(1 for w in ID_WORDS if re.search(w, sq))
    if id_score >= 2 or (id_score >= 1 and RX_IC_SHAPE.search(text or "") and len(sq) < 800):
        return "ID_CARD"
    head = sq[:250]
    scores = {}
    for t, sigs in SIGS.items():
        sc = sum(2 for rx in sigs if re.search(rx, sq))
        if re.search(HEADLINE.get(t, "$^"), head):
            sc += 5
        scores[t] = sc
    if scores["K1"] and scores["K2"]:       # shared signals: decide on K1/K2 specific ones
        k1 = bool(re.search(r"FORMK[1IL]|K[1IL]/\d\d/|IMPORTER", sq))
        k2 = bool(re.search(r"FORMK2|K2/\d\d/|EXPORTER", sq))
        scores["K2" if k1 and not k2 else "K1" if k2 and not k1 else "_"] = 0
    best = max(scores, key=scores.get)
    return best if scores[best] >= 4 else "OTHER"


# ---------------- OCR ----------------
def _page_image(page):
    """Native scan image when the page is a single image (best quality), else render."""
    img = None
    imgs = page.get_images(full=True)
    if len(imgs) == 1:
        try:
            pix = pymupdf.Pixmap(page.parent, imgs[0][0])
            if pix.alpha or pix.n > 3:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            img = Image.open(io.BytesIO(pix.tobytes("png")))
        except Exception:
            img = None
    if img is None:
        pix = page.get_pixmap(dpi=OCR_DPI)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
    g = ImageOps.grayscale(img)
    if g.width < 2000:                       # tesseract likes ~30px text height
        f = 2400 / g.width
        g = g.resize((int(g.width * f), int(g.height * f)), Image.LANCZOS)
    if page.rotation:
        g = g.rotate(-page.rotation, expand=True, fillcolor=255)
    return g


def _deskew(g):
    """Small-angle deskew by maximising the variance of row ink (projection profile)."""
    small = g.resize((g.width // 4, g.height // 4))
    ink = Image.fromarray(((np.array(small) < 140) * 255).astype("uint8"))
    best, best_a = -1, 0.0
    for a in np.arange(-6, 6.5, 0.5):
        prof = np.array(ink.rotate(float(a), fillcolor=0)).sum(axis=1)
        v = float(np.var(prof))
        if v > best:
            best, best_a = v, float(a)
    return (g.rotate(best_a, expand=True, fillcolor=255), best_a) if abs(best_a) >= 0.5 else (g, 0.0)


def _ocr(img, psm=6):
    d = pytesseract.image_to_data(img, lang=OCR_LANG, config=f"--psm {psm}", output_type=pytesseract.Output.DICT)
    lines, confs = {}, []
    for i, w in enumerate(d["text"]):
        if not w.strip():
            continue
        lines.setdefault((d["block_num"][i], d["par_num"][i], d["line_num"][i]), []).append(w)
        c = float(d["conf"][i])
        if c >= 0 and len(w) >= 3 and re.search(r"[A-Za-z0-9]", w):
            confs.append(c)
    text = "\n".join(" ".join(v) for v in lines.values())
    conf = sum(confs) / len(confs) if confs else 0.0
    q = conf * min(1.0, len(confs) / 12)
    return text, q


def _clean(g):
    g = ImageOps.autocontrast(g, cutoff=1)
    return g.filter(ImageFilter.MedianFilter(3))


def _binarize(g):
    return g.point(lambda p: 255 if p > 160 else 0)


def ocr_page(page):
    """(text, info). Rotation: OSD then brute force; skew: projection profile; noise: median + threshold."""
    g = _clean(_page_image(page))
    info = {"rotation": 0, "skew": 0.0}
    try:
        osd = pytesseract.image_to_osd(g, config="--psm 0 -c min_characters_to_try=5")
        rot = int(re.search(r"Rotate: (\d+)", osd).group(1))
        if rot:
            g = g.rotate(-rot, expand=True, fillcolor=255)
            info["rotation"] = rot
    except Exception:
        pass
    g, info["skew"] = _deskew(g)
    text, q = _ocr(g, 6)
    if q < 60:
        cands = [(q, text, info["rotation"], "psm6")]
        t2, q2 = _ocr(g, 4)
        cands.append((q2, t2, info["rotation"], "psm4"))
        b = _binarize(g)
        t3, q3 = _ocr(b, 6)
        cands.append((q3, t3, info["rotation"], "bin"))
        if max(c[0] for c in cands) < 40:        # maybe upside-down / sideways and OSD failed
            for ang in (90, 180, 270):
                r = g.rotate(-ang, expand=True, fillcolor=255)
                t4, q4 = _ocr(r, 6)
                cands.append((q4, t4, (info["rotation"] + ang) % 360, f"rot{ang}"))
                if q4 >= 60:
                    break
        q, text, info["rotation"], info["method"] = max(cands, key=lambda c: c[0])
    info["quality"] = round(q, 1)
    return text, info


# ---------------- extraction ----------------
def read_pdf(path):
    """-> (pages, cache path). Page dict = {page, text, source, info}. OCR cached by file hash + OCR version."""
    data = path.read_bytes()
    if len(data) > MAX_BYTES:
        raise ValueError("file too large")
    h = hashlib.sha256(data + OCR_VERSION.encode()).hexdigest()[:20]
    cache = OCR_CACHE / f"{h}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8")), cache
    doc = pymupdf.open(stream=data, filetype="pdf")
    if doc.needs_pass or doc.page_count > MAX_PAGES:
        raise ValueError("encrypted or too many pages")
    pages = []
    for i, p in enumerate(doc):
        t = p.get_text()
        if len(t.strip()) >= 50:
            pages.append({"page": i + 1, "text": t, "source": "text", "info": {}})
        elif pytesseract:
            t, info = ocr_page(p)
            pages.append({"page": i + 1, "text": t, "source": "ocr", "info": info})
        else:
            pages.append({"page": i + 1, "text": "", "source": "none", "info": {"error": "no OCR"}})
    cache.write_text(json.dumps(pages), encoding="utf-8")
    return pages, cache


def scrub_cache(cache, page_types):
    """Withheld pages (ID cards, unreadable): delete their OCR text from the cache (data minimisation)."""
    pages = json.loads(cache.read_text(encoding="utf-8"))
    for p in pages:
        if p["page"] in page_types:
            p["text"] = ""
            p["info"]["withheld"] = page_types[p["page"]]
    cache.write_text(json.dumps(pages), encoding="utf-8")


UNREADABLE_Q = 45


def split_bundle(path, pages):
    """Each page of a scanned bundle is its own document unless it says it continues ('Page 2 of 3')."""
    docs = []
    for p in pages:
        w = p["info"].get("withheld")
        t = (w if isinstance(w, str) else "ID_CARD") if w else classify(p["text"], path.name)
        if not w and p["source"] == "ocr" and t not in ("K1", "K2", "PERMIT") and RX_IC_SHAPE.search(p["text"] or ""):
            t = "ID_CARD"            # an IC number on a scanned page: treat the page as an identity document
        if not w and p["source"] in ("ocr", "none") and t == "OTHER" and p["info"].get("quality", 0) < UNREADABLE_Q:
            t = "UNREADABLE"         # could be an ID card / signature page: withheld, human review only
        cont = docs and re.search(r"(?i)page\s*[2-9]\s*(of|/)|continued|sambungan", p["text"] or "") \
            and t in ("OTHER", docs[-1]["doc_type"]) and docs[-1]["doc_type"] not in ("ID_CARD", "UNREADABLE")
        if cont:
            docs[-1]["pages"].append(p)
        else:
            docs.append({"doc_type": t, "pages": [p]})
    out = []
    for n, d in enumerate(docs, 1):
        pf, pt = d["pages"][0]["page"], d["pages"][-1]["page"]
        out.append({"doc_id": path.stem if len(docs) == 1 else f"{path.stem}#{n}", "file": path.name,
                    "page_from": pf, "page_to": pt, "doc_type": d["doc_type"],
                    "source": "+".join(sorted({p["source"] for p in d["pages"]})),
                    "text": "\n".join(p["text"] for p in d["pages"]),
                    "quality": min((p["info"].get("quality", 100) for p in d["pages"]), default=100),
                    "rotation": max((p["info"].get("rotation", 0) for p in d["pages"]), default=0)})
    return out


# ---------------- label/value field extraction (works on text PDFs and OCR text) ----------------
LABELS = {
    "bl_no": ["B/L NO", "BL NO", "BILL OF LADING NO"],
    "vessel": ["VESSEL / VOYAGE", "VESSEL/VOYAGE", "VESSEL", "VESSEL / B/L"],
    "shipper": ["SHIPPER"], "consignee": ["CONSIGNEE"], "notify": ["NOTIFY PARTY"],
    "seller": ["SELLER", "EXPORTER/SELLER"], "buyer": ["BUYER", "IMPORTER/BUYER", "SOLD TO"],
    "importer": ["IMPORTER"], "exporter": ["EXPORTER"],
    "containers": ["CONTAINER / SEAL", "CONTAINERS", "CONTAINER NO", "CONTAINER", "CONTAINER(S)"],
    "packages": ["PACKAGES", "NO OF PACKAGES", "TOTAL PACKAGES", "CARTONS"],
    "gross_weight": ["GROSS WEIGHT", "TOTAL GROSS WEIGHT", "G.W.", "GROSS WT"],
    "net_weight": ["NET WEIGHT", "TOTAL NET WEIGHT"],
    "quantity": ["QUANTITY", "TOTAL QUANTITY", "QTY"],
    "invoice_no": ["INVOICE NO", "INVOICE NUMBER", "INV NO", "INVOICE REF"],
    "applicant": ["APPLICANT"], "deliver_to": ["DELIVER TO"], "do_no": ["D/O NO", "DO NO"],
    "decl_no": ["DECLARATION NO"], "hs_code": ["HS CODE"], "description": ["DESCRIPTION", "DESCRIPTION OF GOODS"],
    "value": ["VALUE (CIF MYR)", "VALUE (FOB MYR)", "VALUE"], "status": ["STATUS"], "date": ["DATE", "DATE OF ISSUE"],
    "submitted": ["SUBMITTED"], "goods": ["GOODS"],
    "permit_no": ["PERMIT NO", "APPROVAL NO", "LICENCE NO", "CERTIFICATE NO", "PERMIT / APPLICATION NO", "APPLICATION NO"],
}
_LABEL_LOOKUP = {re.sub(r"[^A-Z]", "", l): f for f, ls in LABELS.items() for l in ls}
_LABELS_LONGEST = sorted(_LABEL_LOOKUP, key=len, reverse=True)


def extract_fields(text):
    """Label line followed by value lines; also 'Label: value' on one line."""
    fields = {}
    cur = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z /().]{2,40}?)\s*[:]\s*(.+)$", line)
        key = re.sub(r"[^A-Z]", "", line.upper())
        lab = key if key in _LABEL_LOOKUP else next(
            (k for k in _LABELS_LONGEST if key.startswith(k) and len(key) - len(k) <= 8 and len(k) >= 5), None)
        if lab and len(line) <= 60 and not re.search(r"\d{4,}", line):
            cur = _LABEL_LOOKUP[lab]
            fields.setdefault(cur, [])
            continue
        if m and re.sub(r"[^A-Z]", "", m[1].upper()) in _LABEL_LOOKUP:
            f = _LABEL_LOOKUP[re.sub(r"[^A-Z]", "", m[1].upper())]
            fields.setdefault(f, []).append(m[2].strip())
            cur = None
            continue
        if re.match(r"(?i)description of goods\s*:", line):
            fields.setdefault("description", []).append(line.split(":", 1)[1].strip())
            continue
        if cur:
            fields[cur].append(line)
            if cur in ("bl_no", "invoice_no", "decl_no", "hs_code", "quantity", "gross_weight", "packages",
                       "value", "status", "date", "submitted", "net_weight", "vessel", "permit_no"):
                cur = None
    return fields


def invoice_quantity(text):
    """Sum of line quantities in an invoice / packing list table (Description, Qty, ... rows)."""
    lines = [l.strip() for l in (text or "").splitlines()]
    qty, in_table = 0, False
    for i, l in enumerate(lines):
        if re.match(r"(?i)^(qty|quantity)$", l):
            in_table = True
            continue
        if in_table and re.match(r"(?i)^(total|country|payment)", l):
            break
        if in_table and re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", l) and i > 0 and re.search(r"[A-Za-z]", lines[i - 1]):
            qty += int(l.replace(",", ""))
    return qty or None


def _num(rx, text, flags=re.I):
    m = re.search(rx, text or "", flags)
    v = parse_number(m.group(1)) if m else None
    return abs(v) if v is not None else None


def summarise_fields(doc_type, text):
    """Normalised comparison fields (numbers, references). Party roles are taken later from the MASKED text."""
    t = text or ""
    f = extract_fields(t)
    first = lambda k: (f.get(k) or [None])[0]
    out = {
        "bl_no": (find_bls(" ".join(f.get("bl_no", []) + f.get("vessel", []))) or find_bls(t) or [None])[0],
        "invoice_no": (RX_INVNO.findall(t.replace("El-", "EI-").replace("Sl-", "SI-")) or [None])[0],
        "vessel": None, "containers": find_containers(" ".join(f.get("containers", []))) or find_containers(t),
        "packages": None, "gross_weight": None, "net_weight": None, "quantity": None,
        "hs_code": None, "description": None, "status": None,
    }
    m = re.search(r"\b((?:PELICAN|ORCHID|TANJUNG|MERIDIAN)\s+[A-Z]+)\s*V\.?\s*(\d{2}[NSEWnsew])", t)
    if m:
        out["vessel"] = f"{m[1]} V.{m[2].upper()}"
    if out["invoice_no"]:
        out["invoice_no"] = out["invoice_no"].upper()
    # packages / weights
    out["packages"] = parse_number(first("packages")) or \
        _num(r"(\d[\d,]*)\s*(?:CARTONS|PACKAGES|PALLETS|CTNS|PKGS|BAGS|DRUMS|CASES|ROLLS|BUNDLES|CRATES)\b", t)
    out["gross_weight"] = abs(parse_number(first("gross_weight")) or 0) or None
    if doc_type == "PL":     # "TOTAL: 577 cartons   Net 21,137.9 kg   Gross 23,175.1 kg"
        out["gross_weight"] = _num(r"gross\s*([\d,]+\.?\d*)\s*kg", t) or out["gross_weight"]
        out["net_weight"] = _num(r"net\s*([\d,]+\.?\d*)\s*kg", t)
        out["packages"] = _num(r"total\W*(\d[\d,]*)\s*cartons", t) or out["packages"]
    if not out["gross_weight"] and doc_type == "BL":
        out["gross_weight"] = _num(r"([\d,]+\.\d+)\s*KGS?\b", t)
    # quantities
    if doc_type in ("K1", "K2"):
        out["quantity"] = parse_number(first("quantity"))
        m = re.search(r"^\s*(\d{8})\s+(.+?)\s+(\d[\d,]*)\s*$", t, re.M)      # OCR row: HS  DESCRIPTION  QTY
        if m:
            out["hs_code"], out["description"] = m[1], m[2].strip()
            out["quantity"] = out["quantity"] or parse_number(m[3])
        out["hs_code"] = out["hs_code"] or (re.sub(r"\D", "", first("hs_code") or "") or None)
        out["description"] = out["description"] or first("description")
        st = re.search(r"STATUS\W+([A-Z /]{3,30})", t)
        out["status"] = st[1].strip() if st else first("status")
    if doc_type == "INV":
        rows = re.findall(r"^(.*[A-Za-z].*?)\s+(\d{1,3}(?:,\d{3})+|\d+)\s+\d+\.\d+\s+[\d,]+\.\d{2}\s*$", t, re.M)
        out["quantity"] = sum(int(q.replace(",", "")) for _, q in rows) if rows else invoice_quantity(t)
    if doc_type == "BL":
        d = re.search(r"(?i)description of goods\s*:\s*(.+)", t)
        out["description"] = d[1].strip() if d else first("description")
    if doc_type == "PERMIT":
        st = re.search(r"(?i)status\s*:?\s*([A-Z ]{3,20})", t)
        out["status"] = st[1].strip() if st else None
        g = re.search(r"(?i)goods\s*:\s*(.+?)(?:\s+HS\s*(\d{8}))?$", t, re.M)
        if g:
            out["description"], out["hs_code"] = g[1].strip(), g[2]
        pn = re.search(r"\bPRM\d{5,7}\b", t)
        out["permit_no"] = pn[0] if pn else None
    if doc_type == "DO":
        out["do_no"] = (re.findall(r"\bDO\d{5,7}\b", t) or [None])[0]
    if doc_type in ("INV", "PL") and not out["description"]:
        d = re.search(r"^(.+?)\s+-\s+type\s+[A-Z]\b", t, re.M)
        out["description"] = d[1].strip() if d else None
    return out


ROLE_LABELS = [("SHIPPER", "shipper"), ("CONSIGNEE", "consignee"), ("NOTIFY", "notify"), ("SELLER", "shipper"),
               ("BUYER", "consignee"), ("IMPORTER", "consignee"), ("EXPORTER", "shipper"),
               ("APPLICANT", "applicant"), ("DELIVER TO", "consignee")]
RX_PARTY_TOK = re.compile(r"\[PARTY_(P\d+)\]")


def party_roles(masked_text):
    """Party ids by role, from MASKED text. Handles 'LABEL\\nvalue' and two-column OCR rows
    ('SELLER BUYER' followed by '[PARTY_A] [PARTY_B]')."""
    lines = [l for l in (masked_text or "").splitlines() if l.strip()]
    roles = {}
    for i, l in enumerate(lines):
        up = l.upper()
        if RX_PARTY_TOK.search(l) and not any(lab in up for lab, _ in ROLE_LABELS):
            continue
        found = sorted((up.find(lab), role) for lab, role in ROLE_LABELS
                       if re.search(r"(?<![A-Z])" + lab + r"(?![A-Z])", up))
        if not found or len(l) > 80:
            continue
        for nxt in lines[i + 1:i + 4]:
            toks = RX_PARTY_TOK.findall(nxt)
            if toks:
                if len(found) == 1:
                    roles.setdefault(found[0][1], toks[0])
                else:
                    for (_, role), tok in zip(found, toks):
                        roles.setdefault(role, tok)
                break
    return roles


def refs(text, filename=""):
    t = f"{filename} {text}"
    return {"jobs": find_jobs(t), "bls": find_bls(t), "containers": find_containers(t),
            "invoices": sorted({x.upper() for x in RX_INVNO.findall(t)})}
