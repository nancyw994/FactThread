# Release checklist (M0; draft 2026-12-01). One copy filled in per release candidate (RC).

RC id / tag: ______  Commit: ______  Code hash (pipeline/ web/ scripts/ config/): ______  Date (ET): ______

## A. Approval and scope
- [ ] Nancy approved this RC and its scope in writing (message id: ____).
- [ ] Formal G5 human review completed and recorded (AI-assisted reviews labelled as such, not counted as human).
- [ ] Adoption gates of the frozen protocol met for every behaviour turned on for users.
- [ ] No frozen file modified (FROZEN.json, FROZEN_P4.json, v4/v5 results, gold labels, G5, freeze tools) — hashes listed.
- [ ] Refreeze rule: any evaluation cited for this RC was pre-registered on THIS code hash.

## B. Flags and configuration
- [ ] Written flag set for the RC (every `FACTTHREAD_*` value); experimental flags default off in code.
- [ ] E1 `FACTTHREAD_NO_RELEVANT_PASSAGE` off; P4 `FACTTHREAD_CITATION_PROMPT_EXPERIMENT` off; CEM display-only.
- [ ] `FACTTHREAD_ALLOW_PAID=false`, `FACTTHREAD_OPENROUTER_FALLBACK=false`, provider pinned; scheduler limits set.
- [ ] Version strings recorded on records (adaptive-reading, citation-hygiene, citation-quality-warnings, scheduler, CEM, prompts).

## C. Tests
- [ ] Full suite green: `env -u FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS .venv/bin/python -m unittest discover -s tests` (count: ____).
- [ ] Flag-off golden parity byte-identical (`tests/fixtures/adaptive_flag_off_golden.json`).
- [ ] UI smoke (`scripts/article_ui_smoke.mjs`) and a11y audit (`scripts/a11y_audit.mjs`) on the dev server.

## D. Security and data
- [ ] Every commit to be pushed reviewed (full diff), not only the final tree.
- [ ] Secret scan 0 hits; no `.env`, keys, private ratings, blind-test answers, caches, third-party page text.
- [ ] New docs suitable for a public repo; LICENSE decision recorded; third-party dependency licences checked.
- [ ] Remote/branch correct; normal fast-forward push only (no force push, no backup branches).

## E. Dev-environment verification (M0)
- [ ] RC run first in the isolated dev clone (`scripts/dev_server_isolated.sh`, 127.0.0.1:8210, own data/).
- [ ] Production PIDs/ports recorded before/after; production `data/` and checkout unchanged by dev runs.
- [ ] Dev server stopped after verification.

## F. Deployment and rollback
- [ ] Previous RC tag and its flag set recorded as the rollback target.
- [ ] Rollback = flags off (display-only features) or redeploy previous tag; tested in dev.
- [ ] Restarting a production service only with Nancy's explicit approval (PID, port and cwd re-confirmed).
- [ ] Post-release: feedback review view checked; incidents logged.
