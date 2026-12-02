# FactThread — Alpha 0 plan (proposal, not executed)

Status: **proposal for Nancy's decision (Release Readiness Sprint, item D).** Nothing in this file has been run:
no real model call, no real web retrieval, no deployment, no configuration change. Each phase starts only after
Nancy explicitly authorizes it. Numbers marked *proposed* are for her to decide; numbers marked *verified* come
from the official Cerebras documentation cited in §3; anything marked *unverified* has a conservative placeholder.

## 1. Scope

| Item | Alpha 0 |
|---|---|
| Testers | **1: the project owner (Nancy).** No other users, no sign-up, no public URL |
| Duration | **7 days** from the first authorized real call, then stop and review |
| Provider | **Cerebras free trial only**, model `gpt-oss-120b` (`FACTTHREAD_PROVIDER=cerebras`) |
| Paid spend | **$0.** No credit purchase, `FACTTHREAD_ALLOW_PAID` unset (false), no paid model, no automatic paid fallback |
| Model requests | **at most 100 in total** (*proposed*), including 429s and requests whose answer was discarded |
| Other fallbacks | `FACTTHREAD_OPENROUTER_FALLBACK=0` set explicitly (its code default is **on**); no automatic provider switch (the chain for `gpt-oss-120b` with provider `cerebras` has exactly one entry) |
| Inputs | Only authorized public inputs (§6). No sensitive or personal documents |
| Environment | A separate alpha checkout and data directory (§7); production services 8124/8000, the prod checkout, `main`, the DB and the env vars are not touched |
| Path | **Baseline only** (§4). Experimental adaptive reading stays off |

Out of scope (scope freeze, item E): the CEM demo, Judge integration, new agents, retrieval redesign, benchmarks,
v6, P4 adoption, major UI redesign, image authenticity, accounts and sharing.

## 2. Configuration (alpha process only)

```
FACTTHREAD_PROVIDER=cerebras            FACTTHREAD_SCHEDULER=1           FACTTHREAD_UNIFIED_INPUT=1
FACTTHREAD_OPENROUTER_FALLBACK=0        FACTTHREAD_ALLOW_PAID=           (unset = false)
FACTTHREAD_OFFLINE=                     (unset: real calls; only after authorization)
FACTTHREAD_SCHED_STATE_DIR=<alpha dir>/sched   (ledger + request counter survive restarts)
FACTTHREAD_SCHED_CEREBRAS_RPM=4         FACTTHREAD_SCHED_CEREBRAS_TPM=24000
FACTTHREAD_SCHED_CEREBRAS_RPD=40        FACTTHREAD_SCHED_CEREBRAS_TPD=300000
FACTTHREAD_SCHED_CEREBRAS_SAFETY=1.0    (the numbers above already include the margin)
FACTTHREAD_SCHED_CEREBRAS_SHARED_RPM=4  FACTTHREAD_SCHED_CEREBRAS_SHARED_TPM=24000
FACTTHREAD_SCHED_CEREBRAS_SHARED_RPD=40 FACTTHREAD_SCHED_CEREBRAS_SHARED_TPD=300000
FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS=<phase cap, cumulative: 10 → 40 → 100>
FACTTHREAD_SCHED_ON_RATE_LIMIT=stop     FACTTHREAD_JUDGE_CONCURRENCY=1   FACTTHREAD_RETRIEVAL_CONCURRENCY=1
FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS=4096    FACTTHREAD_RATE_LIMIT_PER_MIN=10
FACTTHREAD_AUTH=token  FACTTHREAD_AUTH_TOKENS_FILE=<alpha dir>/tokens.json   FACTTHREAD_RETENTION_DAYS=14
experimental flags unset (defaults off): FACTTHREAD_ADAPTIVE_READING, FACTTHREAD_ITERATIVE_RETRIEVAL,
  FACTTHREAD_PASSAGE_FALLBACK, FACTTHREAD_CITATION_SUBSPAN, FACTTHREAD_CLAIM_EVIDENCE_MAP,
  FACTTHREAD_CITATION_PROMPT_EXPERIMENT, FACTTHREAD_PASSAGE_COVERAGE, FACTTHREAD_NO_RELEVANT_PASSAGE
```

