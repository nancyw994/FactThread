# FactThread — Architecture

Status as of 2026-11-19, HEAD after the "chat + claim card + SSRF" slice. Spec references (§n) are to `docs/FactThread_Master_Spec.md`.
Sibling docs: [`research.md`](research.md) (literature and tool review), [`skill_registry.md`](skill_registry.md), [`competitive_analysis.md`](competitive_analysis.md), [`evaluation.md`](evaluation.md), [`../PLAN.md`](../PLAN.md).

Principles that constrain every decision below: evidence first; never fabricate a citation, a coverage claim or a test result; abstain instead of forcing a verdict; stdlib-first Python (no new service, no heavy dependency); free-tier models only (Groq `openai/gpt-oss-120b`), no OpenRouter, no paid fallback; saved baselines and labels are never edited to fit outputs.

---

## 1. Current architecture (as built)

```text
Browser pages                web/ (stdlib ThreadingHTTPServer, 127.0.0.1)
  /chat      (new)  ─┐        check_server.py  routes, job registry, public_view()
  /check            ├─ JSON ─▶ articles.py      ArticleBook: extract → select → check, persisted
  /article          ┘                    │
                                          ▼
 pipeline/  (pure functions + hooks, every network/model call injectable for tests)
   article_text.py      URL → article body (rule-based, no model)            ──┐
   extract_claims.py    article → candidate claims, exact spans, fidelity rules  │ safe_fetch.py
   search_evidence.py   claim → queries (ddgs) → candidate pages → passages     │ (SSRF guard,
   acquire_url.py       page fetch, page cache, passage selection              ──┘  every hop)
   acquire_evidence.py  passage scoring, omission/document handling
   judge_evidence.py    LLM judge (Groq) + code-side quote/offset validation
   verdicts.py   (new)  taxonomy + decision rules → assessment
   claim_card.py (new)  six-question card from a saved record
   scripts/llm_client.py provider routing (Groq first; paid/OpenRouter gated off)
 data/   saved runs, baselines, regressions, fixtures (never rewritten by the app)
```

Legacy first-generation pipeline (`pipeline/01_extract … 05_annotate`, `steps.py`, `run.py`, `web/server.py`, `web/index.html`, `verify/`) still exists for the original essay demo and is not on the current request path.

### 1.1 Request flows

1. **Single claim** — `POST /api/jobs {claim}` → `App.start` → background thread → `search_evidence.investigate`: plan queries, DuckDuckGo search (`ddgs`), pick pages (named sources first), fetch through `safe_fetch`, select passages, ask the judge, validate quotes against the stored page text → record. `GET /api/jobs/<id>` returns `public_view(record)`.
2. **Article** — `POST /api/fetch-article {url}` (optional) → body text, or `POST /api/upload` (raw PDF/PNG/JPEG/WebP body, `X-Filename` header) → reviewable text + page map + `upload_id`; `POST /api/articles {text, article_source_url, upload_id?}` → extraction (Groq) with exact-span validation and deterministic normalization-fidelity rules; user selects ≤5 claims; `POST /api/articles/<id>/check`; same investigation per claim. Articles persist under `data/web/articles/` and survive restarts; single-claim jobs are in memory plus a checkpoint.
3. **Chat page** — a thin client over flows 1 and 2 (see §1.4).

### 1.2 What a saved record contains

`queries[]`, `candidates[]`, `selected[]`, `fetches[]` (url, final_url, status, `content_sha256`, `fetched_at`, cache state), `passages[]` and `sources[]` (stable `source_id` from URL+body hash), `evidence_refs[]` (`source_id`, exact `quote`, `start`/`end`, `url`), `verdict`, `explanation`, `citation_passed`, `judge_status`, `limitations[]`, `pipeline_version`, provider/model. Human labels exist only for evaluation and are stripped from every public view.

### 1.3 Verdicts and workflow state (new, `pipeline/verdicts.py`)

Two axes, never mixed (§7): `label` (what the evidence says) and `workflow_state` (where the run is). `assess(record, candidate)` is pure and deterministic; it only re-expresses the judge's output, gates it with the citation audit, or refuses to publish.

