#!/usr/bin/env python3
"""Local page for one claim. The check itself is pipeline/search_evidence.py.

    .venv/bin/python web/check_server.py

OpenRouter and paid model fallback stay off. The API key is read only by the
pipeline on this machine. This page does not sign anyone in and does not check
a whole article.

The article checker remains ``python web/server.py``.
"""

from __future__ import annotations

import copy
import hashlib
import html as html_lib
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlparse, urlsplit, urlunsplit

WEB = Path(__file__).resolve().parent
ROOT = WEB.parent
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(WEB))

import acquire_url  # noqa: E402
import brand_assets  # noqa: E402
import cancellation  # noqa: E402
import store as run_store  # noqa: E402
import article_text  # noqa: E402
import citation_audit  # noqa: E402
import compound  # noqa: E402
import provenance  # noqa: E402
import injection  # noqa: E402
import integrated_product  # noqa: E402  (FACTTHREAD_UI_INTEGRATED_VERIFICATION, default off)
import product_search  # noqa: E402  (FACTTHREAD_SEARCH_PROVIDER, default: the shipped search)
import ui_text_en  # noqa: E402  (English text for the chat page, on request only)
import ingest_document  # noqa: E402
import iterative  # noqa: E402
import orchestrator  # noqa: E402
import security  # noqa: E402
import articles as article_mode  # noqa: E402
import article_report  # noqa: E402
import claim_card  # noqa: E402
import claim_understanding  # noqa: E402
import claim_intelligence  # noqa: E402
import run_accounting  # noqa: E402
import search_evidence  # noqa: E402
import verdicts as verdict_rules  # noqa: E402

PAGE = WEB / "check.html"
ARTICLE_PAGE = WEB / "article.html"
CHAT_PAGE = WEB / "chat.html"
UNIFIED_PAGE = WEB / "unified.html"  # M2 dev UI; served only with FACTTHREAD_UNIFIED_INPUT on
JOBS = ROOT / "data" / "web" / "jobs"
UPLOADS = ROOT / "data" / "web" / "uploads"
DB = ROOT / "data" / "web" / "factthread.db"
UPLOAD_HOST = "upload.factthread.invalid"  # reserved TLD: never resolvable, never fetched over the network
FOLLOWUPS = {
    "compare_evidence": "对比证据",
    "find_primary_source": "找原始来源",
    "challenge": "质疑结论",
    "recheck": "重新核查",
    "upload_evidence": "用上传的文件作证据",
}
ACTIVE = frozenset({"running", "cancelling"})
SSE_HEARTBEAT_S = 15.0
SSE_MAX_S = 3600.0
VERDICTS = acquire_url.VERDICTS
VERDICT_LABELS = {
    "supported": "支持",
    "refuted": "反驳",
    "insufficient_evidence": "证据不足",
}
SEARCH_LABELS = {
    "not_run": "未开始",
    "ok": "完成",
    "source_not_found": "未找到来源",
    "search_unavailable": "搜索不可用",
    "search_rate_limited": "搜索限流",
}
FETCH_LABELS = {
    "not_run": "未开始",
    "ok": "完成",
    "fetch_failed": "读取失败",
    "passage_not_found": "未选到段落",
    "truncated": "完成",
    "empty_body": "页面为空",
}
JUDGE_LABELS = {
    "not_run": "未开始",
    "completed": "完成",
    "rate_limited": "等待重试",
    "failed": "引用未通过",
    "validation_failed": "引用未通过",
    "model_error": "判断失败",
    "pending": "等待重试",
    "clarification_required": "需要澄清",   # Integrated 1.1 outcome (UI flag on only)
}
READ_LABELS = {
    "ok": "已读取",
    "truncated": "已读取",
    "fetch_failed": "读取失败",
    "empty_body": "页面为空",
    "not_run": "未读取",
}
SECRET = re.compile(r"(api[_-]?key|secret|token|sk-|gsk_|bearer\s)", re.IGNORECASE)
_BOILERPLATE = re.compile(
    r"^(the claim is not treated as false\.?|the provider rate limit|not requested because the provider rate limit|the model was not called because the provider rate limit|saved evidence is kept|the named source )",
    re.IGNORECASE,
)
BUDGET_WORKFLOW_ZH = "预算已用尽（未发送请求）"
STOPPED_WORKFLOW_ZH = "已停止（未发送请求）"
STOPPED_NOTE_ZH = ("模型服务出现 429、5xx 或超时后，Alpha 已进入停止状态：之后不会再发出任何模型请求（重启后仍然停止），也不会自动重试或换用其他模型。"
                   "本次没有得出结论，这不代表该论点为假；证据已保存。")
BUDGET_NOTE_ZH = "本次 Alpha 的请求或令牌预算已用尽，没有发出模型请求，也没有得出结论。这不是限流，不会自动重试，也不代表该论点为假；证据已保存。"
MAX_CLAIM = 4_000
MAX_BODY = 100_000
EXCERPT = 180


def public_view(
    record: dict[str, Any],
    active: str | None = None,
    *,
    allow_paid: bool = False,
    allow_openrouter: bool = False,
    candidate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fields the page may show. Human labels and provider secrets stay out."""
    judge_status = record.get("judge_status") or "not_run"
    verdict = record.get("verdict") if record.get("verdict") in VERDICTS and judge_status == "completed" else None
    assessment = verdict_rules.assess(
        record, candidate, active=active, citation_l2=citation_audit.mode_from_env(), bodies=citation_audit.page_bodies(record)
    )
    if verdict and assessment.get("rule") == "R2":
        verdict = None  # the layer-1 re-audit failed: nothing the model cited is shown as cited
    # layer-2 audit in enforce mode, or the compound policy withheld "supported": the model's label is not published
    downgraded = assessment.get("rule") == "R10" or assessment.get("reason_code") == "compound_part_uncovered"
    if downgraded:
        verdict = "insufficient_evidence"
    integrated = integrated_product.is_integrated(record)   # only records written with the UI 1.1 flag on
    if integrated:
        assessment = integrated_product.assessment(record, assessment, active=active)
        if assessment.get("rule") == "IV1.1":
            verdict = assessment.get("label") if assessment.get("workflow_state") == "completed" else None
    pending = judge_status == "rate_limited"
    budget = record.get("budget_exhausted") if pending and isinstance(record.get("budget_exhausted"), dict) else None
    stopped = bool(budget and budget.get("kind") == "stopped")   # a persisted scheduler stop (429 / 5xx / timeout)
    if budget:   # a local request/token budget (or a persisted stop) ended the run: not a rate limit, not retryable
        assessment = {**assessment, "workflow_zh": STOPPED_WORKFLOW_ZH if stopped else BUDGET_WORKFLOW_ZH}
    retry_at = _retry_at(record) if pending and not budget else None
    cooling = bool(retry_at and retry_at > datetime.now(timezone.utc))
    citations = _citations(record, published=bool(verdict))
    citation_pages = {_page_key(item.get("url")) for item in citations if item.get("url")}
    citation_pages.discard(None)
    cited_roles = {item.get("role") for item in citations}
    fetches = list(record.get("fetches") or [])
    fetched_ok = record.get("page_fetch_succeeded")
    if fetched_ok is None:
        fetched_ok = any(item.get("fetch_status") in {"ok", "truncated", "empty_body"} for item in fetches)
    relevant = record.get("relevant_passage_found")
    if relevant is None:
        relevant = bool(record.get("passages"))
    sufficient = record.get("sufficient_evidence_found")
    if sufficient is None and judge_status == "completed":
        sufficient = verdict in {"supported", "refuted"}
    reads = _reads(record)
    limitations = _limits(record)
    # Free-form model limitations are not validated provenance. Keep them in the
    # stored record for diagnostics, but do not present them as established facts.
    if integrated and limitations:
        limitations = ["Model-generated limitations were omitted because they were not independently validated. See the source and retrieval details below."]
    provenance.apply(record, affect_verdicts=provenance.verdicts_enabled())
    injection.apply(record)
    card = claim_card.build_card(
        record,
        citations=citations,
        reads=reads,
        limitations=limitations,
        assessment=assessment,
        candidate=candidate,
        explanation=record.get("explanation") if verdict and not downgraded else None,
    )
    view = {
        "claim": record.get("claim") or "",
        "assessment": assessment,
        "card": card,
        "article_source_url": record.get("article_source_url"),
        "stages": {
            "search": _stage(record.get("search_status"), SEARCH_LABELS, active == "search"),
            "fetch": _stage(record.get("fetch_status"), FETCH_LABELS, active == "fetch"),
            "judge": (_stage(judge_status, JUDGE_LABELS, active == "judge") if not budget
                      else {"status": "stopped", "label": "已停止"} if stopped
                      else {"status": "budget_exhausted", "label": "预算已用尽"}),
        },
        "verdict": verdict,
        "verdict_label": ("判断：未完成（已停止）" if stopped else "判断：未完成（预算已用尽）" if budget else "判断：等待重试" if pending
                          else VERDICT_LABELS.get(verdict or "")),
        "status_note": (STOPPED_NOTE_ZH + "（" + str(budget.get("detail") or "") + "）" if stopped
                        else BUDGET_NOTE_ZH if budget else "模型服务暂时限流，证据已保存" if pending else None),
        "explanation": record.get("explanation") if verdict and not downgraded else None,
        "evidence_heading": "引用" if verdict else "已获取的证据",
        "reads": reads,
        "citations": citations,
        "citation_page_count": len(citation_pages),
        "support_scope": "input_article_only" if citations and cited_roles <= {"input_article"} else "beyond_input_article",
        "only_input_article_support": bool(citations) and cited_roles <= {"input_article"},
        "support_scope_label": "仅由输入文章来源支持" if citations and cited_roles <= {"input_article"} else "引用中含其他页面；不自动视为独立佐证" if citations else "尚无引用页面",
        "evidence_retrieval": {
            "fetch_succeeded": fetched_ok,
            "relevant_passage_found": relevant,
            "sufficient_evidence_found": sufficient,
        },
        "scope": _scope(record, pending),
        "limitations": limitations,
        "can_continue": pending and not cooling and not budget,
        "retry_at": retry_at.isoformat() if cooling else None,
        "retry_known": retry_at is not None,
        "openrouter_fallback": allow_openrouter,
        "paid_fallback": allow_paid,
        "paid_label": "本次允许付费模型。" if allow_paid else "本次不允许付费模型。",
        "openrouter_label": "本次允许调用 OpenRouter。" if allow_openrouter else "本次不允许调用 OpenRouter。",
    }
    if budget:
        view["budget_exhausted"] = {"kind": budget.get("kind"), "detail": budget.get("detail")}
    if integrated:
        integrated_product.decorate(view, record)
    # one display state per finished run (verdict / uncertain / each failure kind). Only on the new product paths (a 1.1
    # record, or a run that used the configured search provider): a default baseline view stays byte-identical.
    if not active and (integrated or isinstance(record.get("search_provider"), dict)):
        view["state"] = integrated_product.ui_state(record, view)
    return view


def _retry_at(record: dict[str, Any]) -> datetime | None:
    """The stored server deadline. A missing deadline is not turned into a guess."""
    raw = record.get("retry_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


STAGE_DONE = {"ok", "completed", "source_not_found", "passage_not_found", "fetch_failed", "search_unavailable",
              "failed", "validation_failed", "model_error"}


def _cancelled_stages(stages: dict[str, Any] | None, active: str | None) -> dict[str, dict[str, str]]:
    """Stages after a cancel: what finished keeps its status, the running stage shows cancelled, the rest not started."""
    out: dict[str, dict[str, str]] = {}
    for name in ("search", "fetch", "judge"):
        current = dict((stages or {}).get(name) or {})
        status = str(current.get("status") or "not_run")
        if status == "running" or (name == active and status not in STAGE_DONE):
            out[name] = {"status": "cancelled", "label": "已取消"}
        elif status == "not_run":
            out[name] = {"status": "not_run", "label": "未开始"}
        else:
            out[name] = {"status": status, "label": str(current.get("label") or status)}
    return out


def _stage(status: Any, labels: dict[str, str], active: bool) -> dict[str, str]:
    current = str(status or "not_run")
    if active and current == "not_run":
        return {"status": "running", "label": "进行中"}
    return {"status": current, "label": labels.get(current, current)}


def _scope(record: dict[str, Any], pending: bool) -> list[str]:
    lines = ["只依据已读取的页面段落，不是完整文档。"]
    if pending:
        lines.append("已保存的证据会在继续时复用，不会重新搜索。")
    return lines


def _limits(record: dict[str, Any]) -> list[str]:
    kept: list[str] = []
    for item in record.get("limitations") or []:
        text = str(item).strip()
        if not text or _BOILERPLATE.match(text) or text in kept:
            continue
        if "not a complete document" in text.lower() or text == record.get("document_scope"):
            continue
        kept.append(text)
    return kept


def _citations(record: dict[str, Any], *, published: bool) -> list[dict[str, Any]]:
    titles: dict[str, str] = {}
    for source in record.get("sources") or []:
        titles[str(source.get("source_id"))] = str(source.get("title") or "")
    for fetched in record.get("fetches") or []:
        passage = fetched.get("passage") or {}
        if passage.get("source_id"):
            titles.setdefault(str(passage["source_id"]), str(fetched.get("title") or ""))
    rows = record.get("evidence_refs") if published else record.get("passages")
    source_by_id = {str(item.get("source_id")): item for item in record.get("sources") or []}
    citations = []
    for item in rows or []:
        url = str(item.get("url") or "")
        if urlparse(url).scheme not in {"http", "https"}:
            url = ""
        quote = str(item.get("quote") or "")
        source = source_by_id.get(str(item.get("source_id"))) or {}
        is_input_source = (
            source.get("source_role") == "input_article"
            or item.get("source_role") == "input_article"
            or _same_url(url, record.get("article_source_url"))
        )
        role = "input_article" if is_input_source else _evidence_role(url, record)
        citations.append(
            {
                "quote": quote,
                "excerpt": _excerpt(quote),
                "title": titles.get(str(item.get("source_id"))) or "",
                "url": url,
                "cited": published,
                "role": role,
                "role_label": _role_label(role),
            }
        )
    return citations


def _excerpt(quote: str) -> str:
    text = re.sub(r"\s+", " ", quote).strip()
    if len(text) <= EXCERPT:
        return text
    cut = text[:EXCERPT].rsplit(" ", 1)[0]
    return f"{cut}…"


def _reads(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Named originals stay visible even when a third-party passage is the only quote."""
    fetches = list(record.get("fetches") or [])
    rows: list[dict[str, Any]] = []
    covered: set[str] = set()
    for source in record.get("named_sources") or []:
        host = str(source.get("host") or "")
        match = next((item for item in fetches if search_evidence._host(item.get("final_url") or item.get("url") or "") == host), None)
        url = str(source.get("url") or "")
        role = "input_article" if _same_url(url, record.get("article_source_url")) else _evidence_role(url, record)
        rows.append(_read_row(url, match, role, source.get("fetch_status"), source.get("error")))
        if host:
            covered.add(host)
    for fetched in fetches:
        host = search_evidence._host(fetched.get("final_url") or fetched.get("url") or "")
        if host in covered:
            continue
        url = str(fetched.get("url") or "")
        role = "input_article" if _same_url(url, record.get("article_source_url")) else _evidence_role(url, record)
        rows.append(_read_row(url, fetched, role, fetched.get("fetch_status"), fetched.get("error")))
    return rows


def _read_row(url: str, fetched: dict[str, Any] | None, role: str, status: Any, error: Any) -> dict[str, Any]:
    current = str((fetched or {}).get("fetch_status") or status or "not_run")
    reason = (fetched or {}).get("error") or error
    label = READ_LABELS.get(current, current)
    detail = f"{label}：{reason}" if reason and current not in {"ok", "truncated"} else label
    row = {
        "url": str((fetched or {}).get("final_url") or url),
        "fetch_status": current,
        "detail": detail,
        "page_cache": (fetched or {}).get("page_cache"),
        "role": role,
        "role_label": _role_label(role),
    }
    use = (fetched or {}).get("acquisition_use")
    if use:   # Private Alpha evidence provenance: live_fetch / verified_live_cache_hit, with the copy's own fetch time and hash
        acq = (fetched or {}).get("acquisition") or {}
        row["acquisition"] = use
        row["fetched_at"] = acq.get("original_fetched_at") or acq.get("fetched_at")
        row["content_sha256"] = (fetched or {}).get("content_sha256")
    return row


def _same_url(left: Any, right: Any) -> bool:
    def canonical(raw: Any) -> str | None:
        value = str(raw or "").strip()
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if parsed.scheme.lower() not in {"http", "https"} or not host:
            return None
        port = f":{parsed.port}" if parsed.port else ""
        path = parsed.path.rstrip("/") or "/"
        return urlunsplit((parsed.scheme.lower(), host + port, path, "", ""))

    left_key, right_key = canonical(left), canonical(right)
    return left_key is not None and left_key == right_key


def _evidence_role(url: str, record: dict[str, Any]) -> str:
    input_host = search_evidence._host(record.get("article_source_url") or "")
    host = search_evidence._host(url)
    if input_host and (host == input_host or host.endswith("." + input_host)):
        return "same_institution"
    for source in record.get("named_sources") or []:
        if source.get("host") == host and source.get("role", "original") == "original":
            return "original"
    if host == "rfc-editor.org" or host.endswith(".rfc-editor.org") or host == "ietf.org" or host.endswith(".ietf.org"):
        return "original"
    return "auxiliary"


def _role_label(role: str) -> str:
    return {
        "input_article": "输入文章来源",
        "same_institution": "同机构其他页面",
        "original": "外部页面（原始文档）",
        "auxiliary": "外部页面",
    }.get(role, "外部页面")


def _page_key(url: Any) -> str | None:
    value = str(url or "").strip()
    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if parsed.scheme.lower() not in {"http", "https"} or not host:
        return None
    port = f":{parsed.port}" if parsed.port else ""
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.lower(), host + port, path, "", ""))


