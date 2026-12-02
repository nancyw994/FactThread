# FactThread

Evidence-first claim verification. Paste a claim, an article or an article URL; FactThread extracts checkable claims, searches the web, reads the pages, and returns a **six-question claim card** (what is claimed · evidence · how reliable · contradicting evidence · what is uncertain · why believe it) with exact quotes and real links. It abstains instead of forcing a verdict, and never shows a made-up citation or a "truth percentage".

Product and engineering mandate: [`docs/FactThread_Master_Spec.md`](docs/FactThread_Master_Spec.md). Current design: [`docs/architecture.md`](docs/architecture.md). What is measured and what is not: [`docs/evaluation.md`](docs/evaluation.md). What is built and what is next: [`PLAN.md`](PLAN.md). Research: [`docs/research.md`](docs/research.md), [`docs/skill_registry.md`](docs/skill_registry.md), [`docs/competitive_analysis.md`](docs/competitive_analysis.md).

> Status: a local, single-user prototype. Text claims, pasted articles and article URLs work. PDFs and images are **not** supported yet. No account system; history is stored in your browser.

## Quick start

Requirements: Python 3.11+, `curl` on the PATH, a free [Groq](https://console.groq.com) API key.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env            # then put your GROQ_API_KEY in .env (the file is gitignored)
export SSL_CERT_FILE=$(.venv/bin/python -c "import certifi;print(certifi.where())")   # if you see TLS errors
.venv/bin/python web/check_server.py --port 8124
```

Open http://127.0.0.1:8124/chat — the chat page. Also available: `/check` (one claim) and `/article` (article checker). The server listens on 127.0.0.1 only.

Configuration lives in `.env` / the process environment (a value already exported in your shell wins over `.env`); see [`.env.example`](.env.example). The project policy is **free tier only**: `FACTTHREAD_OPENROUTER_FALLBACK=false`, `FACTTHREAD_ALLOW_PAID=false`. Since the Private Alpha preflight both are also the **code defaults**: any fallback is explicit opt-in (`FACTTHREAD_OPENROUTER_FALLBACK=true`; `--openrouter-fallback` on the dev CLIs). This was an intentional behaviour change, see [`docs/PROVIDER_SAFETY_DEFAULTS.md`](docs/PROVIDER_SAFETY_DEFAULTS.md). Keys are read only by the server process on your machine and never sent to the browser or logged.

PDF / image upload (article page): needs `pypdf`, `pypdfium2`, `Pillow` (in `requirements.txt`; BSD/Apache licences, PyMuPDF deliberately avoided for AGPL). Scanned pages need a local OCR engine: `tesseract` on PATH, or on macOS `swiftc -O scripts/ocr_vision.swift -o ~/.factthread/bin/ocr_vision` (Apple Vision; its confidences are unreliable, so its output is always labelled low-confidence). Without an engine, text-layer PDFs still work and scans fail with `ocr_unavailable`. Uploaded text stays under gitignored `data/web/uploads/`; see PLAN.md Slice 11.

`beautifulsoup4` is listed in `requirements.txt` but only the first-generation `pipeline/source_verification.py` imports it; the current server uses the standard library for HTML, so it runs without it.

### Try it

* Type a claim in the chat, e.g. *"RFC 2606 reserves example.com for documentation."* — Enter sends.
* Paste a news article URL — the page body is fetched (rule-based extraction, no model), claims are extracted, you pick up to five to check.
* Open a card's sections; **Export JSON** saves the card.

If the search service or the model is rate-limited, the card says so (`pending` / `retrieval failed`) and you can continue later; a failed search is never reported as "no evidence exists".

## Tests

```bash
env -u FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS .venv/bin/python -m unittest discover -s tests
```

All tests are offline: search, page fetch and the model are replaced by clearly labelled fixtures, so a pass means the wiring and rules work — not that live answers are accurate. See `docs/evaluation.md` for what has actually been measured.

## Evaluation

```bash
.venv/bin/python pipeline/eval_run.py      # offline: scores saved outputs, writes data/dev/eval/<UTC timestamp>/
```

The harness reports macro-F1, false-supported rate, abstention/coverage, citation validity, extraction checkpoint recall and passage-selection recall with bootstrap 95% confidence intervals and sample sizes, each row labelled with the provider that produced the saved output. Live flags (`--live-judge`, `--direct-baseline`) are opt-in, free-tier Groq only. Read `docs/evaluation.md` §3A before quoting any number: every set is tiny.

## What is where

```text
web/        check_server.py (HTTP + run registry, SSE, cancel, follow-ups), security.py (guards, auth, rate limit, redaction), store.py (SQLite history), articles.py (article mode), chat.html, check.html, article.html
pipeline/   safe_fetch.py (SSRF guard), orchestrator.py (concurrency caps, modes), article_text.py, extract_claims.py, search_evidence.py,
            acquire_url.py, acquire_evidence.py, judge_evidence.py, verdicts.py, claim_card.py,
            passages.py (BM25/RRF candidates, evaluated not wired), eval_run.py / eval_metrics.py / eval_loaders.py (harness)
config/     prompts, schemas (claim_card.v1.json, contracts.v1.json), source_tiers.yaml
data/dev/   frozen baselines, regression and held-out sets, fixtures (never rewritten by the app)
data/web/   saved jobs, articles, uploads and factthread.db (conversation/run history) from the local server (gitignored)
docs/       spec, architecture, evaluation, research, deployment
scripts/    llm_client.py (provider routing; Groq first, paid/OpenRouter gated off)
verify/ skills/   first-generation essay demo (see below)
```

## Security notes

* URL fetching is SSRF-guarded: http/https only, public addresses only (checked after DNS and on every redirect, address pinned), size and time limits. Details and known limits: `docs/architecture.md` §5.
* Searches go to DuckDuckGo (via `ddgs`); claim text and retrieved passages go to Groq. Do not paste private text you would not send to those services.
* Fetched pages and model output are treated as untrusted data; the chat page renders them as text only.
* The legacy first-generation server (`web/server.py`, port 8000) uses a different fetcher that can fall back to the third-party reader `r.jina.ai` and follows redirects unchecked. Do not use it with private or untrusted URLs; the current server never calls it.
* The server binds to 127.0.0.1, refuses foreign `Host` headers and cross-site POSTs, and rate-limits work-starting requests. Optional token auth with per-user ownership (`FACTTHREAD_AUTH=token`) exists, but there is no login page and no TLS: do not expose it beyond localhost without the steps in `docs/deployment.md` §7.

## Development log

A short dated record of what was built and measured. Numbers are copied from `docs/evaluation.md` and `git log`; intervals are 95% (bootstrap over claims unless marked Wilson). N is small throughout. Details and caveats live in the evaluation doc, not here.

- **2026-11-16–17.** Claim-against-URL checking, public-page search, and the article/claim check pages land after the pipeline is moved to the repo root (`246853a`, `3f29e50`, `4d680ea`).
- **2026-11-19.** Article URL fetch fills the article box with extracted body text (`35c0688`). SSRF-guarded fetch: http/https only, DNS-resolved public-IP checks on every redirect hop, address pinning, size and time limits (`cf05c29`). Verdict taxonomy with explicit decision rules (R0–R9) and six-question claim cards (`ef9936f`). Minimal `/chat` UI: history sidebar, composer for a claim, pasted text or URL, and the six-question card (`400824c`). Abstention-aware eval harness with bootstrap CIs, era labels, and a guarded live Groq mode (`7b07565`, recorded in `e914784`; live judge N=12 accuracy 0.92 [0.75, 1.00], false-supported 0/11; easy direct-LLM smoke set N=10 is 10/10 and is not treated as a discriminating baseline). Frozen hard set of 23 labelled claims (`77e3391`).
- **2026-11-19–27.** Hard-set A/B, live Groq `openai/gpt-oss-120b` free tier, N=23 (`docs/evaluation.md` §3A.7; `a33f27b`, `1b3bff9`, `a9d7038`). Direct (no retrieval) 0.26 [0.09, 0.43], false-supported 0/14 (Wilson 0.00–0.22). Shipped pipeline 0.65 [0.48, 0.83], FS 0/14, coverage 0.48 [0.26, 0.70]. Multi-passage (Slice 4b, top 3 passages/page) 0.48 [0.30, 0.70], FS 0/14, paired vs shipped −0.17 [−0.39, 0.04] — **stays off**. Skeptic arm (Slice 6, default rules S1–S4) 0.65 [0.48, 0.83], FS 0/14, 0 changed verdicts, >2× tokens — **stays behind its flag**; optional rescue S5 (0.74 [0.57, 0.91], +0.09 [0.00, 0.22]) **stays off**. Shipped vs direct: +0.39 [0.13, 0.65].
- **2026-11-27.** Citation audit, Slice 5 (`4722c8c`, `b6eb918`, `9fba976`, `e7032a6`; §3A.8). Layer 1 re-audits every verdict type: a cited source/URL must have been read, and the quote must be an exact slice of the stored page; failures are R2, unpublished, nothing is repaired. Layer 2 is a lexical anchor check (R10). On saved outputs, enforce changes 0/23 hard-set verdicts in every arm (FS 0/14 unchanged). Layer-1 re-audit: 64 stored-passed records re-audit clean, **0 hard-set labels change**. Default: L1 on; L2 **`flag`** (display-only); `enforce` opt-in.
- **2026-11-27.** Slice 7, bounded iterative retrieval + compound-claim policy (`6c21d6f`, `ab143f3`; §3A.9). Iterative 0.74 [0.57, 0.91] vs shipped 0.65, paired +0.09 [−0.09, 0.26], FS 0/14, coverage +0.17 [0.04, 0.35], +1 465 tokens/claim. **Iterative default-on (provisional)** — the CI includes 0 and the hard set has been reused. Compound policy failed its criterion (false withholding on one correct claim) and **stays off**.
- **2026-11-27.** Slice 8, provenance / syndication clustering (`c452a3d`; §3A.10). Pairwise precision 0.80 [0.55, 0.93] (12/15), recall 0.92 [0.67, 0.99] (12/13), 0 fabricated wire names. **Display default-on (provisional)**; the verdict hook **stays off** (0 hard-set label changes).
- **2026-11-27.** Slice 10, prompt-injection fixtures and hardening (`2c44989`; criterion in §3A.11). 16 invented fixtures labelled before scoring; untrusted-data delimiters (`judge-evidence-v2`), hidden/invisible-text sanitizer, injection flag on the card (display-only). Offline: 16/16 stand-in attacks caught. Live Groq judge: attack success **0/16 before** and **0/16 after** wrap+sanitize. Live hard-set re-judge, same retrieval, Cerebras `gpt-oss-120b` trial (not Groq; the 0.65 shipped number is a different provider and is not the control): legacy v1 prompt 0.61 [0.39, 0.83], v2 wrap 0.57 [0.35, 0.78], paired −0.04 [−0.13, 0.00], false-supported **0/14** on both. Pre-registered re-judge criterion (FS must not rise) **holds**; v2 is not an accuracy gain. Run `data/dev/eval/20261128T024020Z`.
- **2026-11-27.** Slice 11, PDF / scan / image input (`779ff87`, `b84f173`, `5e32d55`). Local, sandboxed parsing: `pypdf` text layer, `pypdfium2` + local OCR for pages without text; magic-byte type check, 10 MB / 50-page / 40 MP caps, child-process limits and (macOS) a no-network sandbox; encrypted, malformed, bomb-like and unsupported files fail with a visible reason. Every page keeps its number, text-layer-vs-OCR method and OCR line boxes; article candidates and claim cards show "第 N 页（OCR 识别，需对照原图）" and an edited-away quote reports "cannot locate" rather than a guessed page. Measured caveat: Apple Vision reports confidence 1.0 on misread lines, so Vision OCR is always labelled low-confidence and shows no percentage; tesseract could not be installed here (brew permissions), so its path is unit-tested only. Images carry a standing "OCR does not prove authenticity" notice. Synthetic fixtures only; 456 tests OK. Not yet: uploaded files as claim evidence (Slice 12), upload on the single-claim page.
- **2026-11-27.** Slice 12, conversations and follow-ups (`1ed62ba`, `9eaf0dc`, `72547cb`, `3b7bba1`; `docs/architecture.md` §1.6). SQLite history (`data/web/factthread.db`, gitignored) for conversations, messages, runs, run events and feedback; restart-safe, in-flight runs come back `interrupted` with no verdict. SSE progress per run with resume by event id. Cancel stops every further search, fetch and model call (checked before each one and in back-off sleeps); an answer that arrives after cancel is discarded and nothing is published. Follow-ups are linked runs that list which evidence they reused and when it was read: compare evidence and find primary source (offline), challenge (stored pages + independent counter-search; the user's argument is not sent to the model), recheck (fresh reads; a past "as of" date is noted as not reproducible), and an uploaded PDF/image as the only evidence with page/OCR locators, labelled as the user's own material. Export (Markdown/JSON), feedback, deletion of a conversation and its artifacts. No live model calls were made; 470 tests OK. Not yet: cancel and follow-ups for article-mode claims, auth.
- **2026-11-28.** Slice 13, orchestration (`a8f95b5`; `docs/architecture.md` §1.7, `docs/evaluation.md` §3A.12). Claims are searched/fetched in parallel (cap 3) and judged one at a time (Groq free-tier TPM), with results always in input order; a rate limit or cancel seen by one worker stops the others; a page shared by two claims is fetched once. Offline tests: parallel output equals sequential (40/40 runs; only the cold-cache `fetched`/`hit` label of a shared page can differ). Quick/Deep/Research modes pick existing arms; from saved hard-set usage: quick 3 689 tokens and 2.6 s p50 model time per claim, deep 5 154 / 3.7 s (accuracy 0.74 vs 0.65), research ~9 752 / 8.3 s (estimate). Deep stays the single-claim default; article batches keep Quick. Article checks can now be cancelled. Wall-clock latency with search/fetch not measured.
- **2026-11-28.** Slice 14, hardening (`10d901a`, `870c2ae`, `852cf1a`, `0eede54`, `7f50b71`; `docs/deployment.md`). Local server now refuses foreign `Host` headers (DNS rebinding), cross-site and non-JSON POSTs, and malformed IDs; sends security headers and a CSP; rate-limits work-starting requests (30/min, 429 + Retry-After); returns generic 500s; logs one redacted line per request and redacted traces. Optional bearer-token auth with per-object ownership: two test users cannot see, export, follow up or delete each other's conversations, runs, articles or uploads, and never share a reused run. curl ignores proxies and `~/.curlrc`, closing the proxy bypass of the SSRF pin. Retention purge (`--purge-older-than-days`, dry-run first). axe-core 4.10.2 audit: 0 WCAG 2.1 A/AA violations on /chat, /article, /check in light and dark (initial state only; contrast on a few nodes needs a manual look). 499 tests OK. No login page, no TLS, not deployed.
- **2026-11-28.** Slice 15, article-mode gaps (`42cb976`, `8afdc40`, `2a32359`; PLAN Slice 15, `docs/architecture.md` §1.8). Article claims now take the same follow-ups as single claims (compare evidence, primary source, challenge, recheck) through a hidden parent run, so the Slice 12 code is reused, not copied; an uploaded PDF/image can be the evidence for an article claim with page/OCR locators and a "your own material, not independent" label. The shared page cache has a TTL (`FACTTHREAD_PAGE_CACHE_TTL_HOURS`; server default 24 h, off for evaluation/CLIs) with atomic re-reads, a failed re-read keeping the old copy, and a purge that spares pages saved runs used; a follow-up reuse report bug (read times captured after the run) was fixed. The article report gives detected / checked / skipped / failed / pending counts, caveats and Markdown/JSON export, with no overall score; fetched pages carry read time and fingerprint; PDF/image URLs, non-HTML types and paywalled pages get explicit messages. Headless-Chrome smoke and axe: 0 violations in the follow-up/report state. 526 tests OK. Offline only, no live model call. Still open: coverage auditor, structured attribution/time fields, chunked-vs-whole (need live labelled runs); robots.txt policy.
- **2026-11-28.** Fresh held-out set drafted, not yet labelled or run (`docs/evaluation.md` §3A.9b; `data/dev/eval/fresh_set_v1/`). 40 claims on 2025-2026 events (13 supported / 13 refuted / 14 insufficient by the drafter's guess; Nancy's labels will decide), written from public web pages with no model call: numeric near-misses, compound claims, attributions, time-qualified dates (e.g. a superseded Windows 10 ESU end date) and unverifiable private decisions. Blind CSV for labelling; `pipeline/eval_hard.py --set fresh_set_v1` refuses to run until every `human_label` is filled, and each pre-registered system (`direct`, `shipped`, `iterative`) may run once. Purpose: confirm the Slice 7 iterative gain (+0.09 [−0.09, 0.26] on the reused hard set) before trusting it. Never tune on this set.
- **2026-11-28.** Fresh held-out set labelled and run once (`docs/evaluation.md` §3A.9b; `data/dev/eval/20261128T062855Z/fresh_set_v1/`, local only). Nancy's labels: 13 supported / 13 refuted / 14 insufficient (40/40 agreement with the drafter's guess). Cerebras `gpt-oss-120b`, no paid: iterative 0.42 [0.28, 0.60] vs shipped 0.30 [0.17, 0.45], paired +0.12 [0.03, 0.23], false-supported 0/27 both, supported found 3/13 vs 1/13, 0 verdicts lost. **Iterative stays default-on (confirmed on held-out).** The set is consumed for this decision. Direct also 0.42; the tie is 15 iterative `no_verdict` (6 citation-validation failures that never triggered a second round, 8 passage-not-found, 1 fetch-failed), not false-supported. Compound policy still off (0 changes).
- **2026-11-28.** Held-out confirmation set v2 drafted (`data/dev/eval/fresh_set_v2/`, 40 unlabelled claims; protocol in `docs/evaluation.md` §3A.9d). Pre-registered to decide `FACTTHREAD_CITATION_SUBSPAN` and `FACTTHREAD_PASSAGE_FALLBACK` (both still off): `iterative` vs `iterative_subspan` vs `iterative_both`, each once, citation flag decided separately from fallback, §3A.9 rule. Nancy labelled it (14/11/15) and each system ran once on Cerebras: `iterative` 13/40, `iterative_subspan` 14/40, `iterative_both` 24/40; false-supported 0 in all. Subspan stays off (one verdict lost to unseeded round-2 variation); the fallback passed its own rule but was only tested together with subspan, so by the pre-registered text **both flags stay off** pending a fallback-only comparison on a new set.
- **2026-11-28.** Held-out set v3 drafted for a fallback-only comparison (`data/dev/eval/fresh_set_v3/`, 40 unlabelled claims; protocol in `docs/evaluation.md` §3A.9e, committed before any run). `iterative` vs `iterative_fallback` (only `FACTTHREAD_PASSAGE_FALLBACK` on), the latter seeded from the iterative run's round-1 search and replayed round 2; §3A.9 rule plus a decisive-wrong guard. Both flags stay off; no run until Nancy labels the sheet.
- **2026-11-28.** fresh_set_v3 labelled by Nancy (12 supported / 14 refuted / 14 insufficient_evidence) and run once per §3A.9e on Cerebras: `iterative` 16/40, `iterative_fallback` 16/40 (paired 0.00 [-0.12, 0.12]); false-supported 1 vs 0, decisive recall 8/26 vs 5/26, no-verdict 12 vs 7, 3 claims lost a verdict. The pre-registered rule failed (decisive recall, no-verdict-lost), so `FACTTHREAD_PASSAGE_FALLBACK` stays off; no default changed.
- **2026-11-28.** Offline failure-mode analysis of the flags-off iterative arm on v2+v3 (`pipeline/failure_modes.py`, docs §3A.9f, no model/search call): of 51 wrong or no-verdict claims out of 80, 41 fail at passage selection, 3 at search, 2 each at citation, judge and label ambiguity, 1 at fetch. Proposed (not implemented) fix: coverage-greedy passage selection behind a default-off flag, with a pre-registered offline gate and a fresh_set_v4 run.
- **2026-11-28.** `FACTTHREAD_PASSAGE_COVERAGE` (coverage-greedy passage selection, default off) implemented as pre-registered in §3A.9f with unit tests; offline gate on the saved v2/v3 pages: flag off byte-identical 80/80 (pass), 27/29 decisive passage failures fully covered (pass, threshold 24), but 21 of 27 already-complete claims changed (fail), so the fix is not adopted and fresh_set_v4 was not built. No live call.
- **2026-11-28.** Claim-level `passage-coverage-2` passed its offline gate (80/80 byte-identical, 27/29 targets covered, 0/27 complete claims changed) and the live test is pre-registered (docs §3A.9g, `iterative` vs `iterative_coverage`). `data/dev/eval/fresh_set_v4/` holds the 40-claim blind labelling sheet for Nancy; nothing has been run, and if the six-part rule fails the direction is dropped.
- **2026-11-28.** No-verdict recovery (`docs/evaluation.md` §3A.9c; `38a98f2`, `dcc2f26`, `d595975`). Root cause on the held-out run: 5 of 6 citation failures were exact sub-quotes that kept the passage offsets; 8 passage-not-found came from the all-anchors gate. New flags, both **off** by default: `FACTTHREAD_CITATION_SUBSPAN` (offset re-anchor after repair fails; quote never changed) and `FACTTHREAD_PASSAGE_FALLBACK` (gated BM25 passage). Offline replay: 5/6 and 8/8 recoverable, 0 hard-set verdicts or passages changed, Slice 5 fixtures unchanged (L2 40/49). Live Cerebras re-judge (trial credit, 15 calls): 7 of 9 correct, 1 confident wrong `refuted`, FS 0. Diagnostic only: fresh_set_v1 is consumed, so turning a flag on needs a new labelled set.

## First-generation essay demo (legacy)

The original pipeline (extract → classify → search → compare → annotate) is kept. Demo it on the **synthetic**
Harbor Lab sample (fictional entities, written for this project):

```bash
.venv/bin/python3 pipeline/run.py --essay data/dev/extract/harbor.txt --run-id harbor-demo   # local Ollama
.venv/bin/python3 web/server.py                       # configured provider (Groq by default); port 8000
```

For a demo with no model and no network at all, use the offline dev mode of the current app
(`FACTTHREAD_OFFLINE=1 FACTTHREAD_UNIFIED_INPUT=1`, synthetic corpus, simulated judge).

Third-party texts are not in the repository (content audit, Release Readiness and Private Alpha preflight): the
essays the legacy demo was first run on, their annotated outputs and source logs are kept privately. The documented
human-gold run keeps its claims and verdicts (`data/runs/2026-09-18-qwen25-3b/`, scored against
[`verify/human_gold.json`](verify/human_gold.json)); the human catch is in [`verify/error_log.md`](verify/error_log.md).
Notes: [`docs/pipeline.md`](docs/pipeline.md), [`docs/judges_summary.md`](docs/judges_summary.md), [`docs/design.md`](docs/design.md). Optional Gemini extractor: add `GEMINI_API_KEY` to `.env`, set `FACTTHREAD_ARTICLE_MODEL=gemini-3.8-flash`, and confirm your Google project is on the free tier first.
