"""Paste one article, extract candidate claims, then check up to three of them.

The single-claim page is unchanged. OpenRouter and paid models stay off.
A changed article drops the previous extraction. A changed claim does not
reuse the previous judgment. Completed claims are not run again.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import traceback
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import cancellation
import claim_intelligence
import claim_understanding
import claim_understanding_exp
import claim_understanding_verify
import extract_claims
import ingest_document
import integrated_product  # (FACTTHREAD_UI_INTEGRATED_VERIFICATION, default off) t245u: article claims too
import orchestrator
import product_search  # (FACTTHREAD_SEARCH_PROVIDER, default: the shipped search)
import search_evidence
import security

ROOT = Path(__file__).resolve().parents[1]
PROMPT = ROOT / "config" / "prompts" / "extract_claims.md"
# Experimental Structured Claim Understanding addendum (FACTTHREAD_CLAIM_UNDERSTANDING_SEMANTIC with
# FACTTHREAD_CLAIM_UNDERSTANDING): appended to the default prompt only then; the default prompt file is untouched.
SEMANTIC_PROMPT_ADDENDUM = ROOT / "config" / "prompts" / "claim_understanding_semantic_exp1.md"
SEMANTIC_PROMPT_VERSION = "article-claims-v3+claim-understanding-semantic-exp1"
MAX_SELECT = 3
ARTICLE_DEFAULT_MODE = "quick"
MAX_ARTICLE = 12_000
VERDICTS = search_evidence.VERDICTS
FINISHED = frozenset({"completed", "failed", "validation_failed"})
TYPE_LABELS = {
    "checkable_fact": "可核查事实",
    "opinion": "观点",
    "prediction": "预测",
    "intention": "意图",
    "needs_context": "缺少上下文",
}
EXTRACTION_RESPONSE_FORMAT = {"type": "json_object"}
ARTICLE_MODEL = os.environ.get("FACTTHREAD_ARTICLE_MODEL", "openai/gpt-oss-120b").strip()
EXTRACTION_CODE_VERSION = "article-extraction-5"
PROMPT_VERSION = "article-claims-v3"


def _configured_output_limit() -> int:
    raw = os.environ.get("FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS", "4096").strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError("FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS must be a positive integer") from exc
    if value <= 0:
        raise RuntimeError("FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS must be a positive integer")
    return value


EXTRACTION_MAX_COMPLETION_TOKENS = _configured_output_limit()
# Cerebras gpt-oss-120b documents low / medium (default) / high; "none" is not supported.
REASONING_EFFORTS = ("low", "medium", "high")


def _configured_reasoning_effort() -> str | None:
    """FACTTHREAD_ARTICLE_REASONING_EFFORT for Article/PDF extraction only. Unset or empty: None (the parameter is
    not sent; the provider default applies). Any other value than low / medium / high is refused (fail closed),
    so a typo can never run the default while the record claims another setting."""
    raw = os.environ.get("FACTTHREAD_ARTICLE_REASONING_EFFORT", "").strip().lower()
    if not raw:
        return None
    if raw not in REASONING_EFFORTS:
        raise RuntimeError("FACTTHREAD_ARTICLE_REASONING_EFFORT must be low, medium or high (or unset)")
    return raw


EXTRACTION_REASONING_EFFORT = _configured_reasoning_effort()


def extraction_prompt() -> str:
    """The extraction instructions. Default: the article-claims-v3 file exactly as before. Experimental semantic
    generation on: the same text plus the addendum, in the same single request (no extra call)."""
    base = PROMPT.read_text(encoding="utf-8")
    if claim_understanding_exp.required_enabled():   # Arm B (default off): required semantic output, same request
        return base.rstrip("\n") + "\n\n" + claim_understanding_exp.required_addendum()
    if not claim_understanding.semantic_generation_enabled():
        return base
    return base.rstrip("\n") + "\n\n" + SEMANTIC_PROMPT_ADDENDUM.read_text(encoding="utf-8")


def provider_extract(text: str, repair_errors: list[str] | None) -> dict[str, Any]:
    """Extract with the explicitly configured model, keeping paid routes off."""
    import sys

    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import llm_client

    llm_client.configure_providers(allow_openrouter_fallback=False, allow_paid=False)
    import injection
    user = injection.wrap_user({"article": text}, kind="article")
    if repair_errors:
        user += (
            "\n\nThe previous reply was not accepted. Repair instructions (trusted, not article text):\n"
            + json.dumps(repair_errors, ensure_ascii=False)
        )
    purpose = "extraction_repair" if repair_errors else "extraction"
    try:
        with cancellation.labels(purpose=purpose):   # ledger: reserved / actual tokens and settlement basis, by purpose
            result = llm_client.ask_llm_usage(
                {"instructions": extraction_prompt()}, user,
                model=ARTICLE_MODEL,
                response_format=EXTRACTION_RESPONSE_FORMAT,
                max_completion_tokens=EXTRACTION_MAX_COMPLETION_TOKENS,
                include_reasoning=True,
                reasoning_effort=EXTRACTION_REASONING_EFFORT,
            )
    except Exception as exc:  # noqa: BLE001 — only the wording of a local budget refusal changes; others re-raise
        budget = _local_budget_exhaustion(exc)
        if budget is None:
            raise
        return {"claims": [], "status": "request_failed", "budget_exhausted": budget,
                "error": ("本地累计预算已用尽（budget_exhausted，"
                          f"{'tokens' if budget.get('kind') == 'tokens' else 'requests'}: {budget.get('detail') or ''}）："
                          "请求没有发送给模型提供方。这不是提供方的速率限制（429）。")}
    return _provider_outcome(result, purpose)


def provider_batched_understanding(text: str, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Arm C (FACTTHREAD_SCU_EXP_BATCHED_UNDERSTANDING, default off): ONE request structuring already validated
    candidates. Same model, response format, completion cap and reasoning setting as extraction. Nothing in the
    product calls it; a private experiment runner does, on stored candidates. Off: refused before any request."""
    if not claim_understanding_exp.batched_enabled():
        raise RuntimeError(f"{claim_understanding_exp.BATCHED_ENV} is off; no batched understanding request is made")
    import sys

    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import llm_client

    llm_client.configure_providers(allow_openrouter_fallback=False, allow_paid=False)
    payload = claim_understanding_exp.batched_input(text, candidates)
    system = claim_understanding_exp.batched_prompt()
    user = claim_understanding_exp.batched_user(payload)
    outcome: dict[str, Any]
    try:
        with cancellation.labels(purpose="claim_understanding_batched"):
            result = llm_client.ask_llm_usage(
                {"instructions": system}, user, model=ARTICLE_MODEL, response_format=EXTRACTION_RESPONSE_FORMAT,
                max_completion_tokens=EXTRACTION_MAX_COMPLETION_TOKENS, include_reasoning=True,
                reasoning_effort=EXTRACTION_REASONING_EFFORT)
        outcome = {"content": result.get("content"), "finish_reason": result.get("finish_reason"),
                   "content_source": result.get("content_source", "content"),
                   "provider_call": _provider_call(result, "claim_understanding_batched")}
    except Exception as exc:  # noqa: BLE001 — recorded as request_failed; never retried, never a second request
        outcome = {"status": "request_failed", "error": _safe_error(exc)}
    return {"payload": payload, "outcome": outcome,
            "understanding": claim_understanding_exp.understand_batched(text, candidates, payload, outcome)}


