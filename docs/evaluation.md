# FactThread — Evaluation

Status as of 2026-11-19. Every number below is copied from a **saved artifact in this repository** (path given) or from a command run during this session (marked *session*). Nothing here is a new benchmark result, nothing was re-run to improve a score, and no number from `research.md` is presented as a FactThread result. Spec §10 targets (≥90% extraction recall and citation-entailment precision on a small annotated set; zero fabricated citations in acceptance fixtures) are **proposals, not achieved**.

**Reading guide.** *Dev* = used to find or fix defects, so scores are optimistic. *Held-out* = frozen before the run and not used for fixes. *Regression* = kept to catch backsliding; not evidence of generalisation. All sets are tiny; none has confidence intervals; every model run is a single run at temperature 0, so run-to-run variance is unmeasured.

---

## 1. Datasets and baselines that exist

| Artifact | Path | What it is | Role |
|---|---|---|---|
| Chan Chan 29-claim baseline | `data/dev/article_mvp_regression/baselines/chan_chan_groq_gpt-oss-120b_8192.json` + `manual_review_chan_chan_29.md` | Saved Groq extraction (29 accepted claims) of a news article and a human claim-by-claim review incl. omissions and attribution failures | Frozen baseline — **never edit**; "a usable baseline, not evidence that full-article extraction beats chunking" |
| Article MVP regression set | `data/dev/article_mvp_regression/` (`articles.json`, `gold_cases.json`, `frozen_checkpoints_prompt_v2.json`, `before/`, `after/`, `offline_replay/`) | 4 short articles (Chan Chan, Heatwave, Lucy, Dengue); 3 manual checkpoints each; retrieval before/after runs; saved raw model replies | Regression (used to diagnose and fix defects) |
| Held-out generalisation set | `data/dev/article_generalization/` (`articles.json`, `frozen_checkpoints_generalization.json`, `SHA256SUMS`, `runs/prompt-v2-16384/…`) | 3 new articles (NIH PFAS release, NPR first-time buyers, NPR/AP Rubio outages); **21 checkpoints frozen before the model run** (SHA256-verified) | Held-out for prompt v2 (but see §3: the rules added afterwards were informed by its findings) |
| Extraction toy set | `data/dev/extract/` (`gold.json`, `harbor/acme_price/payments_team/clinic_policy.txt`, `error_review.md`) | 4 short synthetic passages with human claim lists | Dev |
| Judge sets | `data/dev/judge/eval_expected.json` (12), `eval_heldout.json` (12), `eval_final.json` (8), `revisions.json` | Synthetic/fictional evidence packets with expected `supported/refuted/insufficient_evidence`; `written_before_run: true`; `final` "not used to edit the prompt or regression labels" | Dev / held-out / final (the dev set drove prompt revisions listed in `revisions.json`) |
| Search → fetch → judge cases | `data/dev/search/cases.json` (3), `data/dev/url/cases.json` (4), `cases_pages.json` (3) | Live end-to-end claims with human labels | Smoke/dev |
| Source-tier policy | `config/source_tiers.yaml` | Host → tier table used by the reliability rubric | Config |
| First-generation human gold | `verify/human_gold.json`, `verify/error_log.md`, `verify/manual_review.md` | Original essay demo: human labels vs agent verdicts (agent stamped reprints as "supported") | Historical |
| Unit/integration tests | `tests/` | offline, stubbed hooks; labelled fixtures | CI |

Not present: FEVER/AVeriTeC subsets, any direct-LLM or single-agent-RAG baseline on the same claims, PDF/screenshot/image sets, a calibrated-confidence set, latency/cost logs for the web path.

## 2. Metrics (Spec §10) — definition and whether measured

