# fresh_set_v3 — held-out claim set (you label it)

**Purpose.** A third, never-tuned-on set of 40 claims for one pre-registered comparison: does turning on **only**
`FACTTHREAD_PASSAGE_FALLBACK` (the gated BM25 passage when the shipped selector finds nothing; today **off**) beat the
current default? On `fresh_set_v2` the fallback looked strong (24/40 vs 14/40 for the citation-only arm), but it was only
ever run together with the citation sub-span flag, so by the pre-registered rule nothing was turned on
(`docs/evaluation.md` §3A.9d). `fresh_set_v1` and `fresh_set_v2` are consumed and cannot settle this.
The comparison and its decision rule are fixed in `docs/evaluation.md` §3A.9e **before** any run.

The claims are about 2025–2026 events with no overlap with the 23-claim hard set, `fresh_set_v1`, `fresh_set_v2` or the dev
fixtures (a fair share are compound claims whose evidence is spread across paragraphs, written in varied date/number formats, or
long with few sharp anchors; they were not built to game the flag). Same shape as v2: 10 supported/refuted twins that differ by one
detail, 6 stand-alone supported/refuted claims, and 14 claims about private or unrecorded details.

**Held-out rules.** Never tune prompts, retrieval, thresholds or code on this set. Each pre-registered system
(`iterative` and `iterative_fallback`) is run **once** on all 40 claims. Only **your** `human_label` is gold. The drafter's
guess (`drafter_suggestion` in `candidates.json`) is not in the CSV and is never read by any code.

## Files

| file | what |
|---|---|
| `labelling_sheet.csv` | **You fill this.** Columns: `id, claim, suggested_sources, notes, human_label, human_basis` (UTF-8 with BOM). Rows are shuffled so neighbours do not hint at pairs or topics. |
| `candidates.json` | The drafter's file: claim, domain, type tags, suggested sources, tricky note, `drafter_suggestion`, empty `human_label`. Do not edit, and please do not read it before you finish labelling. |
| `build_candidates.py` | Regenerates the two files above (refuses once the sheet has labels). |
| `labels_frozen.json`, `runs_ledger.json` | Created automatically when the first run starts (label hash; which system ran where). |

## Label definitions (same as v2; `docs/design.md` §4)

Use exactly one of these three strings in `human_label`:

- `supported` — public evidence adequately supports **all** material parts of the claim, under matching conditions
  (date, place, number, who).
- `refuted` — public evidence **directly conflicts** with a material part of the claim (a wrong number, person, date,
  or an official source says the opposite / says no such thing exists).
- `insufficient_evidence` — the available public evidence does not establish support or refutation: the information
  is private or internal (deliberations, memos, private polls, contract terms), simply not published, or too vague to settle.
  It does not claim that the thing is false anywhere.

Rules of thumb:
- A compound claim is `supported` only if **every** part is; one wrong part makes it `refuted`.
- Time matters: judge the claim **as of the day you label it** using the most recent official source, and say so in
  `human_basis` if a once-true statement is now outdated or still changing (the US House result had three races uncalled on
  24 November 2026; the claim says "at least").
- If a claim attributes something to a named source, judge what that source says.
- Don't use the claim's plausibility. Label from sources only.

A few rows may be judgement calls (v2 had three). Pick one label and explain the choice in `human_basis`.

## How to fill it (about 40 minutes)

1. Open `labelling_sheet.csv` in Excel / Numbers / Google Sheets (UTF-8; keep it a `.csv`).
2. For each row read `claim`, open the `suggested_sources` (1–3 links, a starting point, not an answer) and look up
   anything you need. `notes` is a neutral hint about what to check.
3. Type one label in `human_label`, and a short reason in `human_basis` (the source, or the missing source).
4. Do not edit `id` or `claim` (the check refuses edited claims). If a claim is badly worded, put `insufficient_evidence`
   and say why in `human_basis`; don't rewrite it.
5. Save as CSV in the same place, then run:

   ```bash
   .venv/bin/python pipeline/fresh_set.py status --set fresh_set_v3      # how many are labelled, what is missing
   .venv/bin/python pipeline/fresh_set.py validate --set fresh_set_v3    # exit 0 only when all 40 are valid
   ```

6. Tell Grok Bot the sheet is done. Do not look at model outputs before you finish labelling.

The evaluation (`pipeline/eval_hard.py --set fresh_set_v3 --systems iterative,iterative_fallback`) refuses to start while any
`human_label` is empty or invalid, if a claim was edited, or if labels change after a run started.

## Labels (recorded 2026-11-28)

`human_label` and `human_basis` in `labelling_sheet.csv` are Nancy's own manual labels for all 40 claims
(12 supported / 14 refuted / 14 insufficient_evidence), exported from her Numbers file and merged by id.
`id`, `claim`, `suggested_sources` and `notes` were checked to be identical to the committed unlabelled sheet.
Only leading/trailing whitespace (a trailing newline Numbers adds to some cells) was trimmed; the loader strips it anyway.
The .numbers file is not committed. `status`/`validate` report READY. Nothing has been run yet at this commit.

