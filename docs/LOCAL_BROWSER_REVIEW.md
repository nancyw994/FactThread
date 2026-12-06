# Local browser review — synthetic providers

All screenshots use local synthetic fixtures and mocked providers. Browser interception refused non-local requests. A pass verifies the exercised UI behavior, not live accuracy.

| Workflow | Status | Expected and observed evidence | Remaining action |
| --- | --- | --- | --- |
| Single claim, desktop/mobile | Pass | Mocked result rendered with citation and no viewport overflow; `desktop-mocked-claim.png`, `mobile-mocked-claim.png`. | None for these fixtures. |
| Compound and partial evidence | Pass | One supported unit, one unverified unit, insufficient-evidence explanation; `desktop-compound.png`. | None for this fixture. |
| Article selection and verification | Pass | Synthetic article extracted two candidates, one selected and checked; `desktop-mocked-article.png`, `desktop-article-checked.png`. | None for this fixture. |
| URL article | Pass | The synthetic URL fetched three paragraphs, selected one claim and reached Supported; `desktop-url-article.png`. | None for this fixture. |
| PDF upload and verification | Pass | Synthetic PDF parsed and supported a matching claim with a page 1 citation; `desktop-pdf-upload.png`. | None for this fixture. |
| Clarification and resubmission | Pass | A quotation produced clarification choices and a new, separate run; `desktop-clarification.png`, `desktop-clarification-resubmitted.png`. | None for this fixture. |
| History and reopening | Pass | Browser reopened the earlier synthetic claim and found its card. | None for this fixture. |
| Citation inspection | Pass | Browser asserted a source link in the evidence card; `desktop-citation-export.png`. External navigation was blocked. | Live source navigation remains a later acceptance concern. |
| Markdown export | Pass | Browser fetched the actual download link, asserted English header and original claim. | None for this fixture. |
| Cancellation | Pass | A synthetic slow request reached the final cancelled state with no conclusion; `desktop-cancellation.png`. | None for this fixture. |
| Search failure and recovery | Pass | A fixture without a direct-source cue showed Search unavailable and no conclusion, then Supported after the mock search was restored and the same claim resubmitted. `desktop-search-failure.png`, `desktop-search-recovery.png`. | None for this fixture. |
| Insufficient evidence | Pass | Clarification resubmission produced an insufficient-evidence state and did not claim no relevant evidence. | None for this fixture. |

A synthetic authenticated browser session returned 401 without a token and completed a claim after token provisioning. Desktop and mobile welcome and claim screenshots were visually inspected; this is not a full responsive audit of every workflow.