| Metric | Definition | Measured today? |
|---|---|---|
| Extraction coverage of frozen checkpoints | faithful / partial / missing per checkpoint (human-scored) | **Yes**, small sets (§3.1) |
| Extraction precision/recall/F1 | needs exhaustive claim gold | **No** — only checkpoint coverage; `uncovered_sentences` is a review aid, not recall |
| Qualifier / attribution preservation | checkpoint scoring + deterministic fidelity checks | Partially (checkpoint scores; replay diagnostics) |
| Quote validation | accepted vs rejected-by-exact-span claims | **Yes** (accept/reject counts) |
| Verdict accuracy / macro-F1 | judge vs human label | Accuracy only, on 8–12-case sets; **macro-F1 not computed** |
| **False-supported rate** | judge says supported when label ≠ supported | **Yes**, same sets (§3.2) |
| Citation validity | quote found verbatim in stored page at stated offsets | **Yes** (binary pass counts); *entailment and completeness of citations are not measured* |
| Evidence recall@k, stance accuracy | needs gold evidence | **No** |
| Abstention risk–coverage | verdict error vs coverage at varying abstention | **No** (harness planned, PLAN slice 9) |
| Latency p50/p95, tokens/cost per checked claim | logged per run | **Partially**: token usage exists for some runs; no web-path latency distribution |
| Calibration (Brier/ECE) | needs held-out labelled scores | **No**; numeric confidence is deliberately not shown (Spec §7) |

## 3. Honest current numbers (saved artifacts only)

### 3.1 Claim extraction (Groq `openai/gpt-oss-120b`, whole article, `max_completion_tokens` 16384, JSON object mode)

| Run | Source file | Result | Caveat |
|---|---|---|---|
| Chan Chan, 8192 cap | `baselines/chan_chan_…_8192.json`, `manual_review_chan_chan_29.md` | 29 accepted. Manual review: 1 omitted article statement (what is unknown about the remains); attribution lost/weakened in claims 7–9, 11–12, 23–25, 28–29; 1 relationship dropped (16); overlap (25/24, 1/22); qualifier drift (23 "so far", 29 "Evidently"); the rest preserve meaning | Single run; the reviewer is one person |
| Regression, prompt `article-claims-v2` | `docs/article_extraction_eval_and_fix.md` appendix; `frozen_checkpoints_prompt_v2.json` | Chan 31 accepted/0 rejected; Heatwave 34/1; 7 frozen checkpoints: **3 faithful, 2 partial, 2 missing**; reference claims 6/6 covered; 25,328 tokens | Regression set, not independent; single run |
| Held-out, prompt v2 | `article_generalization/runs/prompt-v2-16384/…/checkpoint_scores.json` | PFAS 29 accepted/5 rejected, NAR 40/1, Rubio 26/0; 21 checkpoints: **14 faithful, 7 partial, 0 missing**; 31,948 tokens | Small; frozen before the run; single run |
| Same outputs re-scored after deterministic rules (replay only, no new model call) | `checkpoint_scores_replay_extraction4.json` | **16 faithful, 5 partial, 0 missing**; 3 of the remaining partials now flagged `needs_context` | **Not a new model result.** The rules were designed after reading these outputs' failures, so this is a repair measurement, not an out-of-sample score. Unresolved: NAR-2 (subject lost), RUB-4 (key sentence outside the quote) |
| Quote-validation repair (replay) | docs appendix "排版级引文匹配修复" | Of 7 previously rejected claims, 5 recovered by typographic-only matching (replacing the quote with the exact article span, with a note); 2 real rewrites stay rejected; all previously accepted claims unchanged | Replay only |
| NPR midterms, live, article-extraction-4/5 (*session context*) | `data/web/articles/0aa50349737ae24d.json` | 23 accepted/0 rejected; hedges and attributions kept; 3 pronoun-subject claims flagged by the new rules | **Unscored** — no frozen checkpoints; do not cite as a result |

Not yet true / unverified: that prompt v2 improves recall or fidelity (only compared against old outputs by replay); that whole-article extraction beats chunking (never compared).

### 3.2 Judge (evidence-given and search-based verdicts)

| Set (n) | Fixed-rule baseline | LLM judge | Source |
|---|---|---|---|
| `eval_expected` — dev (12) | 7/12 correct, 2 false-supported | **11/12** correct, **0 false-supported**, citations 12/12 validated | `data/dev/extract/last_verdict_compare.json`, `last_verdict_llm.json` |
| `eval_heldout` (12) | 9/12, 2 false-supported | 11/12, 0 false-supported, citations 12/12 | `last_verdict_llm.json` → `heldout` |
| `eval_final` (8) | 6/8, 0 false-supported | 8/8, 0 false-supported, citations 8/8 | `last_verdict_llm.json` → `final` |

