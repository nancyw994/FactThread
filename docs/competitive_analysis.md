# FactThread — Competitive / Landscape Analysis

Access date for all pages: **2026-11-19**. Analyst: Competitive Analyst workstream (single subagent). Bounded, not exhaustive. No user interviews or hands-on product trials were done: I read each vendor's own pages (or, where marked, a search-engine excerpt of them). Marketing pages describe *claimed* features; absence of a feature on a page I read is **not** evidence the product lacks it.

Legend: **[V]** page fetched and read this session · **[S]** search-engine excerpt only (page not fetchable by my tools) · **[P]** peer-reviewed/paper source · "n/s" = not stated on the pages I read · vendor numbers are vendor-reported and unaudited.

## 1. Products reviewed (what each actually offers, per its own page)

### 1.1 Google Fact Check Explorer / Fact Check Tools
* Pages: https://toolbox.google.com/factcheck/explorer [V], https://toolbox.google.com/factcheck/about [V], API https://developers.google.com/fact-check/tools/api [V], Search Central notice https://developers.google.com/search/blog/2025/06/simplifying-search-results [V].
* What it is: a *search engine over published fact-checks* (ClaimReview markup by fact-checking organisations), not a verifier. Search by keywords/topics/full quotes; restrict to a publisher; see the matching claim and the publisher's rating. Google states it "does not endorse or create any of these fact checks". Image search (by URL or upload) exists as an "image context" **beta** limited to approved testers. The *Claim Search API* returns the same results and needs an API key; use is subject to Google API ToS. [V]
* Notable change [V]: Google's June 12 2025 blog lists **Claim Review** among structured-data types phased out of *Search results* (display), with Search Console support removed from 2025-09-09; the post says use of these types outside Google Search is not affected. The About page still documents Explorer and the markup tool. (Whether Explorer's corpus coverage changed after this is **not verified**.)
* Implication: valuable as a **prior-fact-check lookup** (has anyone already checked this exact claim?); useless for claims no publisher has checked (most claims in an arbitrary article).

### 1.2 ClaimBuster (UT Arlington IDIR Lab)
* Pages: https://idir.uta.edu/claimbuster/ [V]; paper (KDD 2017) read via https://ranger.uta.edu/~cli/pubs/2017/claimbuster-kdd17-hassan.pdf [P].
* Offers [V]: claim-spotting model (check-worthiness), **free API key**, "Fact-Check Your Own Text", US political debates, live event coverage, open-sourced model training code, Docker image, dataset. Primarily for journalists. The page does not describe retrieval of evidence or verdicts; the paper reports 72% precision / 67% recall for check-worthy sentences and precision@100 = 0.96. [P]
* Implication: a ranking signal for "which claims first", not a verifier. FactThread could use it as a *comparison baseline* for check-worthiness only.

### 1.3 Full Fact AI
* Pages: https://fullfact.ai/ [V], https://fullfact.ai/product/ [V], Nieman Lab (by Full Fact's editor, 2026-06-25) https://www.niemanlab.org/2026/06/full-fact-is-battling-ai-generated-elections-content-with-ai-tools-of-its-own/ [V].
* Offers [V]: monitors text, video, audio, social media; **automatic claim detection** ranked by "SIFT score"; **SIFT analysis** = AI-generated verdict on accuracy, **harm score out of 100**, factors (misleading, believable, actionable, consequential), claim interpretations, source-linked corrections and key facts; **claim matching** against tracked/previously fact-checked claims with alerts; live transcription of broadcasts with inline highlighted claims; Slack integration; claim-type filters (quantity, correlation, opinion, prediction, voting…). Languages: English, French, Arabic (site). Used by "over 45 organisations in 30 countries" (site) / "over 40 … three languages … 30 countries" and ≈ a third of a million sentences per weekday (Nieman). Full Fact reports scanning 16,514 images/videos for SynthID watermarks and finding 136 with apparent watermarks during one election period. [V, vendor-reported]
* Access model: tools for fact-checking organisations/newsrooms; no public self-serve claim checker on the pages I read. Human-in-the-loop emphasised.
* Implication: strongest reference for **claim detection + repeat-claim matching + workflow**. Not aimed at an individual reader pasting an article. Its numeric "harm score" and AI "verdict" differ from FactThread's no-numeric-score principle (Spec §7) — a design difference, not a quality ranking.

