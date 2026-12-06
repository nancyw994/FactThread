---
name: claim-checker
description: Fact-check essay claims against live web sources.
version: 0.2.0
author: TAPIA team the-ascent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Research, FactCheck, Claims, Web]
    category: research
    requires_tools: [web_search, web_extract]
---

# Claim Checker

Follow `docs/pipeline.md`. Definitions are in
`config/` (not in this file).

Preferred command:

```bash
python3 pipeline/run.py --essay data/dev/extract/harbor.txt
```

(Synthetic sample. Third-party essays are not in the repository; pass a text you may use with `--essay`.)

Then stop. Humans fill `verify/manual_review.md`. Do not rewrite
verdicts after a human disagrees.

Classification (search?) is `supported_in_text` / `verifiable` / `opinion`.
Verdict badges also include `misleading`. Reprints of this essay cannot support
a claim.
