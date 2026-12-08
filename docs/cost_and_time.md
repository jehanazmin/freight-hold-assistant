# Cost estimate and time saved

## Cost per run

**Model:** OpenAI `gpt-6-luna`, standard tier: **USD 0.10 per 1M input tokens, USD 0.50 per 1M output tokens**
(cached input USD 0.01). Source: OpenAI API pricing page https://developers.openai.com/api/docs/pricing,
as reported by several price trackers in Sep–Oct 2026; checked 8 Dec 2026.
**Embeddings:** local model (fastembed, ONNX), MYR 0 per call. The index is built once in about a minute.
**Exchange rate:** USD 1 = MYR 4.45 (assumption; update on the day).

Measured with `python -m fha.eval.cost --price-in 0.10 --price-out 0.50 --msgs-per-day 60 --chats-per-day 40`
after the evaluation runs (tokens come from `logs/llm_trace.jsonl`, not estimates):

| Item | Tokens in (mean) | Tokens out (mean) | USD per call | MYR |
|---|---|---|---|---|
| Customer message draft | **≈ 1,290** | **≈ 520** | **≈ 0.00039** | **≈ 0.0017** |
| Staff chatbot question | (see cost script output) | (see cost script output) | ≈ 0.00032 | ≈ 0.0014 |
| Per day (60 messages + 40 questions) | | | **USD 0.036** | **MYR 0.16** (MYR 3.52 per 22-day month) |

**Where the numbers come from:**
- **Draft:** measured in the message evaluation (`docs/eval_messages.txt`, latest run): 3 model drafts used
  3,863 input and 1,551 output tokens in total, so ≈ 1,290 in and 520 out per draft. Cost:
  1,290 × 0.10/1M + 520 × 0.50/1M ≈ USD 0.00039 (MYR 0.0017). That is close to the estimate made before
  measuring (≈ USD 0.0004).
- **Staff question:** cost derived from the measured per-day total, which comes from the trace via
  `python -m fha.eval.cost`: USD 0.036 = 60 × 0.00039 + 40 × c, so c ≈ USD 0.00032 (MYR 0.0014).
- **Messages that never reach the model:** in the message evaluation, 15 of 20 messages were decided by code
  before any model call (injection, unlinked sender, another customer's job, not enough evidence, no
  reference). They cost nothing. The per-day figure assumes every message reaches the model, so it is an
  upper bound.

**Volume justification:** 100 jobs over ~6 months in the exports, about 4 active customer messages per job per week
during holds, plus sales staff questions. This gives about 60 messages and 40 staff questions a day at peak (assumption).

**Customer messages without a model call:** unlinked senders, injections, another customer's job, not enough
evidence and no reference. On the sample set this is roughly half of the messages.

**How to reduce cost:**
- answer cache (identical facts + prompt version);
- facts minimised;
- only the 4 best procedure sections sent;
- code decides before the model is called;
- batch API (half price) for the chatbot's non-urgent questions;
- cached input pricing for the fixed system prompt.

## Time saved per question

"Before" minutes are estimates from the README's description of today's process (assumptions below).

**"After" total: measured on the prototype.** The audit log records when a staff member opens a ticket and when they
approve it (`python -m fha.eval.review_time`). The one complete review was ticket #8, also shown in the demo video:
the staff member read the evidence, timeline, D&D table and mismatch check, opened a citation, checked the
reminder e-mail and approved. It took **2.8 minutes** from opening to approval, rounded to **3 minutes**.
Six other approvals took 0.0–0.7 minutes. They were re-approvals of tickets already read earlier, so they
do not represent a full review and are not used. This is a small sample (one complete review). A larger timed
session would give a firmer figure.

The split over the steps is an **estimate** of where the 3 minutes go. With the prototype, the staff member checks
what the ticket screen already shows instead of collecting it.

| Step | Before (minutes) | After (minutes, estimated split) |
|---|---|---|
| Identify the job / B/L / container | 2 | 0.1 |
| Job system, customs portal, permit status | 6 | 0.4 |
| E-mails and Ops tracker | 8 | 0.6 |
| Scanned documents and mismatch check | 6 | 0.5 |
| D&D days, amount, who caused which days | 8 | 0.7 |
| Find procedure / similar cases | 4 | 0.3 |
| Write the reply (check, edit and approve the draft) | 5 | 0.4 |
| **Total** | **39** | **3 (measured)** |

**Time saved: 36 minutes per question (92%).** Before 39 min → after about 3 min of staff time, plus 9–14 seconds
of automatic processing before the ticket appears.

**Assumptions:**
- An experienced executive with all systems open.
- A D&D question (a plain "why held?" question skips the D&D step: before ≈ 31 min).
- Excludes waiting for replies from customs or carriers.
- "After" excludes the agent's processing time (seconds), but includes all human review.
