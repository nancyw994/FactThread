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
* (V1) No prompt asked for the semantic block; §8 adds an experimental prompt version. Quality of model-produced blocks is unmeasured.
* Extraction's cross-attempt dedup is still span-only (Extraction Reliability Sprint limitation); structured identity
  is computed here but not yet used to replace it.
* User claims: (V1) API only — wired into the single-claim path in §8 (deterministic only).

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

## 8. Experimental Integration (SCU V1, 2026-12-03) — offline only

Nancy's conditional accept: V1 architecture and deterministic validation accepted; `FACTTHREAD_CLAIM_UNDERSTANDING`
stays default off; no live evaluation. This phase wires the layer into the two product paths and adds the same-call
semantic-generation interface. No model was called.

### Flags

| Flag | Default | Effect |
|---|---|---|
| `FACTTHREAD_CLAIM_UNDERSTANDING` | off | deterministic understanding on both paths; prompt, requests, candidates and verdicts unchanged |
| `FACTTHREAD_CLAIM_UNDERSTANDING_SEMANTIC` | off | only together with the first: Article/PDF extraction uses the experimental prompt version and may carry a semantic block in the same reply |

### Path 1: Article / PDF extraction (`web/articles.py`)

`ArticleBook._extract` → `extract_claims.extract_claims(text, complete)` (unchanged; the callable is the original one
when the flag is off) → each reply goes through `provider_extract` (one request; repair as before) → with the
semantic flag, `claim_understanding.intake_semantic` classifies the reply's block → after extraction,
`understand_candidates(text, candidates, document, locate, semantic_intake, link_by_quote=True)` → stored as
`article["claim_understanding"]` (saved 0600 with the article, restored, returned by the snapshot, drawn as a
collapsed panel under each candidate on `/article`). Spans are offsets into the article text; PDF/image pages come
from `ingest_document.locate` for claim, subclaim and context spans. Candidates are computed before and never
modified; a failure of the layer stores `status: "failed"` with no claims.

### Path 2: typed claim (`web/check_server.py`)

`App.start` (also used by conversations and the unified input) → for a new check run, `understand_user_claim(text)`
→ stored in the run's `meta.claim_understanding` (persisted with the run, restored, returned by the snapshot, shown
on `/` as a collapsed panel). The typed text is the only source (`source.kind: user_claim`, `span_basis:
typed_text`, no pages, no article span is invented); an open reference stays `requires_context`. No model call is
made: the interface accepts a semantic block only from a caller that already has one (recorded / synthetic, or a
future block of a request the check already sends); the product passes none (`semantic_response.status:
not_requested`, `model_calls_added: 0`). The search, judge and verdict code never read the block.

### Semantic generation interface

* Prompt versioning: the default prompt file `config/prompts/extract_claims.md` (article-claims-v3, sha256
  `220814bc…6df6965`) is unchanged and is sent byte-for-byte when the semantic flag is off. With it on, the request
  instructions are that text plus `config/prompts/claim_understanding_semantic_exp1.md`
  (`SEMANTIC_PROMPT_VERSION = article-claims-v3+claim-understanding-semantic-exp1`); the extraction fingerprint then
  includes the addendum version and hash, so experimental and default extractions are never reused for each other.
  Same model, same `max_completion_tokens`, same reasoning setting, same response format, one request.
* Size control: the addendum asks for the claims list first and the block last, to leave the block out rather than
  shorten claims, entries only for claims that need them, ≤ 12 entries, ≤ 4 subclaims, ≤ 300 characters per
  subclaim, ≤ 2 context items, no extra fields. Code enforces `SEMANTIC_LIMITS` (16,000 characters per block, 12
  entries; per entry 4 subclaims / 300 characters / 2 context / 6 entities / 4 relations).
* Failure states (`semantic_response.status`, per-reply rows in `semantic_response.intake`): `not_requested`
  (semantic flag off; a block in a reply is ignored), `absent`, `truncated` (finish_reason=length; the extraction
  already refuses the whole reply, nothing from it is used), `malformed`, `oversized` (set aside whole, never cut to a
  part), `rejected` (no entry passed grounding), `partial`, `validated`. An entry is linked to a claim only by its
  exact `source_quote` (model ids are ignored because extraction renumbers accepted claims). With the semantic flag,
  `_parse_extract` never takes the semantic block, or any object nested in a parsed one, for the extraction itself.
  Deterministic understanding is always produced; the result status is `ok`, `partial` (some candidates could not be
  structured) or `failed`.

