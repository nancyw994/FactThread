# SciFact live development diagnostic — 2026-12-06

Status: two-case product diagnostic, not independent evaluation or release acceptance. The owner confirmed that the active Cerebras balance was free-trial credit. Tavily pay-as-you-go had previously been disabled by the owner. Actual provider billing state was not independently accessible. There was no paid-provider fallback configured. Results cannot establish general accuracy, source independence, or clinical guidance.

## Setup

- Candidate: `94e4d08`, restarted locally before testing, with authenticated product conversation/API and the existing real verification pipeline. No UI automation or screenshots were produced for this run.
- Data: SciFact 202101 development set; local archive SHA-256 `11c621288d41ac144d29b13b0f8503b3820b7d6e8b1f6ff24dff335c196d76be`. One support and one contradiction case were selected reproducibly using seeds 601 and 602, excluding the two previously examined examples. The set has been used for development and is not a held-out test. Its labels refer to annotated corpus evidence, whereas this run searched the live web.
- Product settings: Cerebras `gpt-oss-120b`, Tavily primary, paid and OpenRouter fallbacks disabled; no repair request, maximum one follow-up round, up to two model requests and four searches per case. Existing cumulative limits and ledgers were not changed. Model input reservations are calculated by the scheduler from constructed prompts; maximum completion was 4,096 tokens per request.
- Pre-run counts: 152 model requests, 777,284 charged tokens, 64 Tavily calls. Post-run: 155 requests, 794,660 charged tokens, 68 Tavily calls. Delta: **3 model requests, 17,376 reported/charged tokens, 4 Tavily calls**. Separate Tavily account quotas and aggregate billing were not independently verified.

## Results

### Development claim 239 — SUPPORT

Input: “Cellular aging closely links to an older appearance.”

Gold corpus label: SUPPORT. User-visible result: Supported. The model and published verdict agree. The cited sources were a consumer genetics site and an article in Dermatology Times; their excerpts discuss telomere or skin-cell aging and visible age-related signs. They are relevant to a relationship, but their independence, the generality of the claim, and whether this evidence suffices for the precise scientific wording have not been independently reviewed. The product reported citation validation passed; that validates the pipeline's quotation checks, not scientific relevance or reasoning. The annotated gold article was not the source of the published evidence, so this is not an oracle-evidence test.

One model request, two Tavily calls, 6,730 actual tokens; 10.14 seconds. Scheduler admission reservation was 10,475 tokens.

### Development claim 674 — CONTRADICT

Input: “LDL cholesterol has no involvement in the development of cardiovascular disease.”

Gold corpus label: CONTRADICT. The model's raw and merged verdicts were Refuted; the published result was Insufficient Evidence because all cited material belonged to one source group with no source accepted as authoritative. The live retrieval read a dietary information article and another page; a scientific PDF returned HTTP 403. The model cited three passages from the dietary article: two describe an association between LDL and cardiovascular disease, while the third is a reference title and does not independently establish the asserted relationship. Exact citation validation reported passed. Citation relevance, source authority and whether a single secondary source is enough for the broad claim remain separate questions. The annotated gold article was not used as cited evidence.

Two model requests, two Tavily calls, 10,646 actual tokens; 22.15 seconds. Scheduler reservations were 9,030 and 8,918 tokens.

## Interpretation

The published labels matched one of two development labels; the second is an abstention relative to a corpus contradiction label. The raw model labels matched both labels. This tiny sample, the mismatch between live and gold evidence, and lack of independent expert review prevent meaningful estimates of accuracy, false-abstention rate or false-support risk. The second result establishes a source-sufficiency gate as the immediate cause of withholding; it does not establish that overriding the gate would be safe. The cited reference-title passage also warrants improved evidence selection. Source independence remains unverified: multiple hostnames or publication IDs alone do not prove independent research.

## Subsequent offline fix

The saved investigation record shows that the only follow-up round re-read a reference-title paragraph from the already cited secondary page, while another initial search candidate was left unread. The candidate verifier now excludes a narrowly recognizable standalone journal/year/title entry with a bracketed study-type annotation from direct evidence and from follow-up pins. For gaps specifically asking for an original or independent source, it avoids re-pinning sources already cited for that unit. Existing bounded search, fetch and judge limits still apply; an unused initial search result can be read when the targeted follow-up query is a duplicate. Other kinds of missing evidence may still reuse the earlier page.

Offline replay of the saved parsed model result removes the one reference-only citation (three to two); the raw model verdict remains refuted. A synthetic end-to-end regression verifies that the source gap can lead to an unused initial search result with no extra search and at most the existing follow-up judge. These checks do not prove the unvisited real candidate is relevant, accessible, independent, or sufficient, and do not establish the final live verdict after the fix. Standalone references with different layouts may not be recognized, and the provenance expected-failure case remains open. The frozen live result above remains unchanged.

Private local records retain the full product responses and ledger details. No prior records or frozen datasets were modified, and no public release or deployment was performed.
