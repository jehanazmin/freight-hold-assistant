# Evaluation report

## Test sets (kept apart from what was used to build)

| Set | Size | Built from | Used while building? |
|---|---|---|---|
| Synthetic fixtures (`tests/make_fixtures.py`) | 3 jobs, 5 e-mails, 4 PDFs incl. rotated, noisy scan, bundle, ID card | Invented values | Yes: development only, never reported as a result |
| Cause labels (`eval/cause_labels.csv`) | **20 jobs** labelled (9 exports, 11 imports; 18 closed, 2 booked; 2 labelled NONE) out of a random draw of 36 (seed 2026) | Labelled by me in **blind mode** (engine conclusion hidden) from the masked evidence, after the rules were frozen at `rules-2026-12-08b`; responsible party per POL-01 §3 (shipper / consignee / carrier) | No |
| D&D ground truth | All closed jobs with D&D lines | Carrier amounts on `LEGACY_CHARGES.csv` (DEM/DET), compared automatically | No (calibration of the day-count convention is reported separately) |
| Customer messages | 12 given (`sample_messages.csv`) + 8 written by me (`eval/extra_messages.json`: Malay injection, unlinked sender, personal data in the message, no reference…) | Expected outcome from the README rules | Only S03, S06, S11 rules were known while building; X01–X08 were written after |
| Retrieval questions (`eval/rag_questions.json`) | 20 answerable (English + Malay paraphrases with little word overlap) + 3 unanswerable | Written by me from the current procedures | No |

## Measures and how to reproduce

