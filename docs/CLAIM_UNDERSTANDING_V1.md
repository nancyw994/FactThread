# Structured Claim Understanding V1

Status: built offline, behind `FACTTHREAD_CLAIM_UNDERSTANDING` (default **off**). No model call was made while
building it. Code: `pipeline/claim_understanding.py`; development check: `pipeline/eval_claim_understanding.py`;
development set: `tests/fixtures/claim_understanding_dev_v1.json`; tests: `tests/test_claim_understanding.py`,
`tests/test_claim_understanding_integration.py`.

Goal: turn an extracted candidate (or a claim the user typed) into a grounded, structured, independently verifiable
representation, without inventing anything the source does not establish. Grounding status and fidelity warnings
say how faithfully a claim represents its **source**; they are not fact-check verdicts. Verdict labels stay those
of `pipeline/verdicts.py`.

## 1. Research (sources opened 2026-12-03) and what was taken

| Work | Actual method | Strength | Limitation | Cost | Relevance / adopted |
|---|---|---|---|---|---|
| **FActScore** (Min et al., 2023; arXiv 2305.14251; github.com/shmsw25/FActScore) | Few-shot prompt splits each sentence into "atomic facts" (one piece of information each; InstructGPT output revised by humans), each checked against a knowledge source (retrieval + LM); score = share supported. | Fine-grained; shows sentences mix true and false parts. | Biography-tuned; no pronoun resolution; decomposes everything including unverifiable content; the score depends on the decomposer. | One LM call per sentence for splitting, plus verification. | Atomic subclaims as the unit; **not** adopted: a single score, splitting everything. |
| **SAFE** (Wei et al., 2024; arXiv 2403.18802; github.com/google-deepmind/long-form-factuality) | LLM splits a response into facts, **revises each to be self-contained** (resolves vague references using the response), checks relevance, then multi-step Google Search + rating. | Explicit decontextualization step; agrees with crowd raters 72%. | Revision + relevance add calls and cost; relevance check can drop verifiable claims (VeriScore §A); paid search. | Several calls per fact. | The revision step is the model of our **context resolution**, but we require the resolved referent to be grounded in a cited, exact context span and never add a call for it. |
| **VeriScore** (Song, Kim, Iyyer, 2024; arXiv 2406.19276; github.com/Yixiao-Song/VeriScore) | Extract only **verifiable** claims (one event/state with all necessary modifiers) from a focused sentence with a sliding context window (0–3 sentences before, 0–1 after), so pronouns are resolved during extraction; no separate revision step; fine-tuned open models available. | Sensible claims; context in the same pass is cheaper than SAFE's revision. | Can omit contextual information (Decomposition Dilemmas); still LM-judged. | One call per sentence window. | **Adopted:** context-in-the-same-pass (our semantic block rides on the extraction reply), "keep all necessary modifiers", ignore unverifiable content (our existing fact types). |
| **AVeriTeC** (Schlichtkrull, Guo, Vlachos, 2023; arXiv 2305.13117) | Real claims; verification as question generation + answering over web evidence; labels supported / refuted / not enough evidence / conflicting evidence-cherry-picking; annotation explicitly avoids **context dependence** ("unemployment is rising": where, when?). | Realistic claims and labels; context dependence named as a failure source. | Dataset/QA pipeline, not a decomposer. | n/a | **Adopted:** context dependencies (time anchors, comparison baselines, references) as first-class fields; claims needing context are marked, not guessed. |
| **ClaimDecomp** (Chen et al., 2022; arXiv 2205.06938) | Complex political claims → yes/no subquestions covering explicit propositions **and implied facets**; answers aggregated to a veracity. | Handles complex claims without rewriting them. | Implied facets hard to predict from the claim alone. | One generation per claim. | The whole claim stays the verification unit for non-conjunctive logic; subclaims are components, implied questions are left to the future Verification Planner. |
| **Decomposition Dilemmas** (Hu et al.; arXiv 2411.02400) | Measures decompose-then-verify; categorizes decomposition errors. | Shows a trade-off: decomposition helps complex inputs / weaker verifiers, adds noise otherwise; FActScore-style splits produce ambiguous subclaims, VeriScore omits context. | Analysis, not a method. | n/a | Do not split by default; split only clearly independent propositions; every split is checked for lost material facts and qualifiers. |
| **A Closer Look at Claim Decomposition** (Wanner et al.; arXiv 2403.11903) | DecompScore; neo-Davidsonian / logical-atomism decomposition prompts. | Shows metrics are sensitive to the decomposer. | Fine-grained splits can drop qualifiers that change a fact's truth. | One call per sentence. | Qualifier and time-expression preservation checks on the union of subclaims. |
| **Molecular Facts** (Gunjal & Durrett; arXiv 2406.20079) | Two criteria: decontextuality and **minimality** (add as little as needed); ambiguity detection then targeted decontextualization. | Explicit that over-atomic facts verify wrongly and over-added context is unsupported. | Model-dependent. | Two calls. | Minimality is our `unsupported_addition` check: anything added must come from a cited context span. |
| **Claimify** (Metropolitansky & Larson; arXiv 2502.10855) | Selection → Disambiguation → Decomposition; a sentence whose ambiguity cannot be resolved from context is labelled "cannot be disambiguated" and not decomposed; evaluation of entailment, coverage, decontextualization. | Only extracts when the interpretation is confident. | Several stages (calls). | 3 stages. | **Adopted:** ambiguity is retained (`ambiguous` resolution, `requires_context`), never guessed; coverage check of the source's material content. |

