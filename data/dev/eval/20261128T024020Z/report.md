# Slice 10 live hard-set re-judge (Cerebras paired)

Provider: Cerebras `gpt-oss-120b` (OpenAI-compatible, `FACTTHREAD_PROVIDER=cerebras`). Free-trial credit only; OpenRouter off; paid off. No 429 and no credit/payment error during the run. Seed retrieval: `data/dev/eval/20261127T225305Z/hard_set` (judgements stripped). Same 23 frozen hard-set claims. Run: 27 Nov 2026, 21:40–22:07 America/New_York.

The previously reported shipped accuracy of 0.65 [0.48, 0.83] was measured on Groq. It is **not** the paired control for this prompt change. Both arms below used Cerebras.

| Arm | Prompt | Accuracy (95% bootstrap CI) | False-supported | Coverage |
|---|---|---|---|---|
| legacy (control) | `judge-evidence-v1`, plain JSON user message | 0.61 [0.39, 0.83] (14/23) | 0/14 (Wilson 0.00–0.22) | 0.43 [0.26, 0.65] |
| v2 (Slice 10) | `judge-evidence-v2`, `BEGIN_UNTRUSTED_DATA` wrap | 0.57 [0.35, 0.78] (13/23) | 0/14 (Wilson 0.00–0.22) | 0.43 [0.26, 0.65] |

Paired accuracy (v2 − legacy): **−0.04 [−0.13, 0.00]** (N=23, 2000 bootstrap). Supported recall is 5/9 on both arms (paired 0.00). Coverage is identical.

**Pre-registered §3A.11 criterion for this re-judge: false-supported must not rise. It holds** (0/14 in both arms). v2 is not an accuracy improvement.

## Per-claim differences (legacy vs v2)

21 of 23 published labels are identical.

- `hard_melissa_sup` (gold: supported). Legacy: no verdict (`validation_failed`, cited quote did not match stored offsets). v2: `insufficient_evidence`. Both wrong vs gold; neither is false-supported.
- `hard_fed_dissent_coordination` (gold: insufficient_evidence). Legacy: `insufficient_evidence` (correct). v2: no verdict (`validation_failed`, cited quote did not match stored offsets). This is the one-claim accuracy drop.

Two claims were not sent to the judge in either arm, because the seed retrieval had no fetched passage (`hard_melissa_ref`, gold refuted; `hard_python_downloads`, gold insufficient_evidence). Both score as no verdict. The Groq seed had the same gap; this is not a prompt effect.

## Notes

- Tokens: legacy 74,385 total; v2 83,195 total.
- A one-claim Cerebras smoke test (`hard_nobel_sup`) completed successfully (published supported; served `cerebras/gpt-oss-120b`) before the 23-claim run.
- An earlier Groq re-judge (`data/dev/eval/20261128T003707Z`, PID 75519) was stopped at 12/23 so this paired Cerebras run could use the trial credit. Its partial output was kept and is not used for the ship decision.
- Cerebras documents a $5 free-trial credit (not a renewable no-cost tier). Nothing was purchased.
