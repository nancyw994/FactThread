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

SciFact [licenses](https://github.com/allenai/scifact/blob/master/LICENSE.md) identify claim annotations as CC BY 4.0 and the abstract corpus as ODC-By 1.0. Original papers may have separate rights.
