# Claim-Evidence Mapping (CEM) — design, revision 2 (2026-12-01, per Nancy t133u)

Status: next core intelligence feature (t130u). Design + **offline prototype** (`pipeline/claim_evidence_map.py`,
`tests/test_claim_evidence_map.py`, `tests/fixtures/cem_synthetic_cases.json`), all uncommitted. **Default off**
(`FACTTHREAD_CLAIM_EVIDENCE_MAP`), **display-only**, never changes a verdict, a label or an existing record field. No
shipped module imports it. No model call was made; no model experiment is approved.
Default cost: **no extra agent and no extra model call** — the existing Judge call returns the mapping as extra keys
of its structured JSON reply (Evidence-ID protocol). G5 is unchanged; nothing here may be evaluated on v1-v5 for adoption.

## 1. Why
Known failures are mismatches between one part of a claim and one piece of evidence, not missing retrieval: fs37
(“last played on 4 July” read as “recorded on 4 July”, then absence used as contradiction), fs39 (“highest since
reunification” read as all-time), fs09 (reason states a value the excerpt lacks), fs14 (169 seats won vs 172 needed),
fs08/fs13 (refutation correct, coverage incomplete). Per-case prompt patches (P4) showed no improvement (REVISE).
CEM makes each atomic fact, the evidence deciding it and the kind of (mis)match explicit, so code can check part of it.

## 2. Atomic claim decomposition (A)
* One subclaim = **one independently checkable fact**, keeping the entity, event, time and qualifiers it needs to be
  checkable on its own (“Mira Selt won the Varnholt Prize in Geology”, “the prize was awarded in 2031”), not fragments
  (“in 2031”) and not two facts joined by “and”.
* Qualifiers stay with the fact they restrict (“highest turnout since the Accord” is one fact; splitting off “since …”
  would lose the scope). Non-essential descriptors may be `material: false`.
* `claim_span` (+ `claim_start` when the span repeats in the claim) optionally anchors the subclaim in the claim text.
* At most 8 subclaims (validator); a longer claim is an article-level task.

## 3. Evidence-level relations (B) — the edge is the unit
Relation and mismatch are stored **per subclaim-evidence edge**, not per subclaim. Many-to-many: one subclaim may
have several edges, one evidence item may serve several subclaims.

| Edge field | Meaning |
|---|---|
| `subclaim_id` | the subclaim |
| `evidence_id` | a supplied Evidence-ID (`ev_<16 hex>`) |
| `relation` | `supported` \| `contradicted` \| `unverified` (this item addresses the subclaim but does not decide it) |
| `mismatch_types` | list, zero or more of §5 (several allowed on one edge) |
| `explanation` | why this item has this relation to this subclaim (required unless `unverified`) |
| `evidence_quote` (+ `quote_start`) | exact substring of the evidence item; required for supported/contradicted, optional for unverified |

Code adds `reference`: `source_id`, `url`, `content_sha256`, `item_start/end` and absolute `doc_start/end`, all
**copied from the stored Evidence-ID span** — the model never supplies a URL, hash or document offset.
A subclaim with **no edge** is unverified with no evidence; it needs no quote.

## 4. Conflicting evidence (C)
Per-subclaim internal status computed by code from its edges: `supported` (≥1 supported, 0 contradicted),
`contradicted` (≥1 contradicted, 0 supported), **`conflicting`** (both), `unverified` (neither). `conflicting` is an
internal/display state only. The formal verdicts stay exactly `supported | refuted | insufficient_evidence`; no new class.

## 5. Mismatch taxonomy and Semantic Relation Mismatch (D)

