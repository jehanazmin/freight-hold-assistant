# Freight Hold Assistant

An AI-assisted tool for Selat Bestari Logistics (a fictional freight forwarder at Port Klang) that answers the
two questions customers ask most: **"Why is my container held?"** and **"Why was I charged demurrage and
detention?"**

It reads the legacy job system's exports, e-mails, the Ops tracker and scanned shipping documents, links them by
job, B/L and container number, and works out the most likely cause with a timeline, evidence and the
responsible party. D&D days and amounts are calculated in code. Mismatches between the B/L, invoice, packing list
and customs declaration are flagged. A procedures-and-cases assistant cites the company's current procedures by
document, section and page. Customer questions arrive on Telegram as tickets; an AI agent drafts a reply with its
sources, or hands the ticket to a person, and **nothing is sent until a staff member approves it**. A privacy
gateway masks personal data before any AI model or search index sees it, in line with Malaysia's PDPA.

- Author: Jehan Azmin

## Problem
Customers and sales staff ask "why is my container held?" and "why was I charged D&D, whose fault is it?" on chat.
Today an operations executive answers each one by hand. They open the job system (which stores only a status code
such as `HLD`), the customs portal, permit status, shipping-line e-mails, scanned documents and the Excel tracker,
one by one, and answer from memory of the procedures. It takes about 30–40 minutes per question. Answers are often
wrong or inconsistent, D&D splits are estimated by hand, and personal data is spread everywhere.

## What it does
**Built and working**
- Ingests all exports and documents without database access:
  - legacy reports (fixed width, comma decimals, trailing minus, repeated headers, mixed container formats);
  - SE16 tables and the 5-sheet tracker;
  - 575 e-mails;
  - 474 PDFs, including OCR of scanned, rotated and noisy pages and splitting of bundles.
- Links everything by job, B/L and container number.
- Privacy gateway:
  - structured fields, free text, OCR text and customer messages are masked into tokens; values sit in an encrypted vault;
  - ID-card pages and unreadable scans are withheld;
  - a code gate blocks any model call that still contains personal data;
  - a leak test with a positive control proves it.
- Shipment engine (plain code):
  - the most likely cause with confidence, evidence ids, a timeline and the responsible party (POL-01);
  - D&D per container from TAR-01, split by cause and party (POL-01 §2);
  - document mismatches (B/L, invoice, packing list, declaration), ignoring cosmetic differences;
  - "not enough evidence" when that is true.
- RAG over **current** procedures and **masked** closed cases:
  - local embeddings + BM25 hybrid;
  - citations with document, section, page and a link that opens the PDF at that page;
  - bad-practice and incomplete cases flagged;
  - "No matching procedure or case";
  - comparison with keyword search.
- Telegram agent (simulator or real bot, same code):
  - every message becomes a ticket;
  - identity and ownership checks, injection detection;
  - a draft with sources, or a manual hand-over with a reason;
  - validated output, template fallback.
- Staff web app:
  - sign-in and server-enforced roles (ops, supervisor, admin);
  - dashboard with pending and overdue counts and a supervisor view of response times and common causes;
  - ticket list and detail, approve / edit / reject with recorded diff;
  - shipment lookup, read-only staff chatbot (procedures, cases, tickets within role);
  - admin pages for users, chat links and procedure upload with re-index; audit log.
- Reminder e-mail after `REVIEW_REMINDER_MINUTES`: once per ticket, survives restarts, link only.
- Exactly-once sending, retries, rate limiting, caching, circuit breaker, load test.

**Designed only**
- Consent text at Telegram linking.
- DPO workflow.
- Disk encryption and server hardening.
- Local-model option for drafting (`LLM_BASE_URL` points to an OpenAI-compatible local server; not evaluated).

## Demo video

https://github.com/user-attachments/assets/68125c92-974a-46f4-a8a3-b1b2e11e453e

## Architecture
The sources, the privacy boundary (red dashed: only masked text crosses it), what the model receives, and the new
components (green):
![Architecture](docs/architecture.png)

More detail: [Design](docs/design.md) (users, flow, AI vs code vs person, data linking and assumptions).

## How to run
1. **Prerequisites:**
   - Windows 10/11 (or macOS/Linux) and Python 3.12.
   - Docker Desktop with the legacy system running (`docker compose up`, see the course README), which starts the
     Telegram simulator and the test mailbox on port 8082.
   - Tesseract OCR 5 (Windows: UB Mannheim installer).
2. **Install:**
   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. **Settings:**
   - Copy `.env.example` to `.env` and fill in your own values: `EXPORTS_DIR`, `COMPANY_DIR`, `TESSERACT_CMD`,
     `LLM_API_KEY`, `LLM_MODEL=gpt-6-luna`, `TELEGRAM_BOT_TOKEN`.
   - `TELEGRAM_API_BASE=http://127.0.0.1:8082` for the simulator, or `https://api.telegram.org` for your own bot.
