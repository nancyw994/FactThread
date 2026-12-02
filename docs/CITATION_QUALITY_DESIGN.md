# Citation quality: four dimensions (design, 2026-11-30)

Status: internal data structure implemented (`pipeline/citation_quality.py`, `citation-quality-1`), attached only on
the Evidence-ID path (`FACTTHREAD_ADAPTIVE_READING` on). No UI change yet.
Evaluation integrity: these dimensions are NOT applied to the v5 G5. v5 G5 stays as frozen (AI-assisted FAIL, REVISE
pending Nancy's human review). The new rubric may be used only for separate diagnostics or a future evaluation whose
labels, material subclaims, rubric and gates are frozen before any run.

## 1. Why four dimensions

The v5 review showed one "sufficiency" score mixing two questions: does the cited evidence establish the published
verdict, and does it address every part of the claim. A refutation proven by one contradicted subclaim (fs08, fs13,
fs14) was rated "partial" because other subclaims were not cited. Separating the dimensions keeps real defects
(fs37 absence-as-contradiction, fs39 scope, fs09 misdescribed IE reason) from being mixed with incomplete coverage.

| Dimension | Question | Decided by | Today |
|---|---|---|---|
| Citation Authenticity | Is each cited span an exact slice of a page actually read in this run? | Code | `audit_l1` (exact slice, URL read, source in run); Evidence-ID reconstruction. Deterministic, already enforced (R2). |
| Citation Relevance | Does each cited item bear on the claim (same subject)? | Code signal + human/model confirmation | `audit_l2` lexical anchors (`bears_on` per reference). A signal, not entailment. |
| Verdict Sufficiency | Does the cited set establish the published verdict? supported: every material subclaim supported; refuted: at least one material subclaim explicitly contradicted (same subject, time, conditions); insufficient_evidence: the reason is faithful to the cited text and reasonable. | Human, or a future separately approved model step | `unrated`. Code adds display-only hints: P2 `scope_qualifier_mismatch`, P3 `ie_reason_unfaithful`. |
| Claim Coverage | Which material subclaims does the cited set address, and how? | Human, or the future Judge mapping (section 5) | `unrated`; structure ready (`subclaims`, relations supported / contradicted / unverified, computed `share`). |

Hygiene (navigation, reference lists, markup in a cited excerpt) is not a fifth quality dimension; P1 removes it at
packet-build time and it can be reported as a note.

## 2. Data model (`citation-quality-1`)

Attached to the assessment as `assessment.citation_quality` (and `assessment.audit_warnings`), only when
`record.reading.citation_protocol == "evidence_id"`. Flag-off output is byte-identical (golden fixture test).

```json
{
  "version": "citation-quality-1",
  "citations": [{"evidence_id": "ev_…", "source_id": "src_…", "url": "…", "start": 0, "end": 0}],
  "authenticity": {"status": "passed|failed|not_run", "decided_by": "code", "basis": "audit_l1 …"},
  "relevance": {"status": "lexical_pass|lexical_flag|not_checked", "decided_by": "code_signal_needs_review",
                "per_ref": [{"source_id": "…", "bears_on": true}], "rating": null},
  "verdict_sufficiency": {"status": "unrated", "decided_by": "human_or_approved_model", "rating": null,
                          "hints": ["scope_qualifier_mismatch"], "rule": "…"},
  "claim_coverage": {"status": "unrated", "decided_by": "human_or_approved_model",
                     "subclaims": [], "relations": ["supported", "contradicted", "unverified"], "share": null}
}
```

Future fields (not implemented): `subclaims[i] = {"id": "s1", "text": "…", "material": true, "relation":
"supported|contradicted|unverified", "evidence_ids": ["ev_…"], "rated_by": "human|judge|none"}`; `share` is
computed as addressed / material, never rated. A human rating carries `rater`, `rated_at` and `rubric_version`.

`audit_warnings`:

```json
{"version": "citation-quality-warnings-2", "effect": "display_only", "status": "warned|clear",
 "warnings": [{"code": "scope_qualifier_mismatch", "evidence_id": "…", "claim_scope": "highest in the history",
               "cited_qualifier": "since German reunification", "sentence": "…", "message": "…"},
              {"code": "ie_reason_unfaithful", "absent_numbers": ["7.7"], "absent_names": [], "clause": "…", "message": "…"}]}
```

A warning never changes a label, rule or reason code in any `FACTTHREAD_CITATION_AUDIT_L2` mode: it is not an L2
`reason`, so R10 cannot see it (tested).

## 3. Automatic vs human/model

* Automatic and decisive: Authenticity (L1, Evidence-ID).
* Automatic signals, not decisions: Relevance (L2 lexical), P2 scope hints, P3 IE-reason hints, P1 hygiene log.
* Human (now) or approved model (later): Verdict Sufficiency, Claim Coverage, final Relevance. For an evaluation the
  rater, rubric and material subclaims are declared and frozen before the run; an AI-assisted rating counts only
  after Nancy confirms it.

## 4. UI display concept (no refactor; for the next product phase)

On the claim card, under the verdict, one compact "Citation check" row with four chips:

* Authenticity: "Quotes verified" (green) / "Quote check failed" (red; the verdict is already withheld by R2).
* Relevance: "On topic" / "Check relevance" (amber, L2 flag).
* Sufficiency: "Not yet rated" (grey) or the human rating; an amber "Check scope" or "Check reason" note when a P2/P3
  hint exists, with the cited qualifier or the absent value shown inline ("cited: 'since German reunification'").
* Coverage: hidden until subclaims exist; then "2 of 3 parts verified, 1 contradicted" with each part linked to its
  Evidence-ID excerpt.

Warnings are wording-level hints; the card must not present them as a verdict change. The existing `audit_l2` display
stays as it is.

## 5. FUTURE design only: lightweight Claim-Evidence Mapping (not implemented, no model calls added)

Idea: in the SAME existing Judge call (no extra call, no planner, no new agent), the Judge also returns the claim's
material subclaims, the Evidence-IDs that decide each one, and a relation per subclaim.

Reply extension (Evidence-ID protocol only, behind its own future default-off flag):

```json
{"verdict": "refuted", "evidence_ids": ["ev_a"], "explanation": "…",
 "subclaims": [{"text": "won the final in Basel on 27 July 2025", "relation": "unverified", "evidence_ids": []},
               {"text": "Hampton saved three penalties", "relation": "contradicted", "evidence_ids": ["ev_a"]}]}
```

Code-side checks (deterministic, fail closed): every subclaim Evidence-ID must be one of the supplied IDs and be
cited in `evidence_ids`; `refuted` needs at least one `contradicted` subclaim with an ID; `supported` needs every
subclaim `supported` with an ID; an `unverified` subclaim can never make a verdict `refuted` (the fs37 rule in code);
a mapping that fails these checks is shown as "mapping unavailable" and never changes the verdict by itself in the
first version. Claim Coverage is then computed (`share`), and Verdict Sufficiency gets a machine pre-rating that a
human confirms.

Costs and risks: more completion tokens per claim; the model may split subclaims inconsistently (needs a frozen
subclaim list for evaluation); a prompt/reply change needs Nancy's approval and a new pre-registered evaluation;
no tuning on v5.

## 6. Pre-registration notes for a future evaluation (from the v5 lessons)

* Material subclaims listed per claim and frozen with the gold label.
* Separate columns: verdict_sufficiency, per-subclaim coverage, relevance, hygiene note, IE reason_faithful.
* Gate on verdict_sufficiency (threshold and baseline comparison set before the run); coverage gate or report-only
  decided in advance; rater declared in advance.

See docs/CLAIM_EVIDENCE_MAPPING_DESIGN.md (revision 2, 2026-12-01) for the full CEM design: atomic subclaims,
evidence-level edges (many-to-many), a ten-type mismatch taxonomy incl. the Semantic Relation Mismatch family,
coverage integrity, logical structure, schema integrity, deterministic validators and a pre-frozen evaluation plan.
