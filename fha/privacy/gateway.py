"""Privacy gateway: everything passes through mask() before it is stored in masked.db,
embedded, logged or sent to a model. LeakScanner is the last check before any model call.

Layers (applied in this order):
 1. Pattern rules  - IC / passport numbers, emails, phone numbers, bank accounts.
 2. Dictionary     - every known party, contact, staff member, address, phone, email
                     (from the party master, Telegram contacts, tracker PIC column, email headers).
                     Companies -> [PARTY_P1001] (stable, lets code link records without names);
                     people -> [PERSON_nnn] / [STAFF_nnn]; each part of a person's name is masked too.
 3. Heuristics     - titles (Encik, Puan, Mr...), bin/binti/a/l names, greetings ("Hi <name>,"),
                     labelled fields (Attn:, Contact, Signed for...:), signature blocks, address lines.
Over-masking is accepted; under-masking is the failure we test for.
"""
import re

from .vault import Vault

try:
    from rapidfuzz import fuzz, process
except ImportError:  # pragma: no cover
    fuzz = process = None

NAME_STOP = {"bin", "binti", "bt", "bte", "a/l", "a/p", "al", "ap", "anak", "sdn", "bhd", "enterprise",
             "trading", "company", "co", "ltd", "the", "and", "of", "mr", "mrs", "ms", "dr", "encik", "puan",
             "en", "pn", "cik", "tuan", "dato", "datuk", "datin", "haji", "hajjah", "hj"}
CO_SUFFIX = r"(?:sdn\.?\s*bhd\.?|sdn\.?\s*b\w*|sd\w*|s\b|bhd\.?|b\b|enterpri\w*|ent\b\.?|co\.?,?\s*ltd\.?|ltd\.?|"\
            r"pte\.?\s*ltd\.?|gmbh|trading|plc|inc\.?|llc|corp\.?|limited)"
GREETING_EXCLUDE = {"team", "sir", "madam", "all", "customer", "customers", "there", "everyone", "kastam", "valued",
                    "colleague", "colleagues", "partner", "partners", "shipper", "shippers", "consignee", "boss", "bro",
                    "tuan/puan", "sir/madam", "good", "ops", "operations", "finance", "pihak"}

COMMON_WORDS = GREETING_EXCLUDE | {"shipping", "line", "carrier", "customs", "agency", "terminal", "port", "marine",
                                   "container", "logistics", "transport", "haulage", "depot", "sdn", "bhd", "the",
                                   "for", "and", "signature", "driver", "vehicle", "ic", "tel", "fax", "email", "date",
                                   "declarant", "importer", "exporter", "licensed", "agent", "consignee", "notify",
                                   "seller", "buyer", "applicant", "description", "station", "submitted", "status",
                                   "approved", "released", "received", "jun", "jul", "aug", "sep", "oct", "nov",
                                   "dec", "jan", "feb", "mar", "apr", "may", "communication", "protection", "data",
                                   "terms", "demurrage", "detention", "policy", "procedure", "operations", "supervisor",
                                   "manager", "executive", "officer", "sales", "import", "export", "valued"}
RX_IC = re.compile(r"(?<![\w/])\d{6}\s?[-–]\s?\d{2}\s?[-–]\s?\d{4}(?!\w)|(?<![\w/])\d{12}(?!\w)")
RX_PASSPORT = re.compile(r"\b[A-Z]\d{8}\b")
RX_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
RX_PHONES = [
    re.compile(r"(?<![\w])\+\d{1,3}[\s-]?\(?\d{1,4}\)?(?:[\s-]?\d{2,4}){2,4}(?![\w])"),   # +60 12-345 7531, +86 ...
    re.compile(r"(?<![\w.,])0\d{1,2}[\s-]\d{3,4}[\s-]?\d{4}(?![\w])"),                     # 012-345 1234, 03-3456 1234
    re.compile(r"(?<![\w.,])01\d{8,9}(?![\w])"),                                           # 0125551234
]
RX_PHONE_FRAG = re.compile(r"(?<![\w.,])(?:\+?60[ ]?)?0?1\d[ -]?5{2,3}[ -]?\d{0,4}\]?|(?<![\w.,])-?5{3}[ ]?\d{3,4}(?![\w])")
RX_NOTE = re.compile(r"(?i)\b(pls|please|call|hubungi|tel|hp|h/p|whatsapp|wa|telefon|ring)\b")
RX_BANK = re.compile(r"(?i)(bank\s*a/?c|account\s*(?:no\.?|number)|akaun(?:\s*bank)?|iban|a/c\s*no\.?)\s*[:#.]?\s*[A-Z]{0,4}[\d][\d\s-]{5,}\d")
RX_TITLE = re.compile(r"\b(?i:mr|mrs|ms|miss|dr|encik|en|puan|pn|cik|tuan|dato'?|datuk|datin|haji|hj|madam)\.?\s+"
                      r"([A-Z][A-Za-z'’-]+(?:\s+(?:binti|bin|bte|bt|a/l|a/p|[A-Z][A-Za-z'’-]+)\b){0,4})")