def provider_verification_understanding(text: str, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Arm C architecture with the revised Verification-Oriented task (FACTTHREAD_SCU_EXP_VERIFICATION_UNITS,
    default off): ONE request over already validated candidates, sent with their missing_context notes. Same model,
    response format, completion cap and reasoning setting as extraction. Nothing in the product calls it. Off:
    refused before any request. Never retried; a failure is recorded as request_failed."""
    if not claim_understanding_verify.enabled():
        raise RuntimeError(f"{claim_understanding_verify.VERIFY_ENV} is off; no verification understanding request is made")
    import sys

    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import llm_client

    llm_client.configure_providers(allow_openrouter_fallback=False, allow_paid=False)
    payload = claim_understanding_verify.build_input(text, candidates)
    system = claim_understanding_verify.prompt()
    user = claim_understanding_verify.user(payload)
    outcome: dict[str, Any]
    try:
        with cancellation.labels(purpose="claim_understanding_verification"):
            result = llm_client.ask_llm_usage(
                {"instructions": system}, user, model=ARTICLE_MODEL, response_format=EXTRACTION_RESPONSE_FORMAT,
                max_completion_tokens=EXTRACTION_MAX_COMPLETION_TOKENS, include_reasoning=True,
                reasoning_effort=EXTRACTION_REASONING_EFFORT)
        outcome = {"content": result.get("content"), "finish_reason": result.get("finish_reason"),
                   "content_source": result.get("content_source", "content"),
                   "provider_call": _provider_call(result, "claim_understanding_verification")}
    except Exception as exc:  # noqa: BLE001 — recorded as request_failed; never retried, never a second request
        outcome = {"status": "request_failed", "error": _safe_error(exc)}
    return {"payload": payload, "outcome": outcome,
            "understanding": claim_understanding_verify.understand(text, candidates, payload, outcome)}


def _local_budget_exhaustion(exc: BaseException) -> dict[str, Any] | None:
    """The scheduler's own cumulative request/token budget refusal (nothing was sent), found on the error or its
    causes. A provider 429 or a persisted stop is not this and keeps its existing handling and wording."""
    seen = 0
    while exc is not None and seen < 5:
        marker = getattr(exc, "factthread_budget_exhausted", None)
        if isinstance(marker, dict) and marker.get("kind") in {"tokens", "requests"}:
            return dict(marker)
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return None


def _write_private(path: Path, text: str) -> None:
    """Write ``path`` atomically (temp file in the same folder, then os.replace) with mode 0600 for the new file and
    after the replacement, whatever the umask or the mode of a file it replaces."""
    import tempfile

    descriptor, temp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")   # created 0600
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _provider_outcome(result: dict[str, Any], purpose: str) -> dict[str, Any]:
    """Turn one provider reply into the extraction contract. Never starts a request."""
    finish_reason = result.get("finish_reason")
    call = _provider_call(result, purpose)
    if finish_reason == "length":
        usage = result.get("usage") or {}
        reasoning = _reasoning_tokens(usage)
        return {"claims": [], "status": "output_truncated", "finish_reason": finish_reason, "provider_call": call,
                "error": (f"extraction output truncated: finish_reason=length at max_completion_tokens="
                          f"{result.get('max_completion_tokens')} (completion_tokens={usage.get('completion_tokens')}, "
                          f"reasoning_tokens={reasoning}); the truncated reply is not used as an extraction")}
    if result.get("content_source", "content") != "content":
        return {"claims": [], "status": "empty_content", "finish_reason": finish_reason, "provider_call": call,
                "error": ("extraction reply has no answer content (content_source="
                          f"{result.get('content_source')}); reasoning text is not used as an extraction")}
    try:
        parsed = _parse_extract(result["content"], skip_semantic=claim_understanding.semantic_generation_enabled()
                                or claim_understanding_exp.required_enabled())
        parsed["finish_reason"] = finish_reason
        parsed["provider_call"] = call
        return parsed
    except extract_claims.ExtractionParseError as exc:
        return {"claims": [], "provider_parse_error": True, "error": str(exc), "finish_reason": finish_reason,
                "provider_call": call}


def _reasoning_tokens(usage: dict[str, Any]) -> Any:
    details = usage.get("completion_tokens_details") if isinstance(usage, dict) else None
    return details.get("reasoning_tokens") if isinstance(details, dict) else None


def provider_claim_intelligence(system: str, user: str, request: dict[str, Any]) -> dict[str, Any]:
    """Claim Intelligence planning request (FACTTHREAD_CLAIM_INTELLIGENCE=llm, default off). One request per tier
    batch, completion cap and reasoning effort chosen by claim complexity; no fallback route, no paid route, never
    retried. Refused when the flag is not llm."""
    if claim_intelligence.mode() != "llm":
        raise RuntimeError(f"{claim_intelligence.ENV} is not llm; no claim intelligence request is made")
    import sys

    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import llm_client

    llm_client.configure_providers(allow_openrouter_fallback=False, allow_paid=False)
    with cancellation.labels(purpose="claim_intelligence_plan"):
        result = llm_client.ask_llm_usage(
            {"instructions": system}, user, model=ARTICLE_MODEL, response_format=EXTRACTION_RESPONSE_FORMAT,
            max_completion_tokens=int(request["max_completion_tokens"]), reasoning_effort=request["reasoning_effort"])
    return {"content": result.get("content"), "finish_reason": result.get("finish_reason"),
            "provider_call": _provider_call(result, "claim_intelligence_plan")}


def _quote_span(text: str, candidate: dict[str, Any]) -> tuple[int, int] | None:
    ranges = candidate.get("source_ranges") or []
    if ranges and isinstance(ranges[0], (list, tuple)) and len(ranges[0]) == 2:
        start, end = int(ranges[0][0]), int(ranges[-1][1])
        if 0 <= start < end <= len(text):
            return start, end
    words = re.findall(r"\S+", candidate.get("source_quote") or "")
    if not words:
        return None
    m = re.search(r"\s+".join(map(re.escape, words[:25])), text)   # whitespace/line breaks may differ (PDF text)
    return (m.start(), m.end()) if m else None


def _passage_window(text: str, start: int, end: int, limit: int = 1200) -> tuple[int, int]:
    """The blank-line block around [start, end); a long block (or PDF text without blank lines) is cut to whole
    sentences around the quote."""
    a = max(text.rfind("\n\n", 0, start), -1) + 1
    b = text.find("\n\n", end)
    b = len(text) if b < 0 else b
    if b - a <= limit:
        return a, b
    room = max(0, (limit - (end - start)) // 2)
    lo, hi = max(a, start - room), min(b, end + room)
    k = max(text.rfind(". ", lo, start), text.rfind(".\n", lo, start))
    lo = k + 2 if k >= 0 else lo
    k = text.find(". ", end, hi)
    hi = k + 1 if k >= 0 else hi
    return lo, hi


def claim_intelligence_items(text: str, candidates: list[dict[str, Any]], document: dict[str, Any] | None = None,
                             title: str | None = None) -> list[dict[str, Any]]:
    """Each candidate's normalized claim plus the passage holding its source quote and the passage before it (the
    only context sent). The quote is located by its source range, else by its words across line breaks."""
    items = []
    for c in candidates:
        span = _quote_span(text or "", c)
        passages = []
        if span:
            a, b = _passage_window(text, *span)
            pa, pb = _passage_window(text, max(0, a - 2), max(0, a - 1), limit=600) if a > 1 else (0, 0)
            if pb > pa and text[pa:pb].strip():
                passages.append({"id": "P0", "text": re.sub(r"\s+", " ", text[pa:pb]).strip()[-600:]})
            passages.append({"id": "P1", "text": re.sub(r"\s+", " ", text[a:b]).strip()})
        items.append({"claim_id": c.get("id"), "claim": c.get("normalized_claim") or re.sub(r"\s+", " ", c.get("source_quote") or "").strip(),
                      "document": {"title": title or (document or {}).get("title"), "publisher": (document or {}).get("publisher"),
                                   "date": (document or {}).get("date")},
                      "passages": passages})
    return items


def _provider_call(result: dict[str, Any], purpose: str) -> dict[str, Any]:
    """Private diagnostic record of one extraction request (stored with the article, never shown on the page)."""
    attempts = result.get("attempts") or []
    ledger = (attempts[-1].get("scheduler") if attempts and isinstance(attempts[-1], dict) else None) or {}
    labels = cancellation.current_labels()
    usage = result.get("usage") or {}
    return {
        "purpose": purpose,
        "article_id": labels.get("article_id"),
        "run_id": labels.get("run_id"),
        "raw_output": result.get("content"),
        "content_source": result.get("content_source", "content"),
        "reasoning_text": result.get("reasoning_text"),
        "finish_reason": result.get("finish_reason"),
        "usage": usage,
        "reasoning_tokens": _reasoning_tokens(usage),
        "max_completion_tokens": result.get("max_completion_tokens"),
        "reasoning_effort_sent": result.get("reasoning_effort"),   # None: not sent (provider default)
        "model": result.get("model"),
        "provider": result.get("provider"),
        "http_status": result.get("http_status"),
        "elapsed_s": result.get("elapsed_s"),
        "ledger_request_id": ledger.get("request_id"),
        "ledger_status": ledger.get("status"),
        "ledger_tokens_charged": ledger.get("tokens_charged"),
    }


# Retain the old hook name for existing callers while making provider selection explicit.
groq_extract = provider_extract


def _parse_extract(raw: str, *, skip_semantic: bool = False) -> dict[str, Any]:
    """Find a complete claims object without treating malformed text as empty output.

    ``skip_semantic`` (experimental semantic generation only): a semantic block also has a "claims" list; it,
    and any object nested inside an already parsed one, is never taken for the extraction itself, even when the
    outer object is broken. Off: exactly the previous behaviour."""
    decoder = json.JSONDecoder()
    parsed: list[dict[str, Any]] = []
    covered_until = -1
    for index, char in enumerate(raw):
        if char != "{":
            continue
        if skip_semantic and index < covered_until:
            continue
        try:
            value, end = decoder.raw_decode(raw[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and isinstance(value.get("claims"), list):
            if skip_semantic and value.get("schema") in (claim_understanding.SEMANTIC_SCHEMA,
                                                         claim_understanding_exp.REQUIRED_SCHEMA):
                continue
            parsed.append(value)
            if skip_semantic:
                covered_until = index + end
    if parsed:
        return parsed[-1]
    raise extract_claims.ExtractionParseError("model response contains no complete JSON object with a claims list")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _extraction_fingerprint() -> str:
    config = {
        "prompt_sha256": hashlib.sha256(PROMPT.read_bytes()).hexdigest(),
        "prompt_version": PROMPT_VERSION,
        "model": ARTICLE_MODEL,
        "max_completion_tokens": EXTRACTION_MAX_COMPLETION_TOKENS,
        "response_format": EXTRACTION_RESPONSE_FORMAT,
        "code_version": EXTRACTION_CODE_VERSION,
    }
    if EXTRACTION_REASONING_EFFORT is not None:   # unset keeps the earlier fingerprint (same request as before)
        config["reasoning_effort"] = EXTRACTION_REASONING_EFFORT
    if claim_understanding.semantic_generation_enabled():   # experimental prompt: never reuses a default extraction
        config["semantic_prompt_version"] = SEMANTIC_PROMPT_VERSION
        config["semantic_addendum_sha256"] = hashlib.sha256(SEMANTIC_PROMPT_ADDENDUM.read_bytes()).hexdigest()
    if claim_understanding_exp.required_enabled():   # Arm B: never reuses a default or Arm A extraction
        config["required_prompt_version"] = claim_understanding_exp.REQUIRED_PROMPT_VERSION
        config["required_addendum_sha256"] = hashlib.sha256(
            claim_understanding_exp.REQUIRED_PROMPT_ADDENDUM.read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class ArticleBook:
    """In-memory articles. Tests pass extract, search, and judge hooks."""

    def __init__(
        self,
        *,
        view: Callable[..., dict[str, Any]],
        extract: Callable[[str, list[str] | None], Any] | None = None,
        search: Callable[..., Any] | None = None,
        getter: Callable[[str], dict[str, Any]] | None = None,
        complete: Callable[[str, str], str] | None = None,
        cache_dir: Path | None = None,
        articles_dir: Path | None = None,
        sleeper: Callable[[float], None] | None = None,
        rng: Callable[[], float] | None = None,
        documents: Callable[[str], dict[str, Any] | None] | None = None,
        fetch_lookup: Callable[[str], dict[str, Any] | None] | None = None,
        plan_complete: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.plan_complete = plan_complete or provider_claim_intelligence   # used only when FACTTHREAD_CLAIM_INTELLIGENCE=llm
        self.fetch_lookup = fetch_lookup
        self.documents = documents
        self.view = view
        self.extract_complete = extract or provider_extract
        self.search = search
        self.getter = getter
        self.complete = complete
        self.cache_dir = cache_dir
        self.articles_dir = articles_dir
        self.sleeper = sleeper
        self.rng = rng
        self.allow_paid = False
        self.allow_openrouter = False
        self.articles: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        # t245u: ``() -> (scoped_search_or_None, info)``; the server sets it to product_search.for_check on its App so
        # article claims use the same configured search provider (one shared adapter and ledger) as typed claims
        self.search_provider: Callable[[], tuple[Any, dict[str, Any]]] | None = None
        self._restore()

    def start_extract(
        self, text: str, article_source_url: Any = None, upload_id: Any = None,
        can_reuse: Callable[[str], bool] | None = None,
    ) -> dict[str, Any]:
        article_text = _article(text)
        document = None
        if upload_id:
            document = self.documents(str(upload_id)) if self.documents else None
            if not document or not document.get("ok"):
                raise ValueError("上传的文件已失效，请重新上传。")
            upload_id = str(upload_id)
        else:
            upload_id = None
        source_url = _source_url(article_source_url)
        digest = _sha(article_text)
        fingerprint = _extraction_fingerprint()
        with self.lock:
            existing = next(
                (
                    item
                    for item in self.articles.values()
                    if item["text_sha"] == digest
                    and _canonical_url(item.get("article_source_url")) == _canonical_url(source_url)
                    and item.get("source_document_id") == upload_id
                    and item["status"] in {"extracted", "done"}
                    and item.get("extraction_fingerprint") == fingerprint
                    and (can_reuse is None or can_reuse(item["id"]))
                ),
                None,
            )
        if existing:
            if existing.get("source_fetch") is None and self.fetch_lookup:
                with self.lock:
                    existing["source_fetch"] = self.fetch_lookup(digest)
            return self.snapshot(existing["id"])
        article_id = _id()
        article = {
            "id": article_id,
            "text": article_text,
            "text_sha": digest,
            "extraction_fingerprint": fingerprint,
            "article_source_url": source_url,
            "source_document_id": upload_id,
            "source_document": document,
            # Slice 15: read time and page fingerprint of the fetched web page, recorded by the server when
            # *it* fetched this exact text (a pasted or edited text has none).
            "source_fetch": (self.fetch_lookup(digest) if self.fetch_lookup else None),
            "status": "running",
            "phase": "extract",
            "error": None,
            "extraction_status": None,
            "extraction_diagnostics": [],
            "uncovered_sentences": [],
            "candidates": [],
            "selection": [],
            "records": {},
            "attempt_history": {},
        }
        import injection as _injection
        article["injection"] = _injection.scan(raw=article_text, visible=article_text)
        with self.lock:
            self.articles[article_id] = article
        self._save(article)
        threading.Thread(target=self._extract, args=(article,), daemon=True).start()
        return self.snapshot(article_id)

    def start_check(
        self,
        article_id: str,
        ids: Any,
        edits: Any,
        *,
        retry: bool = False,
        article_source_url: Any = None,
        mode: Any = None,
        verification_scope: str | None = None,
    ) -> dict[str, Any]:
        article = self._get(article_id)
        if article["status"] == "running":
            raise RuntimeError("running")
        scope = verification_scope or article.get("verification_scope") or "general"
        if scope not in {"general", "source_confirmation", "independent"}:
            raise ValueError("Unknown verification scope.")
        if scope != "general" and not integrated_product.enabled():
            raise ValueError("This verification scope requires the integrated verifier.")
        if article.get("selection") and scope != (article.get("verification_scope") or "general"):
            raise ValueError("Verification scope cannot change for an existing article check.")
        selection = self._selection(article, ids, edits)
        with self.lock:
            article["verification_scope"] = scope
            # No mode given keeps the article page's measured behaviour (one retrieval round),
            # which is the "quick" preset; "deep"/"research" are opt-in here (Slice 13).
            article["mode"] = orchestrator.mode(mode) if mode not in (None, "") else ARTICLE_DEFAULT_MODE
            if article_source_url is not None:
                article["article_source_url"] = _source_url(article_source_url)
            current = {item["candidate_id"]: item for item in article.get("selection") or []}
            for item in selection:
                previous = article["records"].get(item["pipeline_id"])
                if retry and previous is not None:
                    history = article.setdefault("attempt_history", {}).setdefault(item["pipeline_id"], [])
                    history.append(previous)
                    article["records"].pop(item["pipeline_id"], None)
                current[item["candidate_id"]] = item
            article["selection"] = list(current.values())
            article["status"] = "running"
            article["phase"] = "check"
            article["error"] = None
            article["token"] = cancellation.Token()
            self._save(article)
        threading.Thread(target=self._check, args=(article,), daemon=True).start()
        return self.snapshot(article_id)

    def continue_article(self, article_id: str) -> dict[str, Any]:
        article = self._get(article_id)
        if article["status"] == "running":
            raise RuntimeError("running")
        view = self.snapshot(article_id)
        if not view["can_continue"]:
            if view.get("cooling"):
                raise RuntimeError("cooldown")
            raise RuntimeError("finished")
        with self.lock:
            article["status"] = "running"
            article["phase"] = "check"
            article["error"] = None
            article["token"] = cancellation.Token()
            self._save(article)
        threading.Thread(target=self._check, args=(article,), daemon=True).start()
        return self.snapshot(article_id)

    def claim_record(self, article_id: str, candidate_id: str) -> dict[str, Any]:
        """A checked claim, for a follow-up (Slice 15). Returns copies: the caller cannot change the article.

        Follow-ups only make sense on a settled article, so a running one is refused. A claim that was
        selected but has no saved result yet comes back with ``record: None``.
        """
        import copy

        with self.lock:
            article = self._get(article_id)
            if article["status"] == "running":
                raise RuntimeError("running")
            item = next((i for i in article.get("selection") or [] if i["candidate_id"] == str(candidate_id)), None)
            if item is None:
                raise ValueError("这条论点还没有被选去核查，先核查它。")
            record = article["records"].get(item["pipeline_id"])
            record = copy.deepcopy(record) if record else None
            if record:
                record.pop("active_stage", None)
            return {
                "candidate_id": item["candidate_id"],
                "claim": item["claim"],
                "pipeline_id": item["pipeline_id"],
                "record": record,
                "article_source_url": article.get("article_source_url"),
                "verification_scope": article.get("verification_scope") or "general",
                "mode": article.get("mode") or ARTICLE_DEFAULT_MODE,
            }

    def cancel(self, article_id: str) -> dict[str, Any]:
        """Stop a running article check (Slice 13). No new search, fetch or model call starts in any
        worker; an answer already on the wire is discarded. Claims finished before the cancel keep
        their result; the rest stay unfinished and can be continued."""
        with self.lock:
            article = self._get(article_id)
            token = article.get("token")
            if article["status"] != "running" or article.get("phase") != "check" or token is None:
                raise RuntimeError("finished")
            token.cancel("user")
            article["cancel_requested"] = True
        return self.snapshot(article_id)

    def snapshot(self, article_id: str) -> dict[str, Any]:
        with self.lock:
            article = self.articles.get(article_id)
            if article is None:
                raise KeyError(article_id)
            selection = list(article.get("selection") or [])
            records = dict(article.get("records") or {})
            status = article["status"]
            shown_article = {
                "id": article["id"],
                "status": status,
                "phase": article.get("phase"),
                "error": article.get("error"),
                "extraction_status": article.get("extraction_status"),
                "extraction_diagnostics": list(article.get("extraction_diagnostics") or []),
                "uncovered_sentences": list(article.get("uncovered_sentences") or []),
                "text_sha": article["text_sha"],
                "article_source_url": article.get("article_source_url"),
                "verification_scope": article.get("verification_scope") or "general",
                "candidates": list(article.get("candidates") or []),
                "mode": article.get("mode") or ARTICLE_DEFAULT_MODE,
                "cancelled": bool(article.get("cancelled")),
                "cancelling": bool(article.get("cancel_requested")) and status == "running",
                "cancel_record": article.get("cancel_record") if article.get("cancelled") else None,
                "claim_understanding": article.get("claim_understanding"),
                "verification_plan": article.get("verification_plan"),
            }
            article_text_now = article["text"]
            document = article.get("source_document")
            source_fetch = article.get("source_fetch")
        claims = []
        cooling = False
        retry_at = None
        unfinished = False
        for item in selection:
            record = records.get(item["pipeline_id"])
            candidate = next(
                (c for c in shown_article["candidates"] if c.get("id") == item["candidate_id"]), None
            )
            candidate = _stored_candidate(candidate) if candidate else None
            if record is None:
                shown = self.view(
                    {"claim": item["claim"], "search_status": "not_run", "fetch_status": "not_run", "judge_status": "not_run"},
                    allow_paid=False,
                    allow_openrouter=False,
                    candidate=candidate,
                )
            else:
                active = record.get("active_stage") if status == "running" else None
                view_record = dict(record)
                view_record["article_source_url"] = shown_article.get("article_source_url")
                shown = self.view(view_record, active=active, allow_paid=False, allow_openrouter=False, candidate=candidate)
                if shown.get("retry_at") and (retry_at is None or shown["retry_at"] < retry_at):
                    retry_at = shown["retry_at"]
                if _cooling(record):
                    cooling = True
            shown["candidate_id"] = item["candidate_id"]
            if document and candidate:
                shown["source_locator"] = ingest_document.locate(document, article_text_now, candidate.get("source_ranges") or [])
            claims.append(shown)
            if _unfinished(record):
                unfinished = True
        return {
            "id": shown_article["id"],
            "status": shown_article["status"],
            "phase": shown_article.get("phase"),
            "error": shown_article.get("error"),
            "extraction_status": shown_article.get("extraction_status"),
            "extraction_diagnostics": shown_article.get("extraction_diagnostics") or [],
            "uncovered_sentences": shown_article.get("uncovered_sentences") or [],
            "text_sha": shown_article["text_sha"],
            "source_text": article_text_now,
            # A trailing whitespace trim leaves source offsets unchanged; a leading trim does not.
            "source_text_matches_document": bool(document and isinstance(document.get("text"), str)
                                                  and document["text"].startswith(article_text_now)
                                                  and not document["text"][len(article_text_now):].strip()),
            "article_source_url": shown_article.get("article_source_url"),
            "verification_scope": shown_article.get("verification_scope") or "general",
            "candidates": [_candidate_with_locator(item, document, article_text_now) for item in shown_article["candidates"]],
            "source_document": ingest_document.public_summary(document) if document else None,
            "source_fetch": source_fetch,
            "selected": [item["candidate_id"] for item in selection],
            "mode": shown_article["mode"],
            "cancelled": shown_article["cancelled"],
            "cancelling": shown_article["cancelling"],
            **({"cancel_record": shown_article["cancel_record"]} if shown_article.get("cancel_record") else {}),
            # experimental, present only when FACTTHREAD_CLAIM_UNDERSTANDING produced it; not a verdict
            **({"claim_understanding": shown_article["claim_understanding"]} if shown_article.get("claim_understanding") else {}),
            # experimental, present only when FACTTHREAD_CLAIM_INTELLIGENCE produced it; not a verdict
            **({"verification_plan": shown_article["verification_plan"]} if shown_article.get("verification_plan") else {}),
            "can_cancel": status == "running" and shown_article.get("phase") == "check" and not shown_article["cancelling"],
            "claims": claims,
            "can_continue": unfinished and not cooling and status != "running",
            "cooling": cooling,
            "retry_at": retry_at,
            "max_select": MAX_SELECT,
            "paid_fallback": False,
            "openrouter_fallback": False,
            "paid_label": "本次不允许付费模型。",
            "openrouter_label": "本次不允许调用 OpenRouter。",
        }

    def _extract(self, article: dict[str, Any]) -> None:
        token = cancellation.Token()   # accounting labels for the extraction requests of this article (never secrets)
        token.labels = {"run_id": f"article-{article['id']}-extract", "article_id": article["id"]}
        # Experimental Structured Claim Understanding (FACTTHREAD_CLAIM_UNDERSTANDING, default off). Off: the
        # extraction callable is used as is and nothing below changes. On: no extra request is made. Only with
        # FACTTHREAD_CLAIM_UNDERSTANDING_SEMANTIC too (experimental prompt) is a "claim_understanding" block of
        # an extraction reply taken in; it is classified per reply (absent / truncated / malformed / oversized)
        # and then validated against the article. Without it, understanding is deterministic only.
        # Arm B (FACTTHREAD_SCU_EXP_REQUIRED_SEMANTIC, default off, independent of the two flags above): the same
        # single request asks for a required block; each reply's block is classified (missing_required / truncated /
        # malformed / oversized) and its entries are linked to published candidates by quote position.
        required = claim_understanding_exp.required_enabled()
        understanding = claim_understanding.enabled() or required
        semantic = claim_understanding.semantic_generation_enabled()
        intake: list[dict[str, Any]] = []
        complete = self.extract_complete
        if understanding:
            def complete(text: str, repair: Any, _inner: Callable[..., Any] = self.extract_complete) -> Any:
                outcome = _inner(text, repair)
                if required:
                    try:
                        row = outcome if isinstance(outcome, dict) else {}
                        intake.append(claim_understanding_exp.intake_required(
                            row.get("claim_understanding"), row.get("claims"), attempt="repair" if repair else "initial",
                            outcome_status=row.get("status"), finish_reason=row.get("finish_reason")))
                    except Exception:  # noqa: BLE001 — never affects the extraction outcome
                        security.log_exception()
                        intake.append({"attempt": "repair" if repair else "initial", "status": "malformed",
                                       "reason": "required intake failed; nothing from this reply is used", "chars": None})
                elif semantic:
                    try:
                        row = outcome if isinstance(outcome, dict) else {}
                        intake.append(claim_understanding.intake_semantic(
                            row.get("claim_understanding"), attempt="repair" if repair else "initial",
                            outcome_status=row.get("status"), finish_reason=row.get("finish_reason")))
                    except Exception:  # noqa: BLE001 — never affects the extraction outcome
                        security.log_exception()
                        intake.append({"attempt": "repair" if repair else "initial", "status": "malformed",
                                       "reason": "semantic intake failed; nothing from this reply is used", "chars": None})
                return outcome
        if str(os.environ.get("FACTTHREAD_ACCEPTANCE_FAIL_CLOSED") or "").lower() in {"1", "on", "true", "yes"}:
            original_complete = complete
            attempts = [0]
            def complete(text: str, repair: Any) -> Any:
                attempts[0] += 1
                if attempts[0] > 1:
                    raise RuntimeError("Acceptance stopped: automatic article extraction repair is disabled")
                return original_complete(text, repair)
        try:
            with cancellation.scope(token):
                extracted = extract_claims.extract_claims(article["text"], complete)
            if str(os.environ.get("FACTTHREAD_ACCEPTANCE_FAIL_CLOSED") or "").lower() in {"1", "on", "true", "yes"} and extracted.get("repair_failure"):
                # The initial response may contain individually validated candidates alongside rejected ones.
                # Keep only those validated candidates, clearly marked incomplete; never send a repair request.
                extracted["status"] = "incomplete"
            with self.lock:
                article["extraction_calls"] = list(extracted.get("calls") or [])
            candidates = [_stored_candidate(item) for item in extracted.get("claims") or []]
        except Exception as exc:  # noqa: BLE001 — the page gets a short failure, not a key
            security.log_exception()
            with self.lock:
                article["status"] = "error"
                article["error"] = _safe_error(exc)
                article["extraction_status"] = "request_failed"
            self._save(article)
            return
        extraction_status = str(extracted.get("status") or "completed")
        if extraction_status in {"request_failed", "parse_failed", "invalid_input"} | extract_claims.TERMINAL_OUTPUT_STATUSES:
            with self.lock:
                article["status"] = "error"
                article["phase"] = None
                article["extraction_status"] = extraction_status
                article["extraction_diagnostics"] = list(extracted.get("attempts") or [])
                article["error"] = _safe_error(RuntimeError(str(extracted.get("error") or extraction_status)))
            self._save(article)
            return
        if required:
            understood = self._understand_required(article, candidates, intake)
        else:
            understood = self._understand(article, candidates, intake if semantic else None) if understanding else None
        planned = self._plan(article, candidates) if claim_intelligence.enabled() else None
        with self.lock:
            if understood is not None:
                article["claim_understanding"] = understood   # set before the status flips, never after
            if planned is not None:
                article["verification_plan"] = planned        # experimental (FACTTHREAD_CLAIM_INTELLIGENCE); not a verdict
            article["candidates"] = candidates
            article["selection"] = []
            article["records"] = {}
            article["attempt_history"] = {}
            article["status"] = "extracted"
            article["phase"] = None
            article["extraction_status"] = extraction_status
            article["extraction_diagnostics"] = list(extracted.get("attempts") or [])
            article["uncovered_sentences"] = extract_claims.uncovered_sentences(
                article["text"], extracted.get("claims") or [], extracted.get("rejected") or []
            )
        self._save(article)

    def _understand(self, article: dict[str, Any], candidates: list[dict[str, Any]],
                    intake: list[dict[str, Any]] | None) -> dict[str, Any]:
        """Attach structured claims next to the candidates (never replacing or removing them). A failure of this
        layer is recorded as status "failed" with no claims; candidates and verdicts are not touched."""
        try:
            result = claim_understanding.understand_candidates(
                article["text"], candidates, document=article.get("source_document"), locate=ingest_document.locate,
                semantic_intake=intake, link_by_quote=intake is not None, semantic_requested=intake is not None)
            result["prompt_version"] = SEMANTIC_PROMPT_VERSION if intake is not None else PROMPT_VERSION
        except Exception as exc:  # noqa: BLE001 — experimental layer: extraction result stands without it
            security.log_exception()
            result = claim_understanding.failed_result(_safe_error(exc))
        return result

    def _plan(self, article: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
        """Claim Intelligence verification plans for the extracted candidates (default off). Never blocks or changes
        extraction, checks, evidence or verdicts; a failure is stored as status failed."""
        try:
            items = claim_intelligence_items(article["text"], candidates, article.get("source_document"))
            complete = self.plan_complete if claim_intelligence.mode() == "llm" else None
            return claim_intelligence.plan_claims(items, complete)
        except Exception as exc:  # noqa: BLE001 — experimental layer
            security.log_exception()
            return {"mode": claim_intelligence.mode(), "status": "failed", "error": _safe_error(exc), "plans": {}}

    def _understand_required(self, article: dict[str, Any], candidates: list[dict[str, Any]],
                             intake: list[dict[str, Any]]) -> dict[str, Any]:
        """Arm B: structured claims next to the candidates (never replacing them); failure stores status failed."""
        try:
            result = claim_understanding_exp.understand_required(
                article["text"], candidates, intake, document=article.get("source_document"), locate=ingest_document.locate)
            result["prompt_version"] = claim_understanding_exp.REQUIRED_PROMPT_VERSION
        except Exception as exc:  # noqa: BLE001 — experimental layer: extraction result stands without it
            security.log_exception()
            result = claim_understanding.failed_result(_safe_error(exc))
        return result

    def _check(self, article: dict[str, Any]) -> None:
        selection = list(article.get("selection") or [])
        pending = [item for item in selection if _unfinished(article["records"].get(item["pipeline_id"]))]
        if not pending:
            with self.lock:
                article["status"] = "done"
                article["phase"] = None
            self._save(article)
            return
        previous = {"claims": [article["records"][item["pipeline_id"]] for item in pending if item["pipeline_id"] in article["records"]]}

        token = article.get("token")
        if token is None:
            token = article["token"] = cancellation.Token()
        with self.lock:
            article["cancelled"] = False
            article["cancel_requested"] = False
            article["cancel_record"] = None

        def progress(stage: str, record: dict[str, Any]) -> None:
            with self.lock:
                if article["status"] == "running" and not token.is_set():
                    current = dict(record)
                    current["active_stage"] = stage
                    article["records"][str(record.get("id"))] = current
                    self._save(article)

        options: dict[str, Any] = {}
        if self.sleeper is not None:
            options["sleeper"] = self.sleeper
        if self.rng is not None:
            options["rng"] = self.rng
        options["sleeper"] = cancellation.sleeper(options.get("sleeper"))
        flags = orchestrator.mode_options(article.get("mode") or ARTICLE_DEFAULT_MODE)
        try:
            with cancellation.scope(token):
                provider_search, search_info = self.search_provider() if self.search_provider is not None else (None, {})
                if integrated_product.enabled():   # UI flag (default off): the integrated verifier, one claim at a time
                    result = self._check_integrated(article, pending, provider_search, search_info, progress)
                else:
                    result = self._check_baseline(article, pending, previous, provider_search, search_info, progress, flags, options)
                cancellation.check()  # cancelled while the last request was on the wire: discard it
        except cancellation.Cancelled as exc:
            self._finish_cancelled(article, getattr(exc, "provider_status", None) or "stopped_before_next_request")
            return
        except Exception as exc:  # noqa: BLE001
            security.log_exception(f"article {article.get('id')}")   # kept whether or not a cancel was accepted
            error = _safe_error(exc)
            with self.lock:
                cancelled = token.is_set()   # race rule: decided under self.lock; an accepted cancel wins
                if not cancelled:
                    article["status"] = "error"
                    article["error"] = error
            if cancelled:
                self._finish_cancelled(article, _provider_status_of(exc), error)
                return
            self._save(article)
            return
        with self.lock:
            late = token.is_set()   # cancel accepted after the last check(): results that came back are discarded
        if late:
            self._finish_cancelled(article, "completed")
            return
        with self.lock:
            for record in result["claims"]:
                article["records"][str(record.get("id"))] = record
            article["status"] = "done"
            article["phase"] = None
        self._save(article)

    def _check_integrated(self, article: dict[str, Any], pending: list[dict[str, Any]], provider_search: Any,
                          search_info: dict[str, Any], progress: Callable[[str, dict[str, Any]], None]) -> dict[str, Any]:
        """Each selected claim through the integrated verifier (web/integrated_product.run), with the configured search
        provider. The article's own URL is the input document: read for what it says, never counted as independent."""
        records = []
        for item in pending:
            job = {"id": item["pipeline_id"], "claim": item["claim"], "meta": {"article_context": True, "verification_scope": article.get("verification_scope") or "general"}}
            overrides = {"search": provider_search} if provider_search is not None else {}
            out = integrated_product.run(self, job, plan_overrides=overrides, progress=progress,
                                         input_source_url=article.get("article_source_url"))
            for rec in out.get("claims") or []:
                if provider_search is not None:
                    rec["search_provider"] = {k: v for k, v in {**search_info, **product_search.summary(provider_search)}.items() if k != "notice"}
                records.append(rec)
        return {"claims": records}

    def _check_baseline(self, article: dict[str, Any], pending: list[dict[str, Any]], previous: dict[str, Any],
                        provider_search: Any, search_info: dict[str, Any], progress: Callable[[str, dict[str, Any]], None],
                        flags: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        result = search_evidence.investigate(
            [{"id": item["pipeline_id"], "claim": item["claim"]} for item in pending],
            search=cancellation.guard(product_search.baseline(provider_search) if provider_search is not None else self.search),
            getter=cancellation.guard(self.getter),
            judge="llm",
            allow_openrouter_fallback=False,
            allow_paid=False,
            cache_dir=self.cache_dir,
            complete=cancellation.guard(self.complete),
            input_source_url=article.get("article_source_url"),
            previous=previous if previous["claims"] else None,
            progress=progress,
            concurrency=orchestrator.retrieval_concurrency(),
            judge_concurrency=orchestrator.judge_concurrency(),
            iterative=flags["iterative"],
            skeptic=flags["skeptic"],
            **options,
        )
        if provider_search is not None:   # per-check search accounting (no key, no response bodies)
            for rec in result.get("claims") or []:
                rec["search_provider"] = {k: v for k, v in {**search_info, **product_search.summary(provider_search)}.items() if k != "notice"}
        return result

    def _finish_cancelled(self, article: dict[str, Any], provider_status: str | None = None,
                          provider_error: str | None = None) -> None:
        """Keep claims that finished before the cancel; drop partial work of the others. ``cancel_record`` keeps
        what the provider really did with the request in flight (never published as a result)."""
        with self.lock:
            article["cancel_record"] = {"provider_status": provider_status or "stopped_before_next_request",
                                        "provider_error": provider_error,
                                        "results_discarded": provider_status == "completed"}
            for key, record in list(article["records"].items()):
                if _unfinished(record):
                    clean = dict(record)
                    clean.pop("active_stage", None)
                    if clean.get("judge_status") in {"pending", "running"}:
                        clean["judge_status"] = "not_run"
                    article["records"][key] = clean
            article["status"] = "done"
            article["phase"] = None
            article["cancelled"] = True
            article["cancel_requested"] = False
            article["error"] = None
        self._save(article)

    def _selection(self, article: dict[str, Any], ids: Any, edits: Any) -> list[dict[str, str]]:
        if article["status"] == "running":
            raise RuntimeError("running")
        if not article.get("candidates"):
            raise ValueError("先提取文章中的条目。")
        wanted = ids if isinstance(ids, list) else []
        changes = edits if isinstance(edits, dict) else {}
        by_id = {item["id"]: item for item in article["candidates"]}
        chosen: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw_id in wanted:
            candidate_id = str(raw_id)
            if candidate_id in seen or candidate_id not in by_id:
                continue
            seen.add(candidate_id)
            edited = changes.get(candidate_id, by_id[candidate_id]["normalized_claim"])
            text = str(edited or "").strip()
            if not text:
                raise ValueError("要核查的条目不能是空的。")
            legacy_id = _sha(text)
            scoped_id = _sha(f"{article['text_sha']}\0{text}")
            pipeline_id = legacy_id if legacy_id in article.get("records", {}) else scoped_id
            chosen.append({"candidate_id": candidate_id, "claim": text, "pipeline_id": pipeline_id})
        if not chosen:
            raise ValueError("先选择要核查的条目。")
        if len(chosen) > MAX_SELECT:
            raise ValueError("每批最多选择 3 条。")
        return chosen

    def _get(self, article_id: str) -> dict[str, Any]:
        article = self.articles.get(article_id)
        if article is None:
            raise KeyError(article_id)
        return article

    def _save(self, article: dict[str, Any]) -> None:
        if self.articles_dir is None:
            return
        self.articles_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.articles_dir, 0o700)   # private article store: owner only (raw extraction output lives here)
        except OSError:
            pass
        path = self.articles_dir / f"{article['id']}.json"
        stored = {
            "id": article["id"],
            "text": article["text"],
            "text_sha": article["text_sha"],
            "extraction_fingerprint": article.get("extraction_fingerprint"),
            "article_source_url": article.get("article_source_url"),
            "source_document_id": article.get("source_document_id"),
            "source_document": article.get("source_document"),
            "source_fetch": article.get("source_fetch"),
            "candidates": article.get("candidates") or [],
            "selection": article.get("selection") or [],
            "records": article.get("records") or {},
            "attempt_history": article.get("attempt_history") or {},
            "status": article.get("status"),
            "mode": article.get("mode"),
            "verification_scope": article.get("verification_scope"),
            "cancelled": bool(article.get("cancelled")),
            **({"cancel_record": article["cancel_record"]} if article.get("cancel_record") else {}),
            "phase": article.get("phase"),
            "error": article.get("error"),
            "extraction_status": article.get("extraction_status"),
            "extraction_diagnostics": article.get("extraction_diagnostics") or [],
            # private: raw extraction output, usage, finish_reason, ledger request id (not part of the page snapshot)
            "extraction_calls": article.get("extraction_calls") or [],
            "uncovered_sentences": article.get("uncovered_sentences") or [],
            **({"claim_understanding": article["claim_understanding"]} if article.get("claim_understanding") else {}),
            **({"verification_plan": article["verification_plan"]} if article.get("verification_plan") else {}),
        }
        _write_private(path, json.dumps(stored, indent=2, ensure_ascii=False) + "\n")

    def _restore(self) -> None:
        """Reload locally saved articles so a paused batch can continue after restart."""
        if self.articles_dir is None or not self.articles_dir.is_dir():
            return
        for path in self.articles_dir.glob("*.json"):
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                text = _article(saved.get("text"))
                digest = _sha(text)
                if digest != saved.get("text_sha") or path.stem != saved.get("id"):
                    continue
                selection = saved.get("selection") if isinstance(saved.get("selection"), list) else []
                records = saved.get("records") if isinstance(saved.get("records"), dict) else {}
                candidates = saved.get("candidates") if isinstance(saved.get("candidates"), list) else []
                backfilled_ranges = False
                # Backfill exact offsets for saved extractions that predate positions.
                for candidate in candidates:
                    quote = str(candidate.get("source_quote") or "")
                    resolved_ranges = extract_claims._exact_quote_ranges(text, quote)
                    fallback_kind = None
                    if not resolved_ranges:
                        fallback_ranges, fallback_kind = extract_claims._fallback_quote_ranges(text, quote)
                        resolved_ranges = fallback_ranges if len(fallback_ranges) == 1 else []
                    if resolved_ranges:
                        exact_quote = text[slice(*resolved_ranges[0])]
                        if exact_quote != quote:
                            candidate["source_quote"] = exact_quote
                            notes = list(candidate.get("extraction_notes") or [])
                            note = (extract_claims._QUOTE_WHITESPACE_NOTE if fallback_kind == "whitespace"
                                    else extract_claims._QUOTE_TYPOGRAPHY_NOTE)
                            if note not in notes:
                                notes.append(note)
                            candidate["extraction_notes"] = notes
                            backfilled_ranges = True
                        if candidate.get("source_ranges") != resolved_ranges:
                            candidate["source_ranges"] = resolved_ranges
                            backfilled_ranges = True
                    context_gaps = extract_claims.claim_context_gaps(
                        str(candidate.get("source_quote") or ""),
                        str(candidate.get("normalized_claim") or ""),
                    )
                    existing_gaps = list(candidate.get("missing_context") or [])
                    for gap in context_gaps:
                        if gap not in existing_gaps:
                            existing_gaps.append(gap)
                            backfilled_ranges = True
                    candidate["missing_context"] = existing_gaps
                    if not candidate.get("source_ranges"):
                        candidate["source_ranges"] = resolved_ranges
                        backfilled_ranges = True
                status = saved.get("status") or ("done" if selection else "extracted")
                # A process that stopped mid-request leaves its last stage checkpoint
                # available; mark it idle so the user can continue that item.
                if status == "running":
                    status = "error"
                    saved["error"] = "The article operation was interrupted by a service restart. No unfinished result was published."
                    if saved.get("phase") == "extract":
                        saved["extraction_status"] = "request_failed"
                restored = {
                    "id": path.stem,
                    "text": text,
                    "text_sha": digest,
                    "extraction_fingerprint": saved.get("extraction_fingerprint"),
                    "article_source_url": _source_url(saved.get("article_source_url")),
                    "source_document_id": saved.get("source_document_id") if isinstance(saved.get("source_document"), dict) else None,
                    "source_document": saved.get("source_document") if isinstance(saved.get("source_document"), dict) else None,
                    "source_fetch": saved.get("source_fetch") if isinstance(saved.get("source_fetch"), dict) else None,
                    "status": status,
                    "phase": None,
                    "error": saved.get("error"),
                    "extraction_status": saved.get("extraction_status"),
                    "extraction_diagnostics": saved.get("extraction_diagnostics") or [],
                    "extraction_calls": saved.get("extraction_calls") if isinstance(saved.get("extraction_calls"), list) else [],
                    "uncovered_sentences": saved.get("uncovered_sentences") or [],
                    "candidates": candidates,
                    "selection": selection,
                    "records": records,
                    "attempt_history": saved.get("attempt_history") if isinstance(saved.get("attempt_history"), dict) else {},
                    "mode": orchestrator.mode(saved.get("mode")) if saved.get("mode") else None,
                    "verification_scope": saved.get("verification_scope") or "general",
                    "cancelled": bool(saved.get("cancelled")),
                    "cancel_record": saved.get("cancel_record") if isinstance(saved.get("cancel_record"), dict) else None,
                    **({"claim_understanding": saved["claim_understanding"]}
                       if isinstance(saved.get("claim_understanding"), dict) else {}),
                    **({"verification_plan": saved["verification_plan"]}
                       if isinstance(saved.get("verification_plan"), dict) else {}),
                }
                self.articles[path.stem] = restored
                if backfilled_ranges:
                    self._save(restored)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue


