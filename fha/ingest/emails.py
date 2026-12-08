"""Read .eml files (plain text). Treated as untrusted content: never executed, only parsed."""
import email
import email.utils
import re
from email import policy

from ..config import INTERNAL_DOMAIN


def sender_category(domain):
    d = (domain or "").lower()
    if d == INTERNAL_DOMAIN:
        return "internal", None
    if "-agency" in d:
        carrier = {"pelican": "PLCN", "orchid": "ORCH", "tanjung": "TJMR", "meridian": "MRDN"}
        return "carrier", next((v for k, v in carrier.items() if d.startswith(k)), None)
    if any(k in d for k in ("customs", "kastam", "jkdm")):
        return "customs", None
    if "terminal" in d or "port" in d:
        return "terminal", None
    if "depot" in d:
        return "depot", None
    if d.startswith("misc"):
        return "misc", None
    if any(k in d for k in ("haul", "transport", "truck")):
        return "haulier", None
    return "external", None      # customer / supplier: decided later from the party master domains


def parse_eml(path):
    m = email.message_from_bytes(path.read_bytes(), policy=policy.default)
    body = m.get_body(preferencelist=("plain",))
    text = body.get_content() if body else ""
    frm = email.utils.getaddresses([str(m.get("From", ""))])
    to = email.utils.getaddresses([str(m.get("To", "")), str(m.get("Cc", ""))])
    try:
        sent = email.utils.parsedate_to_datetime(str(m.get("Date")))
    except Exception:
        sent = None
    from_name, from_addr = frm[0] if frm else ("", "")
    domain = from_addr.split("@")[-1].lower() if "@" in from_addr else ""
    cat, carrier = sender_category(domain)
    attachments = [p.get_filename() for p in m.iter_attachments()]
    return {"email_id": path.stem, "sent_at": sent, "from_name": from_name, "from_addr": from_addr,
            "from_domain": domain, "to": to, "subject": str(m.get("Subject", "")), "body": text,
            "sender_cat": cat, "carrier_code": carrier, "attachments": attachments}


def display_names(msgs):
    """All display names seen in From/To/Cc -> fed to the masker dictionary."""
    names = set()
    for e in msgs:
        for n, a in [(e["from_name"], e["from_addr"])] + e["to"]:
            n = re.sub(r"[\"']", "", n or "").strip()
            if n and "@" not in n and len(n) >= 3:
                names.add((n, (a or "").split("@")[-1].lower()))
    return names