RX_BIN = re.compile(r"\b[A-Z][A-Za-z'’-]+(?:\s+[A-Z][A-Za-z'’-]+){0,3}\s+(?:binti|bin|bte|bt|a/l|a/p)\s+[A-Z][A-Za-z'’-]+(?:\s+[A-Z][A-Za-z'’-]+){0,2}")
RX_GREET = re.compile(r"(?m)^(\s*(?i:hi|hello|hai|dear|salam|assalamualaikum|good morning|good afternoon|good evening)\s+)"
                      r"((?!\[)[A-Z][A-Za-z'’-]*(?:\s+(?!\[)[A-Z][A-Za-z'’-]*){0,3})(\s*[,!:])")
RX_LABEL = re.compile(r"(?im)^([^\w\[\n]*(?:attn|attention|contact(?: person)?|pic|handler|prepared by|approved by|checked by|"
                      r"received by|issued by|authorised by|authorized by|signed for [^:\n]{0,40}(?=:)|signed|signature|"
                      r"name|nama|diterima oleh|disediakan oleh|tandatangan|cop dan tandatangan|customer contact|"
                      r"cust contact|driver(?: signature| name)?|pemandu|collected by|vehicle(?: no\.?)?|lorry(?: no\.?)?|"
                      r"no\.? kenderaan|witness|saksi)\s*[:\-]?\s+)(?!\[)(\S.*?)(?=\s{2,}|\s+[A-Z][A-Za-z]{1,15}:\s|$)")
RX_VEHICLE = re.compile(r"(?i)\b(vehicle|lorry|truck|prime mover|no\.? kenderaan)(\s*(?:no\.?)?\s*[:\-]?\s*)[A-Z]{1,3}[ ]?\d{1,4}(?:[ ]?[A-Z])?\b")
RX_CLOSING = re.compile(r"(?i)^\s*(best regards|regards|kind regards|warm regards|thanks(?: and regards| & regards)?|"
                        r"thank you|terima kasih|sincerely|yours (?:faithfully|sincerely)|cheers|salam hormat|wassalam)"
                        r"\s*[,.!]?\s*$")
RX_ADDR_LINE = re.compile(r"(?im)^.*(?:\b(?:jalan|jln|lorong|lrg|taman|tmn|persiaran|lebuh|kampung|kg\.|"
                          r"lot\s*\d|no\.?\s*\d+[a-z]?,|road|street|str\.|strasse|district|province|industrial park|"
                          r"(?:building|block|blok|floor|level|tingkat)\s*[0-9A-Z]{1,3}\b|\d+(?:st|nd|rd|th)\s+floor|unit\s+\d|suite)\b|\b\d{5}\s+[A-Z][a-zA-Z]+(?:\s|,|$)).*$")
TOKEN = re.compile(r"\[[A-Z]+_[A-Z0-9_]+\]")


def phone_key(v):
    """Same phone in any format -> same token: '+60 12-345 7531' == '012-345 7531'."""
    d = re.sub(r"\D", "", v)
    if d.startswith("60"):
        d = d[2:]
    return d.lstrip("0")


def _flex(words):
    return r"[\s.,&'’-]+".join(re.escape(w) for w in words)


