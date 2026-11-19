# FactThread evaluation run

- Mode: **offline + LIVE (explicit flags)**  |  seed 20261119, 2000 bootstrap resamples (95% percentile CI)
- Git: `849d232` (dirty)  |  Python 3.11.1
- Offline rows score SAVED outputs; none is a new-prompt effect. `era` is the provider recorded inside the artifact: **openrouter** rows predate the no-OpenRouter policy and cannot be reproduced under today's routing.
- Verbatim citation checks verify the quote is the stored text, not that it entails the verdict.

## Verdict systems

| dataset | role | system | era | N | accuracy [95% CI] | macro-F1 [95% CI] | false-supported k/n (Wilson 95%) | coverage | selective risk | cites passed (saved) | cites verbatim (recheck) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| judge_packets_dev | development | llm_judge | openrouter | 12 | 0.92 [0.75, 1.00] | 0.92 [0.65, 1.00] | 0/9 (0.00–0.30) | 0.50 [0.25, 0.75] | 0.00 [0.00, 0.00] | 6/6 | 0/0 |
| judge_packets_dev | development | fixed_rules | no-model | 12 | 0.58 [0.33, 0.83] | 0.56 [0.23, 0.80] | 2/9 (0.06–0.55) | 0.42 [0.17, 0.67] | 0.40 [0.00, 1.00] | 5/5 | 0/0 |
| judge_packets_dev | development | llm_judge_run2 | openrouter | 12 | 0.92 [0.75, 1.00] | 0.92 [0.65, 1.00] | 0/9 (0.00–0.30) | 0.50 [0.25, 0.75] | 0.00 [0.00, 0.00] | 6/6 | 0/0 |
| judge_packets_regression | regression | llm_judge | openrouter | 12 | 0.92 [0.75, 1.00] | 0.94 [0.73, 1.00] | 0/11 (0.00–0.26) | 0.58 [0.33, 0.83] | 0.14 [0.00, 0.50] | 7/7 | 0/0 |
| judge_packets_regression | regression | fixed_rules | no-model | 12 | 0.75 [0.50, 1.00] | 0.69 [0.37, 1.00] | 2/11 (0.05–0.48) | 0.50 [0.25, 0.75] | 0.33 [0.00, 0.75] | 6/6 | 0/0 |
| judge_packets_final | final | llm_judge | openrouter | 8 | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] | 0/6 (0.00–0.39) | 0.62 [0.25, 0.88] | 0.00 [0.00, 0.00] | 5/5 | 0/0 |
| judge_packets_final | final | fixed_rules | no-model | 8 | 0.75 [0.38, 1.00] | 0.74 [0.29, 1.00] | 0/6 (0.00–0.39) | 0.38 [0.00, 0.75] | 0.00 [0.00, 0.00] | 3/3 | 0/0 |
| web_search_cases | smoke | pipeline_judge | groq | 3 | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] | 0/1 (0.00–0.79) | 1.00 [1.00, 1.00] | 0.00 [0.00, 0.00] | 3/3 | 3/3 |
| web_url_cases | smoke | pipeline_judge | groq | 4 | 0.75 [0.25, 1.00] | 0.78 [0.20, 1.00] | 0/3 (0.00–0.56) | 0.75 [0.25, 1.00] | 0.33 [0.00, 1.00] | 3/3 | 3/3 |
| web_url_pages | smoke | pipeline_judge | groq | 3 | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] | 0/2 (0.00–0.66) | 0.67 [0.00, 1.00] | 0.00 [0.00, 0.00] | 2/2 | 2/2 |
| human_gold_essay_demo | historical | legacy_qwen2.5-3b | local-model | 3 | 0.67 [0.00, 1.00] | 0.56 [0.00, 1.00] | 1/2 (0.09–0.91) | 1.00 [1.00, 1.00] | 0.33 [0.00, 1.00] | 0/0 | 0/0 |
| live_judge_heldout | live-regression | llm_judge_live (LIVE) | groq | 12 | 0.92 [0.75, 1.00] | 0.94 [0.73, 1.00] | 0/11 (0.00–0.26) | 0.42 [0.17, 0.67] | 0.00 [0.00, 0.00] | 5/5 | 0/0 |
| direct_baseline_smoke | smoke | direct_llm_no_retrieval (LIVE) | groq | 10 | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] | 0/6 (0.00–0.39) | 0.70 [0.40, 0.90] | 0.00 [0.00, 0.00] | 0/0 | 0/0 |
| **pooled** (same system+era) | mixed | llm_judge | openrouter | 32 | 0.94 [0.84, 1.00] | 0.95 [0.86, 1.00] | 0/26 (0.00–0.13) | 0.56 [0.41, 0.72] | 0.06 [0.00, 0.19] | 18/18 | 0/0 |
| **pooled** (same system+era) | mixed | fixed_rules | no-model | 32 | 0.69 [0.50, 0.84] | 0.65 [0.45, 0.81] | 4/26 (0.06–0.34) | 0.44 [0.28, 0.59] | 0.29 [0.07, 0.55] | 14/14 | 0/0 |
| **pooled** (same system+era) | mixed | pipeline_judge | groq | 10 | 0.90 [0.70, 1.00] | 0.89 [0.56, 1.00] | 0/6 (0.00–0.39) | 0.80 [0.50, 1.00] | 0.12 [0.00, 0.38] | 8/8 | 8/8 |

N<10 intervals are not meaningful; N<30 are smoke-level. Pooling never mixes eras.

## Extraction (human-scored checkpoints; no exhaustive claim gold exists)

| dataset | role | era | N | strict recall (faithful) [95% CI] | lenient recall (faithful+partial) [95% CI] | quote validity k/n | note |
|---|---|---|---|---|---|---|---|
| extraction_regression_v2 | regression | groq | 7 | 0.43 [0.14, 0.86] | 0.71 [0.29, 1.00] | 65/66 |  {'faithful': 3, 'missing': 2, 'partial': 2} |
| extraction_heldout_v2 | held-out | groq | 21 | 0.67 [0.48, 0.86] | 1.00 [1.00, 1.00] | 95/101 |  {'faithful': 14, 'partial': 7} |
| extraction_heldout_v2_replay | replay | groq | 21 | 0.76 [0.57, 0.95] | 1.00 [1.00, 1.00] | 95/101 | REPLAY – not a new model result {'faithful': 16, 'partial': 5} |
| chan_chan_claim_review | regression | groq | 29 | precision strict 0.59 [0.41, 0.76] | precision lenient 0.62 [0.45, 0.79] | – | {'fault': 11, 'ok': 17, 'overlap_only': 1} |

## Live runs: latency and tokens

| run | N | latency p50 / p95 (s) | mean tokens/call | cost USD |
|---|---|---|---|---|
| live_judge_heldout/llm_judge_live | 12 | 2.03 / 2.45 | 2307 | unknown |
| direct_baseline_smoke/direct_llm_no_retrieval | 10 | 0.72 / 1.11 | 473 | unknown |

## Direct-LLM baseline vs saved retrieval pipeline (same claims)

| claim | gold | direct (no retrieval) | pipeline (saved) |
|---|---|---|---|
| search_cern | supported | supported | supported |
| search_rfc | refuted | refuted | refuted |
| search_example | supported | supported | supported |