4. **Data:**
   - Point `EXPORTS_DIR` to the legacy folder's `exports/` (the reports, `Ops_Tracker.xlsx`, `emails/`,
     `documents/`, `REF_*.csv`) and `COMPANY_DIR` to `company_files/` (`procedures/`, `closed_cases/`,
     `telegram_contacts.csv`).
   - Nothing is copied into this repository. Then build the data (the first OCR run takes 10–30 minutes and is cached):
   ```powershell
   python -m fha.ingest.run > ingest_report.txt
   python -m fha.rag.index
   ```
5. **Users** (no default passwords; each command asks for a password of at least 10 characters):
   ```powershell
   python -m fha.app.manage create-user --role admin --username admin1 --email admin1@selatbestari.test
   ```
   Then sign in as `admin1`, open *Users & roles* and create the **supervisor** and **operations** accounts (with
   e-mails for reminders). Open *Telegram links* and import the company contact register, or link chats one by one,
   recording how each was verified.
6. **Start:**
   ```powershell
   uvicorn fha.app.main:app --port 8000
   ```
   Open **http://127.0.0.1:8000**. Send messages in the simulator at http://localhost:8082. Reminder e-mails appear
   in its mailbox.

Tests: `python -m pytest -q tests`. One shipment from the command line: `python -m fha.engine.explain IM260096`.

## Example
*Masked example (replace with your own run):* question "Kenapa container IM260036 masih tahan?"

1. Ticket created.
2. Shipment IM260036 identified, owned by the linked customer.
3. Cause *(engine)* with evidence `email:…`, `tracker:…`, `field:SE16_…`.
4. Timeline: ETA → discharge → declaration → … → release.
5. D&D table per container with the split by cause and party.
6. Malay draft citing *SOP-… v3 section 6, page 3*.
7. Approved by `ops1`, edited, sent.

Screenshot: `docs/example_ticket.png` (masked view only).

## Roles
| Role | Sees and does |
|---|---|
| Operations executive | Own and unassigned tickets, pending drafts (badge after sign-in, refreshed every 30 s); evidence, timeline, D&D, citations; approve / edit / reject; manual reply; shipment lookup; chatbot; *Show original* (logged) |
| Supervisor | Everything ops can do, for **all** tickets, including overdue ones; reassign; audit log of who approved what; response-time and common-cause statistics; receives reminder e-mails |
| Admin | Users and roles, Telegram chat links (with how verified), procedure upload and re-index, audit log. **Cannot approve replies and cannot open tickets** (data minimisation). |

All checks are on the server (`require()`); a direct request to a hidden action returns 403 and is logged.

## Procedures, cases and citations
- Procedures are parsed per numbered section, recording the page of every numbered item. Only rows marked `Current`
  in `PROCEDURE_REGISTER.csv` are indexed, so superseded versions (SOP-IMP-04 v2, SOP-IMP-07 v2, TAR-01 v2) can
  never be cited.
- Closed cases are masked before indexing. They are flagged `BAD_PRACTICE` ("Supervisor note: do not repeat") or
  `INCOMPLETE` ("TBC", "not recorded"), and shown as **history, not rules**. They are never cited in customer replies.
- Citations give document, version, section and page, with a link `/files/procedures/<file>#page=N` that opens the
  PDF at that page (staff only).
- Retrieval is hybrid: local multilingual embeddings + BM25. Results versus keyword search on 23 of my own questions
  are in [Evaluation](docs/evaluation.md) and `docs/eval_rag.txt`.

## Privacy and PDPA
- **Masked:** names (people, sole proprietors, staff), phones, e-mails, IC, passport and registration numbers,
  addresses, bank accounts, vehicle plates, signatures and handwritten notes, in structured fields, free text, OCR
  text and customer messages.
- **The AI never sees:** any image, ID-card pages, the party master, raw documents, chat ids.
- **Cross-border:** only masked text goes to the cloud model (with a TIA). Approved replies go to Telegram, an
  overseas service; customers chose it, and only their own shipment is sent.
- **Leak test:** positive control passed; 0 leaks in model inputs, model outputs, the RAG index and drafts
  (`docs/leak_test_result.txt`). The 1 call blocked by the privacy gate shows the gate working.

See [Privacy Design Note and DPIA](docs/privacy.md).

## Security, load and AI harness
- Server-side roles, CSRF, bcrypt, login rate limit, secrets in `.env`.
- Injection defence by code-first decisions + detector + validation.
- Safe PDF handling, full audit log.
- Exactly-once intake and sending, model rate limit, cache, timeouts, retries, circuit breaker, template fallback,
  load test.
- Versioned prompts, JSON outputs validated (evidence, citations, numbers), tracing per run.

See [Security, load and harness notes](docs/security_load_harness.md) and `docs/load_test_result.txt`.

## Time saved
| Step | Before (minutes) | After (minutes, estimated split) |
| --- | --- | --- |
| Identify the job / B/L / container | 2 | 0.1 |
| Job system, customs portal, permit status | 6 | 0.4 |
| E-mails and Ops tracker | 8 | 0.6 |
| Scanned documents and mismatch check | 6 | 0.5 |
| D&D days, amount, who caused which days | 8 | 0.7 |
| Find procedure / similar cases | 4 | 0.3 |
| Write the reply (check, edit and approve the draft) | 5 | 0.4 |
| **Total** | **39** | **3 (measured)** |

