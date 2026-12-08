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
| Customer message draft (incl. retry share) | *measured* | *measured* | *…* | *…* |
| Staff chatbot question | *measured* | *measured* | *…* | *…* |
| Per day (60 messages + 40 questions) | | | **USD 0.036** | **MYR 0.16** (MYR 3.52 per 22-day month) |

**Expected size (before measurement):** a draft prompt is about 2,000–3,000 input tokens (facts + 4 procedure
sections) and about 150–250 output tokens. That is ≈ USD 0.0004 (MYR 0.002) per message, about MYR 0.15 a day.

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

"Before" minutes are estimates from the README's description of today's process (assumptions below). "After" is
**measured on the prototype** with a stopwatch on 5 demo tickets: from opening the ticket to clicking
*Approve & send*, including reading the evidence.

| Step | Before (minutes) | After (minutes) |
|---|---|---|
| Read the message, identify the job / B/L / container | 2 | 0 (agent) |
| Job system screen + customs portal + permit status | 6 | 0 (engine) |
| Search shipping-line e-mails and the Ops tracker | 8 | 0 (linked evidence) |
| Open scanned documents, compare B/L / invoice / packing list / declaration | 6 | 0 (mismatch check) |
| Work out D&D days, amount and who caused which days (D&D questions) | 8 | 0 (calculated in code) |
| Find the right procedure / remember similar cases | 4 | 0 (citations) |
| Write the reply | 5 | 0 (draft) |
| **Review the evidence, citations and draft; edit; approve** | 0 | *measured, e.g. 3–5* |
| **Total** | **39** | ***measured*** |

Time saved: 39 − *after* minutes (*%*).

**Assumptions:**
- An experienced executive with all systems open.
- A D&D question (a plain "why held?" question skips the D&D step: before ≈ 31 min).
- Excludes waiting for replies from customs or carriers.
- "After" excludes the agent's processing time (seconds), but includes all human review.