### Model self-report is never treated as verified

Fields a model may add about its own output (`grounding_status`, `verified`, `confidence`, `decomposition_status`,
…) are kept in `model_self_report.reported` with `used: false` and listed `disagreements`; the record's statuses are
always computed by code. Field origins are listed in every result (`field_origins`): `deterministic*`, `extraction`
(model wording, quote checked), `semantic_validated` (model-generated; quotes / context / entities passed grounding
checks; meaning not independently verified), `model_self_report` (never used), `unknown`.

Checks added in this phase: a negation dropped from a part whose negated words it keeps (`negation_changed`), a
comparison stated without its comparison (`comparison_dropped`), and both on the union of subclaims.

### Minimal real smoke test (proposal — NOT run; needs Nancy's GO)

New Private Alpha sub-phase, extraction requests only, cap 8 requests / 60,000 tokens. Two new inputs (one web
article, one text PDF; not Voyager / Webb / NIST, not in any dev set). For each: one request with the default prompt
and one with both flags on (low reasoning, completion cap 4096), each with at most one repair. Record finish
reason, completion and reasoning tokens, block size and status, published candidates, and the stored understanding.
Stop at once, without retrying, on: any finish_reason=length or empty content; a provider error or 429; the
experimental reply publishing fewer candidates than the default reply for the same input, or any candidate failing
the exact-quote check; a malformed or oversized block on the first input; any request or token beyond the cap or a
ledger delta that differs from the reported usage; any outbound call other than the provider. No claim checks,
search or judge calls are part of it. A pass only means the interface works on two inputs; it is not a quality
measure.

## 9. SCU Semantic Generation Smoke Test — closed (t179u)

The real smoke ran Article baseline and Article semantic only (4 requests; ledger 35 requests / 146,517 tokens
afterwards). The PDF arms were not run and will not be. Recorded conclusions (Nancy, t179u):

| Item | Result |
|---|---|
| Extraction completion | PASS |
| Published provenance | PASS (every published quote an exact frozen slice) |
| Semantic generation | FAIL — the optional block was absent in both Article semantic replies |
| Atomic decomposition quality | NOT EVALUATED |
| Shared-call architecture | REVISE |

The failure shows that an *optional* appendix in the extraction reply was not produced. It is not evidence that the
model lacks semantic understanding. Both SCU flags stay default off. Private artifacts (snapshots, raw replies,
STOP/RESUME history, RUNSTATE) are kept unchanged outside the repository.

## 10. Semantic Generation Architecture Comparison — built offline, switches off (NOT run)

Code: `pipeline/claim_understanding_exp.py`; Arm B wiring and the Arm C request function in `web/articles.py`;
prompts `config/prompts/claim_understanding_required_exp2.md` (Arm B) and
`config/prompts/claim_understanding_batched_exp1.md` (Arm C); tests `tests/test_claim_understanding_exp.py`.
Existing SCU schema, validation, grounding and UI are unchanged; both new arms convert their entries to
`claim-understanding-semantic-1` and run the existing `validate_semantic` / `understand` checks.

| Arm | Switch (default off) | Requests | What the model gets / returns |
|---|---|---|---|
| A optional same-call | `FACTTHREAD_CLAIM_UNDERSTANDING_SEMANTIC` (+ `FACTTHREAD_CLAIM_UNDERSTANDING`) | 0 extra | closed; real result kept (block absent ×2), summarised by `summarize_optional`, never called again |
| B required same-call | `FACTTHREAD_SCU_EXP_REQUIRED_SEMANTIC` | 0 extra (inside extraction) | extraction prompt + required addendum; reply = `claims` then a required `claim_understanding` block (`claim-understanding-required-1`) |
| C batched independent | `FACTTHREAD_SCU_EXP_BATCHED_UNDERSTANDING` | exactly 1 per article | fixed validated claims (id, exact quote, normalized claim) + merged article passages around them; returns `claim-understanding-batched-1` |

B refuses to run together with Arm A (fail closed before any request). B or C on alone does not turn on the two SCU
flags; the default path (all four off) sends the default prompt byte for byte and stores no understanding.