| Label | Meaning (Spec §7) | Produced today? |
|---|---|---|
| `supported` | direct, relevant, sufficient evidence supports all material parts | yes (judge) |
| `refuted` | direct, relevant, sufficient evidence conflicts with a material part | yes (judge) |
| `insufficient_evidence` | unresolved or inaccessible evidence; search found nothing; evidence not decisive; citation audit failed | yes (judge, R2, R3, R8) |
| `disputed` | mixed credible evidence | only if a judge returns `conflicting_evidence` (`assess_given.py` does; the web path does not) |
| `not_verifiable` | opinion / prediction / intention | yes, from extraction `fact_type` (R1), never from the judge |
| `partially_supported` | residual composite claim cannot be split cleanly | **reserved** — no producer; accepted only from a future judge + passed audit (R6) |
| `misleading` | literally accurate, material context omitted | **reserved** (as above) |
| `outdated` | historical/current mismatch | **reserved** (as above) |

Workflow states: `not_started`, `running`, `pending` (rate-limited, will resume), `completed`, `failed`, `skipped`.

Decision rules, in order (the id is stored in every assessment):

| Rule | Condition | Result |
|---|---|---|
| R0 | judge not completed (not run / running / rate-limited / failed) | no label; workflow state explains |
| R1 | extraction type opinion / prediction / intention and no completed judgment | `not_verifiable`, workflow `skipped` |
| R2 | `citation_passed` is False, **or** the layer-1 re-audit (`citation_audit.layer1`, every verdict type) fails: cited source not in the run, cited URL ≠ the source's URL or never read in the run, bad offsets, quote not an exact slice of the page / stored passage, asserting verdict with no citation | downgrade to `insufficient_evidence` (`citation_audit_failed`); the model's verdict and rationale are not shown; nothing is repaired |
| R3 | judge said supported/refuted but `sufficient_evidence_found` is False | `insufficient_evidence` |
| R4 | judge label supported / refuted / insufficient | same label (`insufficient` carries a reason code) |
| R5 | judge label `conflicting_evidence` | `disputed` |
| R6 | judge label in {partially_supported, misleading, outdated} and audit passed | that label |
| R7 | any other judge label | no label, workflow `failed` — never guess |
| R8 | judge never ran; search finished and found no source | `insufficient_evidence` / `no_source_found`, workflow `completed` |
| R9 | judge never ran; search unavailable or every selected page failed to read | no label, workflow `failed` / `retrieval_failed` — a failed search is not a finding |
| R10 | citation audit layer 2 (`citation_audit.py`, lexical anchors, no model) flagged the cited text of a supported / refuted / disputed judgement **and** mode is `enforce` (applied after R2/R3) | `insufficient_evidence` / `citation_entailment_flagged`; rationale hidden. Mode `flag` (**default**): result shown in `assessment.audit_l2`, label unchanged. Mode `off`: not computed |

`insufficient_evidence` reason codes: `retrieval_failed`, `no_source_found`, `evidence_not_decisive`, `citation_audit_failed`, `citation_entailment_flagged` (R10), `unresolved_conflict` (skeptic arm), `compound_part_uncovered` (compound policy, off by default).

Slice 7. **Bounded iterative retrieval** (`pipeline/iterative.py`, `iterative-1`; web default on, `FACTTHREAD_ITERATIVE_RETRIEVAL=off` disables it):
- At most two retrieval rounds. The second runs only when round 1 ended for an evidence reason: judged insufficient, no relevant passage, pages unreadable, no source found, or a compound part uncovered. It never runs after a decisive verdict, a citation failure, a rate limit or an unavailable search.
- Queries are built deterministically from the claim anchors missing from the round-1 passages, plus any uncovered part. No model call is used to write them.
- Caps: 2 queries, 5 candidates, 2 new pages (round-1 URLs excluded), 1 judge call, and about 9 000 estimated tokens.
- The judge sees the round-1 passages first, then the new ones. Its result is adopted only if it completes with citations passing; otherwise round 1 stands.
- The rounds are recorded in `record.retrieval_rounds`, which holds round1 snapshot, trigger, queries, URLs, status and tokens, and shown in card `retrieval` and Q5. A round blocked by an unavailable search or a rate limit is `pending` and is retried on resume.

