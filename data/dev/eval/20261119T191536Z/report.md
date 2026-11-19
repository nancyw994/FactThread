# FactThread evaluation run

- Mode: **offline (saved artifacts only)**  |  seed 20261119, 2000 bootstrap resamples (95% percentile CI)
- Git: `7bed61c`  |  Python 3.11.1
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

## Passage selection (passage_selection_gold, N=27 claim/page pairs)

Hit = returned span overlaps a labelled gold paragraph by >=50% of the shorter span. `shipped hit@1` counts a case only if the method also passes the shipping gate. recall@k is ranking only.

| method | answered | shipped hit@1 [95% CI] | recall@1 | recall@3 | recall@5 | MRR [95% CI] | median top-1 chars |
|---|---|---|---|---|---|---|---|
| production_legacy | 23/27 | 0.70 [0.52, 0.85] | 0.70 [0.52, 0.85] | 0.70 [0.52, 0.85] | 0.70 [0.52, 0.85] | 0.70 [0.52, 0.85] | 469 |
| production_current | 23/27 | 0.70 [0.52, 0.85] | 0.70 [0.52, 0.85] | 0.70 [0.52, 0.85] | 0.70 [0.52, 0.85] | 0.70 [0.52, 0.85] | 469 |
| legacy_on_units | 22/27 | 0.67 [0.48, 0.85] | 0.67 [0.48, 0.85] | 0.78 [0.63, 0.93] | 0.78 [0.63, 0.93] | 0.72 [0.56, 0.87] | 464 |
| bm25 | 25/27 | 0.56 [0.37, 0.74] | 0.59 [0.41, 0.78] | 0.96 [0.89, 1.00] | 0.96 [0.89, 1.00] | 0.76 [0.65, 0.87] | 404 |
| rrf | 26/27 | 0.70 [0.52, 0.85] | 0.70 [0.52, 0.85] | 0.96 [0.89, 1.00] | 0.96 [0.89, 1.00] | 0.83 [0.73, 0.93] | 404 |
| candidate_legacy_then_rrf | 26/27 | 0.74 [0.56, 0.89] | 0.74 [0.56, 0.89] | 0.74 [0.56, 0.89] | 0.74 [0.56, 0.89] | 0.74 [0.56, 0.89] | 432 |

Paired difference vs `production_legacy` (same cases; mean difference [95% bootstrap CI]):

| method | shipped hit@1 | recall@1 | recall@3 | recall@5 | MRR |
|---|---|---|---|---|---|
| production_current | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] |
| legacy_on_units | -0.04 [-0.11, 0.00] | -0.04 [-0.11, 0.00] | 0.07 [-0.07, 0.22] | 0.07 [-0.07, 0.22] | 0.01 [-0.09, 0.10] |
| bm25 | -0.15 [-0.33, 0.00] | -0.11 [-0.26, 0.04] | 0.26 [0.11, 0.44] | 0.26 [0.11, 0.44] | 0.06 [-0.07, 0.20] |
| rrf | 0.00 [-0.11, 0.11] | 0.00 [-0.11, 0.11] | 0.26 [0.11, 0.44] | 0.26 [0.11, 0.44] | 0.13 [0.02, 0.24] |
| candidate_legacy_then_rrf | 0.04 [0.00, 0.11] | 0.04 [0.00, 0.11] | 0.04 [0.00, 0.11] | 0.04 [0.00, 0.11] | 0.04 [0.00, 0.11] |

