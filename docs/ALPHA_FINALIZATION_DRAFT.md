# Alpha finalization — draft, not cleared for external users

Candidate base: `0f96444` (Integrated 1.1.1 and brand merge). The current worktree has further uncommitted finalization changes. No production deployment or acceptance run has been authorized.

## Setup and configuration

Use Python 3.11 in an isolated environment, install `requirements.txt`, and consult `.env.example` and `docs/PRIVATE_ALPHA_PLAN.md`. For offline verification run `python scripts/run_tests_offline.py`; it blocks outbound traffic. Do not use production credentials or the real ledger for tests. The candidate requires `FACTTHREAD_UI_INTEGRATED_VERIFICATION=on`, `FACTTHREAD_INTEGRATED_VERIFICATION=on`, and `FACTTHREAD_UI_VERIFIER=candidate`. Provider settings and the guard are described in `.env.example` and `scripts/alpha_guard.py`; never commit keys. The local server is designed to bind to loopback. This draft is not an external deployment guide.

## Usage reconciliation — release blocker

The scheduler ledger at `FactThread-alpha-data/real_ledger/cerebras__gpt-oss-120b.json` showed 109 requests sent, 531,779 tokens charged and a persisted maximum of 109 requests when inspected. The shared pool also showed 109 requests. The historical run record shows a starting balance of 61 against a separately approved 100-request project allocation (ceiling 161): 109 minus 61 is 48 consumed, leaving 52 allocated. The persisted cap was locked at 109 after the smoke tests. This project allocation is not a provider quota and does not authorize raising the cap. Do not change the ledger or increase the cap as part of this phase. Search/provider quotas also need independent confirmation; no Tavily requests are authorized here.

## Privacy and security review required before external access

Authentication is optional and off by default; enable token authentication and verify ownership on every endpoint before any multiuser access. Tokens are stored as hashes, but cookies, CSRF, TLS termination, origin/host configuration and reverse-proxy behavior need end-to-end review. Server-side page fetching has SSRF safeguards, but redirects, DNS rebinding and every fetch path must be tested under the actual deployment. Uploads accept PDF/images subject to size, page and parsing restrictions; original bytes are not kept by the upload handler, while extracted text is saved locally. Jobs, conversations, evidence caches and feedback can contain sensitive text. Deletion and retention guarantees, file permissions, backups and third-party model/search processing must be verified and disclosed; no automatic retention period is asserted here. Request rate limits are in-process and are not a distributed abuse-control system. Do not expose the service until these checks pass.

The feedback control writes a local record; establish an owner, retention and review process before inviting testers. Users should not submit secrets or private material until privacy and provider terms are agreed.

## Known incomplete inputs

The intent router rejects more than one URL/file in a message, a single claim checked exclusively against a supplied URL/file, and inspection of pasted text as a source. Do not advertise these as supported. Image and scanned-PDF reading depends on an available OCR engine and requires human review; it cannot authenticate an image. PDF/image ingestion also requires the host to permit the parser's operating-system sandbox. Search and readable source availability, paywalls, and model error constrain every result.

## Proposed product acceptance (NOT RUN; explicit approval required)

Use the actual chat interface, not an evaluation driver. Before authorization, reconcile the authoritative ledger and establish the operator-approved absolute scheduler cap and token reservation limit. Hard ceiling: 12 total model requests across all steps, including extraction, retries, discarded responses and errors; no automatic retries. Search ceiling: 12 Tavily HTTP requests total, including failures. The prior non-Tavily wording reflected a temporary zero-Tavily restriction, not a provider assessment. Instrument provider counters and stop before either ceiling, on any accounting discrepancy, provider error/429, unexpected paid provider, sensitive-data leak, unsafe fetch, or unexpected verdict presentation. A search request means an outbound provider call, including a zero-result or failed call. Before starting, verify independently that the Cerebras and Tavily provider accounts have sufficient free-tier quota with billing or paid fallback disabled; otherwise do not start. If the product cannot enforce both limits across all workflows, do not start.