**Compound policy** (`pipeline/compound.py`, `compound-1`; `FACTTHREAD_COMPOUND_POLICY`, default off):
- The claim is kept whole. Conjuncts are detected conservatively, with at most 4 parts.
- `supported` is published only if every part's anchors appear in the cited text. Otherwise the label is `insufficient_evidence` / `compound_part_uncovered` and the rationale is hidden. A refuted judgement stays refuted.
- `partially_supported` is never produced.
- The result is shown in card `compound`.
Layer-1 re-audit result is stored as `assessment.audit_l1` (`citation-audit-l1-2`: status, failure codes, refs checked, refs whose text was checked); records without a fetch log are `not_run`. Citation audit layer 2 (`FACTTHREAD_CITATION_AUDIT_L2` = off | flag (default) | enforce): for a supported verdict every claim number, ≥ 2/3 of its names and ≥ 0.4 of its content words must appear in the cited text and some passage must bear on the claim; refuted/disputed only need a passage about the same subject. It is a lexical check, not entailment: it cannot see negation, reversed relations, unit conversions, acronyms or pronouns; its result is stored as `assessment.audit_l2` with reasons and the missing anchors.

Legacy first-generation badges map via `verdicts.from_legacy` (`contradicted→refuted`, `unverifiable→insufficient_evidence`, `opinion→not_verifiable`). **Backward compatibility:** `public_view` keeps `verdict`, `verdict_label`, `stages`, `citations` etc. exactly as before and only *adds* `assessment` and `card`; saved records without `citation_passed` keep their label with `audit_status: not_run`.

### 1.4 Six-question claim card (new, `pipeline/claim_card.py`; schema `config/schemas/claim_card.v1.json`)

Built deterministically from a saved record plus the extraction candidate; nothing is invented, and gaps are stated rather than left blank.

| Q (Spec §4) | Source in the record | Honest limits recorded in the card |
|---|---|---|
| 1 What is claimed | normalized claim, exact original span + character ranges, fact type, `missing_context` | speaker/attribution, time/place and qualifiers are **not extracted as fields yet** → `not_extracted` lists them |
| 2 Evidence | cited `evidence_refs` with real URL, exact quote, role, stance; pages read with status | `stance` is `considered` unless a label was published |
| 3 Reliability | rubric `reliability-rubric-1`: authority, directness, recency, independence, methodology → high/medium/low/unknown with reasons | recency and methodology are always `unknown`; independence counts origin clusters from `pipeline/provenance.py` (not raw hosts), still never exceeds `medium`; `unknown` when a cited page could not be compared; no numeric score |
| 4 Contradiction | `found` / `not_found_in_retrieved` / `search_failed` / `not_searched` / `conflict_resolved` / `conflict_unresolved`, plus a `counter_search` block (`ran` / `failed` / `none_found` / `not_run`, its queries and verdict, the adjudication rule and rounds) | `independent_counter_search` is **true** only when the skeptic arm (`pipeline/skeptic.py`, opt-in) ran; "not found" is never worded as "does not exist"; a failed counter-search is `failed`, not `none_found` |
| 5 Uncertainty | typed items: extraction, retrieval, source, inference, temporal | states that the code verifies quotes verbatim, **not** entailment |
| 6 Rationale | the validated explanation, `grounded_in` evidence ids | hidden when the audit failed or no label was published |

`public_view` attaches `assessment` and `card`; article snapshots pass the stored candidate so Q1 carries the original span. Other entities from §8 are in `config/schemas/contracts.v1.json`, each with an `implemented_as` note saying exactly how much exists (most are partial or todo).

### 1.5 Chat page (new, `web/chat.html`, route `/chat`)

Sidebar (new check, history search, delete), conversation, composer (Enter sends; type = auto / claim / article), light/dark, keyboard and screen-reader friendly (`aria-live`, labelled controls), responsive. Inputs: one claim → `/api/jobs`; a URL-only message → `/api/fetch-article` → `/api/articles`; long text → `/api/articles`. Progress is the server's real stage status (no fake progress). Results are expandable six-question cards with JSON export. History was browser-only until Slice 12; it now lives on the server (§1.6) and the browser keeps a view cache, importing server conversations it has not seen. All untrusted text reaches the DOM via `textContent` (a test forbids `innerHTML`). The existing `/check` and `/article` pages are unchanged.

### 1.6 Conversations, runs, events, cancel and follow-ups (Slice 12; `web/store.py`, `pipeline/cancellation.py`, `web/check_server.py`)