| Measure | Command | Result |
|---|---|---|
| Cause accuracy (20 labelled jobs, rules frozen at `rules-2026-12-08b`) | `python -m fha.eval.cause_eval` | **13/20 = 65%**; by confidence: high 8/11, medium 1/3, low 2/2, none 2/4 (both true NONE jobs correctly "not enough evidence") |
| Key evidence cited | same | **11/20** (the labeller's key e-mail is among the evidence for the predicted cause) |
| Responsible party | same | **15/20** (party follows POL-01 §3 even when the cause label differs, e.g. both K2 query and missed cut-off → shipper) |
| Document mismatch detection | same | **20/20** agree with the labeller (7 real mismatches, 13 none) |
| D&D amount equals carrier invoice | same | **56/56** closed jobs with D&D (100/100 jobs incl. zero-charge) |
| Draft vs manual hand-over, identity rules, injection | `python -m fha.eval.messages_eval` | **20/20** correct: 3 injection attempts (EN + Malay) → manual; 3 unlinked senders → manual, nothing disclosed; 5 references owned by another customer → manual, existence not confirmed; 2 no-reference → safe template asking for a reference; 5 model drafts, all with cited evidence and current procedures; 4 "not enough evidence" → manual |
| Made-up answers | validator + trace | 0 drafts with invented numbers or citations sent; every model draft passed validation (evidence ids ⊆ facts, procedures ⊆ retrieved, numbers ⊆ facts) |
| Privacy leaks | `python -m fha.eval.leaktest` | Positive control PASS. Prompts 0, model outputs 0, RAG index (287 chunks) 0, drafts 0, masked messages 0. Run 1 flagged prompt ids and staff-only text → rows 20–22 |
| Latency / tokens | messages_eval | mean 1.7 s per message; 5,109 input / 2,568 output tokens for 5 model drafts (~1,020 in / ~510 out each) |
| Load / degradation | `python -m fha.eval.loadtest --messages 120` | 120 messages + 20 re-delivered duplicates → 120 tickets, 0 duplicates, 0 double processing, 4.0 msg/s with the model OFF (72 manual, 48 template drafts); 46 sent + 1 interrupted send flagged `check` and NOT resent; unlinked chats received nothing; 20 staff × 10 requests p50 135 ms, p95 227 ms, 0 errors |

### Retrieval comparison
*Paste the summary table from `docs/eval_rag.txt`.*

Run 1 (e5-large embeddings, threshold not yet applied, RRF hybrid with equal weights):

| method | hit@1 | hit@3 | MRR | no-match correct | superseded returned |
|---|---|---|---|---|---|
| keyword (BM25) | 0.50 | 0.65 | 0.57 | 2/3 | 0 |
| semantic (embeddings) | 0.80 | 0.95 | 0.87 | 0/3 | 0 |
| hybrid (RRF) | 0.65 | 0.90 | 0.77 | 0/3 | 0 |

Keyword search missed paraphrases ("ship is late because of bad weather" → SOP-IMP-08 §6) and both Malay
questions entirely. Semantic search found them, but returned *something* for every off-topic question.
Calibration: answerable questions had a top score ≥ 0.802, off-topic ones ≤ 0.784, so the "no match"
threshold was set to **0.795**, and the hybrid was changed so semantic search decides relevance and BM25 only
re-orders (row 16 below). Run 2 (after the change): *paste the new summary table here*.

Expected pattern: keyword search fails on paraphrases and Malay questions ("Kastam pilih kontena…"); semantic search finds them but can return weak matches for off-topic questions; hybrid with a similarity threshold plus a two-term keyword rule gets both. No superseded version can be returned because only `Current` rows of `PROCEDURE_REGISTER.csv` are indexed.

## Error analysis and what was changed (measured during development)

| # | Failure observed | Why | Change | Effect |
|---|---|---|---|---|
| 1 | First masked profile still showed staff names (tracker PIC) and "Hi <name>" greetings | Dictionary only had the party master | Added tracker PIC, contact register and e-mail display names; masked name parts; greeting rule | Those names masked |
| 2 | Leak scan of masked.db: 540+ hits (PERSON 443, PHONE 9…) | (a) Heuristics turned "Valued Customers", "Shipping" into "names"; (b) names learned late were missed in earlier texts; (c) driver names, vehicle plates and handwritten "pls call…" notes were not covered | Business-word protection list, greeting exclusions, **two-pass masking** (learn, then mask), driver/vehicle labels, OCR note redaction | 91 hits, then 0 real leaks (remaining hits were label words, e.g. "DECLARANT"; scanner fixed to ignore business words) |
| 3 | "Pelican" vessel names masked as a person | Display name "Pelican Agency" added as a person | Organisation filter for display names, protected vessel and carrier vocabulary | Vessel names kept (linking works) |
| 4 | OCR quality average 23.6, 58 pages withheld as unreadable | Rendered at fixed DPI, no deskew, `psm 6` only, quality measured by keywords | Native scan image + upscaling, projection-profile deskew, OSD + brute-force rotation, `psm 4`/binarised retries, quality = Tesseract confidence | Average 67.5; bundles now split into B/L + INV + PL; unreadable 48 (kept withheld on purpose) |
| 5 | A K1 classified as PERMIT; an invoice as NOTICE | First keyword match won ("Licence CA-…" in K1) | Scored classifier with headline weight and K1/K2 tie-break | K1 OCR 4 → 11 recognised |
| 6 | 24 `PERMIT_EX…` files unlinked | `\b` does not match after `_` in file names | File name `_` → space before reference search | Linked by job no. |
| 7 | Two-column OCR rows ("SELLER BUYER" / "[P1] [P2]") lost the parties | Label/value parser expected vertical layout | Layout-aware `party_roles()` on masked text | Consignee found on OCR invoices and B/Ls |
| 8 | Packing list gross weight = net weight | First "kg" number taken | Parse the TOTAL line (`Net … kg Gross … kg`) | Correct weights → no false weight mismatches |
| 9 | OCR container/B/L with one wrong character (`BLNU6S12947`) unlinked | Exact matching | Fuzzy match (ratio ≥ 90 = one character) against known references, marked `fuzzy-ocr-ref` | 318 → 381 linked documents (with the other fixes) |
| 10 | Exchange rate `4,3529` read as 43,529 | Comma treated as thousands | Rate column parsed as a decimal comma | OCR freight in MYR correct |
| 11 | "Permit not approved yet" counted as a release event | Release regex matched "approved" | Negative rule (`not yet`, `belum`, `pending`) | Hold intervals correct |
| 12 | Load test: web app crashed (`sqlite3 InterfaceError`) with 20 staff at once | One SQLite connection shared by request threads | One connection per thread | 0 errors, p95 ≈ 0.2 s |
| 13 | A ticket was processed twice | Two app instances could both claim a ticket | Atomic claim (`WHERE status='New'`), workers started once per process | 0 double processing in the load test |
| 14 | Hybrid retrieval answered "capital of France" | One shared stop word made a keyword hit | Stop words + keyword-only hits need ≥2 matching terms | Off-topic questions → "No matching procedure or case" |

| 15 | D&D matched the carrier invoice for all 30 export jobs but **0 of the import jobs with D&D**; every import was over by exactly one day (e.g. IM260001: 12 days used, invoice = 11 days → 6 chargeable × tiers = MYR 1,060) | I read TAR-01 §1.2 "free time starts on the day of discharge" as "discharge day = day 1"; the carrier counts elapsed days | Import count changed to elapsed days (`DD_IMPORT_COUNT=exclusive`), kept as a setting and documented | **100/100 jobs** now equal the carrier invoice (imports and exports) |
| 16 | Hybrid retrieval was *worse* than semantic (hit@1 0.65 vs 0.80) and answered all 3 off-topic questions | Equal-weight fusion let weak keyword hits push good semantic hits down; the threshold was not applied (settings read before `.env` loaded) | Semantic search decides relevance (threshold 0.795), BM25 only re-orders; `.env` loaded before settings | see run 2 |
| 17 | Engine report: "haulier shortage" was the primary cause of **52/100 jobs**; "missed cut-off" of most exports | Every pre-alert e-mail says "Pls arrange haulier … early to avoid demurrage"; every export gets a "Cut-off … docs needed" reminder | Routine notices (pre-alert, shipment advice, D&D invoice, cut-off reminder, D/O ready) never count as cause evidence; haulier and cut-off rules made specific ("no trailer", "missed cut-off", "next vsl") | Haulier 52 → 0 as primary cause. New distribution: no evidence 28, document mismatch 10, vessel delay 9, export permit 7, import permit 7, HS query 7, K2 query 6, valuation 6, duty 5, others ≤3. Accuracy: see the labelled test set |
| 18 | Index leak check flagged 9 procedure chunks (TAR-01 title "Carrier demurrage…", POL-02 title "Customer communication…") | Old junk "names" kept in the vault from before fix 2 (e.g. "Valued Customer") made common words count as name parts, so procedure titles were masked and flagged | Name parts and whole "names" made only of business words (customer, carrier, …) are never treated as people | 0 flagged chunks; procedure titles readable again |
| 19 | Retrieval threshold 0.795 did not take effect (run still showed 0.35) | A code edit silently failed to replace the line | Fixed, and the calibration table now prints the active threshold | see run 2 |

| 20 | Leak test flagged every trace line, a ticket's metadata and an event as containing an "e-mail"; the masked run log withheld all 40 model lines | Prompt ids were written `draft_reply@1.0#hash`, which the e-mail pattern reads as `reply@1.0` | Prompt id format `draft_reply:v1.0#hash` | False alarm removed; run log shows the model calls |
| 21 | 209 name-part and 20 address hits in `masked.db` documents | OCR text of scanned documents keeps fragments the dictionary cannot match. No code path sends this text to the model, and no screen shows it | **Data minimisation:** document text is no longer stored in masked.db; only extracted fields (references, numbers, party tokens) are kept; full text stays in staff-only raw.db | 0 hits in documents |
| 22 | 8 address hits in masked e-mails (these snippets *can* be sent as evidence; the privacy gate blocked 1 such call) | Addresses in signatures are split over lines, so the whole-address pattern did not match | Address street part and postcode+city part are also masked on their own | see run 2 of the leak test |
| 23 | Cause errors on IM260001 (vessel delay → predicted document mismatch) and IM260036 (duty → document mismatch) | A computed document mismatch weighed as much as an e-mail stating the hold, although differing documents do not prove the shipment was held for it | Computed mismatch weight 1.5 unless an e-mail/remark also mentions it | see run 2 |
| 24 | IM260033 (consignee not ready) and IM260059 (congestion) → predicted "no evidence" | A customer's own statement "our warehouse is full" had the lowest weight (1.0); the congestion e-mail used wording not in the rule ("gate-out appointments delayed") | Customer self-report of not being ready weighted 2.5 (statement against own interest); congestion wording broadened (`rules-2026-12-08c`) | see run 2 |
| 25 | EX260048, EX260049: labelled *missed cut-off*, predicted *K2 query*; IM260037: labelled *HS query*, predicted *permit* | Genuine ambiguity: the K2 query **caused** the missed cut-off (root cause vs outcome); for IM260037 the permit was approved after discharge **and** an HS query existed | Not changed (changing it would only fit these labels). The UI shows the second cause, and the party is the same (shipper), so the reply is still correct on who must act | — |

**Run 2 (after changes 20–24, `rules-2026-12-08c`):** cause accuracy **16/20 = 80%**, key evidence cited 15/20,
party 16/20, mismatch 20/20, D&D 56/56. By confidence: high 8/10, medium 1/2, low 5/6, none 2/2.
Fixed: IM260036 (duty), IM260033 (consignee not ready), EX260048 (missed cut-off). Still wrong:
IM260001 (vessel delay → mismatch: an e-mail mentions the discrepancy, so the mismatch is corroborated),
IM260037 (HS query → permit), EX260049 (missed cut-off → K2 query, see row 25), IM260059 (congestion →
consignee not ready, low confidence: the customer also said they could not receive).
**Caveat:** these changes were made after seeing the errors on the same 20 jobs, so 80% is optimistic; the
honest estimate for unseen jobs is run 1, **65%**. Two thirds of the remaining errors are "two real causes, picked
the other one", and the UI shows the second cause to the reviewer.

**Side effect checked:** with the mismatch no longer outweighing the duty e-mail, message S02 (IM260036) became a
manual hand-over instead of a draft. The duty e-mail is the only source, so confidence is *low*, and low confidence
always goes to a person (POL-02). Draft/manual decisions stayed 20/20.

## When the answer should not be trusted
- Confidence `low`, or a CONFLICT banner: two causes with different payers and similar weight.
- The primary cause rests only on a tracker remark or a customer message.
- D&D marked *accruing* (container not returned), or **UNATTRIBUTED** days.
- Documents linked by `heuristic` or `fuzzy-ocr-ref`, or OCR quality < 45.
- Template drafts (the model was unavailable): the wording is generic.
