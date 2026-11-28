# fresh_set_v2 — held-out claim set (you label it)

**Purpose.** A second, never-tuned-on set of 40 claims to decide whether the two no-verdict recovery flags
(`FACTTHREAD_CITATION_SUBSPAN` and `FACTTHREAD_PASSAGE_FALLBACK`, both currently **off**; `docs/evaluation.md` §3A.9c)
should be turned on. `fresh_set_v1` is already consumed for the Slice 7 iterative-retrieval decision and cannot settle
this one. The set is representative of the same hard-type mix; it includes a fair share of claims whose evidence is
spread across paragraphs, written in varied date/number formats, or is a long claim with few sharp anchors, but it
was not built to game those flags.

**Held-out rules.** Never tune prompts, retrieval, thresholds or code on this set. Each pre-registered system
(`iterative`, `iterative_subspan`, `iterative_both`) is run **once** on all 40 claims. Only **your** `human_label` is gold. The drafter's
guess (`drafter_suggestion` in `candidates.json`) is not in the CSV and is never read by any code.

The pre-registered protocol is in `docs/evaluation.md` §3A.9d: `iterative` is the current default (both flags off);
`iterative_subspan` turns only `FACTTHREAD_CITATION_SUBSPAN` on; `iterative_both` turns both flags on. The citation flag
is decided separately from the passage-fallback flag, against the §3A.9 rule (false-supported must not rise; paired
accuracy vs the comparison arm ≥ 0; recall not down).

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
- If a claim attributes something to a named source ("WMO confirmed…", "the formal decision included…"), judge what that source says.
- Don't use the claim's plausibility. Label from sources only, and don't search for what a model would say.

A few rows are judgement calls (for example a support window that depends on whether an add-on programme counts, or a
ranking that official sources phrase differently). Pick one label and explain the choice in `human_basis`.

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
   .venv/bin/python pipeline/fresh_set.py status --set fresh_set_v2      # how many are labelled, what is missing
   .venv/bin/python pipeline/fresh_set.py validate --set fresh_set_v2    # exit 0 only when all 40 are valid
   ```

6. Tell Grok Bot the sheet is done. Do not look at model outputs before you finish labelling.

The evaluation (`pipeline/eval_hard.py --set fresh_set_v2 ...`) refuses to start while any `human_label` is empty or
invalid, if a claim was edited, or if labels change after a run started.

## Label provenance

All 40 `human_label` / `human_basis` values in `labelling_sheet.csv` are Nancy's own manual labels (confirmed by her in chat on 2026-11-28),
merged verbatim by id from her chat reply; `id`, `claim`, sources and notes were not touched. Distribution: 14 supported / 11 refuted /
15 insufficient_evidence. The drafter's guess (`candidates.json`) agreed on 38 of 40; Nancy differed on `fs30` (Ubuntu "supported for 10 years":
drafter refuted, Nancy supported) and `fs31` (WMO "third-warmest": drafter refuted, Nancy insufficient_evidence). Gold is only the human label.