**Shared ENTRY grammar.** One entry per claim, linked by id, in one of three forms: atomic
(`"subclaims": []`, only for one proposition with nothing to resolve), structured (≤ 4 subclaims of ≤ 200
characters, each with exact `source_quotes` inside the claim and ≤ 1 context item), or `not_processed` with a short
reason. Entries never carry quotes or offsets of the claim itself: code fills the claim's quote from the stored
candidate; spans and pages are computed by code. Fields that would change a claim (`source_quote`,
`normalized_claim`, `source_ranges`, offsets, category, delete/merge/new) are ignored and listed as
`alteration_attempts`; unknown ids (new claims) and duplicate ids are ignored and listed; self-report fields are
ignored and listed.

**Arm B coverage and missing state.** Per reply: `missing_required` (no block although required), `truncated`
(finish_reason=length: the extraction itself already refuses the reply and makes no repair), `malformed`,
`oversized` (> 16,000 characters, set aside whole), else `accepted`. Entries are linked to published candidates by
the unique position of the reply claim's own quote (extraction renumbers claims); the first linked entry wins
(initial before repair). Reply claims without an entry are listed.

**Arm C batching.** One request for all claims; at most 30 claims and 12,000 context characters per batch; anything
over is marked `not_sent_over_batch_limit` and is never sent in a second request. Context = the claim's sentence(s)
plus 2 sentences before and 1 after, merged into passages. No offsets are sent. A defensive digest check raises if
any candidate changed.

**Two results, kept apart.** `deterministic_analysis_status` (from `understand_candidates`) and
`semantic_generation` (status `complete` / `partial` / `failed` / block status, per-claim `coverage`). Per-claim
states: `structured_validated` and `declared_atomic` count as generated; `structured_flagged_by_checks` (grounding
passed but the code reports an omission, changed meaning, unsupported addition or open reference),
`declared_atomic_disputed` (model says atomic, code sees a possible compound or open reference),
`structured_rejected`, `declared_not_processed`, `missing` and `not_sent_over_batch_limit` do not. "Validated" means
exact quotes and context spans and no code-detected qualifier loss; it is not semantic entailment and not a verdict.
Offline probes showed the code catches dropped qualifiers, negation, swapped or added numbers, a dropped comparison
half and dropped attribution, but not a wrong referent whose context quote contains the resolved words; it also
flags some faithful splits (false positives), so a real comparison still needs manual semantic review.

### Minimal real comparison (proposal — NOT executed, NOT authorized; needs a new GO)

Input: the frozen Article range (sha256 `18025e19…54e5`, 2,126 characters) and, for Arm C, the 15 published
Arm-1 baseline claims. This article is a consumed diagnostic sample from the closed smoke, not an independent
evaluation set; results describe the interface on one input and are not a quality estimate. Arm A is not re-run.

| Arm | Requests | Reservation ceil((system+user)/4)+4096 |
|---|---|---|
| B initial | 1 | ceil((12,002 + 2,423)/4) + 4,096 = 7,703 |
| B repair (existing mechanism, only if quotes are rejected; 20-error bound) | 0–1 | 7,915 |
| C batched | 1 | ceil((4,678 + 7,659)/4) + 4,096 = 7,181 |
| Total | 2 expected, 3 max | 14,884 expected, 22,799 max |