class Masker:
    def __init__(self, vault: Vault | None = None):
        self.vault = vault or Vault()
        self.entities = []      # (compiled regex, token, kind) - applied longest first
        self._seen = set()
        self._dirty = True
        self._learned = set()
        self.fuzzy = {}         # LETTERSONLY name -> token, for OCR text with recognition errors
        self.protected = set()  # business words that must never be treated as a name part (vessels, carriers...)

    def protect(self, words):
        for w in words:
            for x in re.findall(r"[A-Za-z]{3,}", w or ""):
                self.protected.add(x.lower())

    @classmethod
    def from_vault(cls, vault: Vault | None = None):
        """Rebuild the full dictionary from the vault (used by the app, RAG indexer and Telegram intake)."""
        m = cls(vault)
        for tok, kind, value in m.vault.all_values():
            if kind == "PARTY":
                pm = re.match(r"\[PARTY_(P\d+)\]", tok)
                if pm:
                    m.add_party(pm.group(1), value)
            elif kind in ("PERSON", "STAFF"):
                if len(value.split()) <= 6:
                    m.add_person(value, kind, token=tok)
            elif kind in ("ADDR", "EMAIL", "IDNO", "REGNO", "BANKACC"):
                m.add_literal(kind, value, token=tok)
        return m

    # ----- dictionary building -----
    def _add(self, pattern, token, kind, flags=re.I):
        key = (pattern, token)
        if key in self._seen:
            return
        self._seen.add(key)
        self.entities.append((re.compile(pattern, flags), token, kind, len(pattern)))
        self._dirty = True

    def add_party(self, party_id, name):
        """Companies (and sole proprietors named after a person) -> [PARTY_Pxxxx]."""
        tok = self.vault.token_for("PARTY", name, preferred=f"[PARTY_{party_id}]")
        self._fuzzy(name, tok)
        words = [w for w in re.split(r"[\s.,]+", name.strip()) if w]
        core = list(words)
        while core and re.fullmatch(r"(?i)sdn|bhd|enterprise|ent|co|ltd|pte|gmbh|trading|plc|inc|llc|corp|limited|"
                                    r"\(m\)|m", core[-1]):
            core.pop()
        if not core:
            core = words
        self._add(r"(?<![\w])" + _flex(core) + r"(?:[\s.,]+" + CO_SUFFIX + r")?(?![\w])", tok, "PARTY")
        if len(core) >= 3 and len(" ".join(core[:2])) >= 10:      # truncated listings
            self._add(r"(?<![\w])" + _flex(core[:2]) + r"(?![\w])", tok, "PARTY")
        return tok

    def add_person(self, name, kind="PERSON", token=None):
        name = re.sub(r"\s+", " ", (name or "").strip())
        if len(name) < 3 or TOKEN.fullmatch(name):
            return None
        words_l = [w.lower().strip(".,()") for w in name.split(" ")]
        if all(w in COMMON_WORDS or w in self.protected or w in NAME_STOP for w in words_l):
            return None          # e.g. "Valued Customer", "Carrier" - not a person
        tok = token or self.vault.token_for(kind, name)
        if token:
            self.vault.add_alias(kind, name, token)
        words = name.split(" ")
        self._fuzzy(name, tok)
        self._add(r"(?<![\w])" + _flex(words) + r"(?![\w])", tok, kind)
        for w in words:
            wl = w.lower().strip(".,")
            if len(wl) >= 3 and wl not in NAME_STOP and wl not in self.protected and wl not in COMMON_WORDS \
                    and w[:1].isalpha():
                # name parts: case-sensitive (Title case or UPPER) to avoid masking ordinary words
                part = re.escape(w.strip(".,"))
                self._add(r"(?<![\w\[])(?:" + part + "|" + part.upper() + "|" + part.capitalize() + r")(?![\w\]])",
                          tok, kind + "_PART", flags=0)
        return tok

    def _fuzzy(self, name, tok):
        key = re.sub(r"[^A-Z]", "", name.upper())
        if len(key) >= 8:
            self.fuzzy[key] = tok

    def mask_ocr(self, text: str) -> str:
        """mask() plus fuzzy line matching, because OCR turns 'KOPI HIJAU' into 'KOPLHAU',
        plus redaction of handwritten notes ("pls call ... 012-55..") which OCR splits across lines."""
        t = self.mask(text)
        t = RX_PHONE_FRAG.sub("[PHONE_FRAGMENT]", t)
        lines, red = t.split("\n"), 0
        for i, l in enumerate(lines):
            if red:
                if l.strip():
                    lines[i] = "[NOTE REDACTED]"
                    red -= 1
                continue
            if re.search(r"(?i)\b(pls|please)\s+call\b|\bcall\s+(me|pls)\b|\bhubungi\b", l) or \
                    (RX_NOTE.search(l) and re.search(r"\d|\[(PERSON|PHONE|STAFF)", l)):
                lines[i] = "[NOTE REDACTED]"
                red = 2
                continue
            if re.search(r"(?i)\b(contact|attn|attention|signed|signature|driver)\b", l):
                # OCR merges columns, so a name can sit mid-line: keep only tokens and references
                keep = TOKEN.findall(l) + re.findall(r"\b[A-Z]{4}\d{7,8}\b|\b(?:IM|EX)\d{6}\b", l)
                label = re.search(r"(?i)\b(contact|attn|attention|signed[^:]*|signature|driver)\b", l).group(0)
                lines[i] = f"{label}: " + " ".join(keep) if keep else f"{label}: [REDACTED]"
        t = "\n".join(lines)
        if not process or not self.fuzzy:
            return t
        keys = list(self.fuzzy)
        out = []
        for line in t.split("\n"):
            letters = re.sub(r"[^A-Z]", "", TOKEN.sub("", line).upper())
            if len(letters) >= 6:
                hit = process.extractOne(letters, keys, scorer=fuzz.ratio, score_cutoff=80) or \
                    process.extractOne(letters, keys, scorer=fuzz.partial_ratio, score_cutoff=90)
                if hit and len(hit[0]) >= 0.5 * len(letters) or (hit and hit[1] >= 95 and len(hit[0]) >= 10):
                    keep = " ".join(TOKEN.findall(line))
                    line = (self.fuzzy[hit[0]] + " " + keep).strip()
            out.append(line)
        return "\n".join(out)

    def add_literal(self, kind, value, token=None):
        value = (value or "").strip()
        if len(value) < 4:
            return None
        if kind == "PHONE":     # phone patterns are caught by RX_PHONES and normalised to the same key
            return token or self.vault.token_for(kind, phone_key(value))
        if kind == "IDNO":
            value = re.sub(r"\D", "", value)
        tok = token or self.vault.token_for(kind, value)
        flex = r"[\s-]*".join(re.escape(c) for c in value) if kind == "IDNO" \
            else _flex(value.split())
        self._add(r"(?<![\w])" + flex + r"(?![\w])", tok, kind)
        if kind == "ADDR":       # addresses are often split over lines or reordered: mask the parts too
            parts = [p.strip() for p in re.split(r",", value) if len(p.strip()) >= 6]
            for part in parts:
                if re.search(r"(?i)\d|jalan|jln|lorong|taman|road|street|building|district|lot", part) or \
                        re.match(r"\d{5}\s", part):
                    self._add(r"(?<![\w])" + _flex(part.split()) + r"(?![\w])", tok, "ADDR")
        return tok

    def _sorted(self):
        if self._dirty:
            # full entities before name parts, longer patterns first
            self.entities.sort(key=lambda e: (e[2].endswith("_PART"), -e[3]))
            self._dirty = False
        return self.entities

    # ----- masking -----
    def _tok(self, kind, value):
        tok = self.vault.token_for(kind, value.strip())
        if kind == "PERSON":
            # learn names found by heuristics so later texts (and OCR copies) are masked too
            m = re.match(r"[A-Z][A-Za-z'’-]+(?:\s+(?:binti|bin|a/l|a/p|[A-Z][A-Za-z'’-]+)){1,5}", value.strip())
            if m and len(m.group(0).split()) <= 5 and (m.group(0), tok) not in self._learned and \
                    not any(w.lower() in self.protected or w.lower() in COMMON_WORDS for w in m.group(0).split()):
                self._learned.add((m.group(0), tok))
                self.add_person(m.group(0), "PERSON", token=tok)
        return tok

    def mask(self, text: str) -> str:
        if not text:
            return text or ""
        t = text
        # 1. patterns
        t = RX_EMAIL.sub(lambda m: self._tok("EMAIL", m.group(0)), t)
        t = RX_BANK.sub(lambda m: self._tok("BANKACC", m.group(0)), t)
        t = RX_IC.sub(lambda m: self._tok("IDNO", re.sub(r"\D", "", m.group(0))), t)
        t = RX_PASSPORT.sub(lambda m: self._tok("IDNO", m.group(0)), t)
        for rx in RX_PHONES:
            t = rx.sub(lambda m: self._tok("PHONE", phone_key(m.group(0))), t)
        # 2. dictionary
        for rx, tok, _, _ in self._sorted():
            t = rx.sub(tok, t)
        # 3. heuristics
        t = RX_TITLE.sub(lambda m: m.group(0)[:m.start(1) - m.start(0)] + self._tok("PERSON", m.group(1)), t)
        t = RX_BIN.sub(lambda m: self._tok("PERSON", m.group(0)), t)
        t = RX_GREET.sub(self._greet, t)
        t = RX_VEHICLE.sub(lambda m: m.group(1) + m.group(2) + "[VEHICLE]", t)
        t = RX_LABEL.sub(lambda m: m.group(1) + self._label_value(m.group(2)), t)
        t = RX_ADDR_LINE.sub(self._addr, t)
        t = self._signatures(t)
        return t

    def _greet(self, m):
        name = m.group(2)
        if any(w.lower() in GREETING_EXCLUDE for w in name.split()):
            return m.group(0)
        return m.group(1) + self._tok("PERSON", name) + m.group(3)

    def _label_value(self, v):
        toks = TOKEN.findall(v)
        rest = TOKEN.sub("", v).strip(" ,;:-()|—")
        first = (re.findall(r"[A-Za-z]+", rest) or [""])[0].lower()
        if ":" in rest or first in self.protected or first in COMMON_WORDS:
            return v
        # labelled person fields: mask the whole value unless it carries a shipment reference
        if not re.search(r"[A-Za-z]{2,}", rest) or re.search(r"\b(IM|EX)\d{6}\b|\b[A-Z]{4}\d{7,8}\b", rest) \
                or re.fullmatch(r"(?i)same as consignee|n/?a|nil|-+|tba", rest):
            return v
        return " ".join([self._tok("PERSON", rest)] + toks)

    def _addr(self, m):
        line = m.group(0)
        if TOKEN.fullmatch(line.strip()) or re.match(r"(?i)\s*(port of|place of|vessel|container|description)", line):
            return line
        return self._tok("ADDR", line.strip())

    def _signatures(self, t):
        lines = t.split("\n")
        out, sig = [], 0
        for l in lines:
            if sig and l.strip():
                out.append("[SIGNATURE]" if not TOKEN.fullmatch(l.strip()) else l)
                sig -= 1
                continue
            if sig and not l.strip() and out and out[-1] == "[SIGNATURE]":
                sig = 0
            out.append(l)
            if RX_CLOSING.match(l):
                sig = 5
        # collapse repeated [SIGNATURE] lines
        res = re.sub(r"(\[SIGNATURE\]\n?)+", "[SIGNATURE]\n", "\n".join(out))
        return res if t.endswith("\n") else res.rstrip("\n")