def _stored_candidate(claim: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": claim.get("id"),
        "source_quote": claim.get("source_quote") or "",
        "source_ranges": list(claim.get("source_ranges") or []),
        "normalized_claim": claim.get("normalized_claim") or "",
        "fact_type": claim.get("fact_type") or claim.get("category") or "",
        "missing_context": list(claim.get("missing_context") or []),
        "status_reason": claim.get("status_reason"),
        "normalization_notes": list(claim.get("normalization_notes") or []),
        "extraction_notes": list(claim.get("extraction_notes") or []),
        "extraction_attempt": claim.get("extraction_attempt"),   # provenance: initial | repair
    }


def _candidate_view(claim: dict[str, Any]) -> dict[str, Any]:
    fact_type = str(claim.get("fact_type") or "")
    missing_context = list(claim.get("missing_context") or [])
    return {
        "id": claim.get("id"),
        "source_quote": claim.get("source_quote") or "",
        "source_ranges": list(claim.get("source_ranges") or []),
        "normalized_claim": claim.get("normalized_claim") or "",
        "fact_type": fact_type,
        "fact_type_label": TYPE_LABELS.get(fact_type, fact_type),
        "missing_context": missing_context,
        "normalization_notes": list(claim.get("normalization_notes") or []),
        "extraction_notes": list(claim.get("extraction_notes") or []),
        "extraction_attempt": claim.get("extraction_attempt"),
        "context_note": (
            "尚需补充声明中的主体、日期或比较基准。"
            if fact_type == "needs_context" and not missing_context
            else None
        ),
        "default_selected": (
            fact_type not in {"opinion", "prediction", "intention", "needs_context"}
            and not missing_context
        ),
    }


