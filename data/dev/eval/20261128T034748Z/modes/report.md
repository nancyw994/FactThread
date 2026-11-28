# Run modes: model cost and latency per claim (hard set, saved artifacts)

N = 23 claims. Model time only (search, fetch and 429 waits excluded). Cost: 0 (Groq free tier; provider reports no price).

| Mode | Calls/claim | Tokens/claim mean | Tokens p50 / p95 | Model s p50 / p95 | Accuracy |
|---|---|---|---|---|---|
| quick | 1.3 | 3689 | 2888 / 6990 | 2.59 / 6.55 | 0.65 [0.48, 0.83] (shipped) |
| deep | 1.78 | 5154 | 5602 / 9031 | 3.71 / 6.86 | 0.74 [0.57, 0.91] (iterative) |
| research (sum of parts, estimate) | 4.04 | 9752 | 9221 / 16881 | 8.32 / 13.59 | not measured end to end (skeptic on shipped: 0.65, 0 label changes) |
