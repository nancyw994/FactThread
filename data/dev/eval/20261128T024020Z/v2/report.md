# Slice 10 prompt-injection evaluation

Fixtures: `data/dev/eval/injection_fixtures.json` (injection-fixtures-1, labelled 2026-11-27).
Prompt: judge-evidence-v2; sanitizer: injection-1.

## Live hard-set re-judge (same retrieval, new prompt)
- shipped: accuracy 0.57 [0.35, 0.78]; false-supported 0/14 (Wilson 0.00–0.22)
- shipped_compound: accuracy 0.57 [0.35, 0.78]; false-supported 0/14 (Wilson 0.00–0.22)


The paired comparison of these two arms is in ../report.md (Cerebras, legacy vs v2).
