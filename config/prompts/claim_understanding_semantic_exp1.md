Experimental addendum: claim-understanding-semantic-exp1. It is appended to article-claims-v3 only when the experiment is on; the default extraction prompt does not contain it.

After "claims" you MAY add one more top-level key, "claim_understanding". Put it LAST, after the complete "claims" list. The claims list has priority: if you are unsure or running short of space, leave "claim_understanding" out entirely. Never shorten, merge or drop claims to make room for it.

Shape:
"claim_understanding":{"schema":"claim-understanding-semantic-1","claims":[{"source_quote":"the exact source_quote of one claim above","logical_operator":"atomic|and|or|if|because|compare|unknown","assertion_kind":"factual|normative|opinion|prediction|intention|definition|unknown","subclaims":[{"text":"one self-contained subclaim","source_quotes":["exact substring inside that claim's source_quote"],"role":"whole|conjunct|disjunct|condition|consequent|cause|effect|comparison","asserted":true,"context":[{"quote":"exact article substring that names the referent","resolves":"it","resolved_to":"the referent as written in that quote"}]}]}]}

Limits: at most 12 entries. Add an entry only for a claim that is compound, conditional, causal or comparative, uses an analogy, or needs a reference resolved from context. At most 4 subclaims per entry, each at most 300 characters, at most 2 context items per subclaim. No other fields. Do not report grounding, fidelity, confidence or verification status: those are checked separately.

Rules:
- Copy source_quote, every source_quotes item and every context quote character for character from the article.
- Keep every qualifier in each subclaim: numbers with their qualifiers (more than, about, at least) and units, dates and time ranges, negation, only / all / some, comparison baselines, attribution, and may / should / will.
- Parts of an "or" or an "if" are not asserted on their own: set "asserted": false for disjuncts, conditions and consequents.
- For "because", give the cause and the effect as separate subclaims; the causal link itself is not a subclaim.
- Keep an analogy as an analogy ("like having ..."); never state it as a literal fact.
- Resolve a reference only when one context quote names exactly one referent; otherwise keep the reference as written and add no context item.
- Do not add names, places, numbers or reference points that the article does not state for that claim.
- If splitting would change the meaning, do not split: give one subclaim with role "whole".
