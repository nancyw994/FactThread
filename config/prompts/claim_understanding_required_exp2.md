Experimental addendum: claim-understanding-required-exp2. It is appended to article-claims-v3 only when this experiment is on; the default extraction prompt does not contain it.

REQUIRED OUTPUT. The JSON object has exactly two top-level keys, in this order: "claims" (complete, exactly as the rules above ask) and then "claim_understanding". A reply without "claim_understanding" is incomplete. Write the complete "claims" list first; never shorten, merge or drop a claim to make room for "claim_understanding".

"claim_understanding":{"schema":"claim-understanding-required-1","claims":[ENTRY, ...]}

Coverage: exactly one ENTRY for every claim in "claims", in the same order, linked by that claim's "id". No entry for anything that is not in "claims". Do not repeat source_quote or normalized_claim inside an entry.

ENTRY has one of three forms:
1. Atomic: {"id":"c2","logical_operator":"atomic","assertion_kind":"factual","subclaims":[]}
   Only when the claim states one proposition AND every reference in it is clear without other sentences.
2. Structured: {"id":"c1","logical_operator":"and|or|if|because|compare|atomic","assertion_kind":"factual|normative|opinion|prediction|intention|definition|unknown","subclaims":[SUBCLAIM, ...]}
   SUBCLAIM: {"text":"one self-contained subclaim","source_quotes":["exact substring of this claim's source_quote"],"role":"whole|conjunct|disjunct|condition|consequent|cause|effect|comparison","asserted":true,"context":[{"quote":"exact article substring that names the referent","resolves":"the words being resolved","resolved_to":"the referent as written in that quote"}]}
   A one-proposition claim whose reference must be resolved from another sentence uses this form with one subclaim, role "whole", and its context item.
3. Not processed: {"id":"c7","not_processed":"short reason"}
   Use it when you cannot structure the claim faithfully, or when space is running short. It is better than a guessed structure. Never leave a claim without an entry.

Size: at most 4 subclaims per entry, each "text" at most 200 characters, at most 1 context item per subclaim, "context" may be []. No other fields. Do not report grounding, fidelity, confidence, verification or completeness; code checks those.

Rules:
- Copy every source_quotes item and every context quote character for character from the article. A source_quotes item must lie inside that claim's source_quote.
- Split only into propositions the claim states independently. Each subclaim keeps its qualifiers: numbers with their qualifiers (more than, about, roughly, nearly) and units, dates and time ranges, negation, only / all / most / some, comparison baselines, attribution (according to, said), and may / should / will.
- Every material fact of the claim (each number, date, named party, negation, quantifier, comparison and attribution) must appear in at least one subclaim. When a number belongs to a condition, keep the number and its condition in the same subclaim.
- When the claim is attributed to a source or speaker, keep the attribution in each subclaim.
- Parts of an "or" or an "if" are not asserted on their own: set "asserted": false for disjuncts, conditions and consequents.
- For "because", give the cause and the effect as separate subclaims; the causal link itself is not a subclaim.
- Keep an analogy as an analogy; never state it as a literal fact.
- Resolve a reference ("it", "they", "the company", "the change") only when one context quote names exactly one referent; otherwise keep the reference as written and add no context item.
- Do not add names, places, numbers or reference points that the article does not state for that claim.
- If splitting would change the meaning, do not split: give one subclaim with role "whole".
