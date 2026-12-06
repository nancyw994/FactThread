# FactThread product coverage audit

This is a development inventory, not release acceptance. Candidate base `84f0d95`; the separate `FactThread-alpha-mvp` worktree contains uncommitted interface changes and is not included in this candidate. Frozen evaluation artifacts are not evidence of current live quality. No provider requests were made for this audit.

| Requirement | Priority | Existing implementation / files | Status and limitations | Required work and acceptance |
|---|---|---|---|---|
| Text, compound claims, clarification | P0 | `web/chat.html`, `web/check_server.py`, `pipeline/claim_understanding.py` | Partial: flows exist; clarification persistence fixed, real quality not established for all cases. Ambiguous entity identity and retrieval quality need investigation. | Validate clarification and coverage with bounded authorized real workflows; preserve conversation on restart. |
| URL and article extraction and selection | P0 | `web/articles.py`, `web/article.html`, `web/store.py` | Partial: extraction and selection exist; partial extraction disclosed. Persistence fix in candidate awaits live acceptance. | Check selected claims and history after restart; invalid spans excluded; source is not independent corroboration of itself. |
| PDF and images | P0 | `pipeline/ingest_document.py`, `web/check_server.py`, `web/unified_input.py` | Partial: sandboxed parsing and optional OCR exist, subject to local dependencies. End-to-end unified attachment instructions, page citations and image claim extraction are not established. | Implement and test supported paths before claiming them; clearly report missing OCR and unsupported combinations. |
| Unified composer and responsive design | P0 | `web/chat.html`, `web/static/brand/`; uncommitted redesign in other worktree | Partial: chat exists, modes and attachments are not a complete unified multimodal experience; redesign not yet integrated. | Preserve and review redesign, connect only implemented actions, test keyboard, IME, mobile and desktop visually. |
| Evidence, source provenance and citations | P0 | `pipeline/integrated_verification_candidate.py`, `pipeline/claim_card.py`, `web/integrated_product.py` | Partial: exact citation and provenance structures exist; citation validity is not proof of relevance, independence or correctness. | Validate source metadata and semantic coverage; ensure evidence spans resolve and unsupported assertions are not presented as verified. |
| Verdict and execution states | P0 | `web/integrated_product.py`, `web/check_server.py` | Partial: three verdicts and separate execution states exist; live examples exposed confusing withheld rationale and unverified model provenance claims. | Show the actual published verdict and grounded limitations; distinguish search cap from no results; regression test without model calls. |
| History, cancellation, export | P0 | `web/store.py`, `web/articles.py`, `web/check_server.py` | Partial: implemented with local persistence, cancellation and Markdown export; workflow coverage differs by input. | Exercise ownership, restart, cancellation races and export using synthetic data. |
| Budgets, access and privacy | P0 | `scripts/alpha_guard.py`, `pipeline/scheduler.py`, `pipeline/external_search.py`, `web/security.py`; `docs/ALPHA_SECURITY_REVIEW.md` | Partial: local safeguards and ledgers; provider billing, cross-process enforcement and external deployment need separate validation. | Retain hard caps, fail closed, no live requests during development; external access disabled. |
| X-Ray, evidence DNA, graph, contradiction and skeptic | P1 | `pipeline/claim_card.py`, `pipeline/evidence_reasoning.py`, `pipeline/provenance.py`; design docs | Partial internal structures; full interactive products and semantic guarantees are not demonstrated. | Build incrementally from real stored evidence after P0, do not advertise unimplemented graph or analysis. |
| Cross-document, watchlists, sharing | P1/P2 | Existing document and conversation primitives | Not established as supported end-to-end; public sharing and external access disabled. | Defer until core workflows are reliable and authorized. |

## Incremental plan

1. Correct confirmed display problems with regression coverage without changing retrieval, prompts, verdict rules, saved evidence or quotas.
2. Review and integrate the preserved UI changes on the newer candidate only after checking the full diff; implement the shared warm palette and functional controls with unsupported capabilities explicitly unavailable.
3. Complete offline and mocked P0 workflows, ownership and restart tests; visually inspect actual desktop and mobile screenshots. Separate all mocked results from live evidence.
4. Document remaining unsupported inputs, provider limits, accessibility and security; run the network-blocked suite and review the exact staged diff before any local candidate commit.
5. Conduct new live acceptance only after explicit authorization and verified provider billing safeguards. External release remains separately blocked.

## Design and component inventory

The target is warm editorial: background `#F8F6F0`, surface `#FFFFFF`, secondary surface `#F0F2EC`, sidebar `#ECEFE8`, brand `#24554D`, secondary `#59877A`, accent `#DCEAE3`, text `#242B29`, muted `#68736D`, border `#DDE2DA`; semantic colors use labels and must meet contrast requirements. Existing components include sidebar/history, composer and mode selection, job status, clarification, article claim selection, citations and expandable six-question report. Reuse approved assets in `web/static/brand/`. The uncommitted redesign is not this audited candidate; required component and responsive acceptance remain open.

## Current display safeguards

For integrated records, unverified free-form model limitations are omitted from the user view and export, with a disclosure; the original saved record is unchanged. This avoids treating model claims about source provenance as verified, but can hide useful caveats. A later change should validate and represent individual limitations as structured evidence before displaying them. Withheld decisive judgments show a rationale for the published insufficient-evidence state; this does not improve search relevance or establish factual correctness. A search cap is described as an unsent request, not a negative search result.

## Offline UI work in progress

The redesign has been copied from the preserved separate worktree, with the requested warm palette. History rename now persists through an ownership-checked endpoint, deletion errors remain visible, and the composer guards against duplicate submission and IME composition. Browser smoke used synthetic providers only. More input workflows, accessibility, article persistence, image/PDF integration and semantic quality remain unverified.

## Offline document integration

The chat composer now supports one PDF or PNG/JPEG/WebP attachment via picker, drag-and-drop or clipboard file paste. Existing local parsing extracts editable text before claim selection. It exposes available page locators and stored source passages; OCR and image authenticity caveats are explicit. The synthetic browser workflow covered PDF and PNG upload, selection, mock verification and history reload; this is not live accuracy evidence. The composer limits extracted text to 12,000 characters and does not yet combine a file with separate instructions. Removing the preview does not delete previously extracted server-side text. Per the existing policy, OCR requires an available OS-supported engine and the parser sandbox.
