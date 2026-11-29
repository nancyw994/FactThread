# fresh_set_v4 — held-out claim set (you label it)

**Purpose.** A fourth, never-tuned-on set of 40 claims for one pre-registered, last-attempt comparison: does turning on **only**
`FACTTHREAD_PASSAGE_COVERAGE` (claim-level passage coverage: when the passages shipped across all of a claim's pages lack a
specific figure that some fetched page holds, add up to 3 paragraphs that supply it; today **off**) beat the current default?
The offline gate on the saved v2/v3 pages passed (`docs/evaluation.md` §3A.9f), but that is development evidence on consumed sets.
`fresh_set_v1`–`v3` are consumed and cannot settle this. The comparison and its six-part decision rule are fixed in
`docs/evaluation.md` §3A.9g **before** any claim was drafted or any run. If the live rule fails, the direction is dropped.

The claims are about 2025–2026 events with no overlap with the 23-claim hard set, `fresh_set_v1`, `fresh_set_v2`, `fresh_set_v3` or the dev
fixtures (checked by test). Most decisive claims carry several figures or names, because the fix targets figures spread over a
page; they were not built to game the flag. Same shape as v3: 10 supported/refuted twins that differ by one detail, 6 stand-alone
supported/refuted claims, and 14 claims about private or unrecorded details.

**Held-out rules.** Never tune prompts, retrieval, thresholds or code on this set. Each pre-registered system
(`iterative` and `iterative_coverage`) is run **once** on all 40 claims. Only **your** `human_label` is gold. The drafter's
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
  `human_basis` if a once-true statement is now outdated or still changing .
- If a claim attributes something to a named source, judge what that source says.
- Don't use the claim's plausibility. Label from sources only.

Labelling rule for the **next** set onward (added 2026-11-29; v4 was labelled under the rules above and its labels were not changed):

- Do not refute a claim solely because it omits context or makes a weaker factual assertion than the available evidence supports.
  （不要仅仅因为一个陈述省略了背景信息，或者不如证据中的陈述精确，就将其判定为错误。）
- Weaker-but-true, or extra true context left out, stays `supported`. In this set: fs32 (passed *NSYNC's 2.416 million; Adele's higher record omitted), fs35 (highest turnout since 1993; 1969 is the earlier comparable election).
- A specific asserted fact that conflicts with the evidence stays `refuted`. That is not omission. In this set: fs28 (away win since 2002; Europe won away in 2012), fs15 (Cuomo and Sliwa totals swapped), fs01 (previews $5 million more; actually $5 million less).
- Unique / first / highest / only / never that the evidence contradicts is a false assertion, so `refuted`, not omission (fs28).
- Misleading context, if later measured, is a separate `context_warning` field, never part of `human_label`. Not implemented.

A few rows may be judgement calls. Pick one label and explain the choice in `human_basis`.

## How to fill it (about 40 minutes)

1. Open `labelling_sheet.csv` in Excel / Numbers / Google Sheets (UTF-8; keep it a `.csv`).
2. For each row read `claim`, open the `suggested_sources` (1–3 links, a starting point, not an answer) and look up
   anything you need. `notes` is a neutral hint about what to check.
3. Type one label in `human_label`, and a short reason in `human_basis` (the source, or the missing source).
4. Do not edit `id` or `claim` (the check refuses edited claims). If a claim is badly worded, put `insufficient_evidence`
   and say why in `human_basis`; don't rewrite it.
5. Save as CSV in the same place, then run:

   ```bash
   .venv/bin/python pipeline/fresh_set.py status --set fresh_set_v4      # how many are labelled, what is missing
   .venv/bin/python pipeline/fresh_set.py validate --set fresh_set_v4    # exit 0 only when all 40 are valid
   ```

6. Tell Grok Bot the sheet is done. Do not look at model outputs before you finish labelling.

The evaluation (`pipeline/eval_hard.py --set fresh_set_v4 --systems iterative,iterative_coverage`) refuses to start while any
`human_label` is empty or invalid, if a claim was edited, or if labels change after a run started.

## Labels (recorded 2026-11-29)

`human_label` and `human_basis` in `labelling_sheet.csv` were supplied by Nancy via a chat CSV (the later of two chat attachments) and
merged by id, verbatim: 14 supported / 12 refuted / 14 insufficient_evidence. Her first file had 12 `MIXED` rows; she changed those to
`refuted` herself (fs01, fs02, fs05, fs10, fs11, fs13, fs15, fs17, fs28, fs34, fs37, fs40) and lowercased the labels. `id`, `claim`,
`suggested_sources` and `notes` were checked to be identical to the committed blind sheet. fs32 and fs35 were flagged as possible
judgement calls and left as `supported` by her. All 14 `insufficient_evidence` bases contain the sentence "This is a provisional
evidence-gap label; targeted independent searching is still required." followed by a source URL, so those labels are described here as
"supplied by Nancy via chat", not as independently verified human labels, unless she confirms. The source CSV is not committed.
`status`/`validate --set fresh_set_v4` report READY.
