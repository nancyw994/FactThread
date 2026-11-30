# Document-reading evaluation protocol (PROPOSAL, not run)

Status: untracked proposal, 2026-11-29. **Nothing in this document has been run live.** No judge, search or fetch call
has been made for document reading. Any live comparison needs Nancy's explicit approval first.

## What exists today (offline only)

- `pipeline/document_reading.py` (`document-reading-1`): three strategies over an already-fetched page body.
  `passage` (shipped selector, unchanged), `full_document` (whole body if it fits `judge_evidence.EVIDENCE_CHAR_LIMIT`
  = 12,000 chars, else complete chunking, or an explicit `over_budget` refusal), `chunked` (contiguous chunks tiling the
  whole body). Exact-slice provenance, recorded unread ranges, fetch truncation, unconfirmed completeness, and
  `plan_packets` (one packet = one judge call). Not imported by any shipped module. No flag.
- `pipeline/eval_document_reading.py`: offline diagnostic on the saved v1–v4 records (v4 without fs17/fs38) and the
  page cache, read-only. Output in `~/.factthread_local/document_reading_diag/`.
- Offline result that shapes this protocol: on 158 claims, full-document / chunked reading needs about 1,615 estimated
  judge calls (mean 10.2 per claim, p95 25, max 126) and about 57k estimated tokens per claim, against 109 calls and
  about 3.2k tokens for passages. The estimator (chars/4) under-counted provider prompt tokens on the 7 calibratable
  calls (estimate ≈ 0.77× reported). Running every chunk of every page is therefore not affordable on free tiers and
  is not proposed as the first live arm.

## Fixed conditions for any live run

- Free or trial tiers only. `FACTTHREAD_ALLOW_PAID=false`, `FACTTHREAD_OPENROUTER_FALLBACK=false`.
- Same judge model and provider as the baseline; judge prompt unchanged except the packet content (state the delta).
- Search configuration unchanged. **Retrieval held fixed**: no new search and no new fetch. Every arm reads the same
  cached `page-body-v1` bodies, verified by `content_sha256`.
- No experimental flag turned on in the web app; runs go through a separate offline runner with an injected judge client.
- Frozen labels and baselines untouched. v4 stays paused; fs17/fs38 are never completed or probed.

## Which claims

v1–v4 are consumed. A live test must use **one** of:

1. **A new labelled set** (preferred for any decision): drafted, labelled by Nancy and frozen before any run.
2. **Diagnostic-only replay** of stored v1–v4 pages with new judge calls. Confound: the claims, pages and failure
   analysis were already seen while building these strategies, so it is **not held-out** and cannot by itself justify
   changing a default. Every table from it must say so.

## Arms (pre-register before the first judge call)

- A. `passage` — today's packet (control). Reuse stored round-1/2 judge output where retrieval is identical.
- B. `full_document` with budget refusal — pages ≤ 12,000 chars whole; larger pages recorded `over_budget`, not read.
- C. `chunked`, bounded — whole pages ≤ budget plus chunks of larger pages, with a pre-registered per-claim cap on
  judge calls (proposal: 3) chosen before seeing results; chunks over the cap are recorded as unread, never dropped
  silently. Selection rule for which chunks enter the cap must be deterministic and stated in advance.

Aggregation across packets (proposal, to fix before running): a decisive verdict needs at least one packet whose
citations pass; conflicting decisive packets → `insufficient_evidence` with both cited; operational failures (rate
limit, unavailable model, validation failure) are reported as failures, never as `insufficient_evidence`.

## Metrics (all per arm, same claims)

1. Verification quality: accuracy vs frozen labels, per-class recall, decisive-wrong count, no-verdict count.
2. Citation validity: exact-slice pass rate after the judge, citation audit layer 1 / layer 2 outcomes.
3. Evidence coverage: share of each read body sent to the judge; unread chars; lexical key-term coverage (proxy only).
4. Token consumption: provider-reported prompt + completion tokens per claim (not estimates), and judge calls per claim.
5. Latency: wall time per claim and p50 / p95, with rate-limit waits reported separately.

## Stop and decision rules

- Stop the run if any paid route is used, any arm needs a search or fetch, or the free-tier quota would be exceeded.
- Report every number with N and the set name; label diagnostic-replay results "not held-out".
- No default changes without a new labelled set and Nancy's approval.

## Needs Nancy's approval before anything live

- Which set (new labelled set or diagnostic-only replay).
- The per-claim judge-call cap for arm C and the aggregation rule.
- The model calls themselves (count and provider), estimated from `plan_packets` before the run.
