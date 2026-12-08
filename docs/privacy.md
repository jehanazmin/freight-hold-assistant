# Privacy Design Note and DPIA — Freight Hold Assistant

*Teaching exercise, not legal advice. All data in the project is fictional but is treated as real personal data.
Sources checked on 8 December 2026 (listed at the end). Where this note says "assumption" it is an engineering
choice, not a legal requirement.*

## 1. Summary

| Question | Answer |
|---|---|
| Does personal data leave Malaysia? | **Designed so that it does not.** The cloud model (OpenAI `gpt-6-luna`, hosted outside Malaysia) receives only masked text and extracted fields. Embeddings are computed on the local machine. The only intentional overseas transfer is the **approved** reply sent to the customer on Telegram. |
| What does the AI never see? | Names, phone numbers, e-mail addresses, identity numbers, addresses, bank accounts, vehicle plates, signatures, handwriting, any image, ID-card pages, unreadable scans, the party master, Telegram chat ids. |
| How is that proved? | Code gate (`fha/ai/llm.py`) blocks any model call whose input fails the leak scan, and the leak test (`python -m fha.eval.leaktest`) scans prompts, outputs, the search index, logs and drafts. A positive control proves the scanner catches planted data. |
| Who can see real names again? | Signed-in ops and supervisors, through the *Show original* button (logged in the audit trail), and admins only when linking a chat. The model and the workers never call `reveal()`. |
| Human review | Every customer reply is approved by a person (`/tickets/{id}/approve`, server-side check). No code path sends without an `Approved` ticket. |

## 2. Personal data map

Found by profiling and ingesting the real exports (see `ingest_report.txt` counts).