Earlier notes in `docs/research.md` (§1.5, §1.6, §2.4, §3.1–3.5) agree; this table was re-read from the papers above.

**Selected architecture (minimal):** one optional semantic response per extraction (VeriScore-style, context in the
same pass) + a deterministic validator/analyzer that enforces grounding (SAFE/Molecular-facts decontextualization
only with cited context; Claimify ambiguity retention; AVeriTeC context dependence) and checks material-fact
preservation (Wanner; Decomposition Dilemmas). No new service, no new model, no extra request by default.

## 2. Architecture

```
extraction reply ──► extract_claims (unchanged) ──► candidates (unchanged)
      │ (optional "claim_understanding" block in the same JSON reply; or a synthetic/recorded response)
      ▼
validate_semantic ──► per candidate: validated block | rejected block (+errors) | absent
      ▼
understand(text, candidate, block)
  deterministic analyzers (quote + normalized claim): spans, quantities, time, scope words, comparisons,
  negation, modality (main clause), analogy, attribution, entity mentions, context dependencies, logical cues,
  clause boundaries
  context grounding: same-sentence restoration; single-antecedent resolution; ambiguity kept; semantic context
  accepted only if the cited exact span names the referent and no rival candidate
  fidelity: normalized vs source (+validated context) → warnings with severity
  decomposition: subclaims checked on their own spans; their union checked for lost material facts/qualifiers
  identity + dedup (proposition, role, polarity, modality, spans, parent)
  grounding status, decomposition status, field provenance
      ▼
understand_candidates ──► {claims, errors, merged_duplicates, uncovered_material_facts, semantic_response}
aggregate(operator, child verdicts) ──► existing verdict label or "not aggregatable" (advisory only)
```

Integration (`web/articles.py`, only when the flag is on): the extraction callable is wrapped to keep any
`claim_understanding` block already present in a reply; after extraction the result is stored as
`article["claim_understanding"]` beside the candidates (saved privately, restored, shown in the snapshot). Candidates,
the page, verification and verdicts are unchanged. A failure in the layer is recorded and never breaks extraction.
Flag off: the callable is passed through untouched and no key is written (tests prove both; a private replay of the
recorded smoke responses gives byte-identical results to `31d2441`). User-typed claims: `understand_user_claim()`
(the claim is its own source); not wired into the single-claim check path yet.

## 3. Representation (`schema_version: claim-understanding-1`)

Claim: `claim_id`, `parent_claim_id`, `source` (kind, candidate id, extraction attempt, document kind),
`source_text`, `source_spans` [{start, end, text, role, pages?}], `normalized_claim`, `existing_fact_type` (the
extraction label, unchanged), `assertion_kind` (factual / normative / opinion / prediction / intention / definition /
unknown), `atomic_subclaims`, `entities`, `relations`, `temporal_scope` {status explicit / relative_unanchored /
unknown, expressions}, `quantities` [{value, unit, qualifier, ordinal}], `quantifiers`, `comparisons` {type,
baseline}, `negation`, `modality` {kinds, cues}, `analogy`, `attribution`, `context_dependencies` [{kind, text,
resolution {status internal / kept_verbatim / resolved / ambiguous / unresolved / unsupported_resolution,
resolved_to, candidates, context_spans}}], `context_spans`, `logical_structure` {operator atomic / and / or / if /
because / compare / unknown, children, cues}, `grounding_status`, `fidelity_warnings` [{code, severity, detail}],
`decomposition_status`, `semantic` {status, errors, notes}, `field_provenance`.

Subclaim: the same core fields plus `role` (conjunct, disjunct, condition, consequent, cause, effect, comparison,
whole), `asserted`, `independently_verifiable`.

Unknown stays unknown: without a semantic block `relations`, `assertion_kind` (unless a normative/prediction cue),
`atomic_subclaims` and entity types are `unknown`/empty and `field_provenance` says so. No time expression gives
`temporal_scope.status = unknown`, not "timeless".