def _provider_status_of(exc: BaseException) -> str:
    status = getattr(exc, "provider_status", None)
    if status:
        return str(status)
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return "timeout"
    if getattr(exc, "status_code", None) == 429 or "ratelimit" in type(exc).__name__.lower():
        return "rate_limited"
    return f"error:{type(exc).__name__}"


def _provider_from_result(result: dict[str, Any] | None) -> dict[str, Any]:
    """The pipeline returned: the judge stage's own status is the provider outcome (completed, rate_limited, ...)."""
    claims = (result or {}).get("claims") or [{}]
    status = str(claims[0].get("judge_status") or "unknown")
    return {"status": status, "error": claims[0].get("judge_error") if status != "completed" else None}


def _safe_error(exc: BaseException) -> str:
    text = str(exc)
    if SECRET.search(text):
        text = ""
    detail = f"{text[:300]}" if text else ""
    return f"核查没有完成（{type(exc).__name__}）。{detail}".strip()


class App:
    """One in-memory claim at a time. Hooks exist so tests can drive the same page."""

    def __init__(
        self,
        *,
        search: Callable[..., Any] | None = None,
        getter: Callable[[str], dict[str, Any]] | None = None,
        complete: Callable[[str, str], str] | None = None,
        extract: Callable[..., Any] | None = None,
        jobs_dir: Path | None = None,
        cache_dir: Path | None = None,
        sleeper: Callable[[float], None] | None = None,
        rng: Callable[[], float] | None = None,
        ingest: Callable[..., dict[str, Any]] | None = None,
        uploads_dir: Path | None = None,
        db_path: Path | None = None,
    ) -> None:
        self.ingest = ingest or ingest_document.ingest
        self.uploads_dir = uploads_dir or ((jobs_dir.parent / "uploads") if jobs_dir is not None else UPLOADS)
        self.uploads: dict[str, dict[str, Any]] = {}
        self._fetches: dict[str, dict[str, Any]] = {}
        self._ingest_slots = threading.BoundedSemaphore(2)
        self.search = search
        self.getter = getter
        self.complete = complete
        self.jobs_dir = jobs_dir or JOBS
        # The legacy pipeline default is a development/evaluation cache; the product keeps its own private cache.
        self.cache_dir = cache_dir or (acquire_url.CACHE if os.environ.get("FACTTHREAD_PAGE_CACHE_DIR") else self.jobs_dir.parent / "cache")
        self.sleeper = sleeper
        self.rng = rng
        self.allow_paid = False
        self.allow_openrouter = False
        self.jobs: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.article_message_lock = threading.Lock()
        self.runs_dir = (jobs_dir.parent / "runs") if jobs_dir is not None else (JOBS.parent / "runs")
        self.db_path = db_path or ((jobs_dir.parent / "factthread.db") if jobs_dir is not None else DB)
        for private_dir in (self.jobs_dir, self.runs_dir, self.uploads_dir, self.cache_dir):
            if private_dir is not None:
                Path(private_dir).mkdir(mode=0o700, parents=True, exist_ok=True)
                os.chmod(private_dir, 0o700)
        self.store = run_store.Store(self.db_path)
        self.events_cond = threading.Condition()
        self.auth = security.Auth()
        self.limiter = security.RateLimiter()
        self._restore()
        self.articles = article_mode.ArticleBook(
            view=public_view,
            extract=extract,
            search=search,
            getter=getter,
            complete=complete,
            cache_dir=self.cache_dir,
            articles_dir=(jobs_dir.parent / "articles") if jobs_dir is not None else (JOBS.parent / "articles"),
            sleeper=sleeper,
            rng=rng,
            documents=self.get_document,
            # The fetch lookup is process-wide and has no owner key; do not attach another user's URL provenance.
            fetch_lookup=None if self.auth.enabled else self._fetch_record,
        )
        self.articles.search_provider = lambda: product_search.for_check(self, {})   # t245u: same provider as typed claims

    def unified(self) -> Any:
        """M2 unified-input sessions (web/unified_input.py), created on first use; only reached with the flag on."""
        if getattr(self, "_unified", None) is None:
            import unified_input

            self._unified = unified_input.UnifiedSessions(self, offline=bool(getattr(self, "offline", False)))
        return self._unified

    def upload_info(self) -> dict[str, Any]:
        return {
            "max_bytes": ingest_document.MAX_UPLOAD_BYTES,
            "max_chars": ingest_document.MAX_TEXT_CHARS,
            "accepted": ["application/pdf", "image/png", "image/jpeg", "image/webp"],
            "ocr": ingest_document.ocr_status(),
            "authenticity_notice": ingest_document.AUTHENTICITY_NOTICE,
        }

    def upload(self, data: bytes, filename: Any = None) -> dict[str, Any]:
        """Parse one uploaded PDF/image into reviewable text. The file itself is never kept."""
        if not self._ingest_slots.acquire(blocking=False):
            raise RuntimeError("busy")
        try:
            document = self.ingest(data, filename)
        finally:
            self._ingest_slots.release()
        upload_id = None
        if document.get("ok"):
            upload_id = _job_id()
            self.uploads[upload_id] = document
            original_path = self.uploads_dir / f"{upload_id}.bin"
            metadata_path = self.uploads_dir / f"{upload_id}.json"
            created: list[Path] = []
            try:
                self.uploads_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.chmod(self.uploads_dir, 0o700)
                fd = os.open(original_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
                created.append(original_path)
                with os.fdopen(fd, "wb") as out:
                    out.write(data)
                document["original_retained"] = True
                fd = os.open(metadata_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
                created.append(metadata_path)
                with os.fdopen(fd, "w", encoding="utf-8") as out:
                    json.dump(document, out, ensure_ascii=False)
            except OSError:
                document["original_retained"] = False
                for path in created:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        security.log_exception("upload cleanup")
        out = ingest_document.public_summary(document)
        out["upload_id"] = upload_id
        out["original_retained"] = bool(document.get("original_retained"))
        out["text"] = document.get("text") or ""
        out["injection"] = document.get("injection")
        return out

    def get_document(self, upload_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[0-9a-f]{16}", str(upload_id or "")):
            return None
        if upload_id in self.uploads:
            return self.uploads[upload_id]
        path = self.uploads_dir / f"{upload_id}.json"
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(document, dict) and document.get("ok"):
            self.uploads[upload_id] = document
            return document
        return None

    def _article_original_id(self, article_id: str, owner: str | None = None) -> str:
        with self.articles.lock:
            article = self.articles._get(article_id)
            upload_id = str(article.get("source_document_id") or "")
        if not re.fullmatch(r"[0-9a-f]{16}", upload_id) or not self._mine("upload", upload_id, owner):
            raise KeyError(article_id)
        return upload_id

    def article_original(self, article_id: str, owner: str | None = None) -> tuple[bytes, str]:
        upload_id = self._article_original_id(article_id, owner)
        document = self.get_document(upload_id)
        try:
            fd = os.open(self.uploads_dir / f"{upload_id}.bin", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as source:
                data = source.read(ingest_document.MAX_UPLOAD_BYTES + 1)
        except OSError as exc:
            raise KeyError(article_id) from exc
        if not document or len(data) > ingest_document.MAX_UPLOAD_BYTES or hashlib.sha256(data).hexdigest() != document.get("sha256"):
            raise KeyError(article_id)
        if ingest_document.detect_kind(data) == "pdf":
            content_type = "application/pdf"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            content_type = "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            content_type = "image/jpeg"
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            content_type = "image/webp"
        else:
            raise KeyError(article_id)
        return data, content_type

    def delete_article_original(self, article_id: str, owner: str | None = None) -> None:
        upload_id = self._article_original_id(article_id, owner)
        try:
            (self.uploads_dir / f"{upload_id}.bin").unlink()
        except OSError as exc:
            raise KeyError(article_id) from exc

    def fetch_article(self, url: Any) -> dict[str, Any]:
        """Fetch a user-supplied article URL and return its body text for review."""
        if not isinstance(url, str):
            raise ValueError("请提供文章网址。")
        result = article_text.fetch_article(url, getter=self.getter)
        if result.get("ok"):
            record = {k: result.get(k) for k in (
                "url", "final_url", "http_status", "fetched_at", "content_type", "content_sha256", "text_sha256",
                "truncated", "paywall_suspected", "paywall_signals")}
            key = article_mode._sha(result["text"])
            with self.lock:
                self._fetches[key] = record
                while len(self._fetches) > 64:
                    self._fetches.pop(next(iter(self._fetches)))
        return result

    def _fetch_record(self, text_digest: str) -> dict[str, Any] | None:
        """The server's own record of fetching this exact article text, or None (pasted or edited text)."""
        with self.lock:
            record = self._fetches.get(text_digest)
        return dict(record) if record else None

    def start(
        self, claim: str, *, idempotency_key: Any = None, conversation_id: str | None = None, mode: Any = None,
        owner: str | None = None,
    ) -> dict[str, Any]:
        text = _claim(claim)
        run_mode = orchestrator.mode(mode)
        key = _idem(idempotency_key)
        if key:
            row = self.store.run_by_key(key)
            if row and row["id"] in self.jobs:
                view = self.snapshot(row["id"])
                view["idempotent_replay"] = True
                return view
        if conversation_id and not self.store.get_conversation(conversation_id):
            raise KeyError(conversation_id)
        with self.lock:
            same = [
                job for job in self.jobs.values()
                if job["claim"] == text and job.get("pipeline") and job.get("kind", "check") == "check"
                and job["status"] in {"done", "running"} and _job_mode(job) == run_mode
                and self._mine("run", job["id"], owner)
            ]
            # t245u: prefer the newest completed (or still running) run of this claim over an older failed one
            existing = next((job for job in reversed(same) if job["status"] == "running"
                             or _completed_run(((job.get("pipeline") or {}).get("claims") or [{}])[0])),
                            same[0] if same else None)
        if existing and existing["status"] not in ACTIVE:
            record = existing["pipeline"]["claims"][0]
            self._apply_shared_cooldown(record)
            stale = record.get("pipeline_version") != integrated_product.expected_version(search_evidence.PIPELINE_VERSION)
            if stale:
                with self.lock:
                    existing["status"] = "running"
                    existing["error"] = None
                self._spawn(existing, previous=existing.get("pipeline"))
                return _reused(self.snapshot(existing["id"]))
            if record.get("search_status") in search_evidence.SEARCH_DONE or record.get("fetches"):
                if _cooling(record):
                    return _reused(self.snapshot(existing["id"]))
                if self._view(record, existing.get("pipeline")).get("can_continue"):
                    return _reused(self.continue_job(existing["id"]))
                if _completed_run(record):
                    return _reused(self.snapshot(existing["id"]))
                # t245u: an earlier run that FAILED (search unavailable, no evidence acquired, execution failure, a
                # judge that never ran ...) is never shown again as the answer: fall through to a fresh run.
        # A cancelled or interrupted earlier run of the same claim: start again from its last
        # *saved* state (never from the partial work of the stopped run).
        with self.lock:
            earlier = next(
                (
                    job for job in reversed(list(self.jobs.values()))
                    if job["claim"] == text and job.get("pipeline") and job.get("kind", "check") == "check"
                    and job["status"] in {"cancelled", "interrupted"} and _job_mode(job) == run_mode
                    and self._mine("run", job["id"], owner)
                ),
                None,
            )
        meta: dict[str, Any] = {"mode": run_mode}
        understood = _user_claim_understanding(text)   # None when FACTTHREAD_CLAIM_UNDERSTANDING is off
        if understood is not None:
            meta["claim_understanding"] = understood
        planned = _user_claim_plan(text)   # None when FACTTHREAD_CLAIM_INTELLIGENCE is off (default)
        if planned is not None:
            meta["verification_plan"] = planned
        job = self._new_job(text, kind="check", conversation_id=conversation_id, idempotency_key=key, meta=meta)
        self._spawn(job, previous=_rekey(earlier.get("pipeline"), job["id"]) if earlier else None)
        return self.snapshot(job["id"])

    def continue_job(self, job_id: str) -> dict[str, Any]:
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if job["status"] in ACTIVE:
                raise RuntimeError("running")
            record = ((job.get("pipeline") or {}).get("claims") or [{}])[0]
            self._apply_shared_cooldown(record)
            if _cooling(record):
                raise RuntimeError("cooldown")
            fresh = self._view(record, job.get("pipeline"))
            if not fresh.get("can_continue"):
                raise RuntimeError("finished")
            job["status"] = "running"
            job["error"] = None
            previous = job.get("pipeline")
        self._spawn(job, previous=previous)
        return self.snapshot(job_id)

    def snapshot(self, job_id: str) -> dict[str, Any]:
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            record = ((job.get("pipeline") or {}).get("claims") or [None])[0]
            if record and job["status"] not in ACTIVE and job["status"] != "cancelled" and not job.get("offline"):
                self._apply_shared_cooldown(record)
                job["view"] = self._view(record, job.get("pipeline"))
            view = dict(job["view"])
            view["id"] = job["id"]
            view["status"] = job["status"]
            view["error"] = job["error"]
            view["kind"] = job.get("kind", "check")
            view["conversation_id"] = job.get("conversation_id")
            view["parent_run_id"] = job.get("parent_run_id")
            view["followup_type"] = job.get("followup_type")
            view["followup_label"] = FOLLOWUPS.get(job.get("followup_type") or "")
            view["can_cancel"] = job["status"] == "running"
            view["created_at"] = job.get("created_at")
            view["mode"] = _job_mode(job)
            meta = job.get("meta") or {}
            for field in ("answer", "reuse", "as_of", "notices", "cancel", "request_accounting", "claim_understanding",
                          "verification_plan", "search_provider"):
                if meta.get(field) is not None:
                    view[field] = meta[field]
            upload_id = job.get("upload_id")
            status = job["status"]
        note = self._annotations().get(job_id)
        if note:   # a historical run marked outside its record (e.g. retrieval_contaminated); the record is unchanged
            view["annotations"] = run_accounting.public_annotation(note)
            if "request_accounting" not in view and status not in ACTIVE:
                accounting = self._accounting(job_id, record, note)
                if accounting:
                    view["request_accounting"] = accounting
        if upload_id and job["status"] == "done":
            _mark_upload_evidence(view, self.get_document(upload_id), upload_id)
        return view

    def _spawn(self, job: dict[str, Any], previous: dict[str, Any] | None, **plan: Any) -> None:
        with self.lock:
            job["token"] = cancellation.Token()
            job["token"].labels = {"run_id": job["id"]}   # ledger entries name the run that sent them
            job["token"].force_fresh = bool(plan.get("force_fresh"))   # A1 recheck: every page is fetched live in this run
            job["status"] = "running"
            job["error"] = None
            job["_last_stage"] = None
            alpha = getattr(self, "alpha_session", None)
            if alpha:   # Private Alpha: each run names the session record (flags, code version, provider, model, budget)
                job.setdefault("meta", {})["alpha_session"] = alpha
        if getattr(self, "alpha_session", None):
            self.store.update_run(job["id"], status="running", error=None, meta=job.get("meta"))
        else:
            self.store.update_run(job["id"], status="running", error=None)
        self._emit(job, "status", {"status": "running"})
        thread = threading.Thread(target=self._run, args=(job, previous, plan), daemon=True)
        thread.start()

    def _run(self, job: dict[str, Any], previous: dict[str, Any] | None, plan: dict[str, Any] | None = None) -> None:
        plan = plan or {}
        token: cancellation.Token = job["token"]

        def progress(stage: str, record: dict[str, Any]) -> None:
            with self.lock:
                if job["status"] != "running":
                    return  # cancelling: the page keeps the last view, nothing new is shown
                job["view"] = self._view(record, active=stage)
                stages = job["view"].get("stages")
            signature = (stage, json.dumps(stages, sort_keys=True, ensure_ascii=False))
            if signature != job.get("_last_stage"):
                job["_last_stage"] = signature
                self._emit(job, "stage", {"stage": stage, "stages": stages})

        flags = orchestrator.mode_options(_job_mode(job), iterative_default=iterative.enabled())
        # Release Readiness B: the provider's real outcome, kept apart from the user-facing job status
        provider: dict[str, Any] = {"status": "stopped_before_next_request", "error": None}
        try:
            with cancellation.scope(token):
                # FACTTHREAD_SEARCH_PROVIDER (default: the shipped search): a configured provider replaces only the
                # default search; an injected search is kept; a missing key falls back with a notice on the run
                provider_search, search_info = product_search.for_check(self, plan)
                if provider_search is not None or search_info.get("fallback"):   # default runs: job meta unchanged
                    with self.lock:
                        meta = job.setdefault("meta", {})
                        meta["search_provider"] = {k: v for k, v in search_info.items() if k != "notice"}
                        if search_info.get("notice") and search_info["notice"] not in (meta.get("notices") or []):
                            meta["notices"] = [*(meta.get("notices") or []), search_info["notice"]]
                if integrated_product.enabled():   # UI flag (default off): the frozen Integrated 1.1 verifier
                    with self.lock:
                        job.setdefault("meta", {})["verifier"] = integrated_product.active_version()
                    overrides = dict(plan, search=provider_search) if provider_search is not None else plan
                    result = integrated_product.run(self, job, plan_overrides=overrides, progress=progress)
                else:
                    result = search_evidence.investigate(
                        [{"id": job["id"], "claim": job["claim"]}],
                        search=cancellation.guard(product_search.baseline(provider_search) if provider_search is not None
                                                  else plan.get("search", self.search)),
                        getter=cancellation.guard(plan.get("getter", self.getter)),
                        judge="llm",
                        allow_openrouter_fallback=self.allow_openrouter,
                        allow_paid=self.allow_paid,
                        cache_dir=plan.get("cache_dir", self.cache_dir),
                        complete=cancellation.guard(self.complete),
                        sleeper=cancellation.sleeper(self.sleeper or acquire_url.time.sleep),
                        rng=self.rng or acquire_url.random.random,
                        previous=previous,
                        checkpoint=self.jobs_dir / f"{job['id']}.json",
                        progress=progress,
                        iterative=flags["iterative"],
                        compound_policy=compound.enabled(),
                        skeptic=bool(plan.get("skeptic")) or flags["skeptic"],
                    )
                provider = _provider_from_result(result)
                if provider_search is not None:   # per-check search accounting (no key, no response bodies)
                    for rec in result.get("claims") or []:
                        rec["search_provider"] = {**search_info, **product_search.summary(provider_search)}
                        rec["search_provider"].pop("notice", None)
                cancellation.check()  # cancelled while the last request was on the wire: discard it
        except cancellation.Cancelled as exc:
            if getattr(exc, "provider_status", None):
                provider = {"status": exc.provider_status, "error": None}
            self._finish_cancelled(job, previous, provider)
            return
        except Exception as exc:  # noqa: BLE001 — the page shows a short failure, not a secret
            security.log_exception(f"run {job['id']}")   # the underlying error log is kept in every case
            error = _safe_error(exc)
            with self.lock:
                # race rule: the outcome is decided under self.lock; a cancel accepted earlier wins
                cancelled = token.is_set()
                if not cancelled:
                    job["status"] = "error"
                    job["error"] = error
            if cancelled:
                self._finish_cancelled(job, previous, {"status": _provider_status_of(exc), "error": error})
                return
            if self._store_accounting(job, None):
                self.store.update_run(job["id"], status="error", error=job["error"], meta=job.get("meta"))
            else:
                self.store.update_run(job["id"], status="error", error=job["error"])
            self._emit(job, "status", {"status": "error", "error": job["error"]})
            return
        try:
            with self.lock:
                if token.is_set():
                    cancelled = True
                else:
                    cancelled = False
                    # Rendering is part of the run: a failure must not leave the job running forever.
                    rendered = self._view(result["claims"][0], result)
                    job["pipeline"] = result
                    job["view"] = rendered
                    job["status"] = "done"
        except Exception as exc:  # noqa: BLE001 — fail closed if view construction fails
            security.log_exception(f"run {job['id']} view")
            error = _safe_error(exc)
            with self.lock:
                cancelled = token.is_set()
                if not cancelled:
                    job["status"] = "error"
                    job["error"] = error
            if cancelled:
                self._finish_cancelled(job, previous, {"status": "view_failed", "error": error})
                return
            if self._store_accounting(job, None):
                self.store.update_run(job["id"], status="error", error=error, meta=job.get("meta"))
            else:
                self.store.update_run(job["id"], status="error", error=error)
            self._emit(job, "status", {"status": "error", "error": error})
            return
        if cancelled:
            self._finish_cancelled(job, previous, provider)   # a verdict that arrived after the cancel: discarded
            return
        after = plan.get("after")
        if after is not None:
            try:
                after(job, result)
            except Exception:  # noqa: BLE001 — a reuse report must not hide the verdict
                security.log_exception()
        self._store_accounting(job, (result.get("claims") or [None])[0])
        self.store.update_run(job["id"], status="done", pipeline=_storable(result), view=job["view"], meta=job.get("meta"))
        self._emit(job, "result", {"view": self._safe_snapshot(job["id"])})
        self._emit(job, "status", {"status": "done"})

    # ------------------------------------------------------------------ request accounting (ledger is the authority)
    def _annotations(self) -> dict[str, dict[str, Any]]:
        return run_accounting.load_annotations()

    def _schedulers(self) -> list[Any]:
        out = []
        client = sys.modules.get("llm_client")
        if client is not None:
            out += list(getattr(client, "_SCHEDULERS", {}).values())
        dry = getattr(getattr(self, "offline_adapters", None), "_scheduler", None)
        if dry is not None:
            out.append(dry)
        return out

    def _accounting(self, job_id: str, record: dict[str, Any] | None,
                    note: dict[str, Any] | None = None) -> dict[str, Any] | None:
        try:
            entries = run_accounting.ledger_entries(self._schedulers())
            return run_accounting.summarize(job_id, entries, record, extra_ids=(note or {}).get("ledger_request_ids") or (),
                                            source_note=(note or {}).get("accounting_note"))
        except Exception:  # noqa: BLE001 — accounting is display data; it never decides an outcome
            security.log_exception(f"accounting {job_id}")
            return None

    def _store_accounting(self, job: dict[str, Any], record: dict[str, Any] | None) -> bool:
        """Keep the run's ledger view in its meta (export/view) and in its product record. False when none."""
        accounting = self._accounting(job["id"], record)
        if not accounting:
            return False
        with self.lock:
            job.setdefault("meta", {})["request_accounting"] = accounting
            if record is not None:
                record["request_accounting"] = accounting
        return True

    def _safe_snapshot(self, job_id: str) -> dict[str, Any] | None:
        try:
            return self.snapshot(job_id)
        except KeyError:  # deleted while it ran
            return None

    # ------------------------------------------------------------------ Slice 12: runs, events, cancel
    def _blank_view(self, claim: str) -> dict[str, Any]:
        return self._view({"claim": claim, "search_status": "not_run", "fetch_status": "not_run", "judge_status": "not_run"})

    def _new_job(self, claim: str, *, kind: str, status: str = "running", **fields: Any) -> dict[str, Any]:
        job_id = _job_id()
        job = {
            "id": job_id,
            "claim": claim,
            "status": status,
            "error": None,
            "pipeline": fields.get("pipeline"),
            "view": fields.get("view") or self._blank_view(claim),
            "kind": kind,
            "conversation_id": fields.get("conversation_id"),
            "parent_run_id": fields.get("parent_run_id"),
            "followup_type": fields.get("followup_type"),
            "upload_id": fields.get("upload_id"),
            "meta": fields.get("meta") or {},
            "offline": bool(fields.get("offline")),
            "created_at": run_store.now(),
            "token": None,
        }
        self.store.create_run(
            job_id, kind=kind, claim=claim, status=status,
            conversation_id=job["conversation_id"], parent_run_id=job["parent_run_id"],
            followup_type=job["followup_type"], upload_id=job["upload_id"],
            idempotency_key=fields.get("idempotency_key"), meta=job["meta"], view=job["view"],
        )
        with self.lock:
            self.jobs[job_id] = job
        return job

    def _restore(self) -> None:
        """Reload run history after a restart. A run that was in flight is marked interrupted, never done."""
        for row in self.store.all_runs():
            status = row["status"]
            if status in ACTIVE:
                status = "interrupted"
                self.store.update_run(row["id"], status=status)
                self.store.add_event(row["id"], "status", {"status": "interrupted"})
            view = row.get("view") or self._blank_view(row["claim"])
            meta = row.get("meta") or {}
            if status in {"cancelled", "interrupted"}:
                view = self._stopped_view(row["claim"], status, (meta.get("cancel") or {}).get("stages")
                                          if status == "cancelled" else None)
            self.jobs[row["id"]] = {
                "id": row["id"], "claim": row["claim"], "status": status, "error": row.get("error"),
                "pipeline": row.get("pipeline"), "view": view, "kind": row.get("kind") or "check",
                "conversation_id": row.get("conversation_id"), "parent_run_id": row.get("parent_run_id"),
                "followup_type": row.get("followup_type"), "upload_id": row.get("upload_id"), "meta": meta,
                "offline": bool(meta.get("offline")), "created_at": row.get("created_at"), "token": None,
            }

    def _stopped_view(self, claim: str, status: str, stages: dict[str, Any] | None = None) -> dict[str, Any]:
        view = self._blank_view(claim)
        if stages:   # cancelled: finished stages stay finished, the stage that was running shows cancelled
            view["stages"] = copy.deepcopy(stages)
        elif status == "cancelled":   # cancelled before stages were saved (pre-remediation record): unknown, not "not started"
            for stage in (view.get("stages") or {}).values():
                if isinstance(stage, dict):
                    stage["status"] = "unknown"
                    stage["label"] = "未记录"
        view["verdict"] = None
        view["verdict_label"] = None
        view["explanation"] = None
        view["status_note"] = (
            "已取消：之后的搜索、读取和模型调用都没有再发出，本次核查没有发布结论。"
            if status == "cancelled"
            else "服务重启时这项核查还没完成，没有发布结论。可以重新提交。"
        )
        return view

    def _finish_cancelled(self, job: dict[str, Any], previous: dict[str, Any] | None,
                          provider: dict[str, Any] | None = None) -> None:
        """Final job status ``cancelled``. ``meta.cancel`` keeps what the provider really did (completed /
        timeout / rate_limited / error:<Type> / stopped_before_next_request) and its error text; a verdict that came
        back after the cancel is never published."""
        checkpoint = self.jobs_dir / f"{job['id']}.json"
        provider = dict(provider or {"status": "stopped_before_next_request", "error": None})
        with self.lock:
            stages = _cancelled_stages((job.get("view") or {}).get("stages"), (job.get("_last_stage") or (None,))[0])
            job["status"] = "cancelled"
            job["error"] = None
            job.setdefault("meta", {})["cancel"] = {
                "accepted": True, "job_status": "cancelled", "provider_status": provider.get("status"),
                "provider_error": provider.get("error"),
                "verdict_discarded": provider.get("status") == "completed",
                "note": "Requests already sent were not interrupted and still count against quota; "
                        "nothing is resent automatically.",
                "stages": stages}
            job["pipeline"] = previous  # the last saved state, not the stopped run's partial work
            job["view"] = self._stopped_view(job["claim"], "cancelled", stages)
        self._store_accounting(job, None)
        try:
            if previous:
                checkpoint.write_text(json.dumps(previous, ensure_ascii=False), encoding="utf-8")
            else:
                checkpoint.unlink(missing_ok=True)
        except OSError:
            pass
        self.store.update_run(job["id"], status="cancelled", pipeline=_storable(previous), view=job["view"],
                              meta=job.get("meta"))
        self._emit(job, "status", {"status": "cancelled", "view": self._safe_snapshot(job["id"])})

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if job["status"] != "running" or job.get("token") is None:
                raise RuntimeError("not_running")
            job["token"].cancel("user")
            job["status"] = "cancelling"
        self.store.update_run(job_id, status="cancelling")
        self._emit(job, "status", {"status": "cancelling"})
        return self.snapshot(job_id)

    def _emit(self, job: dict[str, Any], event_type: str, data: dict[str, Any]) -> int:
        try:
            seq = self.store.add_event(job["id"], event_type, data)
        except Exception:  # noqa: BLE001 — a deleted run has no event log
            return 0
        with self.events_cond:
            self.events_cond.notify_all()
        return seq

    def events_after(self, job_id: str, after: int, timeout: float) -> tuple[list[dict[str, Any]], str]:
        """Events newer than ``after``; waits up to ``timeout`` for one. Returns (events, current status)."""
        deadline = time.monotonic() + timeout
        while True:
            with self.lock:
                job = self.jobs.get(job_id)
                if job is None:
                    raise KeyError(job_id)
                status = job["status"]
            events = self.store.events(job_id, after)
            if events or status in run_store.TERMINAL:
                return events, status
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return [], status
            with self.events_cond:
                self.events_cond.wait(min(remaining, 1.0))

    # ------------------------------------------------------------------ conversations
    def create_conversation(self, title: Any = "") -> dict[str, Any]:
        return self.store.create_conversation(_job_id(), str(title or "").strip()[:200])

    def list_conversations(self, limit: Any = 50, offset: Any = 0, owner: str | None = None) -> dict[str, Any]:
        try:
            limit_n, offset_n = int(limit or 50), int(offset or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("分页参数不对。") from exc
        return {"conversations": self.store.list_conversations(limit_n, offset_n, owner=owner if self.auth.enabled else None)}

    def _mine(self, kind: str, object_id: str, owner: str | None) -> bool:
        """Ownership is enforced only with auth on; reuse across users is never allowed then."""
        if owner is None or not self.auth.enabled:
            return True
        return self.store.owner_of(kind, object_id) == owner

    def conversation(self, conversation_id: str) -> dict[str, Any]:
        conv = self.store.get_conversation(conversation_id)
        if conv is None:
            raise KeyError(conversation_id)
        messages = self.store.messages(conversation_id)
        runs = {}
        articles = {}
        for message in messages:
            run_id = message.get("run_id")
            if run_id and run_id not in runs and run_id in self.jobs:
                runs[run_id] = self.snapshot(run_id)
            article_id = (message.get("meta") or {}).get("article_id")
            if article_id and article_id not in articles:
                try:
                    articles[article_id] = self.article_view(self.articles.snapshot(article_id))
                except KeyError:
                    pass
        return {**conv, "messages": messages, "runs": runs, "articles": articles}

    def rename_conversation(self, conversation_id: str, title: Any) -> dict[str, Any]:
        if self.store.get_conversation(conversation_id) is None:
            raise KeyError(conversation_id)
        title = str(title or "").strip()
        if not title:
            raise ValueError("Conversation title cannot be empty.")
        self.store.rename_conversation(conversation_id, title)
        return self.store.get_conversation(conversation_id) or {}

    def post_message(self, conversation_id: str, payload: dict[str, Any], owner: str | None = None) -> dict[str, Any]:
        if self.store.get_conversation(conversation_id) is None:
            raise KeyError(conversation_id)
        if payload.get("article_error"):
            with self.article_message_lock:
                key = _idem(payload.get("idempotency_key"))
                if key and any((m.get("meta") or {}).get("article_error_key") == key for m in self.store.messages(conversation_id)):
                    return {"conversation_id": conversation_id, "idempotent_replay": True}
                meta = {"article_error_key": key}
                self.store.add_message(_job_id(), conversation_id, "user", "article", str(payload.get("text") or "")[:MAX_CLAIM], meta=meta)
                self.store.add_message(_job_id(), conversation_id, "assistant", "note", str(payload["article_error"])[:500], meta=meta)
                return {"conversation_id": conversation_id}
        if isinstance(payload.get("article"), dict):
            with self.article_message_lock:
                article = payload["article"]
                key = _idem(payload.get("idempotency_key"))
                if key:
                    for message in self.store.messages(conversation_id):
                        meta = message.get("meta") or {}
                        if meta.get("article_key") == key and meta.get("article_id"):
                            return {"conversation_id": conversation_id, "article": self.article_view(self.articles.snapshot(meta["article_id"])), "idempotent_replay": True}
                view = self.articles.start_extract(article.get("text"), article.get("article_source_url"), article.get("upload_id"),
                                                   can_reuse=lambda aid: False)
                if owner and self.auth.enabled:
                    self.store.set_owner("article", view["id"], owner)
                meta = {"article_id": view["id"], "article_key": key}
                self.store.add_message(_job_id(), conversation_id, "user", "article", str(payload.get("text") or "")[:MAX_CLAIM], meta=meta)
                self.store.add_message(_job_id(), conversation_id, "assistant", "article", "", meta=meta)
                return {"conversation_id": conversation_id, "article": self.article_view(view)}
        key = _idem(payload.get("idempotency_key"))
        if key:
            row = self.store.run_by_key(key)
            if row and row["id"] in self.jobs:
                return {"conversation_id": conversation_id, "run": self.snapshot(row["id"]), "idempotent_replay": True,
                        "messages": [m for m in self.store.messages(conversation_id) if m.get("run_id") == row["id"]]}
        text = str(payload.get("text") or "").strip()[:MAX_CLAIM]
        followup = payload.get("followup")
        if followup:
            if not isinstance(followup, dict):
                raise ValueError("追问格式不对。")
            ftype = str(followup.get("type") or "")
            view = self.followup(
                str(followup.get("run_id") or ""), ftype, conversation_id=conversation_id, text=text,
                as_of=followup.get("as_of"), upload_id=followup.get("upload_id"), idempotency_key=key,
                claim=followup.get("claim"),
            )
            user_text = text or FOLLOWUPS.get(ftype, ftype)
            kind = "followup"
        else:
            view = self.start(text, idempotency_key=key, conversation_id=conversation_id, mode=payload.get("mode"), owner=owner)
            user_text = text
            kind = "claim"
        meta = {"followup_type": view.get("followup_type"), "reused_run": bool(view.get("reused"))}
        if view.get("reused") and view.get("conversation_id") != conversation_id:
            meta["reused_from_conversation"] = view.get("conversation_id")
        user = self.store.add_message(_job_id(), conversation_id, "user", kind, user_text, run_id=view["id"])
        reply = self.store.add_message(_job_id(), conversation_id, "assistant", "run", "", run_id=view["id"], meta=meta)
        return {"conversation_id": conversation_id, "run": view, "messages": [user, reply]}

    def delete_conversation(self, conversation_id: str) -> dict[str, Any]:
        with self.article_message_lock:
            if self.store.get_conversation(conversation_id) is None:
                raise KeyError(conversation_id)
            article_ids = {str((m.get("meta") or {}).get("article_id")) for m in self.store.messages(conversation_id)
                           if (m.get("meta") or {}).get("article_id")}
            runs = self.store.delete_conversation(conversation_id)
            with self.articles.lock:
                uploads = {aid: str((self.articles.articles.get(aid) or {}).get("source_document_id") or "") for aid in article_ids}
                all_uploads = [str(a.get("source_document_id") or "") for a in self.articles.articles.values()]
            originals_failed = 0
            for aid, upload_id in uploads.items():
                if (not re.fullmatch(r"[0-9a-f]{16}", upload_id) or self.store.article_in_use(aid)
                        or all_uploads.count(upload_id) != 1 or self.store.upload_in_use(upload_id)):
                    continue
                try:
                    (self.uploads_dir / f"{upload_id}.bin").unlink(missing_ok=True)
                except OSError:
                    originals_failed += 1
                    security.log_exception("delete conversation original")
        for run in runs:
            self._drop_run_artifacts(run["id"], run.get("upload_id"))
        self.store.drop_owner("conversation", conversation_id)
        return {"deleted": True, "runs_deleted": len(runs), "originals_failed": originals_failed}

    def delete_run(self, job_id: str) -> dict[str, Any]:
        with self.lock:
            job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        self.store.delete_run(job_id)
        self._drop_run_artifacts(job_id, job.get("upload_id"))
        return {"deleted": True}

    def _drop_run_artifacts(self, job_id: str, upload_id: str | None) -> None:
        with self.lock:
            job = self.jobs.pop(job_id, None)
        if job and job.get("token") is not None and job["status"] in ACTIVE:
            job["token"].cancel("deleted")
        for path in (self.jobs_dir / f"{job_id}.json",):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(self.runs_dir / job_id, ignore_errors=True)
        self.store.drop_owner("run", job_id)
        if upload_id and re.fullmatch(r"[0-9a-f]{16}", upload_id) and not self.store.upload_in_use(upload_id):
            if not self._upload_used_by_article(upload_id):
                self.uploads.pop(upload_id, None)
                try:
                    (self.uploads_dir / f"{upload_id}.json").unlink(missing_ok=True)
                    (self.uploads_dir / f"{upload_id}.bin").unlink(missing_ok=True)
                except OSError:
                    pass

    def purge_older_than(self, days: float, *, apply: bool = False) -> dict[str, Any]:
        """Retention (Slice 14). Removes conversations not updated, and stand-alone runs not created,
        within ``days``, plus saved articles and uploads whose file is older and no longer referenced.
        Running work is never removed. ``apply=False`` only reports what would go."""
        from datetime import timedelta

        if days <= 0:
            raise ValueError("days must be > 0")
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        stamp = cutoff.isoformat()
        conversations = [row["id"] for row in self.store.conversations_older_than(stamp)]
        with self.lock:
            active = {job_id for job_id, job in self.jobs.items() if job["status"] in ACTIVE}
        runs = [row["id"] for row in self.store.runs_older_than(stamp)
                if not row.get("conversation_id") and row["id"] not in active]
        old_files = lambda folder: [  # noqa: E731
            path for path in (Path(folder).glob("*.json") if folder and Path(folder).is_dir() else [])
            if datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < cutoff
        ]
        with self.articles.lock:
            running_articles = {aid for aid, art in self.articles.articles.items() if art.get("status") == "running"}
        articles = [path for path in old_files(self.articles.articles_dir) if path.stem not in running_articles]
        report = {"cutoff": stamp, "apply": apply, "conversations": len(conversations), "runs": len(runs),
                  "articles": len(articles), "uploads": 0}
        if not apply:
            report["uploads"] = len(old_files(self.uploads_dir))
            return report
        for conversation_id in conversations:
            try:
                self.delete_conversation(conversation_id)
            except KeyError:
                pass
        for run_id in runs:
            try:
                self.delete_run(run_id)
            except KeyError:
                self.store.delete_run(run_id)
        for path in articles:
            with self.articles.lock:
                self.articles.articles.pop(path.stem, None)
            path.unlink(missing_ok=True)
            self.store.drop_owner("article", path.stem)
        for path in old_files(self.uploads_dir):
            upload_id = path.stem
            if self.store.upload_in_use(upload_id) or self._upload_used_by_article(upload_id):
                continue
            self.uploads.pop(upload_id, None)
            path.unlink(missing_ok=True)
            (self.uploads_dir / f"{upload_id}.bin").unlink(missing_ok=True)
            self.store.drop_owner("upload", upload_id)
            report["uploads"] += 1
        return report

    def purge_expired_pages(self, *, apply: bool = False) -> dict[str, Any]:
        """Slice 15: delete saved page copies older than the page-cache TTL that no saved run or article
        refers to. A copy a saved run read is kept even when expired: the citation audit re-checks that
        run's quotes against it, so deleting it would weaken the audit of an answer already shown.
        (A *reused* copy is another matter: past the TTL it is read again, see ``acquire_url``.)"""
        ttl = acquire_url.page_ttl_seconds()
        report: dict[str, Any] = {"ttl_hours": None if ttl is None else ttl / 3600, "apply": apply,
                                  "expired": 0, "kept_referenced": 0, "deleted": 0}
        if ttl is None:
            return report
        cache = self._cache()
        expired = acquire_url.expired_pages(cache, ttl)
        report["expired"] = len(expired)
        referenced = self._referenced_pages(cache)
        doomed = [path for path in expired if path not in referenced]
        report["kept_referenced"] = len(expired) - len(doomed)
        if not apply:
            report["deleted"] = len(doomed)
            return report
        for path in doomed:
            with acquire_url._page_lock(path):
                try:  # re-check under the lock: a read may have just refreshed it
                    page = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    page = None
                if acquire_url.page_expired(page, ttl):
                    path.unlink(missing_ok=True)
                    report["deleted"] += 1
        return report

    def _referenced_pages(self, cache: Path) -> set[Path]:
        records: list[dict[str, Any]] = []
        with self.lock:
            for job in self.jobs.values():
                records += list(((job.get("pipeline") or {}).get("claims")) or [])
        with self.articles.lock:
            for article in self.articles.articles.values():
                records += list((article.get("records") or {}).values())
                for history in (article.get("attempt_history") or {}).values():
                    records += list(history)
        out: set[Path] = set()
        for record in records:
            for fetch in (record or {}).get("fetches") or []:
                for url in {fetch.get("url"), fetch.get("final_url")} - {None}:
                    out.add(acquire_url._page_cache_path(cache, str(url)))
        return out

    def _upload_used_by_article(self, upload_id: str) -> bool:
        folder = self.articles.articles_dir if hasattr(self.articles, "articles_dir") else None
        if not folder or not Path(folder).exists():
            return False
        for path in Path(folder).glob("*.json"):
            try:
                if upload_id in path.read_text(encoding="utf-8"):
                    return True
            except OSError:
                continue
        return False

    def feedback(self, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if job_id not in self.jobs:
            raise KeyError(job_id)
        rating = str(payload.get("rating") or "")
        if rating not in {"helpful", "not_helpful", "wrong_verdict", "bad_citation"}:
            raise ValueError("反馈类型不对。")
        out = self.store.add_feedback(job_id, rating, str(payload.get("note") or ""))
        try:
            self.record_feedback({"run_id": job_id, "rating": rating, "note": payload.get("note") or ""})
        except Exception:  # noqa: BLE001 — store write already succeeded
            security.log_exception("feedback-file")
        return out

    def export(self, job_id: str, fmt: str = "json", *, english: bool = False) -> tuple[str, str]:
        view = self.snapshot(job_id)
        events = [{"seq": e["seq"], "type": e["type"], "created_at": e["created_at"],
                   "stage": e["data"].get("stage"), "status": e["data"].get("status")} for e in self.store.events(job_id)]
        if english:
            view = ui_text_en.translate(view)
        if fmt == "md":
            return _markdown(view, events, english=english), "text/markdown; charset=utf-8"
        payload = {"export_version": 1, "exported_at": run_store.now(), "run": view, "events": events,
                   "feedback": self.store.feedback(job_id)}
        if view.get("request_accounting"):   # product record side, to check against the ledger view
            payload["record_requests"] = self._record_requests(job_id)
        if english:
            payload = ui_text_en.translate(payload)
        return json.dumps(payload, ensure_ascii=False, indent=2), "application/json; charset=utf-8"

    def record_feedback(self, payload: dict[str, Any], *, owner: str | None = None) -> dict[str, Any]:
        """Append a local feedback line (no external service). Used by the chat feedback control and per-run ratings."""
        row = {
            "at": run_store.now(),
            "owner": owner or "local",
            "run_id": str(payload.get("run_id") or "")[:32] or None,
            "rating": str(payload.get("rating") or "")[:40] or None,
            "note": str(payload.get("note") or "")[:4000],
        }
        folder = (self.jobs_dir.parent if self.jobs_dir is not None else Path(ROOT) / "data" / "web")
        path = folder / "feedback.jsonl"
        folder.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False) + "\n"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return {"ok": True, "stored": "local-file"}

    def _record_requests(self, job_id: str) -> list[dict[str, Any]]:
        with self.lock:
            job = self.jobs.get(job_id) or {}
            record = ((job.get("pipeline") or {}).get("claims") or [None])[0] or {}
        return [{"purpose": r.get("purpose"), "round": r.get("round", 1), "provider": r.get("provider"),
                 "model": r.get("model"), "scheduler_request_ids": r.get("scheduler_request_ids") or [],
                 "usage": {k: (r.get("usage") or {}).get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
                 "elapsed_s": r.get("elapsed_s")} for r in record.get("judge_requests") or []]

    # ------------------------------------------------------------------ follow-ups
    def clarify(self, job_id: str, choice: str, answer: str = "", *, owner: str | None = None) -> dict[str, Any]:
        """t245u: answer a ``clarification_required`` run. The user's chosen reading (or own answer) becomes an explicit
        claim (integrated_product.clarified_claim) that is checked as a new run in the same conversation; the
        original run is kept unchanged and linked from the new one's meta."""
        with self.lock:
            job = self.jobs[job_id]
            if not self._mine("run", job_id, owner):
                raise KeyError(job_id)
            if job["status"] in ACTIVE:
                raise RuntimeError("running")
            record = ((job.get("pipeline") or {}).get("claims") or [None])[0]
        if record is None:
            raise ValueError("This check does not need clarification.")
        claim = integrated_product.clarified_claim(record, str(choice or ""), str(answer or "")[:MAX_CLAIM])
        view = self.start(claim, conversation_id=job.get("conversation_id"), mode=_job_mode(job), owner=owner)
        with self.lock:
            new = self.jobs.get(view["id"])
            if new is not None and new is not job:
                new.setdefault("meta", {})["clarification"] = {"of_run": job_id, "choice": choice, "original_claim": job["claim"]}
                self.store.update_run(view["id"], meta=new["meta"])
        conversation_id = job.get("conversation_id")
        if conversation_id and self._mine("conversation", conversation_id, owner) and self.store.get_conversation(conversation_id) is not None:
            self.store.add_message(_job_id(), conversation_id, "user", "clarification", "Clarification: " + claim, run_id=view["id"])
            self.store.add_message(_job_id(), conversation_id, "assistant", "run", "", run_id=view["id"],
                                   meta={"clarification_of": job_id})
        view["clarification_of"] = job_id
        return view

    def followup(
        self, parent_id: str, ftype: str, *, conversation_id: str | None = None, text: str = "",
        as_of: Any = None, upload_id: Any = None, idempotency_key: str | None = None, claim: Any = None,
    ) -> dict[str, Any]:
        """A follow-up is its own run, linked to the run it asks about. Reused evidence is listed, never silent."""
        if ftype not in FOLLOWUPS:
            raise ValueError("不支持这种追问。")
        with self.lock:
            parent = self.jobs.get(parent_id) if parent_id else None
        if parent_id and parent is None:
            raise KeyError(parent_id)
        if parent is not None and parent["status"] in ACTIVE:
            raise RuntimeError("running")
        record = (((parent or {}).get("pipeline") or {}).get("claims") or [None])[0]
        base_claim = (parent or {}).get("claim") or (_claim(claim) if claim else "")
        if not base_claim:
            raise ValueError("请先选一项核查，或写出要核查的说法。")
        common = {"conversation_id": conversation_id, "parent_run_id": parent_id or None, "followup_type": ftype,
                  "idempotency_key": idempotency_key}
        if ftype in {"compare_evidence", "find_primary_source"}:
            if record is None:
                raise ValueError("这项核查还没有保存的证据，可以先重新核查。")
            answer = _compare_answer(record, parent) if ftype == "compare_evidence" else _primary_answer(record, parent)
            reuse = _reuse_rows(record, None, parent_id, self._cache())
            meta = {"answer": answer, "reuse": reuse, "offline": True,
                    "notices": ["这条回答只用了已保存的证据，没有新的搜索、读取或模型调用。"]}
            job = self._new_job(base_claim, kind="followup", status="done", meta=meta, offline=True,
                                view=self._blank_view(base_claim), **common)
            self._emit(job, "result", {"view": self.snapshot(job["id"])})
            self._emit(job, "status", {"status": "done"})
            return self.snapshot(job["id"])
        if ftype == "challenge":
            if record is None or not record.get("fetches"):
                raise ValueError("这项核查还没有读到的页面，可以先重新核查。")
            notices = [
                "重新判断用的是已保存且未过期的页面原文，并另做一轮独立的反向搜索；超过保存期限的页面会重新读取（每个页面是复用还是重读，列在“复用的证据”里）。",
                "你写的质疑理由已记录在对话里，但没有发给模型：未经核实的说法不能当证据。",
            ]
            job = self._new_job(base_claim, kind="followup", meta={"notices": notices, "challenge_text": text[:2000]}, **common)
            previous = _rekey(parent.get("pipeline"), job["id"])
            rec = previous["claims"][0]
            for field in ("verdict", "explanation", "citation_passed", "validation_status"):
                rec[field] = None
            rec["judge_status"] = "not_run"
            rec["evidence_refs"] = []
            for field in ("counter_search", "adjudication", "primary_outcome"):
                rec.pop(field, None)
            times = {url: _cache_time(self._cache(), url) for url in _fetch_rows(record)}
            self._spawn(job, previous, skeptic=True,
                        after=lambda j, result: self._after_reuse(j, result, record, parent_id, self._cache(), times))
            return self.snapshot(job["id"])
        if ftype == "recheck":
            notices = ["重新搜索并重新读取所有页面，不使用之前保存的页面副本。"]
            stamp = _as_of(as_of)
            if stamp and stamp < datetime.now(timezone.utc).date().isoformat():
                notices.append(
                    f"你要求按 {stamp} 的情况核查。FactThread 只能读到网页今天的版本，读不到当时的版本；"
                    "结论反映的是今天检索到的证据。"
                )
            job = self._new_job(base_claim, kind="followup", meta={"notices": notices, "as_of": stamp or run_store.now()[:10]}, **common)
            cache = self.runs_dir / job["id"] / "pages"
            self._spawn(job, None, cache_dir=cache, force_fresh=True,
                        after=lambda j, result: self._after_reuse(j, result, record, parent_id, cache))
            return self.snapshot(job["id"])
        # upload_evidence
        document = self.get_document(str(upload_id or ""))
        if document is None:
            raise ValueError("没有找到这份上传的文件，请重新上传。")
        if not str(document.get("text") or "").strip():
            raise ValueError("这份文件没有可读的文字。")
        notices = ["这次判断只用你上传的文件作证据，没有搜索网页；文件不是独立来源，结论不代表已被其他来源证实。"]
        status = document.get("parse_status")
        if status in {"ocr", "ocr_low_confidence"}:
            notices.append("文件文字来自 OCR 识别，可能有识别错误；引用处请对照原图核对。")
        if status == "partial":
            notices.append("文件有部分页面没有读出文字，那些页面上的内容没有被使用。")
        if document.get("truncated"):
            notices.append("文件超过字数上限，后面的页面没有被使用。")
        if document.get("kind") == "image":
            notices.append(ingest_document.AUTHENTICITY_NOTICE)
        article_id = ((parent or {}).get("meta") or {}).get("article_id")
        if article_id and str(upload_id) == (self.articles.articles.get(article_id) or {}).get("source_document_id"):
            notices.append("这份文件就是这篇文章本身（论点就是从它里面提取的），所以它只能说明文章写了什么，不能证明文章写的是真的。")
        job = self._new_job(base_claim, kind="followup", upload_id=str(upload_id), meta={"notices": notices}, **common)
        url = f"https://{UPLOAD_HOST}/{upload_id}"
        page = _document_html(document)
        title = str(document.get("filename") or "上传的文件")

        def search(query: str, limit: int) -> tuple[list[dict[str, str]], None]:
            return [{"url": url, "title": title, "quote": ""}], None

        def getter(target: str) -> dict[str, Any]:
            if target != url:
                return {"http_status": None, "final_url": target, "raw": "", "truncated": False,
                        "error": "只读取上传的文件，不访问其他网址。"}
            return {"http_status": 200, "final_url": url, "raw": page, "truncated": False, "error": None}

        self._spawn(job, None, search=search, getter=getter, cache_dir=self.runs_dir / job["id"] / "pages")
        return self.snapshot(job["id"])

    # ------------------------------------------------------------------ Slice 15: article-claim follow-ups
    def article_followup(
        self, article_id: str, candidate_id: Any, ftype: str, *, text: str = "", as_of: Any = None,
        upload_id: Any = None, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Follow-ups on one checked article claim reuse the single-claim machinery unchanged.

        The claim's saved result is copied into a hidden parent run (kind ``article_claim``, linked to the
        article and candidate). The follow-up is an ordinary run whose parent is that copy, so reuse
        reporting, the cancel token, the offline types and the upload-as-evidence rules are the same code
        path as on /chat. A claim that was re-checked gets a new parent; older follow-ups are marked stale.
        """
        key = _idem(idempotency_key)
        if key:
            row = self.store.run_by_key(key)
            if row and row["id"] in self.jobs:
                view = self.snapshot(row["id"])
                view["idempotent_replay"] = True
                return view
        info = self.articles.claim_record(article_id, str(candidate_id or ""))
        parent = self._article_parent(article_id, info)
        return self.followup(parent["id"], ftype, text=text, as_of=as_of, upload_id=upload_id, idempotency_key=key)

    def _article_parent(self, article_id: str, info: dict[str, Any]) -> dict[str, Any]:
        record = info["record"]
        sha = hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]
        link = {"article_id": article_id, "candidate_id": info["candidate_id"], "pipeline_id": info["pipeline_id"],
                "record_sha": sha}
        with self.lock:
            for job in self.jobs.values():
                meta = job.get("meta") or {}
                if job.get("kind") == "article_claim" and all(meta.get(k) == v for k, v in link.items()):
                    return job
        pipeline = None
        if record is not None:
            record = copy.deepcopy(record)
            pipeline = {"claims": [record], "pipeline_version": record.get("pipeline_version")}
        meta = dict(link, mode=info.get("mode"), hidden=True)
        view = self._view(record, pipeline) if record else self._blank_view(info["claim"])
        job = self._new_job(info["claim"], kind="article_claim", status="done", pipeline=pipeline, view=view,
                            meta=meta, offline=True)
        self.store.update_run(job["id"], status="done", pipeline=_storable(pipeline), view=view, meta=meta)
        return job

    def article_followups(self, article_id: str) -> dict[str, list[dict[str, Any]]]:
        """Follow-up runs per candidate, oldest first. ``stale`` = the claim was re-checked after they ran."""
        with self.lock:
            parents = {
                job["id"]: job.get("meta") or {}
                for job in self.jobs.values()
                if job.get("kind") == "article_claim" and (job.get("meta") or {}).get("article_id") == article_id
            }
            kids = [job["id"] for job in self.jobs.values() if job.get("parent_run_id") in parents]
        latest: dict[str, str] = {}
        for pid, meta in sorted(parents.items(), key=lambda kv: (self.jobs[kv[0]].get("created_at") or "")):
            latest[meta["candidate_id"]] = pid
        out: dict[str, list[dict[str, Any]]] = {}
        for job_id in kids:
            try:
                view = self.snapshot(job_id)
            except KeyError:
                continue
            meta = parents[view["parent_run_id"]]
            out.setdefault(meta["candidate_id"], []).append(_followup_summary(view, stale=latest.get(meta["candidate_id"]) != view["parent_run_id"]))
        for rows in out.values():
            rows.sort(key=lambda row: row.get("created_at") or "")
        return out

    def article_report(self, article_id: str, fmt: str = "json", *, english: bool = False) -> tuple[str, str]:
        view = self.article_view(self.articles.snapshot(article_id))
        if english:
            view = ui_text_en.translate(view)
        report = article_report.build(view)
        if english:
            report = ui_text_en.translate(report)
        if fmt == "md":
            return article_report.markdown(report, english=english), "text/markdown; charset=utf-8"
        payload = {"export_version": 1, "exported_at": run_store.now(), "report": report}
        return json.dumps(payload, ensure_ascii=False, indent=2), "application/json; charset=utf-8"

    def article_view(self, view: dict[str, Any]) -> dict[str, Any]:
        """An article snapshot plus each claim's follow-ups (display data only; never changes a verdict)."""
        try:
            upload_id = self._article_original_id(view["id"])
            view["original_available"] = (self.uploads_dir / f"{upload_id}.bin").is_file()
        except KeyError:
            view["original_available"] = False
        followups = self.article_followups(view["id"])
        for claim in view.get("claims") or []:
            claim["followups"] = followups.get(claim.get("candidate_id"), [])
        return view

    def _cache(self) -> Path:
        return self.cache_dir or acquire_url.CACHE

    def _after_reuse(
        self, job: dict[str, Any], result: dict[str, Any], before: dict[str, Any] | None, parent_id: str, cache_after: Path,
        times_before: dict[str, str | None] | None = None,
    ) -> None:
        after = (result.get("claims") or [None])[0]
        job.setdefault("meta", {})["reuse"] = _reuse_rows(
            before, after, parent_id, self._cache(), cache_after, times_before)

    def _view(self, record: dict[str, Any], pipeline: dict[str, Any] | None = None, active: str | None = None) -> dict[str, Any]:
        """Show the switches used for this run. A stored verdict is not rewritten."""
        if pipeline and "paid_fallback" in pipeline:
            allow_paid = bool(pipeline.get("paid_fallback"))
            allow_openrouter = bool(pipeline.get("openrouter_fallback"))
        else:
            allow_paid = self.allow_paid
            allow_openrouter = self.allow_openrouter
        return public_view(record, active, allow_paid=allow_paid, allow_openrouter=allow_openrouter)

    def _apply_shared_cooldown(self, record: dict[str, Any]) -> None:
        """A later deadline for this provider and model replaces a shorter one on the task."""
        if record.get("judge_status") != "rate_limited":
            return
        provider = str(record.get("provider") or search_evidence.DEFAULT_PROVIDER)
        model = str(record.get("model") or search_evidence.DEFAULT_MODEL)
        shared = search_evidence.shared_retry_at(self.cache_dir or acquire_url.CACHE, provider, model)
        if shared is None or shared <= datetime.now(timezone.utc):
            return
        current = _retry_at(record)
        if current is None or shared > current:
            record["retry_at"] = shared.isoformat()


def _idem(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", text):
        raise ValueError("idempotency_key 格式不对。")
    return text


def _followup_summary(view: dict[str, Any], *, stale: bool = False) -> dict[str, Any]:
    """The small, page-safe part of a follow-up run for an article claim card."""
    citations = [
        {"url": c.get("url") or "", "quote": c.get("quote") or "", "role_label": c.get("role_label"),
         "source_locator": c.get("source_locator")}
        for c in (view.get("citations") or [])[:4]
    ]
    return {
        "id": view["id"], "type": view.get("followup_type"), "label": view.get("followup_label"),
        "status": view.get("status"), "error": view.get("error"), "created_at": view.get("created_at"),
        "stale": stale, "verdict": view.get("verdict"), "verdict_label": view.get("verdict_label"),
        "explanation": view.get("explanation"), "answer": view.get("answer"), "notices": view.get("notices") or [],
        "reuse": view.get("reuse") or [], "citations": citations, "evidence_scope": view.get("evidence_scope"),
        "upload": view.get("upload"), "status_note": view.get("status_note"), "can_cancel": bool(view.get("can_cancel")),
    }


def _completed_run(record: Mapping[str, Any]) -> bool:
    """A run that reached a conclusion and may be reused for the same claim text: an Integrated record whose outcome is
    ``completed`` (supported / refuted / insufficient_evidence as a finished judgment), or a baseline record whose judge
    completed. Everything else (search_unavailable, no_evidence_acquired, execution_failure, clarification_required,
    judge not run / failed / rate limited) is a failed or unfinished run and is checked again."""
    integrated = record.get("integrated")
    if isinstance(integrated, Mapping):
        return (integrated.get("outcome") or {}).get("status") == "completed"
    return record.get("judge_status") == "completed"


def _reused(view: dict[str, Any]) -> dict[str, Any]:
    view["reused"] = True
    return view


def _rekey(pipeline: dict[str, Any] | None, job_id: str) -> dict[str, Any] | None:
    if not pipeline:
        return None
    copied = copy.deepcopy(pipeline)
    for record in copied.get("claims") or []:
        record["id"] = job_id
    return copied


def _storable(pipeline: dict[str, Any] | None) -> dict[str, Any] | None:
    """The pipeline result without anything that looks like a secret. Human labels are dropped."""
    if not pipeline:
        return pipeline
    copied = copy.deepcopy(pipeline)
    for record in copied.get("claims") or []:
        record.pop("human_label", None)
        record.pop("human_basis", None)
    return copied


def _as_of(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError("日期格式应为 YYYY-MM-DD。") from exc


def _fetch_rows(record: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for item in (record or {}).get("fetches") or []:
        url = str(item.get("url") or item.get("final_url") or "")
        if url:
            rows[url] = item
    return rows


def _cache_time(cache_dir: Path | None, url: str) -> str | None:
    """When the saved page copy was read (from the page cache file)."""
    if cache_dir is None:
        return None
    try:
        page = json.loads(acquire_url._page_cache_path(Path(cache_dir), url).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return page.get("fetched_at") if isinstance(page, dict) else None


def _reuse_rows(
    before: dict[str, Any] | None, after: dict[str, Any] | None, parent_id: str | None,
    cache_before: Path | None = None, cache_after: Path | None = None,
    times_before: dict[str, str | None] | None = None,
) -> list[dict[str, Any]]:
    """Which pages a follow-up took from the earlier run and which it read again, with read times."""
    old = _fetch_rows(before)
    out: list[dict[str, Any]] = []
    if after is None:
        for url, item in old.items():
            out.append({"url": _display_url(url), "fetched_at": _cache_time(cache_before, url),
                        "fetch_status": item.get("fetch_status"), "status": "reused",
                        "label": f"复用核查 {parent_id} 保存的页面" if parent_id else "复用保存的页面",
                        "from_run": parent_id})
        return out
    same_store = cache_before is not None and cache_after is not None and Path(cache_before) == Path(cache_after)
    for url, item in _fetch_rows(after).items():
        was = old.get(url)
        # With one shared cache the "before" read time must be captured before the run (times_before):
        # read afterwards it would just equal the time after, and a page read again would look reused.
        then = (times_before or {}).get(url) if times_before is not None else _cache_time(cache_before, url)
        now_at = _cache_time(cache_after, url)
        if was is not None and same_store and then and then == now_at and was.get("content_sha256") == item.get("content_sha256"):
            status, label = "reused", "复用之前保存的页面副本，没有重新读取"
        elif was is not None:
            status, label = "refetched", "之前读过，这次重新读取"
        else:
            status, label = "new", "这次新读取的页面"
        out.append({"url": _display_url(url), "fetched_at": now_at, "fetch_status": item.get("fetch_status"),
                    "status": status, "label": label, "from_run": parent_id if status == "reused" else None})
    return out


def _display_url(url: str) -> str:
    return "" if urlsplit(url).hostname == UPLOAD_HOST else url


def _compare_answer(record: dict[str, Any], parent: dict[str, Any] | None) -> dict[str, Any]:
    published = record.get("judge_status") == "completed" and record.get("verdict") in VERDICTS
    cited = {str(item.get("url") or "") for item in record.get("evidence_refs") or []} if published else set()
    quotes: dict[str, list[str]] = {}
    for item in (record.get("evidence_refs") if published else record.get("passages")) or []:
        quotes.setdefault(str(item.get("url") or ""), []).append(_excerpt(str(item.get("quote") or "")))
    items = []
    for row in _reads(record):
        url = row.get("url") or ""
        items.append({
            "url": url, "role": row.get("role"), "role_label": row.get("role_label"), "read": row.get("detail"),
            "fetched_at": (_fetch_rows(record).get(url) or {}).get("fetched_at"),
            "cited": any(_same_url(url, other) for other in cited),
            "quotes": next((q for u, q in quotes.items() if _same_url(u, url)), []),
        })
    clusters = ((record.get("provenance") or {}).get("clusters")) or []
    return {
        "type": "compare_evidence",
        "title": "已保存证据对比",
        "verdict_label": VERDICT_LABELS.get(record.get("verdict") or "") if published else None,
        "items": items,
        "origins": [{"origin": c.get("origin"), "origin_status": c.get("origin_status"), "urls": c.get("urls")} for c in clusters],
        "summary": f"共读取 {len(items)} 个页面，其中 {sum(1 for i in items if i['cited'])} 个被引用；按转载和共同上游归并后为 {len(clusters)} 个来源。",
    }


def _primary_answer(record: dict[str, Any], parent: dict[str, Any] | None) -> dict[str, Any]:
    reads = _reads(record)
    originals = [row for row in reads if row.get("role") == "original"]
    read_ok = [row for row in originals if row.get("fetch_status") in {"ok", "truncated"}]
    named = [{"url": s.get("url"), "host": s.get("host"), "fetch_status": s.get("fetch_status")}
             for s in record.get("named_sources") or []]
    wires = [c for c in ((record.get("provenance") or {}).get("clusters") or []) if c.get("origin_status") == "attributed"]
    if read_ok:
        summary = "已保存的证据里有原始文档，并且已读到：" + "、".join(r["url"] for r in read_ok)
    elif originals:
        summary = "说法提到了原始文档，但没有读到它：" + "、".join(r["url"] for r in originals)
    else:
        summary = "已保存的证据里没有可识别的原始文档。可以用“重新核查”去重新搜索；这里不猜测原始来源。"
    return {
        "type": "find_primary_source",
        "title": "原始来源",
        "summary": summary,
        "originals": originals,
        "named_sources": named,
        "attributed_origins": [{"origin": c.get("origin"), "urls": c.get("urls")} for c in wires],
    }


def _document_html(document: dict[str, Any]) -> str:
    text = str(document.get("text") or "")
    paragraphs = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    body = "".join(f"<p>{html_lib.escape(p)}</p>" for p in paragraphs)
    title = html_lib.escape(str(document.get("filename") or "upload"))
    return f"<html><head><title>{title}</title></head><body>{body}</body></html>"


def _mark_upload_evidence(view: dict[str, Any], document: dict[str, Any] | None, upload_id: str) -> None:
    """Label uploaded-file citations as the user's own material and attach page/OCR locators."""
    view["evidence_scope"] = "user_upload"
    view["upload"] = {
        "upload_id": upload_id,
        "filename": (document or {}).get("filename"),
        "kind": (document or {}).get("kind"),
        "parse_status": (document or {}).get("parse_status"),
        "available": document is not None,
    }
    for item in view.get("citations") or []:
        if urlsplit(str(item.get("url") or "")).hostname != UPLOAD_HOST:
            continue
        item["url"] = ""
        item["role"] = "user_upload"
        item["role_label"] = "你上传的文件"
        quote = str(item.get("quote") or "")
        item["source_locator"] = ingest_document.locate(document, quote, [[0, len(quote)]]) if document and quote else None
    for row in view.get("reads") or []:
        if urlsplit(str(row.get("url") or "")).hostname == UPLOAD_HOST:
            row["url"] = ""
            row["role"] = "user_upload"
            row["role_label"] = "你上传的文件"


def _markdown(view: dict[str, Any], events: list[dict[str, Any]], *, english: bool = False) -> str:
    # Default (no language header) stays Chinese so existing golden tests are unchanged. Quotes and the claim
    # text are interpolated as-is in either language.
    L = {
        "title": "# FactThread check record {}" if english else "# FactThread 核查记录 {}",
        "claim": "- Claim: {}" if english else "- 说法：{}",
        "status": "- Status: {}" if english else "- 状态：{}",
        "created": "- Created (UTC): {}" if english else "- 创建时间（UTC）：{}",
        "followup": "- Follow-up: {} (on {})" if english else "- 追问：{}（针对 {}）",
        "upload": "- Evidence scope: only the uploaded file was used" if english else "- 证据范围：只用了用户上传的文件",
        "verdict": "- Conclusion: {}" if english else "- 结论：{}",
        "no_verdict": "No conclusion published" if english else "未发布结论",
        "explain": "## Explanation" if english else "## 说明",
        "cites": "## Citations" if english else "## 引用",
        "evidence": "## Evidence obtained" if english else "## 已获取的证据",
        "reuse": "## Reused evidence" if english else "## 复用的证据",
        "upload_file": "uploaded file" if english else "上传的文件",
        "read_on": "read on {}" if english else "读取于 {}",
        "unknown": "unknown" if english else "未知",
        "cited": ", cited" if english else "，被引用",
        "notes": "## Notes and limitations" if english else "## 说明与限制",
        "log": "## Process log" if english else "## 过程记录",
        "quote": '- {}:"{}"' if english else "- {}：“{}”",
        "answer_item": "- {} ({}, {}{})" if english else "- {}（{}，{}{}）",
        "reuse_row": "- {}: {} ({})" if english else "- {}：{}（{}）",
    }
    lines = [L["title"].format(view.get("id")), "", L["claim"].format(view.get("claim") or ""),
             L["status"].format(view.get("status")), L["created"].format(view.get("created_at") or "")]
    if view.get("followup_label"):
        lines.append(L["followup"].format(view["followup_label"], view.get("parent_run_id")))
    if view.get("evidence_scope") == "user_upload":
        lines.append(L["upload"])
    lines.append(L["verdict"].format(view.get("verdict_label") or L["no_verdict"]))
    if view.get("explanation"):
        lines += ["", L["explain"], "", str(view["explanation"])]
    elif english and (view.get("state") or {}).get("note_en"):
        lines += ["", L["explain"], "", str((view.get("state") or {}).get("note_en"))]
    if view.get("citations"):
        lines += ["", L["cites"] if view.get("verdict") else L["evidence"], ""]
        for item in view["citations"]:
            where = item.get("url") or ((item.get("source_locator") or {}).get("label")) or item.get("role_label") or ""
            lines.append(L["quote"].format(where, item.get("quote") or ""))
    answer = view.get("answer")
    if answer:
        lines += ["", f"## {answer.get('title')}", "", str(answer.get("summary") or "")]
        for item in answer.get("items") or []:
            lines.append(L["answer_item"].format(item.get("url"), item.get("role_label"), item.get("read"),
                                                 L["cited"] if item.get("cited") else ""))
    if view.get("reuse"):
        lines += ["", L["reuse"], ""]
        for row in view["reuse"]:
            lines.append(L["reuse_row"].format(row.get("url") or L["upload_file"], row.get("label"),
                                               L["read_on"].format(row.get("fetched_at") or L["unknown"])))
    notes = list(view.get("notices") or []) + list(view.get("limitations") or [])
    if view.get("status_note"):
        notes.append(view["status_note"])
    if notes:
        lines += ["", L["notes"], ""] + [f"- {n}" for n in notes]
    lines += ["", L["log"], ""] + [f"- {e['created_at']} {e['type']} {e.get('stage') or e.get('status') or ''}" for e in events]
    return "\n".join(lines) + "\n"


def _job_mode(job: dict[str, Any]) -> str:
    """Runs saved before Slice 13 have no mode; they ran the default (deep) pipeline."""
    return orchestrator.mode((job.get("meta") or {}).get("mode"))


def _cooling(record: dict[str, Any]) -> bool:
    moment = _retry_at(record)
    return bool(moment and moment > datetime.now(timezone.utc))


def _claim(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError("输入一条 claim。")
    if len(text) > MAX_CLAIM:
        raise ValueError("这条 claim 太长。")
    return text


def _user_claim_understanding(text: str) -> dict[str, Any] | None:
    """Experimental structured understanding of a typed claim (FACTTHREAD_CLAIM_UNDERSTANDING, default off).

    Deterministic only: no model call is made, and the typed text is the only source (no article span is
    invented). It is stored next to the run and shown with it; the check, its evidence and its verdict do not
    read it. A failure is recorded as status "failed" and the check runs exactly as without it."""
    if not claim_understanding.enabled():
        return None
    try:
        return claim_understanding.understand_user_claim(text)
    except Exception as exc:  # noqa: BLE001 — experimental layer: never blocks or changes the check
        security.log_exception()
        return claim_understanding.failed_result(_safe_error(exc), source_kind="user_claim")


def _user_claim_plan(text: str, complete: Callable[..., Any] | None = None) -> dict[str, Any] | None:
    """Experimental Claim Intelligence verification plan for a typed claim (FACTTHREAD_CLAIM_INTELLIGENCE, default
    off). rules: deterministic, no model call. llm: one planning request unless the claim is simple. The typed text is
    the only input. Stored next to the run; the check, its evidence and its verdict do not read it."""
    if not claim_intelligence.enabled():
        return None
    try:
        if complete is None and claim_intelligence.mode() == "llm":
            complete = article_mode.provider_claim_intelligence
        out = claim_intelligence.plan_claims([{"claim_id": "typed", "claim": text}], complete)
        return {"mode": out["mode"], "plan": out["plans"].get("typed"), "requests": out["requests"]}
    except Exception as exc:  # noqa: BLE001 — experimental layer: never blocks or changes the check
        security.log_exception()
        return {"mode": claim_intelligence.mode(), "status": "failed", "error": _safe_error(exc)}


def _job_id() -> str:
    import secrets

    return secrets.token_hex(8)


def handler_for(app: App) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        user: str | None = None
        _payload: dict[str, Any] | None = None
        _started: float = 0.0
        _status: int = 0

        # ---------------------------------------------------------- Slice 14 request guard
        def do_GET(self) -> None:  # noqa: N802
            self._guarded("GET", self._get)

        def do_POST(self) -> None:  # noqa: N802
            self._guarded("POST", self._post)

        def do_DELETE(self) -> None:  # noqa: N802
            self._guarded("DELETE", self._delete)

        def _guarded(self, method: str, action: Callable[[], None]) -> None:
            self._started = time.monotonic()
            self._payload = None
            path = _alias(urlparse(self.path).path)
            try:
                if self._admit(method, path):
                    action()
            except Exception:  # noqa: BLE001 — never a stack trace to the client
                security.log_exception(f"{method} {path}")
                try:
                    self._send_json(500, {"error": "服务器内部错误，已记录（不含密钥）。"})
                except Exception:  # noqa: BLE001
                    pass
            finally:
                security.access(
                    f"[access] {method} {path} {self._status} {int((time.monotonic() - self._started) * 1000)}ms "
                    f"user={self.user or '-'}"
                )

        def _admit(self, method: str, path: str) -> bool:
            port = self.server.server_address[1]
            host = self.headers.get("Host")
            if not security.host_ok(host, security.allowed_hosts(port)):
                self._send_json(421, {"error": "Host 不被允许。"})
                return False
            if method != "GET" and not security.origin_ok(self.headers.get("Origin"), self.headers.get("Referer"), host):
                self._send_json(403, {"error": "跨站请求被拒绝。"})
                return False
            if not path.startswith("/api/"):
                self.user = app.auth.user(self.headers.get("Authorization"), self.headers.get("Cookie")) or "-"
                return True  # static pages carry no data; the API calls they make are checked
            if method == "POST" and path == "/api/session" and app.limiter.take(self.client_address[0]) is not None:
                self._send_json(429, {"error": "Too many sign-in attempts. Try again later."})
                return False
            self.user = app.auth.user(self.headers.get("Authorization"), self.headers.get("Cookie"))
            if self.user is None:
                self._send_json(401, {"error": "需要登录令牌。"})
                return False
            parts = [part for part in path.split("/") if part]
            if len(parts) >= 3 and not security.valid_id(parts[2]):
                self._send_json(404, {"error": "没有这项内容。"})
                return False
            if method == "POST" and path != "/api/upload":
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if int(self.headers.get("Content-Length") or "0") > 0 and ctype != "application/json":
                    self._send_json(415, {"error": "请求必须是 JSON（Content-Type: application/json）。"})
                    return False
                try:
                    self._payload = self._read_body_json()
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return False
            if method == "POST" and _starts_work(path):
                wait = app.limiter.take(self.user if app.auth.enabled else self.client_address[0])
                if wait is not None:
                    self.send_response(429)
                    self._status = 429
                    body = json.dumps({"error": "请求太频繁，请稍后再试。", "retry_after_s": round(wait, 1)},
                                      ensure_ascii=False).encode("utf-8")
                    self.send_header("Retry-After", str(max(1, int(wait + 0.999))))
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self._security_headers("application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return False
            if app.auth.enabled:
                return self._owns(path)
            return True

        def _owns(self, path: str) -> bool:
            """With auth on, another user's object is reported as missing (404), never as forbidden."""
            resource = _resource(path)
            if resource and app.store.owner_of(*resource) != self.user:
                self._send_json(404, {"error": "没有这项内容。"})
                return False
            payload = self._payload or {}
            refs: list[tuple[str, str]] = []
            if payload.get("upload_id"):
                refs.append(("upload", str(payload["upload_id"])))
            article = payload.get("article") if isinstance(payload.get("article"), dict) else {}
            if article.get("upload_id"):
                refs.append(("upload", str(article["upload_id"])))
            followup = payload.get("followup") if isinstance(payload.get("followup"), dict) else None
            if followup:
                if followup.get("run_id"):
                    refs.append(("run", str(followup["run_id"])))
                if followup.get("upload_id"):
                    refs.append(("upload", str(followup["upload_id"])))
            for kind, object_id in refs:
                if app.store.owner_of(kind, object_id) != self.user:
                    self._send_json(404, {"error": "没有这项内容。"})
                    return False
            if payload.get("idempotency_key"):
                payload["idempotency_key"] = f"{self.user}:{payload['idempotency_key']}"[:128]
            return True

        def _adopt(self, status: int, payload: dict[str, Any]) -> None:
            """Record the owner of whatever a successful POST created (first writer wins)."""
            if self.command != "POST" or status >= 300 or not self.user or self.user == "-":
                return
            path = _alias(urlparse(self.path).path)
            claims: list[tuple[str, Any]] = []
            if path == "/api/conversations":
                claims.append(("conversation", payload.get("id")))
            elif path == "/api/upload":
                claims.append(("upload", payload.get("upload_id")))
            elif path == "/api/articles":
                claims.append(("article", payload.get("id")))
            elif path == "/api/jobs" or path.endswith(("/followup", "/clarify")):
                claims.append(("run", payload.get("id")))
            elif path.endswith("/messages"):
                claims.append(("run", (payload.get("run") or {}).get("id")))
            elif path == "/api/unified":
                result = payload.get("result") or {}
                claims.append(("run", result.get("run_id")))
                claims.append(("article", result.get("article_id")))
            for kind, object_id in claims:
                if object_id:
                    app.store.set_owner(kind, str(object_id), self.user)

        def _security_headers(self, content_type: str) -> None:
            for name, value in security.HEADERS.items():
                self.send_header(name, value)
            if content_type.startswith("text/html"):
                self.send_header("Content-Security-Policy", security.CSP)

        def _get(self) -> None:
            parsed = urlparse(self.path)
            path = _alias(parsed.path)
            query = parse_qs(parsed.query)
            if path == "/api/conversations":
                try:
                    return self._send_json(200, app.list_conversations(
                        (query.get("limit") or [50])[0], (query.get("offset") or [0])[0], owner=self.user))
                except ValueError as exc:
                    return self._send_json(400, {"error": str(exc)})
            if path.startswith("/api/conversations/"):
                conversation_id = path.removeprefix("/api/conversations/").strip("/")
                try:
                    return self._send_json(200, app.conversation(conversation_id))
                except KeyError:
                    return self._send_json(404, {"error": "没有这个对话。"})
            if path.startswith("/api/jobs/") and path.endswith("/events"):
                return self._events(path.removeprefix("/api/jobs/").removesuffix("/events").strip("/"), query)
            if path.startswith("/api/jobs/") and path.endswith("/export"):
                job_id = path.removeprefix("/api/jobs/").removesuffix("/export").strip("/")
                fmt = (query.get("format") or ["json"])[0]
                try:
                    body, content_type = app.export(job_id, "md" if fmt == "md" else "json",
                                                    english=ui_text_en.wants_english(self.headers) or (query.get("lang") or [""])[0].lower() == "en")
                except KeyError:
                    return self._send_json(404, {"error": "没有这项核查。"})
                return self._send(200, body.encode("utf-8"), content_type)
            if path == "/check":
                body = PAGE.read_bytes()
                return self._send(200, body, "text/html; charset=utf-8")
            if path in {"/", "/chat"}:
                return self._send(200, CHAT_PAGE.read_bytes(), "text/html; charset=utf-8")
            brand = brand_assets.lookup(path)   # brand: logo, favicon, brand.css/js (static, no data)
            if brand is not None:
                return self._send(200, brand[0], brand[1])
            if path in {"/unified", "/api/unified/state"} and _unified_on():
                if path == "/unified":
                    return self._send(200, UNIFIED_PAGE.read_bytes(), "text/html; charset=utf-8")
                try:
                    state = app.unified().state((query.get("conversation_id") or [None])[0], owner=self.user)
                except KeyError:
                    return self._send_json(404, {"error": "没有这个对话。"})
                if _env_flag("FACTTHREAD_ALPHA"):   # the page names the Private Alpha instead of "dev"
                    state["alpha"] = True
                return self._send_json(200, state)
            if path == "/article":
                body = ARTICLE_PAGE.read_bytes()
                return self._send(200, body, "text/html; charset=utf-8")
            if path == "/api/upload-info":
                return self._send_json(200, app.upload_info())
            if path.startswith("/api/articles/") and path.endswith("/original"):
                article_id = path.removeprefix("/api/articles/").removesuffix("/original").strip("/")
                try:
                    data, content_type = app.article_original(article_id, owner=self.user)
                except KeyError:
                    return self._send_json(404, {"error": "Original file unavailable."})
                return self._send(200, data, content_type)
            if path.startswith("/api/articles/") and path.endswith("/report"):
                article_id = path.removeprefix("/api/articles/").removesuffix("/report").strip("/")
                fmt = (query.get("format") or ["json"])[0]
                try:
                    body, content_type = app.article_report(article_id, "md" if fmt == "md" else "json",
                                                    english=ui_text_en.wants_english(self.headers) or (query.get("lang") or [""])[0].lower() == "en")
                except KeyError:
                    return self._send_json(404, {"error": "没有这篇文章。"})
                return self._send(200, body.encode("utf-8"), content_type)
            if path.startswith("/api/articles/"):
                article_id = path.removeprefix("/api/articles/").strip("/")
                if not article_id or "/" in article_id:
                    return self._send_json(404, {"error": "没有这篇文章。"})
                try:
                    return self._send_json(200, app.article_view(app.articles.snapshot(article_id)))
                except KeyError:
                    return self._send_json(404, {"error": "没有这篇文章。"})
            if path.startswith("/api/jobs/"):
                job_id = path.removeprefix("/api/jobs/").strip("/")
                try:
                    return self._send_json(200, app.snapshot(job_id))
                except KeyError:
                    return self._send_json(404, {"error": "没有这项核查。"})
            return self._send_json(404, {"error": "没有这个页面。"})

        def _delete(self) -> None:
            path = _alias(urlparse(self.path).path)
            try:
                if path.startswith("/api/articles/") and path.endswith("/original"):
                    article_id = path.removeprefix("/api/articles/").removesuffix("/original").strip("/")
                    app.delete_article_original(article_id, owner=self.user)
                    return self._send_json(200, {"deleted": True})
                if path.startswith("/api/conversations/"):
                    return self._send_json(200, app.delete_conversation(path.removeprefix("/api/conversations/").strip("/")))
                if path.startswith("/api/jobs/"):
                    return self._send_json(200, app.delete_run(path.removeprefix("/api/jobs/").strip("/")))
            except KeyError:
                return self._send_json(404, {"error": "没有找到要删除的内容。"})
            return self._send_json(404, {"error": "没有这个页面。"})

        def _post(self) -> None:
            path = _alias(urlparse(self.path).path)
            if path == "/api/session":
                auth = self.headers.get("Authorization") or ""
                token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                if not app.auth.enabled or not re.fullmatch(r"[A-Za-z0-9._~-]{16,256}", token):
                    return self._send_json(400, {"error": "Invalid sign-in token."})
                body = b'{"ok":true}'
                self.send_response(200)
                self._status = 200
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Set-Cookie", f"factthread_token={token}; HttpOnly; SameSite=Strict; Path=/")
                self._security_headers("application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/upload":
                return self._upload()
            try:
                payload = self._read_json()
            except ValueError as exc:
                return self._send_json(400, {"error": str(exc)})
            try:
                if path == "/api/unified" and _unified_on():
                    result = app.unified().handle(payload, owner=self.user)
                    return self._send_json(202 if result.get("state") == "dispatched" else 200, result)
                if path == "/api/jobs":
                    return self._send_json(202, app.start(
                        payload.get("claim"), idempotency_key=payload.get("idempotency_key"), mode=payload.get("mode"),
                        owner=self.user))
                if path == "/api/conversations":
                    return self._send_json(201, app.create_conversation(payload.get("title")))
                if path.startswith("/api/conversations/") and path.endswith("/rename"):
                    conversation_id = path.removeprefix("/api/conversations/").removesuffix("/rename").strip("/")
                    return self._send_json(200, app.rename_conversation(conversation_id, payload.get("title")))
                if path.startswith("/api/conversations/") and path.endswith("/messages"):
                    conversation_id = path.removeprefix("/api/conversations/").removesuffix("/messages").strip("/")
                    return self._send_json(202, app.post_message(conversation_id, payload, owner=self.user))
                if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                    job_id = path.removeprefix("/api/jobs/").removesuffix("/cancel").strip("/")
                    try:
                        return self._send_json(202, app.cancel(job_id))
                    except RuntimeError:
                        return self._send_json(409, {"error": "这项核查已经结束，不能取消。"})
                if path == "/api/feedback":
                    return self._send_json(201, app.record_feedback(payload, owner=self.user))
                if path.startswith("/api/jobs/") and path.endswith("/feedback"):
                    job_id = path.removeprefix("/api/jobs/").removesuffix("/feedback").strip("/")
                    return self._send_json(201, app.feedback(job_id, payload))
                if path.startswith("/api/jobs/") and path.endswith("/clarify"):
                    job_id = path.removeprefix("/api/jobs/").removesuffix("/clarify").strip("/")
                    return self._send_json(202, app.clarify(job_id, str(payload.get("choice") or ""),
                                                            str(payload.get("answer") or ""), owner=self.user))
                if path.startswith("/api/jobs/") and path.endswith("/followup"):
                    job_id = path.removeprefix("/api/jobs/").removesuffix("/followup").strip("/")
                    return self._send_json(202, app.followup(
                        job_id, str(payload.get("type") or ""), text=str(payload.get("text") or "")[:MAX_CLAIM],
                        as_of=payload.get("as_of"), upload_id=payload.get("upload_id"),
                        idempotency_key=_idem(payload.get("idempotency_key")),
                    ))
                if path == "/api/fetch-article":
                    fetched = app.fetch_article(payload.get("url"))
                    return self._send_json(200 if fetched.get("ok") else 422, fetched)
                if path == "/api/articles":
                    return self._send_json(
                        202,
                        app.article_view(app.articles.start_extract(
                            payload.get("text"), payload.get("article_source_url"), payload.get("upload_id"),
                            can_reuse=(lambda article_id: app._mine("article", article_id, self.user)),
                        )),
                    )
                if path.startswith("/api/articles/") and path.endswith("/check"):
                    article_id = path.removeprefix("/api/articles/").removesuffix("/check").strip("/")
                    return self._send_json(
                        202,
                        app.article_view(app.articles.start_check(
                            article_id,
                            payload.get("ids"),
                            payload.get("claims"),
                            retry=bool(payload.get("retry")),
                            article_source_url=payload.get("article_source_url"),
                            mode=payload.get("mode"),
                            verification_scope=payload.get("verification_scope"),
                        )),
                    )
                if path.startswith("/api/articles/") and path.endswith("/followup"):
                    article_id = path.removeprefix("/api/articles/").removesuffix("/followup").strip("/")
                    return self._send_json(202, app.article_followup(
                        article_id, payload.get("candidate_id"), str(payload.get("type") or ""),
                        text=str(payload.get("text") or "")[:MAX_CLAIM], as_of=payload.get("as_of"),
                        upload_id=payload.get("upload_id"), idempotency_key=payload.get("idempotency_key"),
                    ))
                if path.startswith("/api/articles/") and path.endswith("/cancel"):
                    article_id = path.removeprefix("/api/articles/").removesuffix("/cancel").strip("/")
                    try:
                        return self._send_json(202, app.article_view(app.articles.cancel(article_id)))
                    except RuntimeError:
                        return self._send_json(409, {"error": "这篇文章没有正在进行的核查，不能取消。"})
                if path.startswith("/api/articles/") and path.endswith("/continue"):
                    article_id = path.removeprefix("/api/articles/").removesuffix("/continue").strip("/")
                    return self._send_json(202, app.article_view(app.articles.continue_article(article_id)))
                if path.startswith("/api/jobs/") and path.endswith("/continue"):
                    job_id = path.removeprefix("/api/jobs/").removesuffix("/continue").strip("/")
                    return self._send_json(202, app.continue_job(job_id))
            except KeyError:
                return self._send_json(404, {"error": "没有这项核查。"})
            except ValueError as exc:
                return self._send_json(400, {"error": str(exc)})
            except RuntimeError as exc:
                if str(exc) == "running":
                    return self._send_json(409, {"error": "这项核查还在进行。"})
                if str(exc) == "cooldown":
                    return self._send_json(409, {"error": "冷却尚未结束。"})
                return self._send_json(409, {"error": "这项核查没有待完成的判断。"})
            return self._send_json(404, {"error": "没有这个页面。"})

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _upload(self) -> None:
            """Raw file body (not JSON); the name travels in X-Filename, percent-encoded."""
            from urllib.parse import unquote

            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            if length <= 0:
                return self._send_json(400, {"error": "没有收到文件。", "failure": "empty_file"})
            if length > ingest_document.MAX_UPLOAD_BYTES:
                self.close_connection = True  # do not read the oversized body
                return self._send_json(413, {
                    "error": ingest_document.REASONS["too_large"], "failure": "too_large",
                    "parse_status": "failed", "reason": ingest_document.REASONS["too_large"],
                })
            data = self.rfile.read(length)
            if len(data) != length:
                return self._send_json(400, {"error": "上传被中断。", "failure": "empty_file"})
            try:
                result = app.upload(data, unquote(self.headers.get("X-Filename") or ""))
            except RuntimeError:
                return self._send_json(503, {"error": "正在解析其他文件，请稍后再试。", "failure": "busy"})
            if not result.get("ok"):
                result["error"] = result.get("reason")
            return self._send_json(200 if result.get("ok") else 422, result)

        def _events(self, job_id: str, query: dict[str, list[str]]) -> None:
            """Server-sent events for one run: stage changes, the final result, and status (incl. cancel)."""
            try:
                after = int(self.headers.get("Last-Event-ID") or (query.get("after") or [0])[0] or 0)
            except ValueError:
                after = 0
            if job_id not in app.jobs:
                return self._send_json(404, {"error": "没有这项核查。"})
            self.send_response(200)
            self._status = 200
            self._security_headers("text/event-stream")
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.close_connection = True
            started = time.monotonic()
            try:
                self.wfile.write(b"retry: 3000\n\n")
                self.wfile.flush()
                while time.monotonic() - started < SSE_MAX_S:
                    try:
                        events, status = app.events_after(job_id, after, SSE_HEARTBEAT_S)
                    except KeyError:
                        self.wfile.write(b"event: deleted\ndata: {}\n\n")
                        return
                    if not events:
                        if status in run_store.TERMINAL:
                            return
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    for event in events:
                        after = event["seq"]
                        data = json.dumps(event["data"], ensure_ascii=False)
                        self.wfile.write(f"id: {after}\nevent: {event['type']}\ndata: {data}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    if any(e["type"] == "status" and e["data"].get("status") in run_store.TERMINAL for e in events):
                        return
            except (BrokenPipeError, ConnectionResetError):
                return

        def _read_json(self) -> dict[str, Any]:
            if self._payload is not None:
                return self._payload
            return self._read_body_json()

        def _read_body_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length < 0 or length > MAX_BODY:
                raise ValueError("请求太大。")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError("请求不是 JSON。") from exc
            if not isinstance(data, dict):
                raise ValueError("请求不是 JSON。")
            return data

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            try:
                self._adopt(status, payload)
            except Exception:  # noqa: BLE001 — ownership bookkeeping must not hide the answer
                security.log_exception("adopt")
            if ui_text_en.wants_english(self.headers):   # the chat page asks for English (X-FactThread-Lang: en)
                payload = ui_text_en.translate(payload)
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self._status = status
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._security_headers(content_type)
            self.end_headers()
            self.wfile.write(body)

    return Handler


_WORK = ("/api/jobs", "/api/articles", "/api/upload", "/api/fetch-article", "/api/unified")


def _unified_on() -> bool:
    """FACTTHREAD_UNIFIED_INPUT (default off): without it /unified and /api/unified do not exist (404)."""
    return _env_flag("FACTTHREAD_UNIFIED_INPUT")


def _starts_work(path: str) -> bool:
    """POSTs that can start searches, fetches, parsing or model calls (rate limited)."""
    if path == "/api/unified" and not _unified_on():
        return False   # flag off: the route does not exist (404) and must not spend a rate-limit slot
    if path in _WORK:
        return True
    return path.endswith(("/messages", "/followup", "/continue", "/check"))


def _resource(path: str) -> tuple[str, str] | None:
    parts = [part for part in path.split("/") if part]
    if len(parts) < 3 or parts[0] != "api":
        return None
    kind = {"conversations": "conversation", "jobs": "run", "articles": "article"}.get(parts[1])
    return (kind, parts[2]) if kind else None


def _alias(path: str) -> str:
    """Spec §8 names (/runs) map onto the existing /jobs routes."""
    return "/api/jobs/" + path.removeprefix("/api/runs/") if path.startswith("/api/runs/") else path


def serve(app: App, port: int = 8000) -> ThreadingHTTPServer:
    app.jobs_dir.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler_for(app))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _env_flag(name: str) -> bool:
    """Same on/1/true/yes rule as pipeline/recovery._flag (default off)."""
    return str(os.environ.get(name) or "off").strip().lower() in {"on", "1", "true", "yes"}


def _offline_on() -> bool:
    return _env_flag("FACTTHREAD_OFFLINE")


def _offline_app(root: Path | None = None) -> App:
    """FACTTHREAD_OFFLINE dev mode: fake search/fetch/judge/extract and its own data/offline/ (db, jobs, uploads,
    cache), so offline runs never mix with real ones. See web/offline_adapters.py."""
    import offline_adapters

    base = (root or ROOT) / "data" / "offline"
    adapters = offline_adapters.OfflineAdapters()
    app = App(**adapters.app_kwargs(), jobs_dir=base / "jobs", cache_dir=base / "cache", uploads_dir=base / "uploads",
              db_path=base / "factthread.db")
    app.offline = True
    app.offline_adapters = adapters
    return app


def _alpha_guard_module():
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    import alpha_guard

    return alpha_guard


def _alpha_session() -> str:
    """Append this session's record (flags without secrets, code version, provider, model, budget) to
    FACTTHREAD_ALPHA_SESSION_LOG and return its id."""
    import subprocess

    alpha_guard = _alpha_guard_module()

    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                                timeout=10).stdout.strip() or None
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                                    capture_output=True, text=True, timeout=10).stdout.strip())
    except (OSError, subprocess.SubprocessError):
        commit, dirty = None, None
    record = {"session": uuid.uuid4().hex[:16], "started_at": datetime.now(timezone.utc).isoformat(),
              "tracked_changes": dirty, **alpha_guard.session_record(commit=commit)}
    log = os.environ.get("FACTTHREAD_ALPHA_SESSION_LOG")
    if log:
        Path(log).parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
    print("alpha session", record["session"], record["mode"], "commit", commit)
    return record["session"]


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--purge-older-than-days", type=float, default=None,
                        help="retention: delete history older than N days, print a summary and exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="with --purge-older-than-days or --purge-expired-pages: only report")
    parser.add_argument("--purge-expired-pages", action="store_true",
                        help="delete saved page copies past FACTTHREAD_PAGE_CACHE_TTL_HOURS that no saved run uses, then exit")
    args = parser.parse_args()
    alpha_guard = _alpha_guard_module()   # Private Alpha: refuse to start on an unsafe configuration (no-op without FACTTHREAD_ALPHA)

    problems = alpha_guard.errors(port=args.port, root=ROOT)
    if problems:
        raise SystemExit("FactThread alpha guard refused to start:\n- " + "\n- ".join(problems))
    security.ACCESS_LOG = True  # one redacted line per request on stderr (tests keep it off)
    # A server reads pages for people asking about today's claims: reuse a saved copy for 24 h by default.
    # Set FACTTHREAD_PAGE_CACHE_TTL_HOURS=0 to keep copies forever (offline replay).
    os.environ.setdefault(acquire_url.PAGE_TTL_ENV, "24")
    raw_ttl = os.environ.get(acquire_url.PAGE_TTL_ENV, "").strip().lower()
    if raw_ttl not in {"", "0", "off", "none", "false"} and acquire_url.page_ttl_seconds() is None:
        security.log(f"[warn] {acquire_url.PAGE_TTL_ENV} must be a positive number of hours or 0; page expiry is off")
    app = _offline_app() if _offline_on() else App()
    if alpha_guard.active():
        app.alpha_session = _alpha_session()
        os.environ[acquire_url.SESSION_ID_ENV] = str(app.alpha_session)   # recorded in each page's acquisition record
    if getattr(app, "offline", False):
        print("FactThread OFFLINE dev mode: synthetic search/fetch, dry-run judge; data in", app.db_path.parent)
    if args.purge_expired_pages:
        print(json.dumps(app.purge_expired_pages(apply=not args.dry_run)))
        return
    if args.purge_older_than_days is not None:
        print(json.dumps(app.purge_older_than(args.purge_older_than_days, apply=not args.dry_run)))
        return
    retention = os.environ.get("FACTTHREAD_RETENTION_DAYS")
    if retention:
        try:
            print("retention:", json.dumps(app.purge_older_than(float(retention), apply=True)))
        except ValueError:
            security.log("[warn] FACTTHREAD_RETENTION_DAYS must be a positive number; retention not applied")
    server = serve(app, args.port)
    print(f"FactThread check: http://127.0.0.1:{server.server_address[1]}")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
