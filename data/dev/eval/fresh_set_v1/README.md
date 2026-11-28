# fresh_set_v1 — held-out claim set (you label it)

**Purpose.** A new, never-tuned-on set of 40 claims to (1) confirm whether the Slice 7 iterative-retrieval gain
(0.74 vs 0.65 on the reused 23-claim hard set, `docs/evaluation.md` §3A.9) is real, and (2) later test article-mode
prompt changes. The hard set has been reused for four changes, so it can no longer settle that question.

**Held-out rules.** Never tune prompts, retrieval, thresholds or code on this set. Each pre-registered system
(`direct`, `shipped`, `iterative`) is run **once** on all 40 claims. Only **your** `human_label` is gold. The drafter's
guess (`drafter_suggestion` in `candidates.json`) is not in the CSV and is never read by any code.

## Files

| file | what |
|---|---|
| `labelling_sheet.csv` | **You fill this.** Columns: `id, claim, suggested_sources, notes, human_label, human_basis`. Rows are shuffled so neighbours do not hint at pairs. |
| `candidates.json` | The drafter's file: claim, domain, type tags, suggested sources, tricky note, `drafter_suggestion`, empty `human_label`. Do not edit. |
| `build_candidates.py` | Regenerates the two files above (refuses once the sheet has labels). |
| `labels_frozen.json`, `runs_ledger.json` | Created automatically when the first run starts (label hash; which system ran where). |

## Label definitions (from `docs/design.md` §4, `docs/architecture.md`, and the hard-set convention)

Use exactly one of these three strings in `human_label`:

- `supported` — public evidence adequately supports **all** material parts of the claim, under matching conditions
  (date, place, number, who).
- `refuted` — public evidence **directly conflicts** with a material part of the claim (a wrong number, person, date,
  or an official source says the opposite / says no such thing exists).
- `insufficient_evidence` — the available public evidence does not establish support or refutation: the information
  is private or internal (board decisions, deliberations, nominations), simply not published, or too vague to settle.
  It does not claim that the thing is false anywhere.

Rules of thumb that match how the hard set was labelled:
- A compound claim is `supported` only if **every** part is; one wrong part makes it `refuted`.
- Time matters: judge the claim **as of today (2026-11-28)** using the most recent official source, and say so in
  `human_basis` if a once-true statement is now outdated (e.g. a superseded date). Decide whether that is `refuted` for
  you; just be consistent.
- If a claim attributes something to a named source ("NASA says…"), judge what that source says.
- Don't use the claim's plausibility. Label from sources only, and don't search for what a model would say.

## How to fill it (about 40 minutes)

1. Open `labelling_sheet.csv` in Excel / Numbers / Google Sheets (UTF-8; keep it a `.csv`).
2. For each row read `claim`, open the `suggested_sources` (1–3 links, a starting point, not an answer) and look up
   anything you need. `notes` is a neutral hint about what to check.
3. Type one label in `human_label`, and a short reason in `human_basis` (the source or the missing source).
   `human_basis` is optional for the check but strongly recommended.
4. Do not edit `id` or `claim` (the check refuses edited claims). If a claim is badly worded, put `insufficient_evidence`
   and say why in `human_basis`; don't rewrite it.
5. Save as CSV in the same place, then run:

   ```bash
   .venv/bin/python pipeline/fresh_set.py status      # how many are labelled, what is missing
   .venv/bin/python pipeline/fresh_set.py validate    # exit 0 only when all 40 are valid
   ```

6. Tell Grok Bot the sheet is done. Do not look at model outputs before you finish labelling.

The evaluation (`pipeline/eval_hard.py --set fresh_set_v1 ...`) refuses to start while any `human_label` is empty or
invalid, if a claim was edited, or if labels change after a run started.