### 1.4 Consensus
* Page: https://consensus.app/home/about-us/ [V].
* Offers [V]: AI research workspace that searches (page says) 400M scholarly works; Research Agent, Library, Full Text Access, Citation Graph, MCP, API; free tier ("Free to use"). Vendor-reported usage: 10M+ researchers. Scholarly literature only; designed to answer research questions, not to adjudicate claims in news/articles. The pages I read do not describe a verdict taxonomy or counter-evidence guarantees.
* Implication: complement for **scientific claims** (a candidate retrieval source via API/MCP if licensed — not evaluated).

### 1.5 Elicit
* Page: https://elicit.com/ [V].
* Offers [V]: research reports "inspired by systematic reviews", systematic-review screening/data-extraction automation, Library, Routines (keep research current), Research Agent, API/MCP; **"sentence-level citations from the underlying sources"** claimed; "up to 1,000 relevant papers … 20,000 data points". Vendor claims such as "99.4% data extraction accuracy" appear in a customer case and "most accurate AI product for scientific research" — **vendor-reported, not verified**.
* Implication: shows the market expects sentence-level citation for AI-generated claims in science; FactThread's quote-span audit matches that bar for general news.

### 1.6 Perplexity
* Official help centre articles surfaced by search: https://www.perplexity.ai/help-center/en/articles/10352895-how-does-perplexity-work and https://www.perplexity.ai/help-center/en/articles/20260806-understanding-source-labels **[S]** (both blocked my fetchers: Cloudflare 403 / timeout).
* Per excerpt [S]: interprets the question, searches the web in real time, synthesises an answer with **numbered citations**; some domains carry "Government / Academic / Trusted" labels that describe the *website category, not the accuracy of a specific claim* (Perplexity's own caution).
* Independent evidence: Factcheck-Bench found Perplexity.ai "struggling to identify false claims" (P, arXiv 2311.09000, 2023 — dated).
* Implication: answer engine, not a claim-level auditor; no per-claim verdict/abstention structure seen in the excerpt.

### 1.7 ChatGPT search and Gemini
* ChatGPT search: https://openai.com/index/introducing-chatgpt-search/ [V, 2024-10-31 post; updated Feb 2025]: web search with **links to sources** (Sources button/sidebar), conversational follow-ups, search model "a fine-tuned version of GPT-4o"; uses third-party search providers and partner content. (Post describes the 2024 launch; current model may differ — not verified.)
* Gemini Apps: https://support.google.com/gemini/answer/14143489 [V] currently documents a **Sources button/side panel** with links and notes that not every response includes sources; a search excerpt [S] describes a "Double-check response" feature that highlights statements as supported/contradicted via Google Search — **I could not confirm this on the current page; treat as unverified.**
* Implication: general assistants offer source links and follow-up chat; none of the pages I read describe claim-by-claim cards, original-span mapping, retrieval-failure vs. no-counter-evidence states, or separate verdict states.

### 1.8 Originality.ai Fact & AI Hallucination Checker
* Page: https://originality.ai/automated-fact-checker [V].
* Offers [V]: paste/upload/URL/API input; goes through content **per sentence, fetches relevant URLs** and uses their content to verify; "Fact Check Score" with "Potentially True or False" per fact, explanation, **source links (URL, title, date)**, exportable citations (APA/MLA/Chicago/IEEE) and PDF bibliography; bulk scan; Chrome and MCP integrations. Vendor-reported accuracy **86.69%** vs GPT-5 86.67% on its own study — **not independently verified**; the page itself says to use it "as a fact checking aid and not … final source of truth" and says it is "steering clear of anything political".
* Implication: closest *commercial self-serve text* analogue (sentence-level, sources per fact). A single score/accuracy figure is what Spec §4/§7 tells FactThread not to emulate.

### 1.9 Loki (open-source) and OpenFactCheck
* Loki paper https://arxiv.org/abs/2410.01794 [P]; repo https://github.com/Libr-AI/OpenFactVerification (MIT, stale since 2024-10 [V]). Five-step pipeline (decompose → check-worthiness → queries → evidence → verify), UI, async, multilingual, multi-LLM, shows supporting/refuting snippets; human-centred design. Authors' own comparison table says Loki is the only surveyed system covering all seven listed aspects. [P, self-reported]
* OpenFactCheck: https://arxiv.org/abs/2405.05583; repo archived, GPL-3.0 [V].
* Implication: open reference for pipeline UX; not maintained.

### 1.10 Factiverse
* Pages: https://www.factiverse.ai/solutions/text [V], plus excerpt of API docs [S].
* Offers [V]: claim detection in text/audio/video at scale; verification "against your trusted sources" showing "what is corroborated, what is contested, and what rests on a single unreliable source"; **114 languages** (vendor-reported); B2B ("Book a demo"); positions itself against raw LLM use as "too slow and too costly" at volume.
* Implication: shows demand for **corroborated vs contested vs single-source** presentation and multilingual support, in an enterprise setting.

### 1.11 Logically
* Excerpts [S]: UKTN https://www.uktech.news/ai/ai-fact-checker-logically-sold-off-in-administration-deal-20250707 and Business Cloud — in July 2025 Logically entered administration; core technology/brand/assets acquired by Kreatur Ltd; "Logically Intelligence" continues as media-monitoring/credibility-assessment services. Not verified from the company site.
* Implication: a cautionary data point on the economics of enterprise fact-checking AI; not a feature source.

### 1.12 Community Notes (X)
* Open-source ranking docs https://github.com/twitter/communitynotes/blob/main/documentation/under-the-hood/ranking-notes.md [V via raw file]: crowd notes become "Helpful" only when raters with different viewpoint factors agree (note score ≥ 0.40; at least 5 ratings; "Not Helpful" needs ≥2 not-helpful ratings from each factor side). Apache-2.0.
* Implication: **agreement among independent perspectives** as a design principle; no per-claim evidence audit.

### 1.13 InVID-WeVerify verification plugin
* Repo https://github.com/AFP-Medialab/verification-plugin (MIT, v0.94, pushed 2026-11-17 [V]); features per search excerpts [S]: keyframe extraction from social videos, reverse image search across engines, magnifier, forensic filters.
* Implication: human toolkit for image/video provenance; FactThread should *link out* rather than claim to detect manipulation (Spec §9).

## 2. Feature matrix

Cells: ● claimed on the page(s) read · ◐ partial / different form · ○ not stated on pages read · — not applicable. Verified-ness: see §1 tags. This is a *reading of vendor claims*, not a hands-on evaluation.

| Capability (Spec ref) | Google Fact Check Explorer | ClaimBuster | Full Fact AI | Consensus | Elicit | Perplexity [S] | ChatGPT search / Gemini | Originality.ai fact check | Loki (OSS) | Factiverse | **FactThread today (repo skim)** |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Input: pasted text / article | ◐ keyword/quote search | ● own text | ● text, pasted blocks | ◐ question | ◐ question | ◐ question | ◐ chat | ● paste/URL/upload/API | ● | ● | ● article mode + single claim |
| Input: URL | ○ | ○ | ● (monitored sources) | — | — | ○ n/s | ○ n/s | ● import from URL | ○ | ○ | ● fetch-and-extract (commit 35c0688) |
| Input: PDF / scans | ○ | ○ | ○ | ◐ papers (corpus) | ◐ papers (corpus) | ○ n/s | ○ n/s | ◐ document upload (formats n/s) | ○ | ○ | ○ (planned) |
| Input: images | ◐ image search (beta) | ○ | ◐ SynthID scan (Full Fact blog) | — | — | ○ n/s | ○ n/s | ○ | ○ | ○ | ○ (planned) |
| Multilingual | ◐ (publisher fact-checks in many languages) | ○ | ◐ EN/FR/AR | ○ | ○ | ○ n/s | ○ n/s | ○ n/s (FAQ asks, answer not shown) | ● claimed | ● 114 langs (vendor) | ○ English MVP |
| Claim extraction / detection | — | ● check-worthy spotting | ● | — | ◐ data extraction from papers | — | — | ● per sentence | ● decomposer | ● | ● with exact source spans + normalization-fidelity rules |
| Check-worthiness / "not verifiable" handling | — | ● | ● claim types (opinion, prediction…) | — | — | — | — | ◐ opinions not checkable | ● | ● | ◐ opinion/prediction typed; unchecked claims labelled |
| Retrieves new live evidence for a claim | ○ (lookup of existing fact-checks) | ○ n/s | ◐ generates "source-linked corrections" | ● scholarly | ● scholarly | ● web | ● web | ● fetches URLs | ● web | ● trusted sources | ● ddgs + page fetch + passage selection |
| Prior-fact-check matching | ● core | ○ | ● core | — | — | ○ | ○ | ○ | ○ | ◐ claim search endpoint [S] | ○ |
| Cites source URL + passage | ◐ link to article | — | ◐ | ● | ● sentence-level | ◐ numbered citations | ◐ source links | ● URL/title/date | ● snippets | ● | ● exact quote must match stored text |
| Counter-evidence search distinct from support | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ◐ supporting/refuting snippets | ◐ supports/disputes | ○ (not yet) |
| Explicit verdict taxonomy beyond true/false | ● publisher ratings vary | — | ◐ accuracy verdict + harm score | — | — | ○ | ○ | ◐ potentially true/false | ◐ support/refute/irrelevant | ◐ supported/disputed/no coverage | ◐ 3-way now; 8 planned |
| Numeric score shown to user | ○ | ● check-worthiness score | ● harm score /100 | ○ | ○ | ○ | ○ | ● Fact Check Score | ○ | ○ | ○ (by design) |
| Source reliability rubric | ○ | ○ | ○ n/s | ◐ | ◐ "how do you rank sources" (FAQ, answer not shown) | ◐ domain labels (not claim accuracy) | ○ | ○ | ○ | ◐ trusted-source configuration | ◐ source tiers config (repo `config/source_tiers.yaml`) |
| Source independence / provenance | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ○ | ◐ "single unreliable source" flag | ◐ `independent_refs` rule; no clustering |
| Follow-up conversation | ○ | ○ | ○ | ◐ | ◐ | ● | ● | ○ | ○ | ○ | ○ (planned) |
| Original-text highlighting | ○ | ○ | ● inline in transcripts | — | — | ○ | ◐ Gemini highlights per [S] | ◐ flags statements | ● shows original + decomposed | ○ | ● source spans in article mode |
| Open source / self-host | ○ (API key) | ◐ model code open | ○ | ○ | ○ | ○ | ○ | ○ | ● MIT | ○ | ● (own repo) |
| Free self-serve | ● | ● API key | ○ (orgs) | ● free tier | ○ n/s (plans) | n/s | n/s | ◐ free trial box, then paid plans | ● | ○ demo | ● local |
| Audience | journalists/researchers | journalists | fact-checkers/newsrooms | researchers | researchers | general | general | writers/editors | general/journalists | enterprise | individual readers/students |

## 3. Gaps — what FactThread might fill, and what it may *not* claim

**No novelty is claimed.** The items below are *candidate differentiators* that follow from the Spec and are plausible given the pages I read; each needs user testing and a literature check before being described as unique. Several partial analogues exist (noted).

1. **Claim-level audit trail for ordinary readers (free, local, self-serve).** The strongest checkers I found are either B2B (Full Fact AI, Factiverse, Logically) or enterprise-priced/closed (Originality.ai fact checker is paid), or lookups of existing fact-checks (Google). Loki is the open analogue but unmaintained since 2024-10. *Gap = accessible + maintained + open.* Risk: free-tier limits (Groq 8000 TPM) bound throughput.
2. **Exact-quote citation validity as a hard gate.** Others show source links (Perplexity, ChatGPT, Gemini [S/V]) or URL+title+date (Originality); Elicit claims sentence-level citations (science). I found no page that states a *verbatim-quote-must-match-fetched-text* rule with explicit "citation blocked" outcomes. Caution: absence on marketing pages ≠ absence in product.
3. **Separate states for "search failed", "no counter-evidence found", "unchecked", "not verifiable", and verdicts (Spec §4 Q4, §7).** Not seen on the pages read; Loki and Factiverse show support/refute lists but do not state this separation. Plausible differentiator; verify by hands-on trials before asserting.
4. **Independence-aware evidence (syndication clustering).** Factiverse mentions flagging "rests on a single unreliable source" (vendor-reported), and community SKILL.md files stress independence; no product page I read describes lineage clustering. Partial analogue exists.
5. **Fidelity of extraction (hedges, attribution, quotes) with exact source spans.** Full Fact AI highlights claims inline in transcripts; Loki shows original and decomposed claims; Gemini reportedly highlights statements [S]. FactThread's differentiator is *measured* fidelity rules (hedge preservation, dangling-pronoun gaps) on a frozen baseline — a quality claim to prove with evaluation, not a feature nobody has.
6. **No numeric truth/harm score; qualitative uncertainty types (extraction/retrieval/source/inference/temporal).** Others show numbers (ClaimBuster score, Full Fact harm/100, Originality "Fact Check Score", Originality's 86.69% study). This is a deliberate *stance*; whether users prefer it is untested.
7. **Follow-up challenge loop on a claim card** (challenge verdict, find primary source, recheck as of date). General assistants offer chat follow-ups (ChatGPT, Gemini, Perplexity [V/S]); I found no structured claim-card recheck workflow on pages read.
8. **Multimodal inputs with honest limits (OCR text ≠ authenticity).** Fact Check Explorer's image search is limited to beta testers [V]; InVID-WeVerify is a human toolkit [S]; Full Fact's SynthID scan is an internal workflow [V]. FactThread should not promise manipulation detection (Spec §9); a *clear failure/limits message* is the realistic edge.

**What FactThread should integrate rather than reinvent**
* Google Fact Check Claim Search API as a **prior-fact-check retrieval source** (needs an API key; label as secondary evidence — it is a publisher's verdict, not primary evidence).
* Full Fact-style **claim typing** (quantity, correlation, opinion, prediction, voting) for filtering/ranking and a repeat-claim index over the user's own history.
* Community Notes-style principle: weigh agreement across **independent** sources.
* Link-outs: InVID-WeVerify and reverse-image tools for image provenance.

**Where competitors are clearly ahead (be honest in positioning)**
* Scale and monitoring (Full Fact AI, Factiverse), languages (Factiverse's 114 vendor-reported), scholarly corpora (Consensus 400M works, Elicit), live web breadth and UX polish (ChatGPT, Gemini, Perplexity). FactThread should not compete on those.

## 4. Caveats
* Perplexity and OpenAI help pages blocked my fetchers; OpenAI's launch post and Gemini's sources page were readable. Gemini "Double-check response" is **unconfirmed** on the current official page.
* Pricing, quotas, accuracy and user counts are vendor-reported and unverified; none were tested hands-on.
* Missing from the review (not searched): Snopes/PolitiFact/Reuters tooling, Meedan Check, Hive/Sensity AI-image detectors, NewsGuard, Ground News, Bing/Copilot answers, Grok on X.
* No user research was done; "gaps" are hypotheses to validate with the interviews Spec §11 recommends.

## Appendix — URL verification (2026-11-19)
Every URL cited in `research.md`, `skill_registry.md`, `competitive_analysis.md` was requested with `curl -L` (log: `url_check.tsv`). All returned HTTP 200 except: `doi.org`/`dl.acm.org` links (403 — publisher bot-block; the ClaimBuster paper text was read from the author-hosted PDF, the SIGIR paper only via a search excerpt); `openai.com` (403 to curl, but the page was read via a separate fetch tool); `perplexity.ai` help pages (403 to curl, timeout to the fetch tool → marked [S]); `idir.uta.edu/claimbuster/` (302 to `idir.claimbuster.org`, read via the fetch tool). A 200 means the URL resolves, not that I read every page in full.
