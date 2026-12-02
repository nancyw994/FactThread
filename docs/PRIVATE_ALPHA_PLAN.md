# FactThread — Private Alpha plan (DRAFT, not executed)

Status: **planning document only (Sprint 2, item 8).** Nothing in this file has been run. No real provider call,
no deployment, no invitation, and no configuration change has been made for it. Every step below needs Nancy's
explicit go-ahead first; numbers marked *proposed* are starting points for that decision, not settings.

## 1. Scope

* A handful of invited testers (proposed: ≤ 5, named in advance) use the unified chat page (`/unified`,
  `FACTTHREAD_UNIFIED_INPUT=1`) on a server Nancy runs. No public sign-up, no public URL.
* Flags for the alpha: `FACTTHREAD_UNIFIED_INPUT=1`, `FACTTHREAD_SCHEDULER=1`, `FACTTHREAD_OFFLINE` **off**,
  P4 off, E1 off, no v6, no paid fallback, no OpenRouter fallback, no automatic provider switch.
* What testers can do: check one claim; check a pasted text, URL or PDF (extract → select → verify); ask the
  record-based follow-ups (no model call); start follow-up tasks (recheck, challenge, compare, primary source).
* Out of scope: image authenticity, accounts/sign-up, sharing, any judge/pipeline change, any new experiment.

## 2. Provider configuration

* Only providers and keys already configured server-side (`.env`, never in the browser, store, exports or logs).
  Free tiers only; `paid_fallback` and `openrouter_fallback` stay false (the UI already states this per run).
* One scheduler per provider/model, attached to one **shared account pool per provider + key name**
  (`scripts/llm_client.shared_pool_for`): models behind the same key are not assumed to have separate quotas.
* Before the alpha, write the observed published limits of each key into the environment, with safety 0.9:
  `FACTTHREAD_SCHED_<PROVIDER>_<RPM|TPM|RPD|TPD>` (per model) and
  `FACTTHREAD_SCHED_<PROVIDER>_SHARED_<RPM|TPM|RPD|TPD>` (account). Unknown limits stay unset and are
  discovered only from 429s / `x-ratelimit-*` headers (which can only make buckets stricter).
* `FACTTHREAD_SCHED_STATE_DIR` set to a private directory so the ledger and pool state survive restarts.

## 3. Request and token budgets (*proposed*)

| Budget | Proposed value | Enforced by |
|---|---|---|
| Work-starting HTTP requests per tester | 10 / minute | `FACTTHREAD_RATE_LIMIT_PER_MIN` (per user with auth on) |
| Model requests per process (all testers) | hard cap via `FACTTHREAD_SCHED_MAX_REQUESTS` per scheduler | scheduler `budget_exhausted` |
| Daily tokens per provider account | ≤ 70 % of the free-tier TPD | `..._SHARED_TPD` with safety 0.9 |
| Claims per document batch | 3 (existing `max_select`) | article workflow |
| Judge concurrency | 1 (existing default) | `FACTTHREAD_JUDGE_CONCURRENCY` |
| Alpha length | 2 weeks, then stop and review | manual |

When a budget is reached the run ends with a visible status (`budget_exhausted`, `parked`, `rate_limited`); nothing
switches provider or pays.

## 4. Rate-limit policy

* On 429: policy `stop` for the key's pool by default (every model behind the key parks until `retry_at`);
  `park` only where a provider documents a per-model limit (`park_members_on_429=False` for that pool).
* No automatic retry of a sent request. A request whose outcome is unknown after a crash/restart is listed with
  `python scripts/scheduler_admin.py list` and resolved by a person (`completed | abandon | resend`), with the
  server stopped. `resend` only forgets the entry; nothing is sent by the tool.
* The UI shows "Rate limited — no verdict yet", the earliest retry time, and that nothing is resent automatically.

## 5. Authorized test inputs

* A fixed list agreed with Nancy before the alpha: the public R1–R8 development cases, the synthetic offline
  corpus claims, and claims/URLs/PDFs that testers write themselves or are allowed to share.
* Not allowed: private documents of third parties, personal data, paywalled full texts, the frozen evaluation and
  held-out sets (G5, FROZEN.json, FROZEN_P4.json, gold labels), and anything copied from `data/runs`.
* Testers are told in writing that inputs are processed by third-party model providers.

## 6. Logging and failure reporting

* Keep: run status, stage statuses, scheduler outcomes (`ok`, `rate_limited`, `parked`, `unknown_needs_resolution`,
  …), token usage per request, HTTP access log without bodies.
* Never log: API keys, auth tokens, request bodies of uploads, full page texts outside the existing page cache.
* Failure report template per incident: time (America/New_York), run/article id, what the tester did, status shown,
  scheduler outcome, whether a provider call was sent, resolution. Collected in one private file, reviewed daily.
* Feedback buttons that already exist (`helpful`, `not_helpful`, `wrong_verdict`, `bad_citation`) are the main
  quality signal. They are tester feedback, not review by a person on the team, and are not reported as such.

## 7. Privacy and data retention

* Auth on (`FACTTHREAD_AUTH=token`, hashed tokens file); per-object ownership is enforced by the existing code.
* Server binds to 127.0.0.1; any remote access only through a tunnel/proxy Nancy controls, listed in
  `FACTTHREAD_ALLOWED_HOSTS`.
* Retention: `FACTTHREAD_RETENTION_DAYS=14` (proposed) and `--purge-expired-pages` at the end of the alpha;
  uploaded files are never kept (only extracted text, already the case).
* The alpha uses its own data directory, separate from production data and from the offline dev data.

## 8. Rollback

* Instant: unset `FACTTHREAD_UNIFIED_INPUT` (the page and endpoint return 404, flag-off byte parity is tested)
  and/or stop the alpha process. Production services and their data are not touched by the alpha at any point.
* Scheduler: unset `FACTTHREAD_SCHEDULER` to return to the unscheduled call path (byte-identical, tested).
* Data: delete the alpha data directory after export of failure reports; nothing is merged into production data.
* Code: the alpha runs a tagged commit of `dev/product`; rollback is checking out the previous tag. No history
  rewrite.

## 9. Readiness checklist (all must be ticked before any real call)

- [ ] Nancy approves this plan, the tester list, the budgets and the input list.
- [ ] Full test suite and the offline network guard pass on the alpha commit (0 outbound attempts).
- [ ] Clean-clone test run passes without private data.
- [ ] Published limits for every key written to `FACTTHREAD_SCHED_*`, shared pools configured, state dir set.
- [ ] `scheduler_admin.py list` shows no unknown requests before start.
- [ ] Paid fallback and OpenRouter fallback confirmed off in the running process (UI labels show it).
- [ ] Auth on with hashed tokens; rate limit per user set; allowed hosts set.
- [ ] Separate alpha data directory; retention configured; production data and services untouched.
- [ ] Failure-report file and daily review owner agreed.
- [ ] Rollback rehearsed once in the dev environment (flag off → 404; scheduler off → unscheduled path).
- [ ] Testers informed: results can be wrong, inputs go to model providers, what not to upload.
- [ ] Stop date set.
