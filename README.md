# FactThread

**Follow the evidence.** FactThread is a conversational information intelligence prototype for examining claims, source material, citations, contradictions and uncertainty. Results are model-assisted, not guarantees of truth.

This is a local private-alpha candidate; it is **not cleared for external access**. See [development handoff](docs/DEVELOPMENT_HANDOFF.md), [security and privacy review](docs/ALPHA_SECURITY_REVIEW.md), and [release and acceptance checklist](docs/ALPHA_FINALIZATION_DRAFT.md). The earlier README remains in Git history.

Status: **LOCAL ALPHA — OFFLINE ACCEPTED, LIVE ACCEPTANCE PENDING**. The accepted browser checks use synthetic providers; no live acceptance has been run.

## Offline setup

Requires Python 3.11, `curl`, and the packages in `requirements.txt`. Create a virtual environment and install dependencies from your approved package source. No API keys are needed for synthetic offline mode:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
FACTTHREAD_OFFLINE=1 .venv/bin/python web/check_server.py --port 8124
```

Open `http://127.0.0.1:8124/chat`. Offline mode uses synthetic providers and separate `data/offline` storage; it does not establish live accuracy. To run the suite with outbound traffic blocked, use `.venv/bin/python scripts/run_tests_offline.py`. On macOS, the test environment must allow the document parser to apply its own `sandbox-exec` policy.

## Inputs and limitations

The chat supports standalone claims, article text and URLs, and interactive clarification where offered. The composer can upload one PDF or PNG/JPEG/WebP image, extract text for review, and submit selected extracted claims to the existing article workflow; uploads can also be used as evidence for an existing check. The composer supports file selection, drag and drop, and clipboard image paste. It currently does not combine an attachment with a separate instruction, accept multiple attachments, or accept extracted text over 12,000 characters. Editing extracted text can remove original page locations. Image OCR does not verify image authenticity. PDF and PNG/JPEG/WebP uploads use a sandboxed local parser; scanned documents and images require an available local OCR engine and review. Uploads are limited to 10 MiB and PDFs to 50 pages; parser and extracted-text limits also apply. The intent router rejects multiple URLs/files in one message, checking a claim exclusively against a supplied URL/file, and inspection of pasted text as a source. Interfaces expose different controls; test the intended workflow before use.

Pages can be inaccessible, stale, incomplete, adversarial or paywalled; source independence and correctness cannot be guaranteed. The three labels are supported, refuted and insufficient evidence. A failure or a request for clarification is not a verdict. Review original sources and quotations.

## Live configuration and privacy

See [`.env.example`](.env.example), [private alpha plan](docs/PRIVATE_ALPHA_PLAN.md), and [release checklist](docs/ALPHA_FINALIZATION_DRAFT.md). The intended primary search provider is Tavily (`FACTTHREAD_SEARCH_PROVIDER=tavily`); DDGS is the existing explicitly labelled fallback for missing or invalid configuration. Model and search providers have separate quotas and ledgers; no availability or cost is implied. Check the active configuration and ledgers rather than assuming a particular request cap. Live acceptance requires authorization.

Authentication is off by default, and the server binds to loopback. Inputs, source excerpts and search queries can be sent to configured third-party providers in live mode. Conversations, original uploaded files, extracted text, cached pages, feedback and exports can contain sensitive information. New originals are stored in owner-only local upload files and can be restored or explicitly deleted from the document reader; older originals are unavailable. Deleting an unshared conversation attempts to remove its original file, while shared originals are retained conservatively. Retention is not automatic unless configured; deletion does not necessarily remove backups, exported copies, provider records or shared cached pages. Never submit secrets or private data before reviewing the privacy draft and provider terms.

## Feedback

The chat feedback control stores feedback locally. Until the operator has defined an access, retention and response process, do not include confidential information in feedback. See the security review for remaining alpha blockers.
