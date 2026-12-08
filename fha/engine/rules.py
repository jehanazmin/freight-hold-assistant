"""Cause catalogue: what can hold a shipment, how it shows up in the evidence (EN + Malay), who pays
(POL-01 section 3) and which procedure applies. Plain code, versioned, testable - no AI involved."""
import re

RULES_VERSION = "rules-2026-12-08c"

# Routine notices that are sent for EVERY job: they describe the process, not a hold, so they never count
# as cause evidence (they still appear in the timeline). Found from the engine report: every pre-alert says
# "Pls arrange haulier ... early to avoid demurrage", which made 'haulier shortage' the cause of 52 jobs.
ROUTINE = re.compile(r"(?i)^\s*(re:\s*|fw:\s*)*(pre-alert|shipment advice|d&d invoice|free time warning|"
                     r"cut-?off .{0,12}docs needed|released - d/?o ready|tariff update|booking .{0,20}confirm)")

# code: (label, direction, responsible party per POL-01, procedure doc, regex on lower-case evidence text)
CAUSES = {
    "HS_QUERY": ("Customs query on HS classification", "IMPORT", "Consignee", "SOP-IMP-01",
                 r"hs query|query.{0,20}\bhs\b|\bhs code\b.{0,30}query|customs query hs|classification|k1 query \(hs\)"
                 r"|tariff code query|kod tarif"),
    "VALUATION": ("Customs query on declared value", "IMPORT", "Consignee", "SOP-IMP-02",
                  r"valuation|value low|declared value|undervalu|proof of (payment|value)|po \+ tt|tt slip"
                  r"|dokumen bayar|nilai"),
    "EXAM": ("Customs physical examination", "IMPORT", "Consignee (waiver may be requested)", "SOP-IMP-03",
             r"\bexam|ce selected|pemeriksaan|kena exam|inspection|periksa"),
    "PERMIT": ("Import permit / agency approval pending", "IMPORT", "Consignee", "SOP-IMP-04",
               r"permit|oga approval|agency (want|asked|request)|approval pending|sirim|mcmc|lesen import|licence pending"
               r"|not approved yet|waiting permit|halal|dvs|miti"),
    "DUTY": ("Duty / tax payment pending", "IMPORT", "Consignee", "SOP-IMP-05",
             r"duty|\bsst\b|cukai|payment required|pending payment"),
    "DO_HOLD": ("Delivery order not released (freight unpaid / carrier hold)", "IMPORT",
                "Billed to consignee; recoverable from shipper", "SOP-IMP-06",
                r"d/?o hold|do hold|freight unpaid|frt origin|tak bayar|d/?o belum|d/?o not released|carrier hold"
                r"|original b/?l|surrender"),
    "DOC_MISMATCH": ("Document mismatch / amendment", "BOTH", "Billed to consignee; recoverable from shipper",
                     "SOP-IMP-07", r"mismatch|discrepan|amend|tidak sama|not match|different weight|wrong consignee"),
    "VESSEL_DELAY": ("Vessel delay", "BOTH", "Carrier (no D&D before discharge)", "SOP-IMP-08",
                     r"vessel (late|delay)|delay notice|revised eta|new eta|eta revised|weather|kapal lewat|omit"),
    "CONGESTION": ("Port / yard congestion", "IMPORT", "Claim from carrier or terminal", "SOP-IMP-08",
                   r"congestion|yard full|bunching|berthing|yard utili[sz]ation|sesak|gate-?out appointment|terminal delay|"
                   r"port delay|high yard|appointments? (are )?(delayed|experiencing)|berth(ing)? delay"),
    "CONSIGNEE_NOT_READY": ("Consignee not ready to receive", "IMPORT", "Consignee", "SOP-IMP-09",
                            r"warehouse (full|closed)|gudang|cuti|hold delivery|consignee not ready|not ready to receive"
                            r"|delay delivery|customer asked.{0,20}hold"),
    "HAULIER": ("Haulier / trailer shortage", "IMPORT", "Company (company-booked haulier, supervisor approval)",
                "SOP-IMP-09", r"no trailer|trailer (not |un)?available|no (driver|prime mover|lorry|lori)|haulier (shortage|cancel|no.?show|"
                r"failed|not available)|tiada (lori|treler)|lori takde|peak season|earliest pickup"),
    "MISSED_CUTOFF": ("Missed vessel cut-off (late documents)", "EXPORT", "Shipper", "SOP-EXP-01",
                      r"missed (the )?cut-?off|after (the )?cut-?off|late docs?|documents? (received |arrived )?late|"
                      r"documents received after|next v(e)?sl|shut ?out|dokumen lewat|tak sempat"),
    "VGM": ("VGM not submitted", "EXPORT", "Shipper", "SOP-EXP-01", r"\bvgm\b"),
    "K2_QUERY": ("K2 export declaration query", "EXPORT", "Shipper", "SOP-EXP-02",
                 r"k2.{0,25}(query|pending|mismatch)|kena query kastam|desc(ription)? mismatch"),
    "EXPORT_PERMIT": ("Export permit / licence pending", "EXPORT", "Shipper", "SOP-EXP-02",
                      r"export permit|lesen eksport|permit (not ready|pnd|pending)|export licen[cs]e|mpob|mtib|dvs"
                      r"|health cert"),
    "ROLLED": ("Cargo rolled by carrier", "EXPORT", "Claim from carrier", "SOP-EXP-03",
               r"rolled|roll notice|roll-?over|shut ?out|overbook"),
    "EMPTY_SHORTAGE": ("Empty container shortage", "EXPORT", "Claim from carrier", "SOP-EXP-03",
                       r"no empty|empty (shortage|not available)|kontena kosong|takde empty|empty release"),
}
CUSTOMS_CAUSES = {"HS_QUERY", "VALUATION", "EXAM", "DUTY"}

# Text that says nothing about WHY (must never be presented as a cause)
VAGUE = re.compile(r"^\s*(delay\s*-?\s*pls chase|pending|follow up|status\?|waiting|on hold|ok|all ok.*|delivered|"
                   r"check w/? customs|released - status\?|closed.*|tunggu|hold)\s*$", re.I)

# Events that END a hold
RELEASE = re.compile(r"released|d/?o ready|d/?o released|cleared|approved|lulus|delivered|gate.?out|loaded|"
                     r"sailed|shipped|amended b/?l received|amendment (done|received)", re.I)

NOT_RELEASED = re.compile(r"not (yet )?(approved|released|cleared)|belum|pending|tunggu|hold", re.I)

# Source reliability weights
WEIGHTS = {"system": 3.0, "carrier": 3.0, "customs": 3.0, "terminal": 2.5, "depot": 2.5, "external": 2.0,
           "internal": 2.5, "document": 3.0, "tracker": 1.5, "customer": 1.0, "misc": 0.0}


def match_causes(text, direction):
    t = (text or "").lower()
    hits = []
    if VAGUE.match(t):
        return hits
    for code, (label, d, party, doc, rx) in CAUSES.items():
        if d not in (direction, "BOTH"):
            continue
        if re.search(rx, t):
            hits.append(code)
    # disambiguation: "permit" words on an export job are export permits; K2 mismatch is a K2 query
    if direction == "EXPORT" and "K2_QUERY" in hits and "DOC_MISMATCH" in hits:
        hits.remove("DOC_MISMATCH")
    if "DUTY" in hits and "VALUATION" in hits:
        hits.remove("DUTY")
    return hits