Grounding status (worst wins): `meaning_changing_normalization` > `unsupported_normalization` > `requires_context` >
`context_resolved` > `directly_grounded`. Warning severities: `meaning_change` (negation, modality, analogy,
attribution, scope word, numeric qualifier, comparison baseline), `unsupported` (added name/number not in quote or
validated context), `context` (name only found nearby, fragment stated as assertion, ambiguity), `omission` (number,
time expression or substantial content missing — reported, does not change grounding), `review` (paraphrase words,
changed analogy marker, label/modality mismatch, logical cue not reflected).

Decomposition status: `atomic`, `decomposed_complete`, `decomposed_incomplete` (union of subclaims loses a number,
time expression, qualifier or content), `possible_compound_not_decomposed` (clause boundary found, no semantic block),
`decomposition_rejected` (semantic block invalid, or a split that asserts a disjunct/condition on its own).

## 4. Rules that keep meaning

* A subclaim must cite exact quotes inside its parent claim's span; one quote outside, missing or ambiguous rejects
  the whole semantic block for that claim (deterministic fields remain).
* Several distinct subclaims may cite the same span; identity is (parent, canonical proposition, role, negation,
  modality, spans), so span is never identity on its own. Only exact identity duplicates are merged, with provenance.
* Under `or` / `if` (or roles disjunct / condition / consequent) subclaims are never asserted or independently
  verifiable; marking one asserted is reported (`split_changes_assertion`) and the decomposition is rejected.
  `because` asserts both parts and needs the causal link itself verified.
* Context resolution: a reference replaced in the normalized claim is resolved deterministically only with exactly
  one candidate name in the window; several → `ambiguous`. A semantic resolution is accepted only if its cited
  context quote is exact, names the referent, and names no rival candidate. Supporting context spans are stored
  separately, with PDF pages.
* Aggregation (`aggregate`) uses existing labels only: `and` (refuted > all supported > disputed > insufficient),
  `because` (parts + link), everything else not aggregatable. Nothing publishes or changes a verdict.

## 5. Development examples and evaluation (offline)

`python pipeline/eval_claim_understanding.py`: 33 synthetic cases (simple, compound, temporal, numerical,
comparative, causal, attributed, conditional/disjunctive, ambiguous, context, analogy, normative, uncertainty,
negation, unsupported addition, dedup, validation), checks grouped by atomicity, material fact preservation, semantic
fidelity, context grounding, unsupported information, classification, logical structure, provenance and dedup. The
semantic responses in the set are hand-written. **A pass means the deterministic layer behaves as designed on these
inputs; it says nothing about how well a model decomposes claims.** The set is development data; future independent
evaluation data must be kept separate and unseen.

The recorded Voyager / Webb / NIST smoke candidates were run privately (deterministic-only, and with hand-written
semantic blocks); third-party text and those outputs stay in the private run directory.

## 6. Known limitations

* Cue detection is English-only and lexical: entity mentions are capitalised spans (common-noun antecedents such as
  "the archive" are not resolved, so such claims stay `requires_context`); sentence splitting breaks on abbreviations
  ("Dec."); entity types are not inferred deterministically; the definite-reference list is a fixed set of nouns.
* `paraphrase_words` cannot tell a harmless paraphrase from added detail; only added names and numbers count as
  unsupported. "Equivalent to" replacing "like having" is only a review warning: whether an analogy survived is a
  semantic judgement.
* Omitted facts are found only inside a claim's own quote, plus sentences with measured quantities that no claim
  covers (`uncovered_material_facts`); omitted non-numeric facts across the article are not found.
* Modality detection excludes modals in embedded wh-clauses only; other embeddings can be misread.
* The semantic block format exists but no prompt asks for it yet; quality of model-produced blocks is unmeasured.
* Extraction's cross-attempt dedup is still span-only (Extraction Reliability Sprint limitation); structured identity
  is computed here but not yet used to replace it.
* User claims: API only; the single-claim check path does not call it.

## 7. Minimal future live evaluation (proposal — not run)

Pre-register before any call. 12 new articles (not Voyager/Webb/NIST, not in any dev set), each run once with a
prompt variant that adds the `claim_understanding` block to the existing extraction JSON (same request; low
reasoning; completion cap 4096), within a new Private Alpha sub-phase cap (≤ 24 requests, ≤ 120k tokens). Two
reviewers label, blind to the layer's output, per claim: material facts preserved, unsupported additions, context
resolution correct / ambiguous, logical operator, analogy/normative/attribution preserved. Metrics: precision and
recall of `unsupported_addition` and `meaning_change` warnings against labels; share of subclaims independently
verifiable and correct; decomposition completeness; block rejection rate; extraction parity (candidates identical
with and without the block). Adopt only if warnings reach ≥ 0.8 precision with ≥ 0.6 recall, rejection rate ≤ 20%,
and no extraction regression; otherwise keep deterministic-only. Needs Nancy's GO.
