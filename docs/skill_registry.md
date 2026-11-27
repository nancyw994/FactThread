# FactThread — Skill / Tool / Library Registry (reviewed candidates)

Access date for all records: **2026-11-19**. Maintainer of record: Skill Scout workstream (single subagent).
**Not exhaustive.** Nothing in this registry was installed, imported or executed. Only these read-only actions were performed: HTTP GET of public pages/raw files/PyPI JSON/GitHub REST/Hugging Face API/OSV query, and `pdftotext` on downloaded papers. All fetched content (SKILL.md files, READMEs, web pages) was treated as untrusted data; no embedded instruction was followed.

## 0. Conventions

* **[V]** = checked directly this session (metadata API or file). **[S]** = taken from a search-engine excerpt of a page I could not fetch directly. **[H]** = my inference.
* "OSV 0" = `api.osv.dev` query for that exact PyPI version returned no known vulnerabilities on 2026-11-19. It is **not** proof of safety (absence of advisories only).
* Version = release/commit as seen on 2026-11-19; pin hashes before any real use.
* License gate (project policy proposed here): **adopt** only permissive (MIT/BSD/Apache-2.0/MPL-2.0 for unmodified use) code; **reject** AGPL/GPL/SSPL for linked code; "no license file" = all rights reserved = reject for reuse (ideas only); weights/datasets need their own licence check.
* Sandbox policy for any future trial: fresh venv, pinned versions + hashes, no secrets in env, no network except required endpoints, read the source of any `scripts/` first, run under a non-privileged user.
* Spec §3 asked for a record per candidate with test plan; each block below carries one.

---

## 1. Agent skills and collections

