# Security, load management and AI harness

## Security

| Requirement | Implementation | Where |
|---|---|---|
| Sign-in | bcrypt hashes, no default passwords (accounts created by CLI or admin with ≥10-character passwords), rate limit 10 attempts / 5 min / IP, constant-time-ish failure path, session cookie signed, SameSite=strict, 8 h | `app/store.py`, `app/main.py` |
| Role-based authority **on the server** | `require(permission)` on every route; ticket queries always filtered by `ticket_scope_sql(user)`; direct requests to hidden actions return 403 and are logged `DENIED` (tested: admin → approve = 403, ops → /admin = 403) | `app/main.py`, `app/store.py PERMS` |
| CSRF | Per-session token on every POST form, rotated at login | `csrf_ok()` |
| Secrets | `.env` only (gitignored), `.env.example` has placeholders; the bot token is used only in the URL of server-side requests, never logged; `vault.key` is generated locally and gitignored; the session secret is random if not set | `config.py`, `.gitignore` |
| Prompt injection | 1) Decisions are made by code before any model call (identity, ownership, routing). 2) An injection detector hands such messages to a person (`RX_INJECTION`, English + Malay). 3) The model has no tools: it can only return JSON text. 4) Prompts state that message, e-mail and document text is data. 5) The output is validated (evidence ids must exist; no promises, tokens or invented numbers). E-mails and documents enter only as masked evidence snippets; they cannot change routing. | `ai/agent.py`, `prompts/*.md` |
| Safe file handling | PDFs opened read-only from bytes with size (25 MB) and page (30) limits, encrypted PDFs rejected, nothing executed; uploads: `%PDF-` magic bytes, 15 MB limit, sanitised file name, opened in PyMuPDF before acceptance; file serving: allow-listed folders, path-traversal check, `.pdf` only, staff only, logged | `ingest/documents.py`, `/admin/procedures/upload`, `/files/` |
| Audit log | Logins (and failures), denials, ticket views, reveals of personal data, approvals (edited or unchanged, with masked diff), rejections, reassignments, chat links, uploads, re-index, file opens; ticket history shows who asked (chat), who approved, when, what changed, and the send result | `audit` + `ticket_events` tables, `/audit` |

## Load management

| Need | Design |
|---|---|
| Many customers at once | Telegram long-polling worker; each update is stored with `UNIQUE(update_id)` and the offset is saved **after** the commit, so nothing is lost and nothing is duplicated. A bounded pool (`AGENT_WORKERS=3`) processes tickets. Each ticket is claimed atomically (`UPDATE … WHERE status='New'`) so only one worker handles it. |
| Exactly-once reply | The outbox row is claimed `queued → sending`; marked `sent` only after Telegram confirms. A row found in `sending` after a restart is set to `check` for a person to verify, **never resent automatically**. Approval itself is atomic (a second approval returns 409). |
| Rate limits | Token bucket for model calls (`LLM_MAX_RPM`); login rate limit |
| Caching | Model answers are cached by (prompt version, model, input) hash; embeddings computed once at index time; OCR results cached by file hash |
| Timeouts / retries | Model call timeout 30 s, 3 attempts with backoff, circuit breaker (opens for 120 s after 3 failed calls); Telegram 35 s; SMTP 10 s; failed sends retried up to 5 times with backoff |
| Graceful degradation | Model down or slow: deterministic template draft built from verified facts (still needs approval) or manual hand-over. Chatbot shows the best cited passages. The dashboard shows Telegram status, `/health` shows model and circuit status. |
| Many staff | One SQLite connection per request thread in WAL mode (a shared connection failed under the load test and was fixed) |

**Load test** (`python -m fha.eval.loadtest --messages 120`): results in `docs/load_test_result.txt`. On the synthetic run: 40 messages + 20 re-delivered duplicates gave 40 tickets, 0 duplicates and 0 double processing. With the model OFF it still produced drafts and hand-overs. The interrupted send was not resent. 20 staff × 10 requests: p95 ≈ 0.2 s, 0 errors.

## AI harness

| Element | Implementation |
|---|---|
| Prompts | `prompts/draft_reply.md`, `prompts/staff_chat.md`, each with `# version:`; the run id records `name@version#sha256[:8]` |
| Tool calls / retrieval | No model tool-calling (safer): code calls the engine and retrieval, then passes results in. Retrieval is hybrid (local embeddings + BM25, RRF), procedures and cases kept separate, threshold for "no match". |
| Structured output | `response_format=json_object`; schema checked in `agent.validate()` / `chat.answer()` |
| Guardrails | Privacy gate before the call; after the call: cited evidence ⊆ facts, cited procedures ⊆ retrieved, every number in the reply must appear in the facts (anti-hallucination), no `[TOKEN]`, no promise/waiver/refund wording, leak scan of the reply |
| Retries / fallbacks | One retry with the validation errors fed back, then the template draft; staff are told it is a template |
| Tracing | `logs/llm_trace.jsonl`: run id, prompt id+version+hash, model, tokens in/out, latency, attempt, outcome (OK / ERROR / CACHE_HIT / BLOCKED / CIRCUIT_OPEN / RATE_LIMITED); masked input/output, leak-scanned before writing. The ticket stores the run id, prompt and validation errors and shows them in the UI. |
| Versioning | `ENGINE_VERSION`, `RULES_VERSION`, `AGENT_VERSION` stored with every ticket's metadata |