**Store.** Stdlib `sqlite3`, one file `data/web/factthread.db` (WAL; gitignored; tests use a temp dir). Tables: `conversations`, `messages` (role, kind, text, run_id, meta), `runs` (= Spec VerificationRun: kind `check`|`followup`, claim, status, parent_run_id, followup_type, upload_id, unique idempotency_key, pipeline/view JSON with human labels stripped, timestamps), `events` (= AgentTrace: sanitised operational events only — `status`, `stage` with stage labels, `result` with the public view; never model reasoning), `feedback`. On start the server reloads every run; a run that was `running`/`cancelling` at shutdown becomes `interrupted` with no verdict.

**Routes** (`/api/runs/...` is an alias of `/api/jobs/...`): `POST/GET /api/conversations`, `GET/DELETE /api/conversations/{id}`, `POST /api/conversations/{id}/messages` (`{text}` = new claim, `{followup:{type, run_id, as_of?, upload_id?, claim?}}` = follow-up, optional `idempotency_key`), `POST /api/jobs` (optional `idempotency_key`), `GET /api/jobs/{id}/events` (SSE; `id:` is the event sequence, `Last-Event-ID` / `?after=` resumes, heartbeat every 15 s, stream ends after a terminal status), `POST /api/jobs/{id}/cancel`, `POST /api/jobs/{id}/followup`, `POST /api/jobs/{id}/feedback`, `GET /api/jobs/{id}/export?format=md|json`, `DELETE /api/jobs/{id}`.

**Cancel.** Each run thread runs inside `cancellation.scope(token)`. `cancellation.check()` is called before every search query (`search_evidence._search_once`), page fetch (`acquire_url.fetch_page`), model call (`acquire_url.judge_acquired.counted`, `judge_evidence._live_complete`, `skeptic.generate_queries`) and inside the back-off sleeper (which wakes on cancel); injected test hooks are wrapped by `cancellation.guard`. `Cancelled` derives from `BaseException`, so the pipeline's `except Exception` stage handlers cannot turn it into `fetch_failed`/`model_error` or a verdict. A request already on the wire finishes, and its answer is discarded: after `investigate` returns, the token is checked again. A cancelled run keeps only the previous *saved* state (or nothing), its checkpoint file is reset, and the page/export/DB show "已取消……没有发布结论" with `verdict: null`. Status goes `running → cancelling → cancelled`.

**Follow-ups** are their own runs, linked by `parent_run_id`, and every one lists its evidence reuse (`reuse`: url, read time from the page-cache file, `reused` | `refetched` | `new`):
* `compare_evidence`, `find_primary_source` — offline over the stored record (reads, cited quotes, provenance clusters, named/original sources); no search, fetch or model call. Find-primary-source does not guess: if no original document was read, it says so and points to recheck.
* `challenge` — re-judges the stored page copies (no re-fetch while the page cache holds them) and adds the independent counter-search (skeptic arm). The user's challenge text is stored in the conversation but **not sent to the model** (an unverified assertion is not evidence; also keeps the judge prompt unchanged).
* `recheck` — fresh search and fresh reads into a per-run page cache (`data/web/runs/<id>/pages`), so nothing is silently reused. `as_of` (YYYY-MM-DD) is recorded; a past date gets an explicit notice that only today's version of a page can be read.
* `upload_evidence` — judges the claim against a Slice 11 upload (`upload_id`) only. The document is served to the unchanged pipeline as a page at `https://upload.factthread.invalid/<id>` (reserved TLD, never resolved; the getter refuses every other URL and no web search runs). Citations are relabelled `role: user_upload` / "你上传的文件", the fake URL is blanked, and each quote gets an `ingest_document.locate` page/OCR locator ("第 N 页（OCR 识别，需对照原图）"). Notices say the file is not an independent source, flag OCR/partial/truncated parses, and carry the image-authenticity disclaimer. A claim that names a source the upload cannot provide still falls under the normal rules (e.g. a named original that was not read keeps it from `supported`).

**Deletion** removes the conversation, its messages, runs, events and feedback (FK cascade), each run's checkpoint and per-run cache directory, and an uploaded document's extracted text when no remaining run or saved article references it. A run deleted while active is cancelled first.

**Not done:** (article-claim follow-ups, article cancel and upload evidence for article claims: §1.8); pagination beyond `limit/offset` on conversations; auth/ownership (single local user; Slice 14).

### 1.7 Orchestration: concurrency caps, modes, article cancel (Slice 13; `pipeline/orchestrator.py`)

`search_evidence.investigate` runs in two phases, each through `orchestrator.run_ordered(items, fn, concurrency=N)`:

* **Retrieval** (search + page fetch per claim), cap `FACTTHREAD_RETRIEVAL_CONCURRENCY` (web app default 3 = article batch size, max 8).
* **Judge** (model call per claim), cap `FACTTHREAD_JUDGE_CONCURRENCY` (default **1**, max 4). Groq's free tier gives 8 000 tokens/minute for `openai/gpt-oss-120b` and a Deep claim uses ~5.2 k model tokens (evaluation §3A.12), so parallel judge calls would mostly become 429 waits; it stays sequential until a measurement says otherwise.

`investigate(concurrency=1, judge_concurrency=1)` is the default, so the evaluation runners stay sequential and reproducible; only the web app passes the caps. `concurrency <= 1` is literally the old loop on the calling thread.

Guarantees (tests `tests/test_orchestrator.py`):

* **Order.** Results are written back by index; claim order never depends on which worker finishes first.
* **Same answer as sequential.** On offline fakes with a cold cache and distinct pages, and on a warm cache with a page shared by every claim, the parallel payload equals the sequential one after removing timestamps (40/40 repeated runs). One documented difference: on a *cold* cache, when two claims in one batch select the same URL, the page is fetched once (per-file lock, `acquire_url._page_lock`) and which claim reports `cache: fetched` vs `hit` depends on timing; content is identical (test `test_cold_cache_shared_page_differs_only_in_the_cache_label`).
* **Cancellation.** The caller's `cancellation.Token` is entered in every worker thread; the first `Cancelled` stops new items, running ones stop at their next `check()`, and `Cancelled` wins over ordinary errors. Test: cancel during the first searches → 0 fetches and 0 model calls.
* **Rate limits.** A per-phase `Gate`: a search rate-limit pause or a judge 429 / shared provider cooldown seen by one worker stops the others from starting new requests (later claims get `not_run` with the usual "not treated as false" note); the shared `model_cooldown.json` remains the cross-run signal. The page cache write is atomic (`os.replace`).

**Modes** (Spec §4): `quick` = one retrieval round; `deep` = up to two rounds (iterative retrieval), the default; `research` = deep + the independent counter-search (skeptic arm). Modes only select existing, separately measured arms (`orchestrator.MODES`); `FACTTHREAD_ITERATIVE_RETRIEVAL=off` still switches iterative off in every mode. Single-claim runs accept `mode` on `POST /api/jobs` and `POST /api/conversations/{id}/messages` (stored in run meta; a repeat claim is reused only from a run of the same mode; pre-Slice-13 runs count as `deep`). The chat composer has a 深度 selector. Article checks accept `mode` on `POST /api/articles/{id}/check`; **no mode keeps the article page's measured behaviour (`quick`, one round)** — a 3-claim Deep batch is ~15 k tokens, about two minutes of Groq free-tier TPM.

**Article cancel:** `POST /api/articles/{id}/cancel` (409 when nothing is running). Every claim worker stops starting searches, fetches and model calls; an answer already on the wire is discarded; claims finished before the cancel keep their verdict, the rest stay unfinished (`can_continue`), and the snapshot shows `cancelled: true`. The article page has a 取消核查 button and a 深度 selector.

### 1.8 Article-claim follow-ups, page-cache TTL, article report (Slice 15; `web/check_server.py`, `web/articles.py`, `web/article_report.py`)

* **Follow-ups on article claims.** `ArticleBook.claim_record` returns a copy of a checked claim's saved record (refused while the article runs, or for a claim that was never selected). `App._article_parent` stores that copy as a hidden run (`kind: article_claim`, `done`, meta `{article_id, candidate_id, pipeline_id, record_sha}`) and reuses it while the record is unchanged; `App.followup` then runs unchanged with that run as `parent_run_id`. So an article follow-up is the Slice 12 follow-up (§1.6) — same reuse rows, cancel token, SSE events, export — with no second implementation. `GET /api/articles/{id}` adds `claims[i].followups` (small summaries; full run at `/api/jobs/{id}`); a follow-up whose parent is not the claim's current parent is `stale`. Ownership: the route is under `/api/articles/{id}` (article owner) and the created run is adopted by the caller; `upload_id` must be the caller's.
* **Upload as evidence.** As §1.6 `upload_evidence`; additionally the article's own `source_document_id` gets a notice that the document is the article, not corroboration.
* **Page-cache TTL.** `acquire_url._cached_page`: with `FACTTHREAD_PAGE_CACHE_TTL_HOURS` set, a copy whose own `fetched_at` is older (or missing/unreadable) is read again under the per-file lock; only a successful read replaces the file (atomic), a failed one leaves it. No TTL (default for libraries, evaluation, CLIs) = old behaviour. The server sets 24 h unless the variable is present (`0`/`off` disables). Expiry only governs reuse; `purge_expired_pages` is the only deletion and spares every copy a saved run or article references. Challenge follow-ups on an expired page therefore re-read it, and their reuse rows say `refetched`.
* **Report.** `article_report.build(view)` derives header, per-claim rows and caveats from the article snapshot; `overall_score` is `null` by design. Fetch provenance (`source_fetch`: fetched_at, final URL, page `sha256`, text `sha256`, paywall signals) is recorded by `App.fetch_article` keyed by the digest of the extracted text and attached to an article only when the submitted text has exactly that digest, so pasted or edited text never claims a fetch.