Same model (Cerebras gpt-oss-120b), temperature 0, reasoning low, completion cap 4,096, JSON object format, no
paid route. New caps would be needed (the closed smoke's remaining budget is not reused). Stop at once on: 429 /
5xx / timeout; empty content; finish_reason=length (record; for B it is an extraction failure of the shared call);
any published quote not an exact frozen slice or any offset/page error; any candidate change in C; any request or
token beyond the new cap or a ledger delta that differs from reported usage; any host other than the provider.

Compare B and C (A = recorded absent) on: (1) semantic generation success (coverage states); (2) atomicity;
(3) material fact coverage against a fact list written from the frozen text before reading replies; (4) context
grounding (does the context span actually name the referent, not only share words); (5) semantic fidelity;
(6) logical preservation (operator, asserted flags, comparison pairs); (7) unsupported additions; (8) token cost
and latency (prompt, completion, reasoning, block share of completion; B's extraction headroom); (9) value for
later Verification Planning (subclaims that would give a distinct, attributable search query). (3)–(7) and (9) are
manual reviews; the code checks are inputs to that review, not its result.

## 11. Architecture decision (t182u) and Verification-Oriented Claim Understanding — built offline, switch off

**Decision.** The real comparison ran once (t181u: B 2 requests, C 1 request; report kept privately). Nancy closed
it: **Arm C (independent batched understanding) is the development architecture.** Arm A and Arm B stay historical
and are not optimized or compared again. Adopting the architecture does not adopt its output: in t181u C declared
14 of 15 claims atomic (only one structured), resolved none of the four context references, and missed several
compound claims. The failure mode is the atomic shortcut, not a missing block.

**Revised task (same single batched request, new prompt file; historical prompts unchanged byte for byte).**
`pipeline/claim_understanding_verify.py`, `config/prompts/claim_understanding_verification_exp1.md`, switch
`FACTTHREAD_SCU_EXP_VERIFICATION_UNITS` (default off), entry `articles.provider_verification_understanding`
(nothing in the product calls it).

- Input = the Arm C payload plus each claim's extraction `missing_context` notes (existing candidate field).
- Context first: each entry lists every reference a fact-checker could not read alone as `resolved` (exact quote
  from the claim's own passages, referent present in that quote) or `unresolved`. A resolution whose quote is not in
  the claim's passages, or whose referent is not in the quote, is recorded as unresolved, never as resolved.
- Every claim returns one or more `fact_units` (a simple claim: exactly one), or explicitly `unresolved` (form B) or
  `not_processed`. There is no atomic answer: an entry without fact units, such as the old
  `{"logical_operator":"atomic","subclaims":[]}`, is `no_fact_units` and counts as no answer.
- Split when parts can be true or false independently or need different evidence; do not split lists under one
  quantifier, conditions, single comparisons, or every and / or / but.
- Code derives the class (`single_fact`, `multi_fact:<operator>`, `context_unresolved`, `not_processed`,
  `no_answer`) from the units that pass the existing `claim_understanding` checks. The extraction registry is never
  changed. Reported separately: `generated` (≥ 1 unit returned), `structurally_validated` (exact quotes, no check
  flag, no open context), `semantic_quality` = `unverified` for every generated entry.

**Validation changes (narrow, only what t181u exposed).**
- `claim_understanding._structure_unit`: words a subclaim restores from its own parent claim's quote are no longer
  counted as context resolution (t181u C c6 was `context_resolved` with no context item; now `directly_grounded`).
  A real resolution from another sentence is still `context_resolved`.
- New contract only: a number in a unit must come from that unit's own quotes or cited context (catches numbers
  swapped between conditions); a unit repeating negated words must keep a negation; a source disjunction split into
  an `and` is flagged; a single unit on a claim the deterministic check calls a possible compound is flagged; extraction
  `missing_context` notes with no context item are flagged; a negation repeated in each split part (shared
  predicate) is not counted as a decomposition loss.
- Per claim: unresolved context (reported by the model / found by checks) and uncovered facts are recorded.

**Known deterministic false positives / negatives (review signals, not verdicts).** FP: "the increase … was about
30%" style sentences called possible compounds; implicit comparison baselines ("fewer", "lower", "more likely")
reported as open context even when a correct split keeps them as written; speaker detection picking "Most" or a
truncated phrase. FN: dropped hedges not in the qualifier lists ("largely"); compound "X and Y showed …" not seen
by the compound detector; definite references such as "the increase" / "the jump" not detected as dependencies
(the model's own unresolved report and the missing_context flag are the only signals); over-splitting of a list
is caught only when the source has a disjunction cue.

**Next minimal real evaluation (design only; NOT run, NOT authorized, no budget requested).**
- Fixed validated claim registry per document (isolates extraction randomness): the consumed black-bear range uses
  the frozen arm-1 registry (15 claims) for regression; each new document needs a registry frozen before any
  understanding call (one extraction run, or a hand-built registry).
- Documents: the black-bear range (regression); two unconsumed documents for preliminary generalization (see the
  t182u report for local candidates and the confirmation status).
- One verification-understanding request per document; same model and parameters as Arm C.
- Dimensions: context resolution correctness; material fact coverage (fact list written from the text before
  reading replies); atomicity and verifiability; semantic fidelity; logical preservation; unsupported additions;
  verification objective utility; token cost.
- Planning baseline: for each claim, verification objective = the normalized claim, query = its words (plus the
  extraction missing_context note as written). Compare per claim whether the fact units give distinct, attributable
  objectives/queries the baseline cannot (independent outcomes, bound conditions, resolved referents). Offline,
  no search.