| Type | Definition | Example |
|---|---|---|
| entity | different person/organisation/place/object | Senate vs House |
| **predicate** | same entities, different relation verb | “last played on 4 July” vs “recorded a goal on 4 July” |
| **event_type** | different kind of event | nominated vs won; semi-final vs final |
| temporal | different date, period or order | 2029 vs 2030 |
| **temporal_scope** | time qualifier narrows/widens | “highest since 2001” vs “highest in history” |
| numerical_value | different value/unit, rounding beyond tolerance, range vs point | 169 vs 172 won |
| **numerical_role** | same number, different role | “172 required for a majority” vs “won 172 seats” |
| scope | non-temporal qualifier (region, population, comparison class) | in Europe vs worldwide |
| **attribution** | a report/opinion read as the fact | “X said the bridge is unsafe” vs “the bridge is unsafe” |
| quantifier | all/some/only/first/“one of the” | “one of the largest” vs “the largest” |

* **Entity and date match ≠ event relation match.** The bold types form the Semantic Relation Mismatch family.
* **A mismatch is not automatically a contradiction.** Evidence about a different relation, role, scope or speaker
  usually leaves the subclaim `unverified`. `contradicted` needs the evidence to state something incompatible with the
  subclaim itself. An edge marked contradicted whose mismatch types are all in the semantic family raises
  `cem_mismatch_not_contradiction`, and a refuted verdict resting only on such edges raises
  `cem_contradiction_rests_on_relation_mismatch` (warnings, display only).
* `absence` is not a mismatch type.
* **Deterministic validators detect only some risk.** They never claim entailment was verified; a flag means “check
  this edge”, the absence of flags proves nothing (`RISK_NOTE`).

## 6. Coverage integrity (E) — three separate dimensions
1. **Decomposition completeness** (`complete | partial | unknown`): model-declared; code can only **downgrade** it
   (declared complete but claim content words / names / numbers appear in no subclaim → `unknown`, with the words listed).
2. **Evidence coverage**: counts of material subclaims by internal status + `share_supported` (computed in code).
3. **Verdict sufficiency** pre-rating (machine hint, human confirms): `all_parts_supported`, `contradiction_present`,
   `insufficient`, or `judge_only` for non-conjunctions.
* `fully_verified` is true only for a conjunction with completeness `complete` and every material subclaim supported.
  **If completeness is unknown (or partial), the UI never says the whole claim is verified / 100%**; the summary reads
  e.g. “1 of 1 identified parts supported (decomposition completeness unknown: not a full verification)”.

## 7. Logical structure (F)
`logical_structure`: `conjunction | disjunction | negation | conditional | unknown` (missing → unknown).
* v1 deterministic aggregation checks **only for simple conjunctions**: supported verdict with a material part not
  supported; supported verdict with completeness not complete; refuted verdict with no contradicted part; refuted
  resting only on semantic mismatches; insufficient despite all parts supported and complete. All are warnings.
* Disjunction, negation, conditional and unknown: `aggregation.checked = false`, left to the Judge; sufficiency `judge_only`.

## 8. Schema (G) — same Judge call, extra keys
```json
{"verdict": "...", "evidence_ids": ["ev_..."], "explanation": "...",
 "logical_structure": "conjunction",
 "decomposition_completeness": "complete|partial|unknown",
 "subclaims": [{"id": "s1", "text": "...", "material": true, "claim_span": "...", "claim_start": 0}],
 "edges": [{"subclaim_id": "s1", "evidence_id": "ev_...", "relation": "supported|contradicted|unverified",
            "mismatch_types": ["predicate", "temporal"], "explanation": "...",
            "evidence_quote": "exact substring of the item", "quote_start": 54}]}
```
Existing keys are unchanged. Stored on the record as `cem` with `version: claim-evidence-mapping-1`, never replacing
existing fields. JSON schema: `claim_evidence_map.JSON_SCHEMA` (the validator is authoritative).

**Schema integrity rules (validator, fail closed):**
* per-link locators: every edge carries its own quote/offset; resolution from the stored span only;
* repeated text: a quote (or claim span) that occurs more than once **requires** `quote_start` (`claim_start`); a given
  offset must match exactly;
* multiple evidence per subclaim and multiple mismatch types per edge are allowed; duplicates (same edge, repeated
  type) are rejected;
