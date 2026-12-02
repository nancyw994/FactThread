# Product integration plan (revised 2026-12-01 per Nancy t133u)

Status: direction approved (t130u, revised order t133u). Implemented this round, all uncommitted and offline:
M0 isolated dev environment + release checklist, M1 scheduler offline prototype (`pipeline/scheduler.py`), CEM schema /
validator / synthetic fixtures offline prototype (`pipeline/claim_evidence_map.py`). Nothing is wired into a shipped
path, no production flag or default changed, no service restarted, no model call made.
Not approved: new model experiments, v6, production flags, changes to frozen protocols / historical results / G5.
Formal release still needs the frozen protocol's human review (G5) and adoption gates; G5 is unchanged.

## 0. What exists today (read from the code at 28aa12f) — reuse, do not rebuild

| Area | Existing code | Reused by |
|---|---|---|
| Server | `web/check_server.py` (`App`, `handler_for`, `serve` binds `127.0.0.1`, `--port`). Pages `/chat`, `/check`, `/article`; API `/api/jobs[/<id>/{events,cancel,continue,followup,feedback,export}]`, `/api/conversations[/<id>/messages]`, `/api/upload`, `/api/upload-info`, `/api/fetch-article`, `/api/articles[/<id>/{check,followup,cancel,continue,report}]`. Host/Origin checks + optional token auth in `web/security.py`. | M0, M2-M5 |
| Storage | `web/store.py` (SQLite `data/web/factthread.db`), `data/web/jobs/`, `data/web/uploads/`, page cache `data/dev/url/cache/` — all relative to the checkout root. Retention `FACTTHREAD_RETENTION_DAYS`, page TTL `FACTTHREAD_PAGE_CACHE_TTL_HOURS`. | M0 (isolation by checkout) |
| Inputs | text (`/api/jobs`), URL/article (`/api/fetch-article`, `web/articles.py`, `pipeline/article_text.py`, `pipeline/fetch_article.py`, `pipeline/safe_fetch.py`), PDF/scan/image (`/api/upload` → `pipeline/ingest_document.py`, `pipeline/ingest_worker.py`, OCR tesseract / macOS Vision, 10 MB cap, "OCR says nothing about authenticity" notice). | M2 |
| Claims | `pipeline/extract_claims.py`, `pipeline/compound.py` (compound claims), `config/claim_taxonomy.yaml` | M2, M4, M6 |
| Retrieval / reading | `pipeline/search_evidence.py`, `acquire_url.py`, `passages.py`, `adaptive_reading.py` (flag), `document_reading.py`, `iterative.py` (flag) | unchanged |
| Judge / verdicts | `pipeline/judge_evidence.py`, `evidence_ids.py` (Evidence-ID, adaptive path), `verdicts.py` (`assess`, `LABELS`), `skeptic.py` | M3, M6 |
| Display data | `public_view()`, `pipeline/claim_card.py` (six-question card), stage chips, `_citations()`, `_reads()` | M3 |
| Citation quality | `citation_hygiene.py` (P1), `citation_quality.py` (P2/P3 warnings, four-dimension record), `citation_audit.py` (L1/L2). Attached by `verdicts.assess` on the Evidence-ID path only. Not yet rendered in `web/`. | M3 |
| Conversation | `chat.html` + conversations API; `followup` for jobs and articles (re-reads the parent record's evidence) | M4 |
| Errors / limits | `judge_status` `rate_limited` + `retry_at`, `_apply_shared_cooldown`, `search_rate_limited`, `pipeline/cancellation.py`, `pipeline/recovery.py`, `continue` | M1 |
| Feedback | `/api/jobs/<id>/feedback` → `store.add_feedback(job_id, rating, note)`, included in export | M5 |
| Provenance | `pipeline/provenance.py`, version strings on records | M5 |
| Experimental flags (default off) | `FACTTHREAD_ADAPTIVE_READING`, `FACTTHREAD_CITATION_PROMPT_EXPERIMENT` (P4, REVISE), `FACTTHREAD_NO_RELEVANT_PASSAGE` (E1, stays off), `FACTTHREAD_CITATION_SUBSPAN`, `FACTTHREAD_PASSAGE_FALLBACK`, `FACTTHREAD_PASSAGE_COVERAGE`, `FACTTHREAD_ITERATIVE_RETRIEVAL`, `FACTTHREAD_CITATION_AUDIT_L2`; new and unwired: `FACTTHREAD_CLAIM_EVIDENCE_MAP` (CEM), `FACTTHREAD_SCHED_*` (scheduler limits). All read through `recovery._flag`. | all |

## 1. Milestones (order of work)

| # | Milestone | Scope | Status |
|---|---|---|---|
| M0 | Independent dev environment + release checklist | separate clone, own data, 127.0.0.1:8210, no provider keys, dry-run; `docs/RELEASE_CHECKLIST.md` | **done this round** (§2) |
| M1 | Scheduler, rate limits, timeout, cancellation, recovery | `pipeline/scheduler.py` + tests; wired into `scripts/llm_client.py` behind `FACTTHREAD_SCHEDULER` (default off); dry-run provider | **Sprint 1: wired behind a default-off flag** (§3, §4.1) |
| M2 | Unified multimodal composer + lightweight intent routing | modality ≠ intent; deterministic router over existing endpoints | **Sprint 1: router + dispatch + dev UI behind `FACTTHREAD_UNIFIED_INPUT` (default off)** (§4.1) |
| M3 | Verdict cards, evidence explorer, citation quality warnings | display existing fields; concise default, expandable detail | planned (§5) |
| M4 | Conversational verification + contextual follow-ups | follow-ups from record data; Quick/Deep/Research kept | planned (§6) |
| M5 | Feedback, release candidate, rollback | reason codes, review view, RC = tag + flag set, flag-off rollback | planned (§7) |
| M6 | Claim-Evidence Mapping | design + offline prototype run **in parallel** with M1-M5; display-only behind its own flag | design revised + offline prototype done (docs/CLAIM_EVIDENCE_MAPPING_DESIGN.md) |

## 2. M0 — independent development environment (implemented)

* **Separate clone**, not a worktree: `../FactThread-dev` (next to the production checkout), `git clone --no-hardlinks` of the local repo,
  branch `dev/product` at `28aa12f` (no commits). Its push URL is set to `DISABLED-no-push-from-dev`, so a stray
  push from dev fails. A clone shares no `.git` state with the production checkout (a worktree would).
* **Own data**: `JOBS`, `UPLOADS`, `DB` and the page `CACHE` are `ROOT/data/...`, so the clone has its own SQLite DB,
  jobs, uploads and cache without code change. The clone has no untracked data, no `.env`, no cache.
* **Launcher** `scripts/dev_server_isolated.sh [DEV_ROOT] [PORT] [FACTTHREAD_FLAG=value ...]` (uncommitted):
  refuses the production checkout, ports 8000/8123/8124, a busy port, or a `.env` in the dev root; runs
  `web/check_server.py` under `env -i` with `HOME=<dev>/.devhome` (so `~/.hermes/.env` and `~/.factthread/*` are not
  visible), no `*_API_KEY` variable, `HTTP(S)_PROXY=http://127.0.0.1:9` (the model client's HTTP transport cannot
  reach a provider), `FACTTHREAD_ALLOW_PAID=false`, `FACTTHREAD_OPENROUTER_FALLBACK=false`, provider pinned;
  experimental flags only when passed explicitly. PID file and log under `<dev>/.devhome/`.
* **Dry-run guarantee for model calls**: `llm_client.lookup_key` finds no key (env, dev `.env`, dev HOME), so
  `require_provider_key` refuses before any request; the proxy is a second layer.
  **Limitation**: page fetches use `curl --noproxy '*'` (`pipeline/safe_fetch.py`) and search is keyless, so retrieval
  is NOT blocked; in dry-run mode do not submit checks. A code-level `FACTTHREAD_DRY_RUN` stub provider (returns a
  canned, clearly labelled reply) is a candidate M1 follow-up, needs approval.
* **Isolation evidence** (recorded locally, outside the repo): listener `127.0.0.1:8210` only (LAN
  address refused), the production processes on 8124 and 8000 unchanged before/after with the same start times,
  dev DB opened at `FactThread-dev/data/web/factthread.db`, production `data/` and `git status` unchanged by the
  dev run, all four provider keys `missing` inside the dev environment, dev server stopped after verification.
* Later (needs approval): `--data-root` for `check_server.py`, a separate venv for the dev clone (today it reuses
  the production `.venv` interpreter read-only with `PYTHONDONTWRITEBYTECODE=1`).

## 3. M1 — scheduler, rate limits, timeout, cancellation, recovery (offline prototype)

Lesson of the P4 run: a fixed 6 s gap hit Cerebras's free tier at 5 requests/minute (429 on call 10). The scheduler
decides **when** one call to **one** provider/model may start; it never chooses or changes the provider.

```
caller (judge step) ── Request(id, provider, model, estimated_tokens, payload)
        │
        ▼
Scheduler(provider, model, Limits, send)        Limits ← PROVIDER_DEFAULTS ← FACTTHREAD_SCHED_* ← overrides
  admission:  stopped? budget? parked until retry_at?  ──► status, no send
  buckets:    rpm (burst 1 → evenly spaced), rpd, tpm, tpd  (continuous-refill token buckets × safety 0.9)
  wait:       sleep in slices, cancellation.Token checked each slice, max_wait_s ──► max_wait_exceeded
  send:       worker thread, send(payload, timeout=…), hard deadline ──► timeout (late answer discarded)
  after:      usage.total_tokens corrects the tpm/tpd charge (debt allowed); x-ratelimit-* headers clamp buckets
  429:        never retried; policy stop (experiments) | park (product: "rate limited, retry at …")
  ledger:     one entry per request id; snapshot()/restore()/save_state() (atomic); run_batch skips ids already ok
```

* **Config-driven**: `limits_for(provider, env, **overrides)`; `PROVIDER_DEFAULTS` holds only observed values
  (`cerebras: rpm 5`). TPM/RPD/TPD for Cerebras were not measured: set `FACTTHREAD_SCHED_TPM` etc. or let response
  headers (`x-ratelimit-remaining-tokens-minute`, `-requests-day`, OpenAI-style names too) clamp the buckets.
  Headers can only make the scheduler more conservative.
* **Budget**: `max_requests` counts every attempt sent, a 429 included (the P4 rule).
* **No paid fallback / no silent switch**: a scheduler is bound to one provider/model and refuses other requests
  (`provider_mismatch`); it never imports `llm_client`. Wiring must keep `FACTTHREAD_OPENROUTER_FALLBACK=false` and
  `FACTTHREAD_ALLOW_PAID=false` and pass a `send` bound to a single provider target.
* **Statuses**: ok, rate_limited, timeout, cancelled, error, stopped, parked, budget_exhausted, too_large,
  max_wait_exceeded, provider_mismatch. They map to the existing user-facing states (§6 of M4): rate-limited with
  retry time, timed out, cancelled, model error — never "insufficient evidence".
* **Recovery**: snapshot is JSON (no prompts, no answers), restored buckets refill only for real elapsed time (a
  backwards clock adds nothing), so a restart cannot burst; `resume()` is an explicit decision and does not skip an
  unexpired park.
* **Tests** `tests/test_scheduler.py` (38, fake clock + fake provider, no network): spacing at 5 rpm and ≤5 calls in
  any 60 s window; safety factor; burst; TPM delay; real-usage correction; too-large; day bucket; max wait; header
  clamp (OpenAI and Cerebras names); headers never add budget; retry-after parks; 429 stop and park policies, no
  retry, no extra sends; retry-after from response headers; budget counts 429; other errors not retried; provider
  mismatch; timeout discards late answer; timeout passed to send; cancel before / while waiting / in flight / inside
  send; batch halt on 429 → save → restore in a new scheduler → resume without repeating completed calls; no burst
  after restart; backwards clock; restore rejects other provider/version; snapshot JSON has no payloads; no shipped
  module imports the scheduler; no network imports.
* **Wiring plan (needs approval)**: one process-wide scheduler per (provider, model) in the server, behind
  `FACTTHREAD_SCHEDULER=on` (default off): the judge's `complete` callable is wrapped so the shipped call path is
  unchanged when off (flag-off golden parity). Replaces neither `_apply_shared_cooldown` nor `continue`; it feeds
  them (`retry_at`).

## 4. M2 — unified multimodal composer + lightweight intent routing

**Modality and intent are separate.** Modality = what was supplied (text, URL, PDF, image, none); intent = what the
user wants done. A URL can be a source to inspect or an article to check; pasted text can be one claim or a whole
article; a PDF can be checked or only inspected.

First Intent Router (deterministic rules + existing conversation context, **no default model call**):

| Intent | Rule signals (first match wins, user override always available) | Existing code it dispatches to |
|---|---|---|
| Ask a follow-up | conversation has an active record AND message is a question/imperative referring to it ("why", "show the source", "what about …", "claim 3", a reply to a card) with no new attachment/URL | `/api/jobs/<id>/followup`, `/api/articles/<id>/followup` |
| Recheck an existing claim | "check again / recheck / re-run / update" + a referenced claim/card, or the Recheck button | new job with the stored claim text (`/api/jobs`), or `continue` when the record stopped on a limit |
| Inspect a source | a lone URL or attachment with "what is this / who published / is this reliable / summarise" or no instruction and no claim-like sentence; or the "Inspect" chip | `/api/fetch-article` / `/api/upload` + `source_verification.py`, provenance line; no verdict |
| Check an article or document | URL/PDF/image/long text (> N sentences or > 1 extracted claim) with "check / fact-check / verify" or default for documents | `/api/articles[...]/check`, `ingest_document` → claim extraction → per-claim jobs |
| Check a claim | short text with one extracted claim (default for typed text) | `/api/jobs` |

* Ambiguous → ask with chips ("Check this claim" / "Check the whole article" / "Inspect the source") instead of guessing;
  the router output is shown and editable (the old "Type" selector becomes the override).
* Rules live in one pure function `route(message, attachments, conversation_state) -> {intent, modality, reason}` with
  table tests; a model-based router is out of scope (would be a separate approval).
* Every input keeps its provenance line (typed / fetched URL with final URL and time / file name + hash + OCR confidence).
* Server: one `POST /api/conversations/<id>/messages` payload `{text?, url?, upload_id?, intent?}` dispatching to the
  existing job/article/upload code; reuse `upload-info` limits and the OCR authenticity notice. No new pipeline.

### 4.1 Sprint 1 implementation (dev clone, flags default off)

* **Offline mode** `FACTTHREAD_OFFLINE=1` (`web/offline_adapters.py`): `check_server.main` builds the App with fake
  search (synthetic corpus `tests/fixtures/offline_corpus.json`, example.com URLs, invented entities), fake fetch (only
  corpus pages; anything else is an error, nothing is fetched), dry-run judge (`pipeline/dry_run_provider.py`; always
  `insufficient_evidence` with a "DRY RUN" explanation; scenarios via `FACTTHREAD_DRY_RUN_SCENARIO`), fake claim
  extraction, and its own `data/offline/` (db, jobs, uploads, cache). `scripts/llm_client.call_with_fallback` refuses
  every model call before any key lookup. Explicitly authorised local caches are not wired (corpus only).
* **No-network tests**: `tests/network_guard.py` blocks non-loopback sockets/DNS and curl/wget subprocesses;
  `scripts/run_tests_offline.py` runs the whole suite under it (0 outbound attempts required).
* **Scheduler wiring** (`FACTTHREAD_SCHEDULER=1`): each provider attempt in `call_with_fallback` runs through one
  process-wide `Scheduler` per (provider, model) with `FACTTHREAD_SCHED_[<PROVIDER>_]<FIELD>` limits, policy `park`
  by default for the server, optional state file (`FACTTHREAD_SCHED_STATE_DIR`). A scheduler stop/park/budget/
  timeout/429 never falls through to another provider; other errors keep the existing fallback rules.
* **Router** `web/intent_router.py` (`intent-router-1`): `UnifiedRequest {text, urls, attachments, mode, intent,
  followup_type, conversation_id, target_run_id}` → `Decision {state: ready|needs_clarification|unsupported|invalid,
  intent, modality, target, mode, rule, reason, options, capability}`. Rules R0-R13 + explicit X-* (table-tested).
* **Dispatch + state** `web/unified_input.py` (`unified-input-1`): per-conversation active run/article, pending
  clarification (answered by `{choice, pending_id}`), history. Endpoint `POST /api/unified` (+ `GET
  /api/unified/state`, page `/unified`), all 404 with the flag off. Sprint 1 uses this endpoint instead of extending
  `/api/conversations/<id>/messages`; with `conversation_id` it calls `post_message`, so messages are recorded.
* **Unsupported (named, never faked)**: several URLs/files in one message; one claim checked against only a supplied
  source; inspecting pasted text; free-text "why/explain" follow-ups; recheck while a run is running.

## 5. M3 — verdict cards, evidence explorer, citation quality warnings

* **Default (concise)**: verdict label (or workflow state), one-sentence core reason, the key evidence excerpt(s) with
  source name and date, number of sources read / cited.
* **Expandable**: the six-question analysis (`claim_card.py`), all sources read (`_reads()`, fetch status), raw
  citations (exact stored slice with offsets and Evidence-ID, "open page"), audit info (prompt / code versions,
  citation protocol, flags, timings, scheduler outcome).
* **Citation Quality chips** (amber, display only, from `citation_quality` / `audit_warnings`): "Quotes verified"
  (authenticity), "Check relevance" (L2), "Check scope" (P2, qualifier inline), "Check reason" (P3, absent value inline),
  later "Coverage" from CEM. Chips never change the label; wording says "check", never "wrong".
* Flag-off views unchanged (golden parity); new rendering reads only fields that already exist.

## 6. M4 — conversational verification and contextual follow-ups

* ChatGPT-style thread: user input → router decision → extracted claims (selectable) → progress chips (`/events`) →
  verdict cards updating in place; one assistant message per check.
* Follow-ups never answer from model memory: they re-read cited evidence (`followup`), resume (`continue`) or start a
  retrieval job (new check). Suggested follow-up chips are generated from the record, not a model: unverified parts
  (CEM, when on), P2/P3 warnings ("check the time range"), retrieval failures ("try again later").
* **Quick / Deep / Research** modes are kept as they are (existing mode handling); the router passes the mode through.
* Distinct user-facing error states (existing `STAGE` labels + M1 statuses): retrieval unavailable, page could not be
  read, model rate-limited (retry time), model error, timed out, cancelled — none shown as "insufficient evidence".

## 7. M5 — feedback, release candidate, rollback

* Per-card thumbs + reason codes (wrong verdict, wrong source, missing source, unclear, other) + note into the existing
  `add_feedback`; per-chip helpful / not helpful for P2/P3/CEM precision. Local review view (dev first), exported with
  the run. Feedback is product signal, never a gold label, never used to tune on a frozen set.
* RC = a tagged commit + a written flag set + `docs/RELEASE_CHECKLIST.md` filled in. Every user-visible behaviour
  carries a version string on the record (`adaptive-reading-1`, `citation-hygiene-1`, `citation-quality-warnings-2`,
  `call-scheduler-1`, `claim-evidence-mapping-1`, prompt versions).
* Rollback = flag off (display-only features need no migration); flag-off golden
  (`tests/fixtures/adaptive_flag_off_golden.json`) byte-identical for every RC; previous RC tag kept deployable.
* **Refreeze rule**: any change under `pipeline/`, `web/`, `scripts/`, `config/` changes the code hash; a frozen
  evaluation is valid only for the hash it froze (FROZEN.json `d70243ec…` ↔ `ef09408`). This round's uncommitted files
  (`pipeline/scheduler.py`, `pipeline/claim_evidence_map.py`, `scripts/dev_server_isolated.sh`) already change it. A
  release decision needs a new pre-registered evaluation on the RC's hash, never a retrofit of an old freeze.

## 8. Implementation roadmap

1. (done, committed locally) M0 env + checklist; M1 scheduler prototype; CEM schema/validator/fixtures; docs.
2. (done) Separate local commits: docs; scheduler + tests; CEM + fixtures + tests; launcher.
3. (Sprint 1, done in the dev clone) M1 wiring behind `FACTTHREAD_SCHEDULER` (default off) + dry-run provider;
   `FACTTHREAD_OFFLINE` dev mode; network-guarded tests.
4. (Sprint 1, done in the dev clone) M2 router + table tests, dispatch adapter, state, dev UI (`/unified`).
5. M3 display of existing fields (chips, explorer), flag-off view unchanged.
6. M4 follow-up chips from record data; M5 feedback reasons, review view, RC procedure.
7. M6 CEM: Judge schema extension (prompt change → needs approval and its own pre-registered held-out evaluation)
   before any model call; display-only first, verdict-affecting use only after a separate approval.

## 9. Release blockers

| Blocker | Why | Owner / next step |
|---|---|---|
| Formal G5 human review | v5 G5 is "REVISE pending human review"; the AI-assisted ratings are not a human review | Nancy |
| Adoption gates for the adaptive path | `FACTTHREAD_ADAPTIVE_READING` stays off for users until G5 and adoption gates pass | after G5 |
| No LICENSE file | the public repo is "all rights reserved" by default; contributors/users have no licence | Nancy decides a licence |
| Gold labels public | `tests/fixtures/p4_regression_cases.json` (pushed) carries 8 v5 gold labels (R1-R8) | Sprint 1: kept and marked `public_development_case: true`, `eligible_for_future_blind_tests: false` (fixtures README); never reuse them in a blind test |
| Refreeze | any RC changes the code hash; old freezes cannot be retrofitted | new pre-registered evaluation per RC |
| P4 prompt | REVISE (incomplete), not adopted, flag stays off | — |
| CEM in verdicts | display-only until a separate pre-registered held-out evaluation + approval | later |
| Scheduler off by default | wired behind `FACTTHREAD_SCHEDULER` (off); limits are per process, so two processes sharing a key are not jointly limited; unknown in-flight requests need `Scheduler.resolve()` (no UI yet) | turn on for the next approved model experiment (one process per key) |
| Unified input dev-only | `/unified` + `/api/unified` behind `FACTTHREAD_UNIFIED_INPUT` (off); several intents marked unsupported (§4.1) | UI review, then M3/M4 |
| Uncommitted Phase 0.5 doc edits | 4 modified tracked docs + untracked docs pending a decision | Nancy |

Not blocked: dev environment, display of existing fields, router/composer in dev, scheduler wiring behind a flag,
feedback (all flag-guarded / dev only).