Time saved: 36 minutes (92%). "Before" is estimated from today's process; the "after" total was measured on
the prototype from the audit log (ticket #8, the full review shown in the demo video: 2.8 min from opening to
approval). Details and limits in [Cost and time](docs/cost_and_time.md).

## Cost estimate
- **Model:** `gpt-6-luna`, USD 0.10 / 1M input and USD 0.50 / 1M output tokens (OpenAI API pricing page, checked
  8 Dec 2026).
- **Embeddings:** local (MYR 0).
- **Measured** (`python -m fha.eval.cost --price-in 0.10 --price-out 0.50`, tokens from the run trace): at 60
  customer messages + 40 staff questions a day, **USD 0.036 (MYR 0.16) per day, MYR 3.52 per 22-day month**.
  Per-call token counts are in [Cost and time](docs/cost_and_time.md).
- **Reduced by:** code decisions before the model (about half the messages never reach it), minimal facts, caching,
  and the batch API for non-urgent use.

## Evaluation
- **Test jobs:** 20 (9 exports, 11 imports; 18 closed and 2 booked), drawn at random (seed 2026), labelled by me in
  blind mode (the engine's answer hidden) from the masked evidence, after the cause rules were frozen
  (`rules-2026-12-08b`). For 2 of the 20 the evidence gives no reason (labelled NONE); these test that the engine does not
  invent a cause.
- **Other test sets:** D&D against carrier invoice lines; 20 customer messages (8 written after building); 23
  retrieval questions.
- **Results:** cause accuracy **65% (13/20)** with frozen rules, 80% (16/20) after the error-analysis changes
  (optimistic, same jobs); party 16/20; mismatch detection 20/20;
  **D&D 56/56** equal to the carrier invoice; draft vs manual **20/20** (incl. 3 injection attempts and 3 unlinked
  senders); retrieval: semantic hit@3 0.95 vs keyword 0.65; leak test: 0 leaks in prompts, model outputs, index and
  drafts, with a positive control; load test 120 messages, 0 duplicates, 0 double sends.
- **Error analysis:** 14 measured failures and the changes that fixed them are in [Evaluation](docs/evaluation.md).

## Assumptions, risks and limits
- Assumptions: D&D day counting and hold intervals, source weights, company-booked haulier, contact register as
  verification, today = 20 Nov 2026 (listed in [Design](docs/design.md)).
- **Do not trust the answer when:**
  - confidence is low or a CONFLICT banner shows;
  - the cause rests only on a tracker remark or customer message;
  - D&D is accruing or has UNATTRIBUTED days;
  - documents were linked by heuristic or fuzzy OCR match;
  - OCR quality is below 45;
  - the draft is a template.
- **Risks:** cause rules are keyword-based (new wording can be missed, but then it says "not enough evidence"
  rather than inventing); rare OCR name fragments can stay in the staff-only masked view; single-machine SQLite
  prototype; the pass-mark tests use only fictional data.

## Improvement plan
**Prototype**
1. Replace keyword cause rules with a small classifier trained on labelled e-mails and remarks (kept local), with
   rules as a fallback.
2. Read dates *inside* e-mails (revised ETA, "until 09/10") to make hold intervals exact.
3. Image redaction of scans for the staff view (black boxes from OCR word positions) instead of withholding whole
   pages.
4. A local model (for example via Ollama) for drafting, so nothing leaves at all; compare quality and cost with
   gpt-6-luna.
5. Move to PostgreSQL and a proper job queue when more than one server is needed.

**The company's way of working** (the tool can only use what people write down)
- Make **"hold reason"** a required coded field with a date when a job is set to `HLD`/`QRY`, with a free-text
  reason. This removes most of the guessing.
- Customs, permit and D/O status from the portals fed in automatically (API or daily export), instead of e-mails.
- Ban personal data in tracker remarks ("call Ong") and stop scanning ID cards into job folders. Keep ID copies, if
  needed at all, in a separate restricted store with short retention.
- Structured customer requests via a verified channel (linking at onboarding with consent), with a reference number
  required.
- Closed cases written with a template and supervisor sign-off, so they are complete and bad practice is marked.

**Plan**
1. First the hold-reason field and the remark rules (low cost, about 2 weeks; ops staff and supervisor; risk: staff
   skip it, so make it required).
2. Then portal integrations (about 1–2 months; IT and vendors; risk: no API, fall back to scheduled exports).
3. Then the classifier and local model (about 1 month; needs labelled data from step 1).
4. Throughout: the DPO reviews the DPIA, the processor contract with the LLM provider, and consent text.

## AI assistance
I used Claude (Anthropic) as a coding assistant to design and write code and documents. Shared with it:
- the course README, guide, grading criteria and docker-compose file;
- the `company_files` (procedures and cases; they hold fictional personal data — recorded here as required);
- **masked** profile and diagnostics reports produced by my own scripts.

## License
MIT (or Apache 2.0). See [LICENSE](LICENSE).
