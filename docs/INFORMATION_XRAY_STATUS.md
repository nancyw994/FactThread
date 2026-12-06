# Information X-Ray: local prototype and quality status

This is a partial offline prototype, not a completed Information X-Ray release. Article snapshots now return saved source text to the authorized article owner. The chat view caches article snapshots in browser local storage, so source text may also be present there; delete the conversation and clear browser storage and backups according to the local retention policy. Existing API ownership checks apply to the source text. Do not expose externally without the separate security and deployment gates.

## Available

- An article's reading view shows submitted or extracted text using text nodes. It highlights only candidate ranges whose saved code-point offsets reproduce the source quote exactly. It makes no fuzzy replacements. A source locator explicitly marked unavailable is not highlighted.
- Click or use the claim selector to inspect a candidate. Unchecked candidates remain `Not checked`; inspection itself does not submit verification. A user can explicitly verify a candidate using the existing article workflow and its existing budget controls. Completed results reuse the existing result card.
- Filters distinguish all claims, unchecked, the three existing verdicts, and original text. The reader and inspector fit a single column on mobile. The browser view selection and scroll state are cached locally; article source, candidates and results are saved server-side.
- Uploaded document views are clearly labelled extracted text. Exact page locators from existing parser output appear in the claim list when available. Original PDF and image files are not retained, so this prototype does not claim to display or restore them.

## Not complete

The view is embedded in chat and is not a separate resizable reader or mobile bottom sheet. It does not automatically open for every input, provide a split-view switch, preserve the selected claim across a new browser profile, navigate to PDF pages, render original PDFs or images, or overlay OCR bounding boxes. It has no manual text-selection verification, full document overview, conflict filter, evidence-specific inspector cards, or complete citation-to-source navigation. When annotations overlap, the highlighted segment opens the first matching candidate; other candidates can be selected from the inspector selector. Selection of an overlap does not guarantee scrolling to every matching segment. Metadata is limited to data the existing article pipeline provides. Original file retention is intentionally unchanged.

A browser smoke test used synthetic local article content and mocked verification. This is functional evidence only, not live source quality, factual correctness, semantic entailment, citation relevance or production acceptance. Phase A, Phase B and Phase C acceptance remain incomplete; do not market this prototype as fully implemented. No live provider or search requests are authorized for this work.

## Offline smoke test

Start an isolated local service with `FACTTHREAD_OFFLINE=1` on port 8244, then run `node scripts/xray_ui_smoke.mjs` with the existing local Puppeteer/Chrome setup. The script blocks browser requests outside localhost and writes synthetic screenshots under `/private/tmp/factthread-xray-shots/`. It changes only the synthetic service's local history. Server-side offline adapters must remain enabled; browser request interception alone does not stop a live server from making provider requests.
