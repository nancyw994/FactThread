# Hard-set results (Slice 9b)

N = 23 frozen labelled claims (`data/dev/eval/hard_set.json`). Intervals are 95% percentile bootstrap over claims (seeded); false-supported also shows a Wilson interval. N is small: read these as effect sizes with wide uncertainty.

| system | era | N | accuracy [95% CI] | macro-F1 [95% CI] | false-supported k/n (Wilson) | coverage [95% CI] | selective risk [95% CI] | refuted caught | supported found | unverifiable abstained | cites verbatim (recheck) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| direct | groq | 23 | 0.26 [0.09, 0.43] | 0.22 [0.08, 0.35] | 0/14 (0.00–0.22) | 0.30 [0.13, 0.48] | 0.57 [0.20, 1.00] | 3/9 | 0/9 | 3/5 | 0/0 |
| shipped | groq | 23 | 0.65 [0.48, 0.83] | 0.68 [0.47, 0.85] | 0/14 (0.00–0.22) | 0.48 [0.26, 0.70] | 0.00 [0.00, 0.00] | 5/9 | 6/9 | 4/5 | 11/11 |

Prediction mix (published label counts; `no_verdict` = the system produced none):

- **direct**: confusion (gold → pred) {"insufficient_evidence": {"insufficient_evidence": 3, "refuted": 2}, "refuted": {"insufficient_evidence": 6, "refuted": 3}, "supported": {"insufficient_evidence": 7, "refuted": 2}}
- **shipped**: confusion (gold → pred) {"insufficient_evidence": {"insufficient_evidence": 4, "no_verdict": 1}, "refuted": {"insufficient_evidence": 3, "no_verdict": 1, "refuted": 5}, "supported": {"insufficient_evidence": 3, "supported": 6}}
- **shipped** retrieval: the labelled source host was among the fetched pages for 15/21 claims; correct on 10/15 of those.

Paired difference vs the direct baseline (same claims; mean difference [95% CI]; positive = system better for accuracy, positive false-supported difference = system is WORSE):

| system | accuracy diff | false-supported diff (n items) | only system correct | only direct correct |
|---|---|---|---|---|
| shipped | 0.39 [0.13, 0.65] | 0.00 [0.00, 0.00] (14) | 11 | 2 |

Weak labels: 3 of 5 unverifiable items are `search-negative` (no source found as of 2026-11-19); `primary-source` accuracy is reported in results.json (`primary_source_only`).