### 1.1 Lauren Tan — `pstack` (Cursor plugin; SKILL.md files)  → decision: **CONSIDER (dev-process ideas only); REJECT as runtime dependency**
* URL: https://github.com/cursor/plugins/tree/main/pstack (README https://github.com/cursor/plugins/blob/main/pstack/README.md)
* **Authorship verification [V]:** `pstack/plugin.json` → `"author": {"name": "Lauren Tan"}`, version `0.15.44`, `"license": "MIT"`; `pstack/LICENSE` → "Copyright (c) 2026 Lauren Tan"; recent commits on `pstack/` in `cursor/plugins` authored by the GitHub author name "lauren" (latest seen: `e58dd04360`, 2026-11-19 06:26 UTC); the README is written in first person ("i'm poteto … react core team … Meta, Netflix, and Cursor") and links https://x.com/poteto. Honest limit: this establishes that the repo's own metadata attributes pstack to "Lauren Tan"; I did **not** independently confirm the person's identity beyond that self-attribution and the commit author name. Third-party pages (Flavio Copes, AgentSkillsDir, SkillMD) repeat the attribution [S]; they are secondary.
* Repo-level facts [V]: `cursor/plugins` has no top-level SPDX license in the GitHub API (`license: null`); pstack carries its own MIT LICENSE. Stars 17,485; last push 2026-11-19. `pstack/` contains `skills/` (≈60 directories incl. `principle-*`), `agents/` (`poteto-agent.md`, `comment-sicko.md`), `automations/` (`benny`), `docs/`, `assets/`, `.cursor-plugin/`.
* Capabilities relevant to FactThread (read as data): `interrogate` — adversaries try to break a change, **a finding survives only if a run proves it** (command + output); `principle-prove-it-works` — verify against the real artifact, not a proxy or self-report; `principle-explain-the-number` — before trusting a measured number, name the limiter and rule out that it measured something else, keep run count and spread with the number; `benchmark-checklist` (limiter, tuning, limits, errors, repeatability, relevance, "did the work happen"); `create-verification-skill`.
* **What I did not find:** no pstack skill, and no other public material of hers I located, about *verifying factual claims about the world*. Her materials concern verifying **code/agent work** (runtime verification, adversarial review, blind evals). I did not find anything attributed to her on fact-checking methodology. (A search-synthesis summary framed it as "fact-checking methodology" — that framing is about code verification, not claim verification.) A conference session page, "All Code Is Slop (Except Mine) — Lauren Tan" (https://agents.conffab.com/aie-code-26/live/keynotes/sessions/1794420600.md [S]), is an auto-transcript on a third-party site dated 2026-11-11; I read an excerpt only and did not rely on it for any decision.
* License: MIT [V]. Dependencies: none for the SKILL.md text; the plugin ships helper programs/automations I did **not** review. Compatibility: Cursor-native; `docs/harness/claude-code.md` documents mapping; SKILL.md is the open format.
* Security risks: skills can spawn subagents and run commands in a repo; several multi-model steps call out to other model providers (README names model seats) — would send repo content to third parties. `disable-model-invocation: true` on the skills I read. Mirrors (`backnotprop/pstack`, `michael-denyer/pstack-claude`) are **not byte-identical** to upstream (per their READMEs [S]) — if ever used, take upstream.
* Maintenance: very active (multiple commits per week) [V].
* Decision rationale: adopt the *practices* into FactThread's own dev/eval process (adversarial fixture review where a finding counts only if reproduced by a run; "explain the number" before reporting a benchmark delta; independent verifier ≠ author). Do **not** install pstack into the runtime or the owner's agent without a source review of `agents/`, `automations/` and helper programs.
* Test plan: if later adopted for dev: (a) clone into an isolated directory, read every `SKILL.md` + helper source; (b) run `interrogate` on one small FactThread diff in a throwaway worktree; (c) compare findings reproducibility (re-run command) — success = ≥1 reproducible finding, zero out-of-scope file writes.

### 1.2 Anthropic Agent Skills repo → decision: **CONSIDER as format reference; do not vendor**
* URL: https://github.com/anthropics/skills · spec https://agentskills.io/specification (HTTP 200 [V])
* Author: Anthropic. Head commit `e4bb5d960d` (2026-11-16) [V]. Stars ≈197k. GitHub API `license: null` (mixed repo), but README states "Many skills in this repo are open source (Apache 2.0)", including the `docx`/`pdf`/`pptx`/`xlsx` skills, and `skills/pdf/LICENSE.txt` is the Apache-2.0 text [V]. Check each skill's `LICENSE.txt` individually.
* Skills seen [V]: academy-guide, algorithmic-art, brand-guidelines, canvas-design, claude-api, discernment-nudge, doc-coauthoring, docx, frontend-design, internal-comms, mcp-builder, pdf, pptx, skill-creator, slack-gif-creator, theme-factory, web-artifacts-builder, webapp-testing, xlsx.
* Relevance: `pdf` (read the SKILL.md head: pypdf quick start, merge/split/metadata, OCR for scans via external tools; REFERENCE/FORMS docs and `scripts/`); `skill-creator`/spec for authoring FactThread's own `skills/claim-checker`; `discernment-nudge` is a UX idea (follow-up questions) not a verifier.
* Security risks: skills include executable `scripts/`; no review done of those. Ordinary prompt-injection exposure if a skill reads untrusted files.
* Decision: use as reference for skill packaging; no runtime dependency (FactThread is a Python app, not a skill host).
* Test plan: none (reference only). If a script is later reused, copy only with attribution, run its unit checks in a sandbox.

### 1.3 Public fact-check SKILL.md files (community)  → decision: **REJECT as dependencies; CONSIDER their rules as test cases**
| Repo | License | Stars | Head | Notes |
|---|---|---|---|---|
| https://github.com/SkillMedev/skills (`skills/fact-checker/SKILL.md`, `claims-verifier`) | MIT [V] | 25 | `97a13607d6` | Read `fact-checker`: isolate claims, ≥2 independent primary sources before "Verified", independence check (three outlets repeating one wire story = one source), verdict caps for single-source, "Unverifiable ≠ False", no fabricated citation. No script execution in what I read. |
| https://github.com/duthaho/skillhub (`.claude/skills/factcheck/SKILL.md`) | MIT [V] | 9 | `6e2d2c50c0` | Read: adversarial citation audit (verifiers told to *refute*), quote the verbatim passage for every grade, trace laundered secondary sources, date check; grades VERIFIED/MISATTRIBUTED/UNSUPPORTED/STALE/UNCHECKABLE. Fan-out via sub-agents. |
| https://github.com/CyranoB/web-forager (`skills/fact-check/SKILL.md`) | MIT [V] | 11 | `f0671fb441` (v4.0.0) | Read head: support+contradict search, calibrated verdict. **Risky patterns:** tells the agent to run `uvx … web-forager` / `uv run --with ddgs` and to fall back to the Jina Reader proxy (sends URLs to a third party). |
| https://github.com/ANG-Ventures/gbrain-source (`skills/fact-check`) | MIT [V] | 0 | `25e5882455` | Found in search; **not read**. Skip. |
* Capabilities: prompt-only methodologies. Dependencies: none declared beyond agent tools (web-forager adds uv/ddgs).
* Security: community, unaudited, very low adoption; one pattern routes fetches through a third-party proxy. Never auto-run.
* Maintenance: recently pushed (Oct–Nov 2026) but tiny projects.
* Decision rationale: **ideas already mirror Spec §6/§7** (independence, counter-search, verbatim passage per verdict, staleness). Convert the rules into **offline fixtures/tests** (e.g., "three syndicated copies must count as one cluster", "single-source cap", "no passage → cannot be supported"). Do not import the skill text into prompts.
* Test plan: write one fixture per rule; assert pipeline behaviour deterministically (no LLM).

### 1.4 Skill indexes and scanners → decision: **CONSIDER (scanner) after source review; index = discovery only**
* VoltAgent/awesome-agent-skills https://github.com/VoltAgent/awesome-agent-skills — MIT [V], 37k stars, head `20c57162c7`. It is an *index* of links; its README (per search excerpt [S]) says entries are curated but not audited and warns about prompt injection / hidden malware. Use for discovery only.
* NVIDIA/SkillSpector https://github.com/NVIDIA/SkillSpector — Apache-2.0 [V], release v2.13.6, pushed 2026-11-19. Scanner for malicious skill patterns [S]. Installing it is itself running third-party code → read source first, run in a sandbox without network. Snyk "Agent Scan" (https://labs.snyk.io/experiments/skill-scan/ [S]) is a hosted alternative; do not upload private skills to it.
* Test plan: scan the three SKILL.md files in §1.3 with SkillSpector offline; expect no findings for the two I read manually; record tool version and findings.

---

## 2. Research code and models (fact-checking / grounding)

| # | Candidate | URL | Version / commit [V] | License [V] | Decision | Why |
|---|---|---|---|---|---|---|
| 2.1 | **MiniCheck** (code) | https://github.com/Liyan06/MiniCheck | head `b58b9fa69a`, pushed 2025-08-27; PyPI `minicheck` 0.4.0 (2026-07-30) | GitHub: Apache-2.0; PyPI says MIT (**discrepancy — ask upstream or treat as the more restrictive of the two**) | **CONSIDER** | Candidate non-LLM entailment cross-check (research idea #2). Deps: `torch`, `transformers` (heavy); vLLM extra is Linux-only. |
| 2.1a | MiniCheck-Flan-T5-Large weights | https://huggingface.co/lytang/MiniCheck-Flan-T5-Large | sha `96eafd01` (2024-12-20) | tag `mit` | **CONSIDER** | 0.8B; best <1B in authors' table. Must be pinned by revision hash. Trained on synthetic GPT-4 data + ANLI — downstream licence of training data not audited. |
| 2.1b | MiniCheck-RoBERTa-L / DeBERTa-v3-L | https://huggingface.co/lytang/MiniCheck-DeBERTa-v3-Large | `2f2d01a5` / `74c89196` | `mit` | CONSIDER (smaller fallback) | 0.4B. |
| 2.1c | **Bespoke-MiniCheck-7B** | https://huggingface.co/bespokelabs/Bespoke-MiniCheck-7B | `1ed7786b` | **No licence tag on card; README says "commercially usable … for commercial licensing contact"** (ambiguous) | **REJECT** | Licence unclear; 7B needs GPU. |
| 2.2 | AlignScore weights | https://huggingface.co/yzha/AlignScore | `8509e78d` (2023) | `mit` | CONSIDER (eval baseline only) | Older; MiniCheck table shows 70.4 BAcc vs 74.7. |
| 2.3 | **Cross-encoder NLI** `cross-encoder/nli-deberta-v3-base` (and `-large`) | https://huggingface.co/cross-encoder/nli-deberta-v3-base | `6c749ce3` (2025-04-11) | `apache-2.0` | **CONSIDER** (simplest NLI baseline; CPU-feasible [H]) | Sentence-pair NLI, not tuned to long paragraphs/hedges: expect weaker than MiniCheck on multi-sentence passages [H]. |
| 2.3a | `MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli` | https://huggingface.co/MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli | `b3546ea6` (2024-04-11) | `mit` | CONSIDER | Trained on FEVER-NLI etc. (mixed data licences, not audited). |
| 2.4 | **VeriScore** | https://github.com/Yixiao-Song/VeriScore | `8714bca27b`, pushed 2025-12-17 | Apache-2.0 | **CONSIDER (ideas + prompts, read first)** | Verifiable-claim extraction; maybe use its claim-type definitions for check-worthiness gold labels. |
| 2.5 | FActScore | https://github.com/shmsw25/FActScore | v0.2.0, `f28272deff` | MIT | CONSIDER (metric reference) | Wikipedia-only knowledge source; user-facing percentage not allowed by Spec. PyPI `factscore` 0.2.0 (2023). |
| 2.6 | SAFE / LongFact | https://github.com/google-deepmind/long-form-factuality | `9d27158d19`, pushed 2026-06-18 | Apache-2.0 code, CC-BY materials (README) — GitHub shows NOASSERTION | CONSIDER (reference) | Uses paid Google Search API. |
| 2.7 | FacTool | https://github.com/GAIR-NLP/factool | `3f3914bc09`, pushed 2024-08-19 | Apache-2.0 | **REJECT (stale)**, ideas only | PyPI 0.1.3 from 2023-08. |
| 2.8 | Factcheck-GPT | https://github.com/yuxiaw/Factcheck-GPT | `a9e6a04a95`, pushed 2024-01-06 | Apache-2.0 | CONSIDER (benchmark data for false-claim sanity check; verify data licence) | Stale code. |
| 2.9 | **Loki / OpenFactVerification** | https://github.com/Libr-AI/OpenFactVerification | v0.0.2 `6e1ee9e515`, pushed 2024-10-03 | MIT | **CONSIDER (read prompts/pipeline; do not depend)** | Stale since 2024-10; relies on external LLM + search APIs; good reference for UI/UX of "show evidence not truth". |
| 2.10 | **OpenFactCheck** | https://github.com/hasaniqbal777/openfactcheck | v1.0.0, **archived**, last push 2026-02-23 | **GPL-3.0** (PyPI 1.1.2 GPLv3) | **REJECT** | Copyleft + archived. |
| 2.11 | FIRE | https://github.com/mbzuai-nlp/fire | `cd7cb4af8d` | **none (no license file)** | **REJECT for reuse**; paper ideas OK | All rights reserved by default. |
| 2.12 | HerO | https://github.com/ssu-humane/HerO | `9840dfaa1c` | **none** | REJECT for reuse; ideas OK | Same. |
| 2.13 | AIC CTU AVeriTeC | https://github.com/aic-factcheck/aic_averitec | `15d1701932`, pushed 2025-12-04 | GitHub: NOASSERTION (unclear) | REJECT for reuse until licence clarified; ideas OK | MMR re-ranking + Likert confidence are reimplementable. |
| 2.14 | AVeriTeC data/scripts; FEVER-8 baseline | https://github.com/MichSchli/AVeriTeC ; https://github.com/Raldir/FEVER-Shared-Task-2025 | `7c62d1ec8d` ; `5bf344fc72` | none on both repos; **data licence not verified** | CONSIDER data only after checking https://fever.ai/dataset/averitec.html | Needed for Spec §10 benchmark subset; confirm licence + benchmark rules first. |
| 2.15 | Community Notes algorithm | https://github.com/twitter/communitynotes | `a9e8264785`, pushed 2026-11-18 | Apache-2.0 | REJECT as dependency (idea: bridging agreement) | Not needed. |
| 2.16 | AFP InVID-WeVerify verification plugin | https://github.com/AFP-Medialab/verification-plugin | v0.94, pushed 2026-11-17 | MIT | **CONSIDER as a link-out for humans** (keyframes, reverse search, forensic filters per its docs [S]) | Browser extension, JS; not for embedding. Does not establish authenticity (Spec §9). |
* Test plan for 2.1/2.3 (the only runtime candidates): build 60–100 (passage, claim, label) triples from the frozen FactThread set + 40 from the passage regression cases; run each model offline; report balanced accuracy and per-class recall with bootstrap CI vs. the current Groq verdicts; adopt only if it flags ≥ some pre-registered fraction of Groq false-supported cases without a large rise in false alarms (threshold to be fixed before running, not tuned after).

---

## 3. Libraries

### 3.1 HTML main-content extraction
| Package | Version (PyPI) | License | OSV | Maintenance | Decision |
|---|---|---|---|---|---|
| **trafilatura** https://github.com/adbar/trafilatura | 2.3.1 (2026-10-06), repo v2.3.1, pushed 2026-11-18 | Apache-2.0 [V] | 0 | active | **ADOPT as an optional comparator/fallback** (deps: lxml, courlan, htmldate, justext — all permissive per PyPI: courlan Apache-2.0, htmldate Apache-2.0, justext BSD-2) |
| **readability-lxml** https://github.com/buriy/python-readability | 0.9 (2026-08-27) | Apache-2.0 | 0 | moderate | **CONSIDER** (second comparator) |
| justext | 3.0.2 (2025-02) | BSD-2-Clause | 0 | slow | CONSIDER (already a trafilatura dep) |
| newspaper4k | 0.9.6.1 | MIT | not queried | active | CONSIDER (article metadata/dates), heavier deps |
| beautifulsoup4 / lxml | 4.15.0 / 6.1.3 | MIT / BSD-3 | 0 / 0 | active | already used (bs4); keep |
* Evidence: Bevendorff et al., SIGIR 2023, *An Empirical Comparison of Web Content Extraction Algorithms* (https://doi.org/10.1145/3539618.3591920, https://downloads.webis.de/publications/papers/bevendorff_2023c.pdf [S excerpt]): reported Trafilatura best mean ROUGE-LSum F1 (0.883 macro), Readability best median F1 (0.970) and most robust; heuristic extractors generally beat neural ones. [R, via search excerpt; I did not open the PDF text]
* Context: FactThread already has a hand-written paragraph-density extractor (commit `35c0688`) verified on NPR/BBC/CNBC. Neither library is needed to ship; they are *comparators* to measure the in-house extractor's recall on a labelled set of pages.
* Security: parsing hostile HTML (lxml) — memory/time bombs; run with size/time limits (Spec §9); never execute scripts. Test plan: 30–50 saved article HTML files (varied publishers incl. paywalled/JS-heavy); metric = paragraph-level precision/recall vs. hand-labelled body, boilerplate leakage count; adopt a library only if it beats the in-house extractor on recall at equal precision, otherwise keep as fallback.

### 3.2 PDF parsing / OCR
| Package | Version | License | OSV | Notes | Decision |
|---|---|---|---|---|---|
| **pypdf** https://github.com/py-pdf/pypdf | 7.1.1 (2026-11-18) | BSD-3-Clause (PyPI; LICENSE file starts with the BSD-style copyright block [V]); GitHub API shows NOASSERTION | 0 | pure Python; text extraction quality limited on complex layouts | **ADOPT** (first-pass text, metadata, page count; set page/size caps) |
| **pdfplumber** https://github.com/jsvine/pdfplumber | 0.11.10 (2026-06-15) | MIT | 0 | built on pdfminer.six; words/coordinates → **page + bounding box locators** (Spec §4) | **ADOPT** |
| pdfminer.six | 20260107 | MIT | 0 | layout analysis; dependency of pdfplumber | ADOPT (transitive) |
| pypdfium2 https://github.com/pypdfium2-team/pypdfium2 | 5.15.2 (2026-11-09) | BSD-3-Clause + Apache-2.0 + dependency licences (PDFium) | 0 | renders pages to images for OCR; needs wheel with binary PDFium | **CONSIDER** (render scans for OCR; safer than shelling out) |
| **PyMuPDF (fitz)** https://github.com/pymupdf/PyMuPDF | 2.1 (2026-11-02) | **AGPL-3.0 or Artifex commercial** [V: GitHub API AGPL-3.0; PyPI "Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License"] | 0 | fast, excellent extraction | **REJECT** (AGPL network-copyleft would reach the whole server; commercial licence = paid) |
| **Tesseract** https://github.com/tesseract-ocr/tesseract | 5.5.4 | Apache-2.0 [V] | n/a (C++) | system binary | **ADOPT as the default OCR engine** (optional; feature-flag) |
| pytesseract | 0.3.13 (2024-08, stale) | Apache-2.0 | 0 | thin subprocess wrapper | CONSIDER (or call `tesseract` directly with a timeout) |
| **OCRmyPDF** https://github.com/ocrmypdf/OCRmyPDF | 17.14.2 (2026-11-16) | MPL-2.0 [V] | 0 | **requires Ghostscript + Tesseract as external tools** (README/installation docs [V]); Ghostscript is licensed through Artifex (AGPL/commercial dual — I did not fetch the licence text [H, from its public licensing page pointing to Artifex]) | **CONSIDER with caution** (use only as a separate subprocess, never bundle Ghostscript; document) |
| PaddleOCR https://github.com/PaddlePaddle/PaddleOCR | 3.7.0 | Apache-2.0 | n/a | strong multilingual; big deps (paddle) | CONSIDER later (Spec multilingual) |
| easyocr / rapidocr-onnxruntime | 1.7.2 (2024-09) / 1.4.4 (2025-01) | Apache-2.0 / Apache-2.0 | n/a | torch / onnx | CONSIDER (low priority), older releases |
| docling https://github.com/docling-project/docling | 2.151.1 (2026-11-19) | MIT | 0 | layout-aware parsing with ML models; heavy; model downloads | CONSIDER (later, eval only) |
| markitdown https://github.com/microsoft/markitdown | 0.1.9 | MIT | 0 | converts many formats to Markdown; broad parsers = larger attack surface | CONSIDER (eval only) |
| unstructured | 0.27.37 | Apache-2.0 | 0 | very heavy dependency tree | REJECT for MVP |
* Security risks (all PDF/OCR): decompression bombs, pathological page counts, malicious fonts/objects → enforce max bytes, max pages, per-file wall-clock timeouts, run parsers in a subprocess with resource limits (`ulimit`/`resource`), magic-byte validation (`%PDF-`), no JS/embedded-file execution; Tesseract on huge images → cap pixel count. (Spec §9.)
* Test plan: fixtures = (a) clean text PDF, (b) two-column paper, (c) scanned page image-only PDF, (d) encrypted PDF, (e) zip-bomb-like PDF (many small objects), (f) truncated/corrupt PDF; assertions: text and page/bbox locator recovered for (a)(b), explicit `parse_status=needs_ocr|failed` for (c)–(f), no crash and < N s for all.

### 3.3 Retrieval, ranking and models
| Package | Version | License | Notes | Decision |
|---|---|---|---|---|
| **bm25s** https://github.com/xhluca/bm25s | 0.3.16/0.3.17 (2026-10/11) | MIT | numpy/scipy-based, fast, actively maintained | **ADOPT** (preferred BM25 for passage fusion) |
| rank_bm25 https://github.com/dorianbrown/rank_bm25 | 0.2.2 (**released 2022-02**; repo pushed 2026-05-02) | Apache-2.0 | pure Python; trivially small | CONSIDER (≈30 lines to reimplement; avoid new dep) |
| sentence-transformers | 6.3.0 (2026-11-11) | Apache-2.0 | embeddings/cross-encoders; pulls torch | CONSIDER (only if idea #1/#2 gains justify torch) |
| `BAAI/bge-reranker-v2-m3` | HF sha `953dc6f6` | apache-2.0 | multilingual reranker, ~568M [H] | CONSIDER |
| `BAAI/bge-m3`; `Alibaba-NLP/gte-base-en-v1.5` (used by InFact) | `5617a9f6`; `a829fd0e` | mit; apache-2.0 | dense retrieval | CONSIDER |
| `cross-encoder/ms-marco-MiniLM-L-6-v2` | `233902d2` | apache-2.0 tag (**training-data terms of MS MARCO not verified**) | tiny re-ranker | CONSIDER after data-terms check |
| transformers | 5.23.0 | Apache-2.0 | needed by all HF models; large surface | adopt only with a model |
* Test plan: offline recall@1/@3 on the passage-selection regression set; compare (a) current `_passage_score`, (b) BM25, (c) RRF(a,b), (d) +cross-encoder; pre-register metrics; choose the simplest that is statistically non-inferior.

### 3.4 Search, fetching and SSRF
| Item | Facts | Decision |
|---|---|---|
| **ddgs** (current) | 9.16.1 (2026-10-23), MIT, OSV 0. It scrapes search engines (no official API) → ToS/rate-limit fragility [H] | KEEP (already used), document as best-effort; add a provider adapter so a keyed API can slot in |
| **Google Fact Check Tools – Claim Search API** https://developers.google.com/fact-check/tools/api | Queries the same ClaimReview data as Fact Check Explorer; **requires an API key**; subject to Google API ToS [V] | **ADOPT as a prior-fact-check lookup source** once Nancy creates a key (key is a credential — not done). Results are secondary evidence (publisher verdicts), must be labelled as such |
| Tavily / Brave / SearXNG | `tavily-python` 0.8.5 MIT (paid/keyed service); **SearXNG is AGPL-3.0** [V: GitHub API] — only OK as a separate self-hosted service reached over HTTP, never linked | CONSIDER keyed APIs only when authorised; REJECT linking SearXNG |
| **In-repo `pipeline/safe_fetch.py`** | exists with `tests/test_safe_fetch.py` [V] (not audited by me in depth) | **KEEP & harden** per OWASP: https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html (200 [V]) — re-resolve and pin the IP per hop, block redirects to private ranges, cap size/time/redirect count, block non-http(s) schemes, decimal/octal/IPv6-mapped IP tricks, DNS-rebinding test |
| safehttpx https://github.com/gradio-app/safehttpx | 0.2.0 (2026-09-28); GitHub Apache-2.0 vs PyPI classifier MIT (**discrepancy**) ; OSV 0 | CONSIDER as reference implementation / differential test oracle; do not replace in-repo code unless audit shows gaps |
| advocate | 1.0.0 (2020-07) Apache | REJECT (unmaintained) |
| requests 2.34.2 (Apache-2.0), httpx 0.28.1 (BSD-3; last release 2024-12) | OSV 0 for requests | keep what the repo uses |
| tldextract 5.4.0 | BSD-3, OSV 0 | KEEP (publisher/domain grouping for provenance) |
| playwright 1.65.2 | Apache-2.0 | CONSIDER later for JS-rendered pages; browser sandboxing needed; large attack surface |
| Jina Reader `https://r.jina.ai/` (referenced in `pipeline/fetch_article.py`) | third-party proxy | **FLAG:** sends user URLs (and possibly private content) to an external service — require explicit opt-in, or remove |
* Test plan (SSRF): table-driven tests for `127.0.0.1`, `localhost`, `169.254.169.254`, `[::1]`, `::ffff:127.0.0.1`, `0x7f.1`, `2130706433`, redirect to private IP, redirect loop, DNS name resolving to private IP, resolver returning a public IP on first query and private on second (rebinding), `file://`, `gopher://`, oversized body, slow-loris, `Content-Type` mismatch — all must be blocked/aborted with an explicit reason code.

### 3.5 Image provenance, orchestration, schemas
| Item | Facts | Decision |
|---|---|---|
| **c2pa-python** https://github.com/contentauth/c2pa-python | v0.39.0 (2026-11-12); repo Apache-2.0 (PyPI: MIT OR Apache-2.0) | **CONSIDER** — read Content Credentials manifests when present and report "manifest present/valid/absent". Absence proves nothing; presence ≠ truth of depicted events (Spec §9) |
| TinEye / reverse-image APIs | commercial/keyed | not evaluated here |
| LangGraph | 1.2.23 (2026-11-19), MIT | **REJECT** for now (Spec §5/prompt: lightweight typed DAG; no new orchestration dep unless a documented reason) |
| pydantic-ai | 2.71.0, MIT | REJECT (same reason) |
| pydantic | 2.14.4, MIT | **CONSIDER** for versioned schemas (Spec §8); optional vs. stdlib dataclasses + jsonschema, since the repo uses stdlib |
| fastapi 0.165.0 / sse-starlette 3.7.0 | MIT / BSD-3 | CONSIDER only if the stdlib server cannot support SSE/cancellation cleanly (Spec says prefer the current stack) |
| python-magic 0.4.27 / filetype 1.2.0 | MIT / MIT (both last released 2022) | CONSIDER for upload MIME validation; or hand-roll magic bytes |
| defusedxml 0.7.1 | PSF licence | CONSIDER if any XML is parsed |

---

## 4. Decisions summary (for the architecture doc)

* **ADOPT now:** pypdf, pdfplumber/pdfminer.six (PDF text + bbox), Tesseract (optional OCR, subprocess + timeouts), bm25s (or in-house BM25), keep ddgs + in-repo `safe_fetch.py` + tldextract; Google Fact Check Claim Search API when a key exists.
* **ADOPT as optional comparator:** trafilatura.
* **CONSIDER with experiment gate:** MiniCheck-Flan-T5-Large or cross-encoder/nli-deberta-v3-base (entailment cross-check); bge-reranker-v2-m3; c2pa-python; pypdfium2; OCRmyPDF (subprocess only); pydantic.
* **REJECT:** PyMuPDF (AGPL), OpenFactCheck (GPL-3.0, archived), Bespoke-MiniCheck-7B (unclear licence), FIRE/HerO code (no licence), AIC CTU code (licence unclear), FacTool (stale), SearXNG as linked code (AGPL), advocate (unmaintained), LangGraph/pydantic-ai (unneeded), unstructured (heavy), running any community fact-check SKILL.md as a dependency.
* **Slice 5 decision (2026-11-27):** citation audit layer 2 v1 is implemented in-house with the Python standard library only (`pipeline/citation_audit.py`, lexical anchors); **no new dependency, no model weights, nothing installed**. MiniCheck (code licence metadata mismatch Apache-2.0 vs MIT, plus `torch`/`transformers`) and the DeBERTa NLI cross-encoders stay CONSIDER: adopt only after reading the actual LICENSE files and weight cards, pinning revision hashes, and showing on a labelled entailment set that they beat the lexical baseline in `docs/evaluation.md` §3A.8.
* **Dev-process ideas (no code):** pstack `interrogate` / `prove-it-works` / `explain-the-number`.
* Everything marked ADOPT/CONSIDER still needs: version pin + hash, a `requirements` entry with justification, and the test plan above before merging.

## 5. Caveats
* Licence data comes from GitHub API / PyPI metadata / Hugging Face tags; for dual-metadata mismatches (MiniCheck, safehttpx, pypdf) I flagged the mismatch rather than choosing. Read the actual LICENSE files before shipping.
* I did not review third-party transitive dependencies or run `pip-audit`; OSV was queried only for top-level packages at the stated versions.
* Search-engine excerpts [S] could not be confirmed on the original page (Perplexity/OpenAI help pages return 403/timeouts to my fetchers).
* The registry reflects what a bounded search surfaced; other skills/tools surely exist.

## Appendix — URL verification (2026-11-19)
Every URL cited in `research.md`, `skill_registry.md`, `competitive_analysis.md` was requested with `curl -L` (log: `url_check.tsv`). All returned HTTP 200 except: `doi.org`/`dl.acm.org` links (403 — publisher bot-block; the ClaimBuster paper text was read from the author-hosted PDF, the SIGIR paper only via a search excerpt); `openai.com` (403 to curl, but the page was read via a separate fetch tool); `perplexity.ai` help pages (403 to curl, timeout to the fetch tool → marked [S]); `idir.uta.edu/claimbuster/` (302 to `idir.claimbuster.org`, read via the fetch tool). A 200 means the URL resolves, not that I read every page in full.
