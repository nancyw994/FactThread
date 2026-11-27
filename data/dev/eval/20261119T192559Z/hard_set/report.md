# Hard-set results (Slice 9b)

N = 23 frozen labelled claims (`data/dev/eval/hard_set.json`). Intervals are 95% percentile bootstrap over claims (seeded); false-supported also shows a Wilson interval. N is small: read these as effect sizes with wide uncertainty.

| system | era | N | accuracy [95% CI] | macro-F1 [95% CI] | false-supported k/n (Wilson) | coverage [95% CI] | selective risk [95% CI] | refuted caught | supported found | unverifiable abstained | cites verbatim (recheck) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| direct | groq | 23 | 0.26 [0.09, 0.43] | 0.22 [0.08, 0.35] | 0/14 (0.00–0.22) | 0.30 [0.13, 0.48] | 0.57 [0.20, 1.00] | 3/9 | 0/9 | 3/5 | 0/0 |
| multi_passage | groq | 23 | 0.48 [0.30, 0.70] | 0.56 [0.33, 0.74] | 0/14 (0.00–0.22) | 0.39 [0.22, 0.61] | 0.00 [0.00, 0.00] | 4/9 | 5/9 | 2/5 | 9/9 |
| shipped | groq | 23 | 0.65 [0.48, 0.83] | 0.68 [0.47, 0.85] | 0/14 (0.00–0.22) | 0.48 [0.26, 0.70] | 0.00 [0.00, 0.00] | 5/9 | 6/9 | 4/5 | 11/11 |
| skeptic | groq | 23 | 0.65 [0.48, 0.83] | 0.68 [0.47, 0.85] | 0/14 (0.00–0.22) | 0.48 [0.26, 0.70] | 0.00 [0.00, 0.00] | 5/9 | 6/9 | 4/5 | 11/11 |
| skeptic_rescue | groq | 23 | 0.74 [0.57, 0.91] | 0.76 [0.56, 0.92] | 0/14 (0.00–0.22) | 0.57 [0.35, 0.74] | 0.00 [0.00, 0.00] | 6/9 | 7/9 | 4/5 | 11/11 |

Prediction mix (published label counts; `no_verdict` = the system produced none):

- **direct**: confusion (gold → pred) {"insufficient_evidence": {"insufficient_evidence": 3, "refuted": 2}, "refuted": {"insufficient_evidence": 6, "refuted": 3}, "supported": {"insufficient_evidence": 7, "refuted": 2}}
- **multi_passage**: confusion (gold → pred) {"insufficient_evidence": {"insufficient_evidence": 2, "no_verdict": 3}, "refuted": {"insufficient_evidence": 2, "no_verdict": 3, "refuted": 4}, "supported": {"insufficient_evidence": 2, "no_verdict": 2, "supported": 5}}
- **shipped**: confusion (gold → pred) {"insufficient_evidence": {"insufficient_evidence": 4, "no_verdict": 1}, "refuted": {"insufficient_evidence": 3, "no_verdict": 1, "refuted": 5}, "supported": {"insufficient_evidence": 3, "supported": 6}}
- **skeptic**: confusion (gold → pred) {"insufficient_evidence": {"insufficient_evidence": 4, "no_verdict": 1}, "refuted": {"insufficient_evidence": 3, "no_verdict": 1, "refuted": 5}, "supported": {"insufficient_evidence": 3, "supported": 6}}
- **skeptic_rescue**: confusion (gold → pred) {"insufficient_evidence": {"insufficient_evidence": 4, "no_verdict": 1}, "refuted": {"insufficient_evidence": 2, "no_verdict": 1, "refuted": 6}, "supported": {"insufficient_evidence": 2, "supported": 7}}
- **multi_passage** retrieval: the labelled source host was among the fetched pages for 15/21 claims; correct on 10/15 of those.
- **shipped** retrieval: the labelled source host was among the fetched pages for 15/21 claims; correct on 10/15 of those.
- **skeptic** retrieval: the labelled source host was among the fetched pages for 15/21 claims; correct on 10/15 of those.
- **skeptic_rescue** retrieval: the labelled source host was among the fetched pages for 15/21 claims; correct on 11/15 of those.

Paired difference vs the direct baseline (same claims; mean difference [95% CI]; positive = system better for accuracy, positive false-supported difference = system is WORSE):

| system | accuracy diff | false-supported diff (n items) | only system correct | only direct correct |
|---|---|---|---|---|
| multi_passage | 0.22 [-0.09, 0.52] | 0.00 [0.00, 0.00] (14) | 9 | 4 |
| shipped | 0.39 [0.13, 0.65] | 0.00 [0.00, 0.00] (14) | 11 | 2 |
| skeptic | 0.39 [0.13, 0.65] | 0.00 [0.00, 0.00] (14) | 11 | 2 |
| skeptic_rescue | 0.48 [0.22, 0.70] | 0.00 [0.00, 0.00] (14) | 12 | 1 |

Paired difference vs the shipped pipeline:

| variant | accuracy diff | false-supported diff (n items) | only variant correct | only shipped correct |
|---|---|---|---|---|
| multi_passage | -0.17 [-0.39, 0.04] | 0.00 [0.00, 0.00] (14) | 2 | 6 |
| skeptic | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] (14) | 0 | 0 |
| skeptic_rescue | 0.09 [0.00, 0.22] | 0.00 [0.00, 0.00] (14) | 2 | 0 |

Skeptic arm (skeptic) on 21 claims with a completed primary judgement: counter-search status {'failed': 2, 'none_found': 1, 'ran': 18}; adjudication rule {'S1': 6, 'S2': 4, 'S3': 1, 'S4': 10}, state {'corroborated': 6, 'counter_silent': 4, 'primary_not_decisive': 10, 'resolved': 1}; conflicts 1, targeted rounds run 1, published verdict changed on 0 claims; the optional rescue policy would change 2. EXTRA model cost over the shipped pipeline: 52 calls, 105765 tokens (5036 per claim), 4.4 s p50 / 8.6 s p95 of model time per claim (search and fetch time not included).

Weak labels: 3 of 5 unverifiable items are `search-negative` (no source found as of 2026-11-19); `primary-source` accuracy is reported in results.json (`primary_source_only`).