---

## 2. Mapping runtime roles (Spec §6) to modules

| Spec role | Today | Gap / target module |
|---|---|---|
| Orchestrator | `App._run`, `ArticleBook._check`, `search_evidence.investigate` (sequential per claim; cooldown/resume on 429; checkpoints) | DAG with budgets, cancellation and per-claim parallelism with concurrency limits → `pipeline/orchestrator.py` |
| Ingestion | `article_text.py` (HTML), `safe_fetch.py` | PDF/OCR/image ingestion with provenance and explicit parse failures → `pipeline/ingest/` |
| Claim extractor | `extract_claims.py` (exact spans, fidelity rules) | attribution/qualifier/temporal fields; compound-claim policy |
| Coverage auditor | `uncovered_sentences` diagnostic (approximate; not a recall metric) | independent second pass over segments |
| Query planner | query construction in `search_evidence.py` (claim context kept) | entity/time-aware, neutral + adversarial queries |
| Supporting evidence agent | `search_evidence` + `acquire_url` (named sources first) | BM25+RRF passage ranking (PLAN slice 5) |
| Skeptic agent | **none** | blind counter-retrieval arm (PLAN slice 6) |
| Provenance agent | `pipeline/provenance.py` (canonical URL, shingles, wire bylines, according-to, same-publisher overlap); card `provenance` + independence; verdict hook off by default | optional MiniCheck-style lineage later; no new deps |
| Reliability agent | `claim_card.reliability` rubric + `config/source_tiers.yaml` | publish dates, methodology flags |
| Adjudicator | `judge_evidence.py` (single LLM call + repair) + `verdicts.assess` | evidence-ID-grounded adjudication over audited evidence; disagreement → targeted retrieval, not majority vote |
| Citation auditor | exact-quote/offset check in `judge_evidence` (layer 1); layer 2 v1 `citation_audit.py` (lexical anchors, behind `FACTTHREAD_CITATION_AUDIT_L2`, rule R10) | NLI/MiniCheck comparator only if it beats the lexical baseline on a labelled entailment set; fabricated-URL blocking audited on all verdicts |
| Report composer | `claim_card.build_card` (no new facts) | report header (claims detected/checked/skipped/failed), Markdown export |

Runtime roles are task roles inside one process today; "multi-agent" is a hypothesis to be measured against the single-agent baseline (Spec §6, §10), not a given. Development used separate research and engineering workstreams; those were not independent runtime agents.

---

## 3. Target architecture (adapted to the existing stack)

Keep Python stdlib + the current modules; add only what a slice needs.

```text
Input (text | URL | PDF | image) ─▶ ingest ─▶ Document(content_hash, segments, parse_status)
   ─▶ extract ─▶ coverage audit ─▶ prioritise ─▶ per-claim DAG (bounded concurrency, budgets, cancel)
        ├─ query plan ─▶ support retrieval ─┐          (neither arm sees the other's verdict)
        └─ query plan ─▶ skeptic retrieval ─┤
                                           ▼
        dedupe + provenance clusters ─▶ passage ranking (BM25 ⊕ current scorer, RRF)
        ─▶ stance + reliability ─▶ adjudicate ─▶ citation audit (L1 verbatim, L2 entailment)
        ─▶ Verdict(label, evidence_ids, rationale, uncertainty, audit_status, as_of, version) ─▶ ClaimCard ─▶ report
   Conversation/Message/VerificationRun/AgentTrace persisted server-side (SQLite, stdlib) — SSE for progress
```

