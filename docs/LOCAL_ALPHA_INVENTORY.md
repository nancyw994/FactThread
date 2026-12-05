# Local alpha inventory and release gates

## Licensing and data hygiene

This is an offline inventory, not legal clearance. The repository has no root project license; the owner must choose terms before distribution. Direct dependencies in `requirements.txt` use minimum versions without a lockfile, and transitive dependencies are not fully inventoried. Installed-package metadata reports: openai Apache-2.0, ddgs MIT, fpdf2 LGPL-3.0-only, PyYAML MIT, pypdf BSD-3-Clause, pypdfium2 BSD-3-Clause/Apache-2.0 plus dependency licenses, and Pillow MIT-CMU. NumPy, requests, beautifulsoup4 and tldextract were not installed in the inspected environment; their licenses and all transitives need verification against the versions actually shipped. LGPL obligations for fpdf2 require review; no incompatibility conclusion is asserted.

Brand SVG/PNG assets are tracked under `web/static/brand`; provenance and reuse rights require owner confirmation. The interface uses system fonts rather than bundled font files. The existing repository already tracks 161 files under `data/dev`, including evaluation artifacts and cached third-party text, plus historical retrieved content elsewhere. Their licensing and suitability for distribution require owner review. Do not delete, rewrite history, or include these files in the local candidate commit. A pattern-only tracked-file scan found URL-word false positives and synthetic test keys; it cannot rule out other credentials or sensitive data. Untracked `data/dev/url/cache/`, `.env`, private evaluation data and generated runtime stores must not be staged.

## Local Alpha checklist

- [x] Server binds to loopback; external deployment is not authorized.
- [x] Verify a local token-authenticated browser workflow and restrictive application-managed storage permissions. Logs and user downloads retain the limitations below.
- [x] Complete mocked browser acceptance for the requested workflows; desktop/mobile screenshots are local artifacts.
- [x] Verify synthetic in-process aggregate caps, concurrent admission, persistence and malformed-ledger fail-closed behavior; run only one process per ledger.
- [x] Unsupported input modes and OCR limits are documented in README.
- [x] Document local handling, retention and available deletion mechanisms, including feedback, temporary files and backup limitations.
- [x] Pass the final network-blocked offline suite (1,609 tests; 45 skipped; zero outbound attempts).
- [x] Commit only the reviewed explicit file list; label the candidate local-only and pending live acceptance.

## External Private Alpha checklist

- [ ] Verify deployment authentication, authorization and HTTPS/TLS.
- [ ] Independently test multi-user isolation and enforce aggregate and per-user limits across all processes.
- [ ] Approve retention/deletion guarantees and third-party data processing terms.
- [ ] Clear project, dependency, font, asset and source-content licensing.
- [ ] Validate monitoring, incident response, secrets provisioning and rollback.
- [ ] Obtain explicit approval for bounded live acceptance; verify actual provider quotas separately.

External access remains disabled until separately authorized and reviewed.

## Local data-safety observations

- The product now selects a separate `data/web/cache` by default (or the explicitly configured cache); application-managed cache, jobs, runs and upload directories are restricted to mode 0700. Page expiry defaults to 24 hours, but expired pages still referenced by saved runs are retained; `--purge-expired-pages --dry-run` previews cleanup.
- Original upload bytes are handled in parser scratch space and are not retained by the upload handler. Extracted text is saved as owner-only upload JSON. Run deletion removes associated artifacts where no longer referenced; the retention CLI can preview old history and unreferenced uploads. A process crash or OS failure can leave temporary files; secure erasure is not guaranteed.
- Conversation history is in owner-only SQLite; API token authentication and object ownership are exercised by negative tests. Browser history also resides in browser storage. User-triggered deletion does not erase prior downloads or backups.
- Feedback JSONL is owner-only and has no automatic per-entry deletion; the local owner can remove the entire feedback file and any backup copies outside the application. Logs apply pattern-based credential redaction, which cannot guarantee removal of all sensitive data. Exported Markdown is a user-controlled download and can contain claims and verbatim quotations; its destination permissions are controlled by the OS/browser, not the server.
- Default local auth remains off for ordinary loopback mode; the private-alpha guard requires token auth. Explicitly configured keys and authorization records remain the operator's responsibility. No claim of comprehensive personal-data redaction or secure deletion is made.