Use `cerebras/gpt-oss-120b` only, with no fallback. Each of the following four workflows has a ceiling of three model requests and three search calls; the two standalone claims share the first workflow's ceilings. Use Tavily as the primary search backend; verify the actual ledger counter and configuration before approval. The DDGS fallback must be named in the UI and must not run during acceptance unless separately approved and budgeted.

1. Submit separately: “The UN General Assembly adopted the Universal Declaration of Human Rights in 1948.” and “The SI unit of electric resistance is the ohm.” Check completed states, labels and source-linked exact quotations.
2. Submit “The UN General Assembly adopted the Universal Declaration of Human Rights in 1948, and the document contains 30 articles.” Check the component explanation and citation navigation.
3. Paste a short public article selected by the operator; extract and check one claim only, inspect the result, export Markdown and verify quotation fidelity.
4. Submit “Did Einstein say ‘Imagination is more important than knowledge’?” If clarification is offered, select the intended reading and resubmit; verify the original and new conversation entries remain distinct. If the product does not ask for clarification, record that behavior rather than forcing a result.

If separately approved, the proposed cumulative model cap is 121 (109 + 12); it remains locked at 109 now. The existing token admission cap is 611,663 with 531,779 charged, leaving 79,884 admission tokens. Reserve no more than 6,657 estimated tokens per request (including at most 4,096 completion tokens) and stop before any reservation would exceed the cumulative cap; actual provider token use may exceed a reservation. The product Tavily ledger currently records 2 calls with a cap of 20; if separately approved and unchanged, set its acceptance cap to 14 (2 + 12), and stop on any fallback or quota discrepancy. Re-read its count immediately before any authorized run; do not change it now. A future owner-only authorization record bound to the existing ledger and a matching configured scheduler cap require separate explicit approval; neither has been changed now. Reserve up to 3 model requests per workflow (12 total); stop rather than start a workflow that cannot finish inside its remaining allowance. Do not judge truth from a predetermined expected verdict. Record actual request counts and search calls from authoritative ledgers, plus any unsent reservations, before and after each step. Confirm that cancellation halts future calls and a failure does not masquerade as insufficient evidence. The listed workflows may exceed these caps in the current product, so enforceability is a prerequisite, not an assumption.

## Rollback and release checklist

- [ ] Complete offline and mocked browser coverage, including desktop, mobile, downloads, PDF, history, cancellation and failures; retain screenshots.
- [ ] Finish English localization and verify original quotations remain unchanged.
- [ ] Audit authentication, ownership, SSRF, uploads, quotas, secrets and retention for the target environment.
- [ ] Reconcile the ledger and separately approve any live acceptance spend.
- [ ] Run the approved acceptance plan and document observed behavior and counters.
- [ ] Assign feedback ownership and document limitations and privacy terms.
- [ ] Tag a reviewed candidate only after tests pass; do not push or deploy without authorization.

Rollback: stop the server, preserve logs, ledgers and user data, and restart the previously approved version using its recorded configuration. Do not reset or delete scheduler state, caches or evaluation artifacts to roll back code. Verify the restored service locally before any re-exposure.

### Future authorization record (not created for the real ledger)

A later separately approved run may use an owner-only (mode 0600) JSON file selected by `FACTTHREAD_ALPHA_AUTHORIZATION_FILE`. It must contain `version: 1`, `provider: "cerebras"`, `model: "gpt-oss-120b"`, the absolute `ledger_path`, integer `baseline_requests_sent` at least 109, and integer `authorized_max_requests` no greater than 161. Set `FACTTHREAD_ALPHA_AUTHORIZED_CUMULATIVE_CAP` to the same authorized maximum and configure the scheduler's cumulative maximum no higher. The guard checks the existing ledger and refuses malformed, insecure, mismatched, or unauthorized records. Other phase, token, and safety rules still apply. This record and any cap change are future operator actions requiring explicit approval; they have not been performed.
