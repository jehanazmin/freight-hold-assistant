# Design — Freight Hold Assistant

## Users and flow

| Who | Asks / does | Today | With the system |
|---|---|---|---|
| Customer (importer / exporter) | "Why is my container held?", "Why was I charged D&D?" on Telegram | Waits while staff search 6+ places | Gets an evidence-based reply after a staff member approves it |
| Operations executive | Answers customers, chases causes | Opens job system, customs portal, permit status, e-mails, scans and the tracker one by one | Opens one ticket: verified evidence, timeline, D&D, mismatches, procedure citations and an AI draft; approves, edits or rejects |
| Supervisor | Watches overdue replies, approves, reassigns | No overview | Dashboard with overdue drafts, response times, common causes; reminder e-mails; audit of who approved what |
| Admin | Users, chat links, procedures | — | Manages accounts and roles, links verified chats, uploads new procedure versions; **cannot approve replies** |

```
Customer --Telegram--> poller --> ticket (New)
   --> agent: mask -> linked? -> injection? -> refs -> owner? -> evidence (engine) -> enough? -> RAG -> draft -> validate
   --> Pending review (draft + sources)  |  Manual reply needed (reason, no draft)
Staff: approve / edit / reject --> outbox --> sender --> Telegram (exactly once)      reminder after 2 h --> e-mail (link only)
```

## What is done by plain code, by AI and by a person (and why)

| Step | Who | Why |
|---|---|---|
| Parse, clean and link exports, OCR | Code | Deterministic, testable, no personal data leaves |
| Masking / re-identification | Code (+ person for reveal) | Must be reliable and provable, not "best effort" by a model |
| Identity check, ownership, injection detection, routing | Code | Security decisions must not be influenced by untrusted text |
| Cause ranking, timeline, evidence | Code (rules, `fha/engine/rules.py`) | Explainable, every cause points to evidence ids; "not enough evidence" is a real outcome |
| D&D days, amounts, split by cause (POL-01 §2) | Code | POL-01 §2.4: never estimated by an assistant |
| Mismatch detection | Code | Exact comparison with tolerances; cosmetic differences (spelling of the same party, container format) ignored by design |
| Retrieval of procedures / cases | Local embeddings + BM25 | Meaning-based search in English and Malay, with exact citations |
| Wording of the customer reply in English or Malay, staff answers | **AI** (gpt-6-luna) | Natural language; it only rephrases verified facts and cited procedure text; output is validated |
| Approve, edit, reject, manual replies, waivers | **Person** | Accountability (POL-02 §2); nothing is sent without approval |

## Data linking and assumptions

- **Keys:** job no. (`IM/EX` + 6 digits), B/L (`PLCN|ORCH|TJMR|MRDN` + 8 digits; the prefix gives the carrier), container (ISO 6346, normalised from `hrdu-3812037`, `KMRU 143608 9` and similar; all 167 pass the check digit).
- **Links:**
  - E-mails link by any of the keys in the subject or body.
  - Else by vessel + customer token (*"D/O ready ORCHID GLORY / [PARTY]"*).
  - Else carrier or terminal notices by vessel + ETA within 21 days.
  - Documents link by the keys in the file name or text, by OCR keys with one wrong character (fuzzy), by the invoice number shared with a linked document, and last by customer + goods (marked `heuristic`).
  - The tracker links by job no.
- **Customer:** job-list names are truncated to ~21 characters and matched to the party master by prefix (all 100 jobs matched).

**Assumptions** (written down, not silent):
1. D&D days are counted as **elapsed days**. Imports: from discharge (day 0) to empty return. Exports: from empty pick-up (`GATE OUT`) to full gate-in (`GATE IN`). This was **calibrated against the carrier invoice lines** in `LEGACY_CHARGES` (e.g. EX260007 DET 7 days = MYR 1,320; IM260001 11 days − 5 free = 6 days = MYR 1,060). My first reading of TAR-01 §1.2 (discharge day = day 1) over-charged every import by one day. The convention is a setting (`DD_IMPORT_COUNT`).
2. "Today" is 20 Nov 2026 (`SCENARIO_TODAY`). Containers not yet returned are counted to today and marked *accruing*.
3. Hold intervals:
   - Customs causes end at the customs approval date (`APPRDT`).
   - Permits end at the permit approval date.
   - Others end at the first release e-mail ("D/O ready", "released"), else at gate-out.
   - A hold starts at the first evidence date or at discharge, whichever is later.
   - Vessel delay creates no D&D (SOP-IMP-08 §6.1).
4. Days not covered by any recorded hold are shown as **UNATTRIBUTED — to be decided by staff**. They are never assigned to a party without evidence.
5. Source weights: system field / carrier / customs = 3, internal e-mail and terminal = 2.5, tracker remark = 1.5, customer = 1. Vague remarks ("delay - pls chase", "pending", "status?") count as **no evidence**.
6. The haulier is assumed company-booked when the job has company haulage charges (POL-01 §3: company pays, with supervisor approval).
7. `telegram_contacts.csv` is treated as the company's verified contact register. An admin imports it and the link records how it was verified.

## Architecture

![Architecture](architecture.png)

**Stack:**
- Python 3.12, FastAPI, Jinja2 + Tabler UI + HTMX (no JS build)
- SQLite in WAL mode (`raw.db`, `masked.db`, `app.db`, `rag.db`, vault)
- PyMuPDF + Tesseract OCR
- fastembed (local ONNX embeddings) + SQLite FTS5
- OpenAI `gpt-6-luna` via the official SDK (base URL configurable, so a local model is possible)
- Telegram Bot API (simulator or real), SMTP

**Why this stack:** one language, one process, runs on a laptop, no extra services, role checks are naturally server-side.