* unverified edges and subclaims without evidence need no `evidence_quote`;
* unknown/malformed Evidence-ID, unknown subclaim, bad enum (incl. `conflicting` as a relation), missing quote or
  explanation where required, non-exact quote, > 8 subclaims / > 32 edges → `invalid`;
* missing/empty subclaims or non-list edges (truncated output) → `incomplete`; no CEM keys → `absent`;
* any non-valid status → **`display_state = "mapping unavailable"`**, errors listed, verdict untouched.
* Supported edge with mismatch types → warning (`supported_edge_with_mismatch`); edge evidence not cited by the
  verdict → warning.

## 9. Lexical risk flags (prototype, risk not proof)
On supported edges: `cem_predicate_risk` (different event-verb families, e.g. recorded/played, won/nominated),
`cem_numerical_role_risk` (same number next to a different role verb in its clause), `cem_value_absent_risk`
(subclaim number absent from the quote; reuses citation_audit matchers), `cem_entity_risk` (a subclaim name is absent
AND the quote names something else), `cem_attribution_risk` (reporting verb in quote, not in subclaim),
`cem_scope_risk` (reuses P2 `citation_quality.scope_warnings`; family temporal_scope or quantifier/scope). On
contradicted edges: `cem_mismatch_not_contradiction`. All carry `kind: risk`, `basis: lexical`.

## 10. Prototype fixtures (synthetic, invented names, no third-party text)
52 cases: conjunction complete; completeness unknown; declared-complete downgraded; many-to-many; conflicting
evidence; repeated text with / without offset; repeated claim span; fs37-style predicate shift (as contradiction / as
supported / correctly unverified); fs14-style numerical role (supported, contradiction-only role, correct value
contradiction); fs39-style temporal scope; quantifier “one of”; fs09-style value absent; attribution; entity;
event type; several mismatch types on one edge; unverified without evidence; supported/refuted aggregation warnings;
non-material part; disjunction / negation / conditional / missing structure left to the Judge; evidence not cited;
supported edge with mismatch; 16 invalid outputs; 5 incomplete/absent outputs.

## 11. How it would feed the product
* Phase A (display only, first; M3/M6): coverage chip, per-subclaim rows linked to Evidence-ID excerpts, risk and
  aggregation warnings as amber “check” chips, “mapping unavailable” when not valid. Labels unchanged.
* Phase B (only after a separate pre-registered evaluation and Nancy's approval): a conjunction aggregation failure
  may **withhold** a label (supported/refuted → insufficient_evidence with a reason code), never upgrade one; own flag;
  flag-off output byte-identical.

## 12. Evaluation plan (pre-frozen, held-out; not approved yet)
* A NEW claim set not seen during design (v1-v5 and the P4 list are development material only; 8 v5 gold labels are
  now public in `p4_regression_cases.json`).
* Frozen before any run: claims, gold labels, gold atomic subclaims with gold edge relations and mismatch types,
  packets (cached evidence), prompts, model config, budget and scheduler limits (RPM + TPM, `call-scheduler-1`),
  metrics, gates, rater identity and blinding.
* Arms: current Evidence-ID Judge vs the same call with the CEM schema (schema is the only variable).
* Metrics: verdict accuracy, false supported/refuted, edge relation accuracy, mismatch-type agreement, completeness
  agreement, validator precision/recall, mapping-unavailable rate, token cost (gate ≤ +20%).
* A human rater confirms subclaim gold; AI-assisted ratings are labelled as such and never called human review.

## 13. Known limitations of the prototype
Lexical flags miss paraphrases and can fire on legitimate wording; the event-verb list is small and English-only;
numerical-role detection uses a ±4-word window within a clause; completeness downgrade is word-based; logical
structure is model-declared (code does not parse it); no real model output has been validated yet.

## 14. Non-goals
No new agents, no extra model calls by default, no retrieval redesign, no per-case prompt patches, no use on v5 for
adoption, no change to G5, no new formal verdict class.