* **Persistence:** artifacts keyed by immutable id + content hash + analysis version (already true for pages and articles). When server-side conversations are needed, use stdlib `sqlite3` (single file, no service); PostgreSQL/Redis/pgvector from Spec §5 are *not* adopted — no workload requires them (documented decision).
* **Progress:** replace polling with SSE (`GET /api/runs/<id>/events`) once runs are unified; polling is correct but chatty.
* **Endpoints:** Spec §8's `POST /runs`, `GET /runs/{id}`, `/events`, `/cancel`, `/claims/{id}/reverify`, `/conversations`, `/export` map onto today's `/api/jobs`, `/api/articles` family; introduce `/api/runs` as a facade when the second input type (PDF) lands, not before.
* **Libraries decided in `research.md` §6 / `skill_registry.md`:** adopt `pypdf` (BSD-3), `pdfplumber`/`pdfminer.six` (MIT), optional `tesseract` subprocess, `bm25s` (MIT); reject PyMuPDF (AGPL). None is installed yet; each is added in the slice that needs it, pinned, with a fallback that reports "not supported" rather than guessing.
* **Models:** one provider configured (Groq free tier). Provider adapters stay behind `scripts/llm_client.py`; a Grok/OpenAI adapter would be added only with explicit authorization (no paid switch).

---

## 4. Data contracts (Spec §8)

Versioned JSON Schemas in `config/schemas/`:

* `claim_card.v1.json` (`factthread.claim_card/1`) — **enforced**: `tests/test_verdicts_and_cards.py` and `tests/test_chat_page.py` validate every generated card with `tests/schema_lite.py` (a stdlib subset validator; `jsonschema` is not installed). It embeds the `assessment` ( = Spec `Verdict`) schema.
* `contracts.v1.json` (`factthread.contracts/1`) — target shapes for Document, Claim, Source, Evidence, Verdict, Conversation, Message, VerificationRun, AgentTrace, UserFeedback. Each has an `implemented_as` field (implemented / partial / browser-only / todo). These are **not** enforced yet, and the file says so.
* Existing: `config/schemas/assessment_response.json`, `evidence_given_input.json` (evidence-given slice), `config/claim.schema.json` (legacy).

Versioning rule: breaking change → new file `*.v2.json` + new `schema` const; the card carries its schema id, the assessment carries `taxonomy_version`, records carry `pipeline_version` and article extraction carries `extraction_fingerprint`.

---

## 5. Security, privacy and quality (Spec §9)

### 5.1 URL fetching / SSRF (implemented: `pipeline/safe_fetch.py`, `tests/test_safe_fetch.py`)

Applied to **every** page the current server fetches: user article URLs (`article_text`) and evidence pages (`acquire_url.fetch_page`, which `search_evidence` uses).

| Control | Implementation |
|---|---|
| Scheme allowlist | `http`, `https` only; `file:`, `ftp:`, `gopher:`, `javascript:`, scheme-relative URLs refused |
| Ports | 80, 443, 8080, 8443 only |
| Credentials in URL | refused |
| Private networks | host resolved by us; **every** returned address must be globally routable (rejects loopback, RFC1918, link-local incl. `169.254.169.254`, CGNAT, multicast, reserved, unspecified, IPv4-mapped/6to4 of those). Decimal/hex/short IPv4 spellings are caught because the check runs on the resolved address |
| DNS rebinding | the validated address is pinned with `curl --resolve host:port:ip`, so a second DNS answer cannot redirect the connection |
| Redirects | curl never follows redirects (`-L` not used, `--proto-redir =http,https`); this module follows ≤5 hops and re-validates each hop |
| Time / size | `--max-time` 30 s per hop; body streamed and cut at 5 MB (marked `truncated`); article text further capped at 12,000 chars at a paragraph boundary |
| Failure handling | refusals and errors are returned as statuses (`blocked: …`), never raised, never turned into a verdict |

Verified offline with faked DNS/curl (21+ cases) and live against `example.com`, `iana.org` (real redirect), `127.0.0.1`, `localhost`. **Known limits:** (a) fixed in Slice 14: curl runs with `-q`, `--noproxy '*'` and no proxy variables, so a configured proxy can no longer bypass the pin (egress through a proxy is therefore unsupported); (b) no `robots.txt` handling and no content-type allowlist yet; (c) the legacy path below.

### 5.2 Third-party reader fallback (`r.jina.ai`) — verified isolated

