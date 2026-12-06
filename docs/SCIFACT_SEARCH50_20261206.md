# SciFact: 50 live search diagnostic — 2026-12-06

This is a retrieval diagnostic, not a fact-verdict benchmark or an independent held-out evaluation. No model requests or fact verdicts were produced. The product's Tavily adapter was called directly, so this does not measure the full conversational pipeline, page reading, citation validation, or reasoning.

## Method

- Dataset: SciFact 202101 `claims_train.jsonl` and its annotated corpus. The train split is not held out. Archive SHA-256: `11c621288d41ac144d29b13b0f8503b3820b7d6e8b1f6ff24dff335c196d76be`.
- Frozen selection: seed 20261206, 25 claims annotated SUPPORT and 25 annotated CONTRADICT, each with at least one labeled evidence-document title; duplicate product queries excluded. Selection is balanced, not representative of real usage.
- Search: one existing product-generated initial query per claim, Tavily basic depth, up to five returned hits; no model requests, provider fallback, retries or raw page-content retrieval. Calls were sequential with the existing `product_ui` ledger, and the product server was temporarily stopped to avoid concurrent ledger writes.
- Strict title signal: normalize case and non-alphanumeric characters; a hit counts only when a gold title of at least six tokens equals or is contained in its returned title. This is an automated **possible title match**, not manually verified document identity or evidence relevance. Alternative relevant sources, abbreviated titles, redirects and incomplete annotations may lead to unmatched results.
- Full frozen case manifest and search responses are retained locally under `~/.factthread_local/alpha/scifact_search50_20261206/` with owner-only file permissions. Raw responses and caches are not included in the repository. The local results JSONL SHA-256 is `086a4754420e4267fe8ede938f295cdef30862008b66b3f3c8ed1180f82a7bc8`.

## Results

- 50 searches sent; 50 HTTP 200 / `ok`, with 250 hits returned in total. No search was retried.
- 12/50 queries had at least one possible annotated-title match in their first five results: 6/25 SUPPORT and 6/25 CONTRADICT. The remaining 38 had no match under this exact-title heuristic; this does not establish that they lacked relevant evidence.
- Search latency median 1.50 seconds; maximum 2.53 seconds, measured around the adapter call.
- Tavily ledger increased from 68 to 118 calls and recorded 50 credits for these requests. Model ledger remained at 155 requests / 794,660 tokens. The owner had stated Tavily pay-as-you-go was disabled; current account billing state was not independently verified.

Manual relevance and independence review, source access, full-text extraction, citation authenticity, claim coverage, factual correctness, and final verdict accuracy were not assessed. No claims of overall recall or 24% fact-checking accuracy follow from this experiment.

## Subsequent source screening and candidate-order fix

One assistant screened the stored title/snippet results for all 50 claims; this was not independent expert annotation, full-document relevance assessment, or adjudication of factual truth. Of the 38 queries without a strict gold-title match, **33** had at least one snippet that appeared to discuss the claim's relevant relationship or its opposite, while **5** were topical but did not clearly cover the required relationship or scope. These are provisional leads, not confirmed evidence or a measured recall rate. The 12 strict title matches remain title-based candidates; no claim that all 250 individual hits were manually graded is made. Case-level screening labels are retained in the private local directory.

A separately fixed-seed stratified sample of 10 cases (3 matched, 7 unmatched) was inspected using the existing safe page fetcher. One selected page per case was attempted: 7 returned readable text and 3 returned HTTP 403. This is a deliberately stratified convenience diagnostic, not an estimate for all 250 results. Snippets and titles alone did not establish whether every source was original research or whether its findings matched the claim's full scope. For one sampled case, both a university profile and a journal page were successfully read and explicitly declared the same DOI; those two pages describe the same document, not two independently established studies. Other source independence remains unknown.

Repeated long titles in some result lists could occupy several of the limited page-reading positions. The candidate now moves repeated normalized long titles behind distinct titles **within the same existing priority band**, while retaining every URL for later use. This is a reading-order hint, not an identity, relevance, or independence determination. On the same 50 saved single-query lists used to choose this change, an offline ordering diagnostic found repeated-title slots among the first three fell from 6 to 0 across 5 changed cases; strict gold-title matches in those first three remained 11/50 in both orderings. This is development-set reuse, not an independent result: no pages were re-fetched in that comparison, real product runs can use multiple queries, and moving a duplicate can affect accessibility or relevance. Outcome-level improvement requires a separate live, paired test.

SciFact [licenses](https://github.com/allenai/scifact/blob/master/LICENSE.md) identify claim annotations as CC BY 4.0 and the abstract corpus as ODC-By 1.0. Original papers may have separate rights.

## Subsequent live product rechecks

Two previously run development cases were rechecked through their existing product conversations against local candidate `e20e32f6f3fec7a295fcf964c6ba71b78ffe9fc1`. These are live rechecks, not an isolated A/B experiment: search results can change, and the candidate also includes the earlier reference-only passage fix. The original results remain preserved. Citation integrity passed for both; this verifies quotation resolution, not semantic sufficiency or source independence.

- Case 674, “LDL cholesterol has no involvement in the development of cardiovascular disease”: the earlier published result was **Insufficient Evidence** (the raw model verdict was Refuted); the recheck published **Refuted**. It cited passages from two secondary websites, including the previously used Diet Doctor article and a second health website. Their underlying studies and independence were not established. The second source does not demonstrate primary-study retrieval. The change is consistent with the dataset label but does not establish that the evidence-selection problem is solved. One model request, 5,001 tokens, two Tavily requests, 8.06 seconds.
- Case 239, “Cellular aging closely links to an older appearance”: both the earlier result and the recheck published **Supported**. The recheck cited the same two secondary sites; primary evidence, exact scope, and independence require further review. One model request, 6,256 tokens, two Tavily requests, 8.08 seconds.

The scheduler ledger advanced from 155 to 157 model requests and from 794,660 to 805,917 charged tokens. The Tavily product ledger advanced from 118 to 122 calls. Both rechecks used Tavily with no configured fallback and completed without provider errors. The owner had stated pay-as-you-go was disabled; billing was not independently verified. Accounting in each product view reports `reconciled: false`, so the ledger totals above are authoritative and per-run attribution should not be treated as independently reconciled. Raw results are retained privately; this small, previously used sample cannot estimate false-support or false-refutation rates.