The one dev miss: an explicit-refutation case (`omission_other_task`) returned `insufficient_evidence` (a conservative error). Caveats: the sets are synthetic and tiny; the dev set drove prompt revisions (`revisions.json`); a "passed" citation check means the quote matches stored text — **not** that the verdict is right (the artifact says so itself); that saved run's usage block records `served_models: openrouter/openai/gpt-oss-120b`, i.e. it predates the current no-OpenRouter policy and is not reproducible under today's routing without that provider.

### 3.3 End-to-end (live search → fetch → judge)

| Set | Result | Source |
|---|---|---|
| `search/cases.json` (3) | judge 3/3, end-to-end 3/3, 0 false-supported, key evidence obtained 3/3 | `data/dev/search/last_search.json` |
| `url/cases.json` (4) | 4/4 completed, **accuracy 3/4**, 0 false-supported; miss: `url_advertising` expected `insufficient_evidence`, got `refuted` | `data/dev/url/last_url.json` |
| `url/cases_pages.json` (3) | 3/3, 0 false-supported | `data/dev/url/last_url_pages.json` |
| *Session* live smoke on `:8124` | one compound claim ("RFC 2606 reserves example.com, example.net and example.org …") → `insufficient_evidence` (`evidence_not_decisive`), citation audit passed, 9 s, 3 stage statuses complete; the judge noted the retrieved excerpt did not mention example.net. An earlier attempt the same minute hit `search_unavailable` (DNS error inside the search library) and was shown as a retrieval failure, not as "no evidence" | not saved as an artifact (job file under gitignored `data/web/jobs/`) |

### 3.4 Tests (*session*)

`env -u FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS .venv/bin/python -m unittest discover -s tests` → **242 tests, OK** (187 at the start of this slice). New: SSRF guard and no-Jina-path checks (23), verdict rules and cards (26), chat/HTTP wiring (6). They prove wiring and rules on labelled fixtures with stubbed search/fetch/judge; they do not measure answer quality.

UI check (*session*, headless Chrome against the real server code with stubbed search/fetch/judge on a separate box, not the user's Mac): claim → six-question card rendered; URL → candidate list → check → cards; history persisted across reload; history search; dark mode; narrow viewport; all through `textContent`. Screenshots were not committed.

## 4. How to run

```bash
# Unit/integration (offline, no keys, ~10 s)
env -u FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS .venv/bin/python -m unittest discover -s tests

# Offline replays on saved model outputs (no model/search calls)
.venv/bin/python data/dev/article_mvp_regression/offline_replay/replay.py --help
.venv/bin/python data/dev/article_generalization/diagnostics/replay_normalization_fidelity.py --help

# Judge on the saved evidence packets (calls Groq; keep FACTTHREAD_OPENROUTER_FALLBACK=false)
FACTTHREAD_OPENROUTER_FALLBACK=false FACTTHREAD_ALLOW_PAID=false .venv/bin/python pipeline/judge_evidence.py --judge llm

# Live URL/search cases (network + Groq free tier; 429s are not billed — back off and resume)
.venv/bin/python pipeline/acquire_url.py --cases data/dev/url/cases.json --no-openrouter-fallback
```

Before any new online run: freeze the checkpoints/labels first, record prompt sha256 and model/provider, run once, and never edit labels to fit outputs.

## 5. Planned ablations and evaluation work (not done)

Same model and budget for every arm (Spec §10); report macro-F1, false-supported rate, abstention risk–coverage, latency p50/p95, tokens per checked claim, bootstrap CIs:

1. direct LLM (no retrieval) → single-agent RAG (current pipeline) → + skeptic arm → + provenance dedup → + citation audit L2 → + bounded iterative retrieval;
2. passage selection: current scorer vs BM25 ⊕ current (RRF) on the frozen passage set (the BBC navigation-chrome and Reuters-401 failures are the first fixtures);
3. long-document: full-context vs chunked extraction with overlap, on a frozen set with exhaustive claim annotation (needed for real P/R/F1);
4. extraction coverage auditor on/off;
5. FEVER / AVeriTeC subsets under their licences, with time cut-offs recorded to avoid leakage and gold-evidence vs live-web runs kept separate;
6. prompt-injection fixtures (verdict must not change; no off-allowlist URL access);
7. a human trust study is separate from all thresholds.

Evaluation hygiene rules carried over from the project: never re-run to chase a score, never replay historical outputs as evidence of a new prompt, keep dev / regression / held-out roles explicit, and annotate every held-out set before looking at outputs.
