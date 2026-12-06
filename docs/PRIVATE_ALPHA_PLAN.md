# FactThread — Private Alpha (Alpha 0) plan

Status: **approved configuration (Nancy, Private Alpha Preflight).** Approved so far: preparing the alpha
environment and the offline preflight. **Not approved yet: any real model request or real web retrieval.**
Phase 1 starts only after Nancy's separate written authorization (draft in the preflight report); every later
phase, and the optional adaptive configuration in Phase 2, needs its own authorization. Numbers marked *verified*
come from the official Cerebras documentation cited in §3; *unverified* values have conservative placeholders.

## 1. Scope

| Item | Alpha 0 |
|---|---|
| Testers | **1: the project owner (Nancy).** No other users, no sign-up, no public URL |
| Duration | **7 days** from the first authorized real call, then stop and review |
| Provider | **Cerebras free trial only**, model `gpt-oss-120b` (`FACTTHREAD_PROVIDER=cerebras`) |
| Paid spend | **$0.** No credit purchase, `FACTTHREAD_ALLOW_PAID` unset (false), no paid model, no automatic paid fallback |
| Model requests | **at most 100 in total**, cumulative caps 10 / 40 / 100 by phase, including 429s and requests whose answer was discarded |
| Other fallbacks | none. `FACTTHREAD_OPENROUTER_FALLBACK` is now **off by default** (intentional change, `docs/PROVIDER_SAFETY_DEFAULTS.md`) and is also set to `0` explicitly; the alpha guard refuses to start if it is on. The chain for `gpt-oss-120b` with provider `cerebras` has exactly one entry |
| Inputs | Only authorized public inputs (§6). No sensitive, personal or private documents |
| Environment | A separate alpha checkout and data directory (§7), `127.0.0.1:8220` only; production services 8124/8000, the prod checkout, `main`, the DB and the env vars are not touched |
| Path | **Phase 1: baseline only** (§4). Phase 2 may add the optional adaptive configuration only with separate authorization. Phase 3 is decided from the Phase 1–2 results |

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
FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS=<cumulative token admission limit: 100000 in Phase 1; persisted, never refills>
FACTTHREAD_DEFAULT_MAX_COMPLETION_TOKENS=4096   (output cap sent to the provider AND the per-request output reservation)
FACTTHREAD_SCHED_ON_RATE_LIMIT=stop     FACTTHREAD_JUDGE_CONCURRENCY=1   FACTTHREAD_RETRIEVAL_CONCURRENCY=1
FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS=4096    FACTTHREAD_RATE_LIMIT_PER_MIN=10
FACTTHREAD_AUTH=token  FACTTHREAD_AUTH_TOKENS_FILE=<alpha dir>/tokens.json   FACTTHREAD_RETENTION_DAYS=14
FACTTHREAD_ALPHA=1     FACTTHREAD_ALPHA_PHASE=<1|2|3, the authorized phase>    FACTTHREAD_ALPHA_PORT=8220
FACTTHREAD_ALPHA_FORBIDDEN_ROOTS=/Users/nancywu/FactThread   (the prod checkout)
FACTTHREAD_ALPHA_SESSION_LOG=<alpha dir>/logs/sessions.jsonl
FACTTHREAD_EVIDENCE_MODE=live           (real runs only; offline runs may not set it)
FACTTHREAD_PAGE_CACHE_DIR=<alpha dir>/evidence_cache_live   (absolute, outside every checkout, not an offline cache)
FACTTHREAD_RUN_ANNOTATIONS=<alpha dir>/annotations/phase1_annotations.json   (optional sidecar run markers)
offline preflight only: FACTTHREAD_OFFLINE=1  FACTTHREAD_DRY_RUN_SCHED_STATE_DIR=<alpha dir>/dryrun_ledger
unadopted experiments unset (defaults off; the guard refuses them): FACTTHREAD_PASSAGE_FALLBACK,
  FACTTHREAD_CITATION_SUBSPAN, FACTTHREAD_CLAIM_EVIDENCE_MAP (CEM), FACTTHREAD_CITATION_PROMPT_EXPERIMENT (P4),
  FACTTHREAD_PASSAGE_COVERAGE, FACTTHREAD_NO_RELEVANT_PASSAGE (E1 arm B), FACTTHREAD_COMPOUND_POLICY,
  FACTTHREAD_PROVENANCE_VERDICTS
