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

Configuration lives in `.env` / the process environment (a value already exported in your shell wins over `.env`); see [`.env.example`](.env.example). The project policy is **free tier only**: `FACTTHREAD_OPENROUTER_FALLBACK=false`, `FACTTHREAD_ALLOW_PAID=false`. Keys are read only by the server process on your machine and never sent to the browser or logged.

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
web/        check_server.py (HTTP + job registry), articles.py (article mode), chat.html, check.html, article.html
pipeline/   safe_fetch.py (SSRF guard), article_text.py, extract_claims.py, search_evidence.py,
            acquire_url.py, acquire_evidence.py, judge_evidence.py, verdicts.py, claim_card.py,
            passages.py (BM25/RRF candidates, evaluated not wired), eval_run.py / eval_metrics.py / eval_loaders.py (harness)
config/     prompts, schemas (claim_card.v1.json, contracts.v1.json), source_tiers.yaml
data/dev/   frozen baselines, regression and held-out sets, fixtures (never rewritten by the app)
data/web/   saved jobs and articles from the local server (gitignored)
docs/       spec, architecture, evaluation, research
scripts/    llm_client.py (provider routing; Groq first, paid/OpenRouter gated off)
verify/ skills/   first-generation essay demo (see below)
```

## Security notes

* URL fetching is SSRF-guarded: http/https only, public addresses only (checked after DNS and on every redirect, address pinned), size and time limits. Details and known limits: `docs/architecture.md` §5.
* Searches go to DuckDuckGo (via `ddgs`); claim text and retrieved passages go to Groq. Do not paste private text you would not send to those services.
* Fetched pages and model output are treated as untrusted data; the chat page renders them as text only.
* The legacy first-generation server (`web/server.py`, port 8000) uses a different fetcher that can fall back to the third-party reader `r.jina.ai` and follows redirects unchecked. Do not use it with private or untrusted URLs; the current server never calls it.
* Do not expose the server beyond localhost: there is no authentication.

## First-generation essay demo (legacy)

The original pipeline (extract → classify → search → compare → annotate) and its human-review artifacts are kept as they were:

```bash
.venv/bin/python3 pipeline/run.py --essay data/essays/shumer_2026-02-09.md     # local Ollama
.venv/bin/python3 web/server.py                                               # needs OPENROUTER_API_KEY; port 8000
```

Open `data/runs/2026-09-18-qwen25-3b/annotated.html`; the human catch is in [`verify/error_log.md`](verify/error_log.md). Notes: [`docs/pipeline.md`](docs/pipeline.md), [`docs/judges_summary.md`](docs/judges_summary.md), [`docs/design.md`](docs/design.md). Optional Gemini extractor: add `GEMINI_API_KEY` to `.env`, set `FACTTHREAD_ARTICLE_MODEL=gemini-3.8-flash`, and confirm your Google project is on the free tier first.