| Source | Personal data found | How it is handled |
|---|---|---|
| `SE16_PTYMST.txt` (party master, 44 parties) | Company and **sole-proprietor** names (a person's name + "Enterprise"), address, registration no., **NRIC (3 rows)**, contact person, phone, e-mail | Never sent to any model. Values feed the masking dictionary and the encrypted vault. Code uses `party_id` only. |
| `LEGACY_JOB_LIST.txt` | Customer name (truncated to ~21 characters) | Matched to `party_id` by prefix; the name is not stored in `masked.db`. |
| `Ops_Tracker.xlsx` (5 sheets) | Customer names, **PIC staff names**, a *Cust contact* column (name + phone), remarks with names ("call Ong") | Remarks and PIC are masked. Customer and contact are only kept in `raw.db`. |
| `emails/` (575) | Sender and recipient names and addresses, greetings ("Hi <name>"), signatures, phones, customer complaints | Display names go into the dictionary. Greetings, signatures, phones and e-mails are masked. The original text stays in `raw.db` (staff only). |
| Text PDFs (B/L, invoice, packing list, K1/K2, D/O, permits) | Shipper, consignee and notify names, addresses, phones, *Attn*, carrier signatory, **importer/exporter ID numbers on K1/K2**, bank account, **driver name + driver IC + vehicle plate + signature** on D/Os | Only *extracted fields* (references, numbers, party tokens) are kept in masked.db; the document text is **not stored there at all** (staff-only raw.db). The model receives fields, never text. |
| Scanned PDFs (195 files, 13 bundles) | Everything above **inside images**: stamps, signatures, handwritten notes ("pls call <name> 012-…"), **ID card copies (34 detected)** | OCR runs locally. ID cards are detected (MyKad words, IC pattern) and **withheld**: their OCR text is deleted even from the cache. Unreadable pages (48) are also withheld, because they could be ID cards. Handwritten note lines and *Contact/Attn/Driver* lines are redacted. No image is ever sent to a model. |
| `company_files/closed_cases` (180) | Customer names, handler names, sometimes contact details | Masked **before** embedding and keyword indexing, then leak-scanned. A line that still fails the scan is not indexed. |
| `telegram_contacts.csv` | Chat id, contact name, phone | Used by an admin to link chats (recorded as *company contact register*). Never sent to a model. |
| Runtime: Telegram messages | Chat id, free text that may contain names, IC, phone | Stored encrypted (`message_enc`, Fernet). The masked copy is used by the agent. |
| Runtime: staff accounts, audit log | Staff names, e-mails, IP addresses | Local SQLite. Passwords stored as bcrypt hashes only. |

## 3. Privacy gateway (built: `fha/privacy/gateway.py`, `vault.py`)

Order of the layers:

1. **Patterns:** IC / passport / 12-digit IDs, e-mails, Malaysian and international phones (normalised so `+60 12-345 7531` and `012-345 7531` get the same token), bank accounts, vehicle plates.
2. **Dictionary:** from the party master, contact register, tracker PIC column and e-mail headers.
   - Companies become `[PARTY_P1001]`, a stable token that still lets code link records.
   - People become `[PERSON_nnn]` / `[STAFF_nnn]`.
   - Every part of a name is masked too ("Hi <name>"), case-insensitive, with truncated company names covered.
   - Business words (vessel and carrier names, goods) are **protected** so they are not mistaken for names.
3. **Heuristics:** titles (Encik, Puan, Mr…), *bin/binti/a/l* names, greetings, labelled fields (Attn:, Contact, Signed for…, Driver:), signature blocks, address lines. A name found this way is learned and masked everywhere: a learning pass runs over all data before the final masking pass.
4. **OCR-specific:** fuzzy matching of OCR-damaged names (`KOPLHAU ENTERPRISE` → `[PARTY_…]`), phone fragments, redaction of handwritten notes, *Contact/Attn* lines reduced to tokens.
5. **Images:** never leave the machine. ID-card pages and unreadable scans are withheld (`[ID DOCUMENT WITHHELD]`) and their OCR text is deleted.
6. **Customer and staff messages:** masked with the same gateway before the agent or the chatbot sees them.

The **vault** stores each token's real value encrypted (Fernet: AES-128-CBC + HMAC, key in `vault/vault.key`, gitignored). Lookup is by HMAC, so the same person always gets the same token.

## 4. What the AI must never see — and the proof

- **Structure:** the AI pipeline reads only `masked.db` and the RAG index. `raw.db` and the vault are not imported by `fha/ai/*` except to *scan*.
- **Data minimisation:** the draft prompt receives `facts_pack()`:
  - job and B/L numbers, status, cause label, responsible party *role*
  - evidence ids with ≤220 characters of masked text
  - D&D numbers computed in code
  - mismatch field names (no values, no party tokens)

  It never receives document text, the party master or chat ids.
- **Gate:** `LLM.json_call()` scans every input. If any vault value or IC/phone/e-mail pattern is present, the call is **BLOCKED** (logged as `BLOCKED_PERSONAL_DATA`) and the agent falls back to a template or a manual reply.
- **Outputs:** drafts are scanned too. Drafts containing a `[TOKEN]` are rejected, because tokens must not reach customers.
- **Leak test:** `python -m fha.eval.leaktest` scans:
  - model inputs and outputs in `logs/llm_trace.jsonl`
  - the RAG index text
  - tickets, drafts, metadata and edit diffs
  - `masked.db`

  It includes a positive control (a canary IC, phone, e-mail and a real contact name must be detected raw and not detected after masking). Result: see `docs/leak_test_result.txt`.

## 5. Cross-border transfer and transfer impact assessment (TIA)

PDPA s.129 (as amended; whitelist removed from 1 April 2025) allows a transfer if a condition is met, for example a substantially similar law, which may be shown with a TIA; contractual clauses; or necessity for a contract. The Commissioner's Cross Border Personal Data Transfer Guideline was issued on 29 April 2025.

| Flow | What leaves | Why it is allowed / needed | Safeguards | Remaining risk (honest) |
|---|---|---|---|---|
| Cloud LLM (OpenAI, USA) | Masked text: job/B/L/container numbers, cause labels, procedure text, masked customer message | Designed as **non-personal** data. We still treat it as pseudonymised, because Selat Bestari holds the key. Then the condition is contractual safeguards (provider data-processing terms, API data not used for training) plus this TIA. | Masking + code gate + leak test; minimal facts; no images; trace kept locally; option to switch to a local model (`LLM_BASE_URL`, e.g. Ollama) | Container and B/L numbers could be linked to a company by someone who also holds shipping records. They are not linked to a person. Low risk. |
| Telegram (operator outside Malaysia) | The **approved** reply text: shipment status, cause, D&D figures of the customer's own job | The customer chose Telegram and asked the question (necessary to answer them, performance of the service). The README requires this channel. | Only linked, verified chats get details; only the owner's jobs; staff approval; no names or IDs in replies (the validator blocks tokens; staff are told not to add personal data); POL-02 rules | Telegram stores messages on its servers. Customers must be told in the privacy notice. Real deployment: get consent at linking. |
| Own Telegram bot demo | Made-up data only | — | Separate bot token in `.env` | None for project data |

**TIA (short):**
- Recipient: OpenAI, USA. Purpose: wording of draft replies and staff answers.
- Data: masked, minimal. Volume: about 60 requests a day.
- Risk of the destination law (US surveillance law) applies to pseudonymous shipment text only.
- Measures: masking, block-on-leak, contractual terms, no training on API data, local trace.
- Conclusion: acceptable for masked data. Not acceptable for raw data, and the system technically prevents raw data from leaving.

## 6. Re-identification (staff only)

- *Show original* on a ticket (ops and supervisor, `pii.reveal` permission) decrypts the customer message. Every use is written to the audit log (`REVEAL_PERSONAL_DATA`) and shown highlighted on the Audit page.
- Admins see party names only on the chat-linking page, where they need them.
- The model, workers and logs never call `reveal()`.

## 7. Access control

- Roles are enforced on the server for every route (`require()` in `fha/app/main.py`). Direct requests are refused with 403 and logged as `DENIED`.
- **ops:** own and unassigned tickets.
- **supervisor:** all tickets, reassignment, audit, statistics.
- **admin:** users, chat links, procedures. Cannot approve replies and cannot see tickets (minimisation).
- Sign-in uses bcrypt hashes, rate limiting (10 tries / 5 min / IP), signed session cookies (SameSite=strict, 8 h) and a CSRF token on every form.

## 8. Logs, retention and deletion (built: `python -m fha.app.retention`)

| Data | Kept | Then |
|---|---|---|
| Original customer message (encrypted) | 90 days after the ticket is sent, closed or rejected | Deleted; the masked copy stays for audit |
| Approved reply in outbox (encrypted) | 90 days after sending | Deleted |
| LLM trace (masked) | 180 days | Deleted |
| OCR cache | Until ingest is complete (`--purge-ocr`) | Deleted; ID-card text is never kept |
| Vault token | While the customer relationship exists | `--forget-token` makes re-identification impossible (erasure) |
| Audit log | 2 years (assumption) | Archive |

These periods are assumptions for the exercise. A real company would align them with its record-keeping duties, for example customs records.

## 9. Breach response (short plan)

1. **Contain** within 1 hour: revoke the API key or bot token, rotate `vault.key` (re-encrypt), disable affected accounts, take the machine offline if needed.
2. **Assess:** which data, how many people. Use the audit log and the trace to see what left.
3. **Notify the Commissioner** as soon as practicable and **within 72 hours** where the breach causes or is likely to cause significant harm, or affects more than 1,000 people (DBN Guideline, in force 1 June 2025). Explain any delay in writing.
4. **Notify affected people** without undue delay, and within **7 days** of notifying the Commissioner, where significant harm is likely.
5. **Record** the incident, and keep records. If the repository or the demo video leaked data: make it private, delete it, republish clean, delete the video upload (GITHUB_GUIDE).
6. **Review:** fix the cause, add a test to the leak test.

**DPO:** the company would appoint a DPO (PDPA amendment, from 1 June 2025). For the exercise, the student plays this role.

## 10. Human review

- The agent only **proposes**. Replies need *Approve & send*; *Edit* records a masked diff; *Reject* records a reason.
- Manual hand-over (with a reason, no draft) happens for: an unlinked sender, another customer's job, an injection attempt, not enough evidence, low confidence or conflicting evidence, and D&D questions with no charge.
- Reminder e-mail after 2 hours (setting), once per ticket, with a link only and no customer data.

## 11. Telegram

- **What customers may be sent:** status, cause and procedure-based next steps for **their own** shipment, after approval. Never other customers' data, names, IDs, internal notes, promised dates or waivers (POL-02 §3, POL-01 §4.3).
- **How a chat is verified:**
  - an admin links the chat id to a party, recording *how* it was verified (contact register import, or a call-back to the phone on file)
  - an unlinked sender gets a manual hand-over: no details, not even whether a job exists
  - linked chats only get jobs whose `party_id` matches
- **Overseas service:** Telegram is operated outside Malaysia, so messages transit and rest overseas. This is covered in §5 and must be in the customer privacy notice.

## 12. Search index

- Only current procedures are indexed, plus closed cases **masked before** embedding and keyword indexing, then leak-scanned per line (`fha/rag/index.py` prints `chunks with leaks after masking`).
- Embeddings are computed locally (fastembed, `intfloat/multilingual-e5-large`). No index text leaves the machine.
- Chatbot answers come from masked chunks and are scanned by the gate.

## 13. DPIA (short)

| Risk | Likelihood | Impact | Control (built) | Residual |
|---|---|---|---|---|
| Personal data sent to cloud LLM | Medium without controls | High | Gateway + code block + leak test + minimal facts | Low |
| ID card / IC reaching model or repo | Medium (34 ID copies) | Very high | ID detection, withholding, OCR text deletion, `.gitignore`, `git grep` checks | Low |
| Unknown names in OCR / handwriting | Medium | Medium | Fuzzy matching, note redaction, OCR text never sent | Low–medium (masked.db staff view may still hold rare OCR fragments) |
| Shipment details to the wrong person | Medium | High | Chat linking, owner check, approval step, injection detection | Low |
| Prompt injection via message, e-mail or document | Medium | Medium | Code-first decisions, injection detector, model cannot act, JSON validation | Low |
| Wrong cause / invented facts sent | Medium | Medium | Rule engine with evidence, "not enough evidence" hand-over, numbers check, human approval | Low–medium |
| Insider misuse of reveal | Low | Medium | Permission, audit log, supervisor review | Low |
| Breach of local machine | Low | High | Encrypted vault and messages, gitignored data, retention job | Medium (single laptop prototype) |

**Decision:** acceptable for a prototype with the controls above. Before production: a DPO review, the processor contract with the LLM provider, consent text at Telegram linking, and disk encryption on the server.

## Sources (checked 8 Dec 2026)
- Personal Data Protection Act 2010 and Personal Data Protection (Amendment) Act 2024; commencement dates 1 Jan / 1 Apr / 1 Jun 2025 — Baker McKenzie, *PDPA Amendment Act 2024 to come into force*: https://insightplus.bakermckenzie.com/bm/data-technology/malaysia-personal-data-protection-amendment-act-2024-to-come-into-force ; Rajah & Tann: https://www.rajahtannasia.com/?p=161886
- PDP Commissioner, Guideline on Cross Border Personal Data Transfer (29 April 2025) — CMS: https://cms.law/en/int/legal-updates/malaysian-guidelines-on-cross-border-data-transfers ; Mayer Brown (25 Jul 2025): https://www.mayerbrown.com/en/insights/publications/2025/07/from-legislative-reform-to-practical-guidance-key-amendments-to-malaysias-pdpa-and-the-launch-of-cross-border-transfer-guidelines
- PDP Commissioner, Guideline on Data Breach Notification and Guideline on Appointment of DPO (25 Feb 2025, in force 1 Jun 2025) — DLA Piper: https://privacymatters.dlapiper.com/2025/03/malaysia-guidelines-issued-on-data-breach-notification-and-data-protection-officer-appointment/ ; CMS: https://cms.law/en/sgp/legal-updates/new-guidelines-on-mandatory-breach-notifications-under-malaysia-s-personal-data-protection-act-2010
- Official portal for notifications: https://www.pdp.gov.my