FACTTHREAD_ADAPTIVE_READING unset (Phase 2 only, with FACTTHREAD_ALPHA_ADAPTIVE_AUTHORIZED=1, see §4)
baseline defaults kept as shipped: FACTTHREAD_ITERATIVE_RETRIEVAL (default ON in the web app, part of the
  baseline), FACTTHREAD_CITATION_AUDIT_L2=flag (display only), default mode "deep"
```

**Alpha guard** (`scripts/alpha_guard.py`, active only with `FACTTHREAD_ALPHA=1`). The server refuses to start, and
`llm_client.call_with_fallback` refuses every provider attempt *before any key lookup*, unless: the port is 8220
(never 8000/8124), the checkout is not the prod checkout, token auth is on, the unadopted experiments are off,
and, for real calls, the scheduler is on, the provider is `cerebras` only, OpenRouter and paid fallback are off,
`FACTTHREAD_SCHED_STATE_DIR` is set, all five Cerebras budgets (RPM, TPM, RPD, TPD, MAX_REQUESTS ≤ 100) are set,
and `FACTTHREAD_ALPHA_PHASE` names a phase. So a real model call with the scheduler disabled is technically
impossible in the alpha configuration (`tests/test_alpha_guard.py`). Offline runs must use a dry-run ledger that is
not the real ledger, so simulated requests never count against the real budget.

**Fail-fast:** a request whose token estimate exceeds the capacity of any bucket (per model or shared pool) is
refused at once with `too_large` (`RequestTooLarge`), naming the bucket and its capacity; nothing is sent and
nothing waits (`tests/test_scheduler_fail_fast.py`).

`TPD` is a rolling bucket that refills continuously (capacity per 24 h), so by itself it is **not** a cumulative cap.
The cumulative token budget is `MAX_TOKENS`. It is an **admission limit based on conservative reservations, not an
absolute hard cap on provider usage.**

* *What is counted.* At admission the scheduler (under its lock, one request at a time, FIFO) refuses a request when
  `tokens_charged + new reservation > MAX_TOKENS`. `tokens_charged` = real usage of settled requests (the provider's
  reported total replaces the reservation when the answer arrives) + the full reservation of every request still in
  flight + the reservation kept for timed-out or errored requests (their real usage is unknown). It is persisted in
  the ledger, never refills, and survives restarts. A request cancelled before it is sent gets its reservation back.
* *Reservation = input estimate + maximum output.* Input estimate = ⌈characters / 4⌉ of the system + user messages;
  maximum output = `FACTTHREAD_DEFAULT_MAX_COMPLETION_TOKENS` (4,096 in the alpha), which is also sent to the provider
  as `max_completion_tokens` so output is really capped. Without it a judge call is sent uncapped while only 2,048
  tokens are reserved; the guard therefore refuses to start a real alpha without it (default behaviour of the
  product, with the variable unset, is unchanged).
* *After the budget is reached* every further request is refused as `budget_exhausted`, nothing is sent, and the run
  shows "预算已用尽" (below).
* *Limits of the guarantee.* The total can still exceed `MAX_TOKENS`, by at most the excess of one request's real usage
  over its reservation (judge concurrency 1 and RPM 4 keep at most one request in flight; the excess is reconciled at
  settlement, so it does not accumulate). Causes: (a) input under-count: ⌈chars/4⌉ is right for English prose but
  non-English or symbol-heavy text can reach about 1 token per character, up to ~4× the input estimate (for a
  maximum-size packet of ~20K characters, up to ~15K tokens above the reservation; for the typical ~8K-character
  prompt, up to ~6K); (b) a provider that ignores `max_completion_tokens` (up to the 32K free-tier maximum output,
  i.e. up to ~28K above the reservation); (c) a timed-out or cancelled-in-flight request whose real usage is never
  reported. Worst case for Phase 1 is therefore about 100,000 + ~15K (input under-count, no ignored output cap), or
  + ~28K if the output cap were ignored. English public inputs are expected to stay below the reservation.
* *Realistic admission.* Typical deep-baseline judge request: ~8.2K characters of prompt ≈ 2.0K input tokens + 4,096
  output = **≈ 6.1K reserved**; a maximum-size packet (12,000 characters of passages) ≈ 5.0K + 4,096 = **≈ 9.1K**.
  The 100K limit admits about 16 reservations of the first kind or 11 of the second even if none settled to a lower
  real usage, so the 10-request cap, not the token budget, is expected to bind first (10 × 9.1K = 91K < 100K). A
  32K output cap would not work: 100K / (2K + 32K) admits only 2–3 requests.
* *Truncation risk of the 4,096 cap.* gpt-oss reasoning tokens count toward the output cap; a reply cut off at the cap
  fails validation and triggers a repair request (which also counts toward the 10).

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

* **Baseline (Phase 1, and the default in every phase):** the pipeline as shipped: search → fetch → passages →
  judge, default mode, iterative retrieval on (its shipped default), scheduler on, every unadopted experiment
  off. The flag-off byte-parity tests cover that this path is unchanged; the one intentional behaviour change is
  the OpenRouter fallback default (off).
* **Optional adaptive experimental configuration (Phase 2 only):** `FACTTHREAD_ADAPTIVE_READING=1` together with
  `FACTTHREAD_ALPHA_ADAPTIVE_AUTHORIZED=1` and `FACTTHREAD_ALPHA_PHASE=2`. It needs Nancy's separate authorization,
  is **not** the default, is **not** an adoption decision, and does not change G5 (G5 has not passed). Runs with it
  are recorded as experimental and are compared against baseline runs, never mixed into them.
* **Always off:** P4 (citation prompt experiment), CEM (claim–evidence map), E1 arm B (no-relevant-passage), and
  the other unadopted flags in §2. No v6.

## 5. Phases

| | Phase 1: smoke test | Phase 2: workflow test | Phase 3: daily usage |
|---|---|---|---|
| Days | day 1 | days 2–3 | days 4–7 |
| Cumulative request cap (`MAX_REQUESTS`) | **10** | **40** | **100** |
| Cumulative token admission limit (`MAX_TOKENS`) | **100K** (reservation-based, see §2; not an absolute cap) | set at that phase's authorization (≥ Phase 1 total) | set at that phase's authorization |
| Daily token bucket (`TPD`, configured) | 100K | 200K | 300K |
| Configuration | baseline only | baseline; optional adaptive config only with separate authorization (§4) | decided from the Phase 1–2 results, authorized separately |
| What | the 3 public smoke claims; one cancel during a check; check the ledger and logs | 1 pasted public article (≤ 3 claims), 1 public URL, 1 public PDF; follow-ups that make no model call; no deliberate 429 | Nancy's own normal use on authorized inputs, ≤ 15 requests/day |
| Exit | Nancy reviews ledger, failure log and results, then authorizes the next phase, or not | same | end of alpha: review and purge |

**Stop conditions (every phase; any one stops the alpha process at once):**

* *Balance:* Cerebras trial credit balance under $1, or not readable.
* *Expiry:* trial credits expire within 24 h, or the expiry date cannot be confirmed.
* *Purchase prompt:* any prompt to buy credits, add a paid plan or change tier; any tier change. Nothing is bought.
* *Quota anomaly:* a 429 that does not match the documented limits, ledger counts that disagree with the console,
  the cumulative request or token cap reached (`budget_exhausted`), any `unknown_needs_resolution` entry, any request to a provider other than Cerebras.
* *Safety:* any key or auth token in a log, store or export; a crash that loses a job; a verdict published after
  a cancel; a citation pointing to text that is not in the evidence; any sensitive input submitted by mistake.

**Budget exhausted display:** a run stopped by the local request or token budget ends with the judge stage
"预算已用尽", the note "…预算已用尽，没有发出模型请求…这不是限流，不会自动重试", no retry button, and `budget_exhausted`
(kind `requests` or `tokens`) in the run view, export and article report; article reports count it separately from
pending claims. It is never shown as a verdict or as a temporary rate limit.

**Failure handling:** stop the process; record the entry in the failure log; `scheduler_admin.py list` and
resolve unknown requests by hand (never resend automatically); fix offline; restart only with Nancy's OK.

**Rollback (this order):** (1) stop the alpha service (`kill` the 8220 process); (2) disable the real provider:
start again only with `FACTTHREAD_OFFLINE=1` (no provider is reachable; no real ledger entry); (3) switch to
offline use, or restore the previous alpha commit in the alpha checkout (`git checkout <commit>`) and start it
offline first. Turning the scheduler off is never a rollback step: the guard refuses real calls without it.
Production is never touched. Rehearsed offline in the preflight.

**Per-run record:** every server start appends a session record to `FACTTHREAD_ALPHA_SESSION_LOG` (code version
with a tracked-changes flag, offline/real mode, phase, provider, model, the five budgets, and all `FACTTHREAD_*`
flags with key/secret/password names removed); each run's metadata carries the same record as
`meta.alpha_session`.

**Data retention:** alpha data dir only; extracted text and verdicts kept 14 days; uploads never kept; purge with
`--purge-older-than-days 14` and `--purge-expired-pages` at the end.

## 6. Authorized inputs

* Allowed: the 3 public smoke claims (Phase 1), the public R1–R8 development cases (regression use only), the
  synthetic offline corpus claims, claims Nancy writes herself, and public web pages, PDFs and articles she
  chooses for a single check.
* Not allowed: sensitive or personal documents (her own or anyone else's), private or paywalled full texts, the
  frozen and held-out evaluation material (G5, `FROZEN.json`, `FROZEN_P4.json`, gold labels, fresh sets), files
  moved out by the content audit, and anything from `data/runs`.
* Inputs and fetched page text are sent to Cerebras (model) and DuckDuckGo (search). Pages are fetched from
  the public web. Real web retrieval is part of what Phase 1 authorizes.

## 7. Separate environment

* A separate checkout of the tagged alpha commit (for example `~/FactThread-alpha`), with its own `data/web/`
  (jobs, articles, uploads, `factthread.db`), its own scheduler state dir and its own tokens file. It shares no
  data with production (`~/FactThread`, ports 8124/8000) or with the offline dev data.
* Bound to `127.0.0.1:8220` (the guard refuses any other port, and 8000/8124 always). No tunnel.
* Two ledgers: the real ledger (`FACTTHREAD_SCHED_STATE_DIR`, must read 0 requests before Phase 1) and the
  dry-run ledger (`FACTTHREAD_DRY_RUN_SCHED_STATE_DIR`) for offline rehearsals.

* **Evidence cache isolation (Phase 1 remediation, 2026-12-02).** Phase 1 claim 1 reused two synthetic test pages:
  `tests/test_search_evidence.py` called `investigate()` without `cache_dir`, so the suite wrote fixture pages into
  the repository default cache `data/dev/url/cache`, which the real alpha server also read (24 h TTL). Now:
  the tests use a temporary cache; real alpha reads only `FACTTHREAD_PAGE_CACHE_DIR` (the guard refuses a path
  inside the repository, the prod checkout or an offline directory, a cache marked for another mode, or unmarked
  page copies); with `FACTTHREAD_EVIDENCE_MODE=live` every saved page carries an acquisition record (mode, URL,
  fetch time, content hash) and every cache read re-checks it, so synthetic/injected copies and legacy copies of
  unknown provenance are never reused (they are moved to `rejected/`, never deleted). Without these variables
  (dev, tests, frozen evals) behaviour is unchanged.

## 8. Logging and reporting

* Keep: run and stage statuses, scheduler outcomes and the ledger (requests sent, tokens charged, the provider
  status of cancelled requests), and an HTTP access log without bodies.
* Never log: API keys, auth tokens, upload bodies.
* Failure log: one private file. Each entry records the time (America/New_York), the run or article id, the
  action, the status shown, the scheduler outcome, whether a request was sent, and the resolution.
* The feedback buttons record Nancy's own feedback. They are not reported as review by an independent person.

## 9. Readiness checklist

- [x] Nancy approved the configuration (1 tester, 7 days, ≤ 100 requests, $0, Cerebras trial only, separate checkout, 8220, no sensitive documents).
- [x] OpenRouter fallback default off; paid off; tests added.
- [x] Content audit follow-ups: frozen-eval third-party files, the rebuttal example and the session notes moved out of the tree (private copies with SHA-256 manifest). Third-party text remains in git **history** (no rewrite approved).
- [x] Scheduler fail-fast for oversized requests; alpha startup/runtime guard; separate dry-run ledger (tests).
- [ ] Full suite, offline network guard and fresh clone pass on the alpha commit (see preflight report).
- [ ] Offline preflight in the alpha environment: auth, end-to-end dry run, cancel, budgets, failure log, retention, guard refusals, rollback rehearsal; real ledger 0 requests.
- [ ] Cloud Console checked by Nancy: Free Trial tier, balance, expiry ≥ 7 days away, Limits page matches §3. No purchase.
- [ ] GitHub visibility decided by Nancy (manual).
- [ ] Nancy's written authorization for Phase 1 (real model calls and real web retrieval, ≤ 10 requests).