class LeakScanner:
    """Finds personal data that survived masking. Reports TOKENS/KINDS only, never the value itself."""

    def __init__(self, vault: Vault, masker: Masker | None = None):
        self.checks = []
        seen = set()
        for tok, kind, value in vault.all_values():
            v = re.sub(r"\s+", " ", value).strip()
            if kind in ("PHONE", "IDNO"):
                digits = re.sub(r"\D", "", v)
                if len(digits) >= 8 and digits not in seen:
                    seen.add(digits)
                    self.checks.append((re.compile(r"\s*[-.]?\s*".join(digits[-8:])), tok, kind))
                continue
            if kind == "ADDR" and not re.search(r"\d", v):
                continue
            if kind in ("PERSON", "STAFF") and (not re.search(r"[A-Za-z]{3,}", v) or all(
                    w.lower() in COMMON_WORDS for w in re.findall(r"[A-Za-z]+", v))):
                continue
            if len(v) >= 4 and v.lower() not in seen:
                seen.add(v.lower())
                self.checks.append((re.compile(r"(?<![\w])" + _flex(v.split()) + r"(?![\w])", re.I), tok, kind))
        if masker:
            for rx, tok, kind, _ in masker.entities:
                if kind.endswith("_PART"):
                    self.checks.append((rx, tok, kind))

    def scan_context(self, text: str):
        """Like scan() but returns a short masked context line for debugging (value replaced by <<KIND>>)."""
        out = []
        if not text:
            return out
        pats = [(RX_IC, "IDNO_PATTERN", None), (RX_EMAIL, "EMAIL_PATTERN", None)] + \
               [(rx, "PHONE_PATTERN", None) for rx in RX_PHONES] + [(rx, kind, tok) for rx, tok, kind in self.checks]
        for rx, kind, tok in pats:
            m = rx.search(text)
            if m:
                a, b = max(0, m.start() - 40), min(len(text), m.end() + 40)
                ctx = (text[a:m.start()] + f"<<{kind}>>" + text[m.end():b]).replace("\n", " | ")
                ctx = RX_IC.sub("<<IDNO>>", RX_EMAIL.sub("<<EMAIL>>", ctx))
                for rx2, _, _ in pats[:2 + len(RX_PHONES)]:
                    ctx = rx2.sub("<<PII>>", ctx)
                for rx2, _, _ in pats:
                    ctx = rx2.sub("<<PII>>", ctx)
                out.append((kind, tok, ctx))
        return out

    def scan(self, text: str):
        findings = []
        if not text:
            return findings
        for rx in (RX_IC,):
            if rx.search(text):
                findings.append(("IDNO_PATTERN", None))
        if RX_EMAIL.search(text):
            findings.append(("EMAIL_PATTERN", None))
        for rx in RX_PHONES:
            if rx.search(text):
                findings.append(("PHONE_PATTERN", None))
                break
        for rx, tok, kind in self.checks:
            if rx.search(text):
                findings.append((kind, tok))
        return findings