def _candidate_with_locator(claim: dict[str, Any], document: dict[str, Any] | None, text: str) -> dict[str, Any]:
    view = _candidate_view(claim)
    if document:
        view["source_locator"] = ingest_document.locate(document, text, claim.get("source_ranges") or [])
    return view


def _unfinished(record: dict[str, Any] | None) -> bool:
    if record is None:
        return True
    outcome = ((record.get("integrated") or {}).get("outcome") or {}).get("status")
    if outcome is not None:   # an integrated record: finished unless no evidence was acquired (search can be retried)
        return outcome == "no_evidence_acquired"
    status = record.get("judge_status") or "not_run"
    if status in FINISHED:
        return False
    if status == "completed" and record.get("verdict") in VERDICTS:
        return False
    return True


def _cooling(record: dict[str, Any]) -> bool:
    from datetime import datetime, timezone

    raw = record.get("retry_at")
    if not isinstance(raw, str) or not raw:
        return False
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment > datetime.now(timezone.utc)


def _article(value: Any) -> str:
    import injection
    text = str(value or "").strip()
    if not text:
        raise ValueError("先粘贴一段文章。")
    if injection.sanitize_enabled():
        text = injection.sanitize_visible(text)
        if not text:
            raise ValueError("先粘贴一段文章。")
    if len(text) > MAX_ARTICLE:
        raise ValueError("这篇文章太长。")
    return text


def _source_url(value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if len(raw) > 2_000:
        raise ValueError("文章来源 URL 太长。")
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("文章来源必须是有效的 http 或 https URL。")
    return urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path or "/", parsed.query, ""))


def _canonical_url(value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if not host:
        return None
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.lower(), f"{host}{port}", path, "", ""))


def _id() -> str:
    import secrets

    return secrets.token_hex(8)


def _provider_status_of(exc: BaseException) -> str:
    status = getattr(exc, "provider_status", None)
    if status:
        return str(status)
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return "timeout"
    if getattr(exc, "status_code", None) == 429 or "ratelimit" in type(exc).__name__.lower():
        return "rate_limited"
    return f"error:{type(exc).__name__}"


def _safe_error(exc: BaseException) -> str:
    text = str(exc)
    if "api_key" in text.lower() or "sk-" in text or "gsk_" in text:
        text = ""
    detail = text[:300] if text else ""
    return f"核查没有完成（{type(exc).__name__}）。{detail}".strip()
