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
- [ ] Flag-off golden parity byte-identical (`tests/fixtures/adaptive_flag_off_golden.json`). Exception, by design: the OpenRouter fallback code default changed from on to off (docs/PROVIDER_SAFETY_DEFAULTS.md); parity is not claimed for a process that relied on the old default.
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

## G. Change classification for RC evaluation (added Sprint 1, 2026-12-01)
This section decides which evaluation an RC needs. It adds a rule for FUTURE RCs only; it does not change any existing
frozen protocol (FROZEN.json, FROZEN_P4.json, the v4/v5 pre-registrations and their gates stay exactly as written).

- **Verification-behaviour change**: anything that can change what a user-visible record says about a claim, with the
  RC's flag set: retrieval (queries, search, fetch, page cache, passage selection, adaptive reading), the evidence
  packet, prompts or model/provider/parameters, the judge's parsing/validation, verdict rules, coverage gates,
  citation selection, recovery/retry logic that changes which evidence a run ends with, claim extraction and the
  router when it changes which claim text is checked. Requires a NEW pre-registered evaluation on THIS code hash
  (claim set, labels, gates frozen before any run); old results cannot be carried over.
- **Display-only change**: changes only how existing record fields are shown, ordered, explained or exported, or
  how a request is routed to an existing, unchanged pipeline (layout, chips, warnings that do not alter the verdict,
  the unified-input page with the same dispatch targets). Requires: flag-off golden parity byte-identical, the full
  suite, UI smoke/a11y, and a written diff review showing no verification code path changed. No new verdict
  evaluation is required, and no verdict-quality claim may be made from it.
- **Infrastructure without verdict effect** (e.g. the call scheduler, offline/dry-run mode): treated as display-only
  only if, with the RC flag set, the same inputs produce the same records (flag-off parity + a dry-run comparison);
  otherwise it is a verification-behaviour change.
- [ ] Every change in the RC listed with its class and the reason (reviewer: ____).
- [ ] Unsure → classify as verification-behaviour.
- [ ] Public development cases (e.g. `tests/fixtures/p4_regression_cases.json` R1-R8, marked
      `eligible_for_future_blind_tests: false`) are never part of the RC's blind evaluation set.