`pipeline/fetch_article.py` still defines `JINA_PREFIX = "https://r.jina.ai/"` and, when a direct GET fails, sends the user's URL to that third-party service. **It is reachable only from the legacy `web/server.py` (port 8000 demo).** The current path (`check_server.py` → `article_text.py` / `acquire_url.py` / `safe_fetch.py`) never imports it, contains no reference to it, and issues requests only to the validated target; `tests/test_safe_fetch.py::NoThirdPartyReaderTests` asserts both. The legacy fetcher received only a pre-check (`safe_fetch.validate_url`); its `requests.get(..., allow_redirects=True)` still follows redirects without per-hop validation, and the Jina fallback is a privacy leak for private URLs. **Recommendation:** do not run the legacy server on untrusted input; remove the fallback when the legacy demo is retired (PLAN, hardening slice).

### 5.3 Other controls — status

| Control | Status |
|---|---|
| Secrets | keys only in gitignored `.env`/process env, read server-side; cards contain no provider fields (a test greps the serialized card for key-like strings); `_safe_error` redacts key-like text. `.env.example` has placeholders only |
| Prompt injection | judge prompt treats evidence as data; output is schema-validated and quotes are checked against stored text; page text cannot trigger actions. Dedicated adversarial fixtures: **in progress** (PLAN slice 10; `data/dev/eval/injection_fixtures.json`, `pipeline/injection.py`) |
| XSS | chat page uses `textContent` only; links limited to `http(s)`; `rel="noopener noreferrer"` |
| File upload / PDF / image parsing | **implemented (Slice 11, `pipeline/ingest_document.py`)**: magic-byte type check (filename/MIME ignored), 10 MB / 50-page / 40 MP caps, parsing in a child process with CPU, memory, file-size and time limits plus macOS `sandbox-exec` (no network, writes only to a scratch dir), encrypted/malformed/bomb-like input fails closed with a visible reason, no script execution (pypdf text extraction and pypdfium2 rasterisation only), OCR through a local binary under a 60 s timeout, uploaded binary not retained, at most 2 concurrent parses. Page provenance and OCR marking: PLAN.md Slice 11 |
| Privacy | the server binds to 127.0.0.1; history in gitignored `data/web/` (SQLite) and the browser; retrieval queries go to DuckDuckGo and passages to the model provider — stated in the README. Deletion: per object (Slice 12) and bulk retention `--purge-older-than-days` / `FACTTHREAD_RETENTION_DAYS` (Slice 14, `docs/deployment.md` §4) |
| Rate limits / auth | **Slice 14 (`web/security.py`)**: optional bearer-token auth (`FACTTHREAD_AUTH=token`, sha256-hashed tokens) with per-object ownership (`owners` table; other users' objects are 404; no cross-user reuse); token-bucket rate limit on work-starting POSTs (default 30/min, 429 + `Retry-After`) |
| Browser-to-localhost attacks | **Slice 14**: `Host` allowlist (421; DNS rebinding), same-origin check on POST/DELETE (403), JSON-only POST bodies (415), path-ID pattern, security headers + CSP on HTML |
| Errors and logs | **Slice 14**: unexpected exceptions → generic 500; access line per request (no query/body) and exception traces through `security.redact` (key-like strings removed) |
| Accessibility | **Slice 14**: axe-core 4.10.2 WCAG 2.1 A/AA audit, 0 violations on /chat, /article, /check (light + dark, initial state only); `docs/deployment.md` §6 |
| Image authenticity | out of scope; OCR/visible-text checking does not establish manipulation. The upload response and the article page state this for every image upload |

---

## 6. Decisions worth knowing

1. **Stay on the stdlib stack** (no Next.js/FastAPI/Postgres/Redis) — allowed by Spec §5 ("prefer current repo stack"); revisit only when a measured need appears.
2. **Reserved labels are not heuristically inferred.** `misleading`, `outdated`, `partially_supported` stay unproduced until a judge change is evaluated; inventing them from keywords would violate "no forced verdicts".
3. **A failed search is never a label** (R9); a finished empty search is `insufficient_evidence` (R8) with the reason kept.
4. **Reliability is a transparent rubric**, not a score; `high` is assigned only with a high-authority source *and* a passed audit.
5. **Prompts were not touched** in this slice; every new behaviour is deterministic code over saved fields, so existing baselines and the judge/extraction evaluations remain comparable.