RPM, TPM, RPD and TPD can each be configured (per model and per shared account pool). The configured budget is
deliberately well below the provider limits. `MAX_REQUESTS` counts every attempt sent, including 429s. With the
state dir set, the count survives restarts, so it works as the cumulative cap for the alpha. Keys stay in the
server-side `.env`; they never reach the browser, store, exports or logs.

## 3. Cerebras free-tier limits for `gpt-oss-120b`

Sources (official Cerebras documentation only, accessed **2026-12-02**):
[Rate Limits](https://inference-docs.cerebras.ai/support/rate-limits) ·
[OpenAI GPT OSS model page](https://inference-docs.cerebras.ai/models/openai-oss).

| Limit | Official value (Free Trial) | Status | Alpha 0 setting |
|---|---|---|---|
| Requests per minute | 5 | verified | 4 |
| Uncached tokens per minute | 30K | verified | 24,000 |
| Total tokens per minute (incl. cached) | 90K | verified | not set (uncached is the binding bucket) |
| Tokens per hour | 1M | verified (Rate Limits page) | not set (TPD below is stricter) |
| Tokens per day | 1M | verified | 300,000 |
| Requests per day | not published | **unverified** | 40 (placeholder) |
| Context window / max output | 65k / 32k tokens (free tier) | verified (model page) | completion cap 4,096 |
| How limits work | token bucket, continuous refill; any metric can trigger a 429; per organization, per model; the estimate uses input + `max_completion_tokens` before the request runs | verified | scheduler buckets match |

**Important finding: Cerebras has no permanently free tier.** The docs say the Free Trial is $5 of credits,
granted only after a verified payment method is added, and the credits expire 30 days after they are granted.
When the credits are used up or expire, access stops until credits are purchased, and there is "no charge
until you choose to purchase additional credits". For Alpha 0 this means:

* $0 paid spend holds only as long as nobody buys credits. Buying credits would move the account to the paid
  Developer tier, so it is a stop condition.
* Before Phase 1 these must be checked in the Cloud Console (they could not be checked from the docs):
  the grant date of Nancy's trial credits and whether they are still valid for 7 days, the remaining balance,
  that the org is still on the Free Trial tier, and the Limits page values for the org. All are **unverified**.
* The docs give per-token prices of $0.35/M input and $0.75/M output. At the 100-request cap with roughly 10k
  tokens per request, Alpha 0 would use about 1M tokens, worth roughly $0.5 of trial credit (*estimate*).

## 4. Baseline vs experimental path

* **Baseline (the only path in Alpha 0):** the default pipeline as shipped: search → fetch → passages → judge
  with the default mode, scheduler on, every experimental flag off. The flag-off byte-parity test
  (`tests/test_adaptive_integration.py`) covers that this path is unchanged.
* **Experimental adaptive path (`FACTTHREAD_ADAPTIVE_READING` and related flags): never the default, not part of
  Alpha 0.** G5 has not passed. It can be considered for a later alpha only after G5 passes and Nancy decides
  separately. P4, E1, v6 and CEM also stay off.

## 5. Phases

| | Phase 1: smoke test | Phase 2: workflow test | Phase 3: daily usage |
|---|---|---|---|
| Days | day 1 | days 2–3 | days 4–7 |
| Model requests (cumulative cap) | ≤ 10 (cap 10) | ≤ 30 more (cap 40) | ≤ 60 more (cap 100) |
| Daily token cap | 100K | 200K/day | 300K/day |
| What | 3 single claims from the public R1–R8 cases; one cancel during a check; check the ledger and logs | 1 pasted public article (≤ 3 claims), 1 public URL, 1 public PDF; follow-ups that make no model call; one deliberate 429 is **not** provoked | Nancy's own normal use on authorized inputs, ≤ 15 requests/day |
| Stop conditions (any one) | any 429 not matching the documented limits; any request to a provider other than Cerebras; any `unknown_needs_resolution` entry; any key or token in a log; any crash losing a job | same as Phase 1, plus a verdict published after a cancel, or a citation that points to text not in the evidence | same, plus the cap reached, credits under $1, credit expiry within 24 h, or any purchase prompt or tier change |
| Failure handling | stop the process; record it in the failure log; `scheduler_admin.py list`, resolve unknown requests by hand (never resend automatically); fix offline, then restart only with Nancy's OK | same | same; a 429 parks or stops by policy, and the earliest retry time is shown |
| Data retention | alpha data dir only; extracted text and verdicts kept 14 days; uploads never kept | same | same; purge (`--purge-older-than-days 14`, `--purge-expired-pages`) at the end |
| Rollback | stop the alpha process; unset `FACTTHREAD_SCHEDULER` / `FACTTHREAD_UNIFIED_INPUT` (both tested byte-identical / 404) | same | same; delete the alpha data dir after exporting the failure log; production is never touched |

Exit from each phase: Nancy reviews the ledger (requests and tokens charged), the failure log and the results,
then authorizes the next phase, or not.

## 6. Authorized inputs

* Allowed: the public R1–R8 development cases (regression use only), the synthetic offline corpus claims, claims
  Nancy writes herself, and public web pages, PDFs and articles she chooses for a single check.
* Not allowed: sensitive or personal documents (her own or anyone else's), private or paywalled full texts, the
  frozen and held-out evaluation material (G5, `FROZEN.json`, `FROZEN_P4.json`, gold labels, fresh sets), files
  moved out by the content audit, and anything from `data/runs`.
* Inputs and fetched page text are sent to Cerebras (model) and DuckDuckGo (search). Pages are fetched from
  the public web. Real web retrieval is part of what Phase 1 authorizes.

## 7. Separate environment

* A separate checkout of the tagged alpha commit (for example `~/FactThread-alpha`), with its own `data/web/`
  (jobs, articles, uploads, `factthread.db`), its own scheduler state dir and its own tokens file. It shares no
  data with production (`~/FactThread`, ports 8124/8000) or with the offline dev data.
* Bound to `127.0.0.1` on a port that isn't 8124 or 8000 (proposed: 8220). No tunnel.

## 8. Logging and reporting

* Keep: run and stage statuses, scheduler outcomes and the ledger (requests sent, tokens charged, the provider
  status of cancelled requests), and an HTTP access log without bodies.
* Never log: API keys, auth tokens, upload bodies.
* Failure log: one private file. Each entry records the time (America/New_York), the run or article id, the
  action, the status shown, the scheduler outcome, whether a request was sent, and the resolution.
* The feedback buttons record Nancy's own feedback. They are not reported as review by an independent person.

## 9. Readiness checklist

- [ ] Nancy approves this plan, the 100-request cap, the phase budgets and the input rules.
- [ ] Release Readiness commits reviewed; full suite and the offline network guard pass on the alpha commit (0 outbound attempts).
- [ ] Fresh-clone test run passes without private data.
- [ ] Cancellation semantics verified offline (cancel → `cancelled`, provider status kept, no late verdict).
- [ ] Cloud Console checked: Free Trial tier, credit balance, grant/expiry date ≥ 7 days away, Limits page matches §3. No purchase made.
- [ ] Alpha checkout and data dir created; env as in §2; `FACTTHREAD_OPENROUTER_FALLBACK=0`, `FACTTHREAD_ALLOW_PAID` unset; experimental flags off.
- [ ] `scheduler_admin.py list` shows no unknown requests, and the request counter is 0 before Phase 1.
- [ ] Offline dry run in the alpha environment (`FACTTHREAD_OFFLINE=1`) passes, including the scheduler and cancel scenarios.
- [ ] Rollback rehearsed once offline (unified off → 404; scheduler off → unscheduled path).
- [ ] Failure log file created; stop conditions printed next to the run.
- [ ] Content audit follow-ups decided, or explicitly deferred (they are not alpha blockers).
- [ ] Nancy's written authorization for Phase 1, which covers real model calls and real web retrieval.
