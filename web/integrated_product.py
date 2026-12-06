"""Product wiring of Integrated Verification 1.1 into the conversational UI (web/check_server.py).

Flag ``FACTTHREAD_UI_INTEGRATED_VERIFICATION`` = off (default) | on. Off: this module is imported but never reaches the
verification module; the shipped ``search_evidence.investigate`` path runs exactly as before. On: a typed-claim check
runs the frozen 1.1 ``verify()`` (imported unchanged, lazily, only here) and its result is mapped into the existing
record fields that ``public_view`` / ``claim_card`` / ``store`` / exports read. ``verify()`` keeps its own guard: it
still refuses to run unless ``FACTTHREAD_INTEGRATED_VERIFICATION`` is on too, so both switches are needed.

Adapters (nothing new is invented):
* search   the App's injected search (tests / offline mode) or the 1.1 ``IntegratedSearch`` (ddgs engine classes).
* fetch    the 1.1 ``IntegratedFetch`` over the App's injected getter, or over 1.1's SSRF-checked ``safe_raw_get``.
* complete the App's injected ``complete`` or the shipped scheduler-backed client (``judge_evidence._bind_judge``), so
           the alpha guard, the cumulative request/token budget, the persisted stop and the ledger labels all apply.
Every adapter call first checks the run's cancellation token (``cancellation.check``), like ``cancellation.guard``.

Outcome classes (1.1 ``outcome.status``) stay separate in the UI:
* completed               a published label (支持 / 反驳 / 证据不足) - 证据不足 here is a finished judgment.
* no_evidence_acquired    no label; workflow "未取得证据（不是结论）"; search / fetch causes listed.
* execution_failure       no label; workflow "未完成（执行失败）"; budget / stop keep the shipped 预算已用尽 / 已停止 display.
* clarification_required  no label; workflow "需要澄清"; the quotation / attribution / proposition readings are listed.
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable, Mapping

import cancellation

FLAG = "FACTTHREAD_UI_INTEGRATED_VERIFICATION"
VERSION = "integrated-verification-1.1"     # must equal the frozen module's VERSION (checked in tests and at run time)
CANDIDATE_VERSION = "integrated-verification-1.1.1-candidate"   # t245u candidate (pipeline/integrated_verification_candidate.py)
VERIFIER_ENV = "FACTTHREAD_UI_VERIFIER"     # candidate (default when the UI flag is on) | 1.1 (the frozen reference)
VERIFIERS = {"candidate": CANDIDATE_VERSION, "1.1": VERSION}
KNOWN_VERSIONS = (VERSION, CANDIDATE_VERSION)
OUTCOMES = ("completed", "no_evidence_acquired", "execution_failure", "clarification_required")

OUTCOME_ZH = {
    "completed": "已完成",
    "no_evidence_acquired": "未取得证据（不是结论）",
    "execution_failure": "未完成（执行失败）",
    "clarification_required": "需要澄清",
}
OUTCOME_NOTE_ZH = {
    "no_evidence_acquired": "没有取得可读取的证据，所以没有交给模型判断，也没有结论。这不是“证据不足”的判断，也不代表该论点为假。",
    "execution_failure": "取得了证据，但没有得到通过校验的判断，所以没有发布结论。这不是“证据不足”的判断，也不代表该论点为假。",
    "clarification_required": "这条论点的含义需要你先澄清（例如：是在核查引语是否原话、是否出自某人，还是引语内容本身是否属实），所以没有发布结论。",
}
SEARCH_UNAVAILABLE_ZH = "搜索不可用（不是结论）"
SEARCH_UNAVAILABLE_NOTE_ZH = ("搜索服务没有正常返回结果（被限流、额度或调用上限用尽、密钥无效，或网络中断），所以没有取得证据，"
                              "没有交给模型判断，也没有结论。这不是“证据不足”的判断，也不代表该论点为假；稍后可以重新核查。")
UNCERTAIN_NOTE_ZH = ("核查已完成：已读取的证据不足以支持或反驳这条论点。“证据不足”是正式结论，不是故障；"
                     "它不代表论点为假，也不代表论点为真。")
RELATION_ZH = {"supported": "支持", "contradicted": "反驳", "unverified": "未核实"}
CONSISTENCY_ZH = {"exact": "一致", "approximate": "近似", "scope_differs": "范围不同", "discrepant": "不一致", "not_addressed": "未涉及"}
KIND_ZH = {"fact": "事实", "number": "数字", "time": "时间", "scope": "范围", "attribution": "归属", "quotation": "引语"}
CLASS_ZH = {
    "speaker_own": "说话者本人的来源",
    "original_publisher": "原始发布者",
    "input_document_from_speaker_or_publisher": "输入文档（说话者或发布者本人）",
    "official_org_hint": "官方机构（提示）",
    "republication_declaring_original": "注明原始来源的转载",
    "report_naming_speaker": "点名说话者的报道",
    "secondary": "二手来源",
    "input_document": "输入文档（不计为独立佐证）",
}
STORED_KEYS = ("version", "claim_id", "original_claim", "notes", "plan_used_as_guidance", "plan_sha256", "label", "outcome",
               "round1", "reading", "whole_documents", "evidence", "investigation", "acquisition", "search",
               "quotation_readings", "accounting", "search_attempts")


def enabled(env: Mapping[str, str] | None = None) -> bool:
    raw = (os.environ if env is None else env).get(FLAG)
    return str(raw or "off").strip().lower() in {"on", "1", "true", "yes"}


def verifier_choice(env: Mapping[str, str] | None = None) -> str:
    raw = str((os.environ if env is None else env).get(VERIFIER_ENV) or "candidate").strip().lower()
    if raw in {"1.1", "frozen", "integrated-verification-1.1"}:
        return "1.1"
    if raw in {"candidate", "1.1.1", "default", ""}:
        return "candidate"
    raise RuntimeError(f"{VERIFIER_ENV}={raw!r} is not a known verifier (candidate | 1.1)")


def active_version(env: Mapping[str, str] | None = None) -> str:
    return VERIFIERS[verifier_choice(env)]


def expected_version(shipped_version: str) -> str:
    """The pipeline version a saved record must carry to be reused (a flag switch re-runs, never mixes paths)."""
    return active_version() if enabled() else shipped_version


def _iv():
    """The selected verifier module, imported lazily and only when the UI flag is on: the t245u candidate (default) or
    the frozen 1.1 reference (``FACTTHREAD_UI_VERIFIER=1.1``), each imported unchanged."""
    if verifier_choice() == "1.1":
        import integrated_verification as module   # frozen 1.1 module
        want = VERSION
    else:
        import integrated_verification_candidate as module
        want = CANDIDATE_VERSION
    if module.VERSION != want:
        raise RuntimeError(f"integrated module version {module.VERSION!r} is not {want!r}")
    return module


class _Adapter:
    """Callable wrapper: cancellation check before every call, a progress hook on first use, attributes delegated
    (``IntegratedSearch.calls`` / ``attempts`` / ``transport_kind`` stay visible to ``verify``)."""

    def __init__(self, fn: Callable, on_call: Callable[[], None] | None = None, on_result: Callable[[Any, tuple], None] | None = None):
        self._fn, self._on_call, self._on_result = fn, on_call, on_result

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        cancellation.check()   # a cancelled run sends no new search, fetch or model request
        if self._on_call is not None:
            self._on_call()
        out = self._fn(*args, **kwargs)
        if self._on_result is not None:
            self._on_result(out, args)
        return out

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fn, name)


def _live_complete(app: Any) -> Callable[[str, str], str]:
    import judge_evidence

    client = judge_evidence._llm_client()
    client.configure_providers(allow_openrouter_fallback=bool(app.allow_openrouter), allow_paid=bool(app.allow_paid))
    bound, _model, _meter = judge_evidence._bind_judge("llm", None, None, judge_evidence.CallMeter())
    return bound


def _missing_event_context(claim: str) -> bool:
    """A bare win/loss with only a date omits what event or contest is meant."""
    return bool(re.fullmatch(r"\s*[\w][\w'’.-]*(?:\s+[\w][\w'’.-]*){0,5}\s+(?:won|lost)\s+(?:in|during)\s+(?:the\s+year\s+)?\d{4}\s*[.!]?\s*", claim, re.I))


def run(app: Any, job: Mapping[str, Any], *, plan_overrides: Mapping[str, Any] | None = None,
        progress: Callable[[str, dict[str, Any]], None] | None = None, input_source_url: str | None = None) -> dict[str, Any]:
    """One typed claim through 1.1; returns a pipeline payload ``{"claims": [record], ...}`` like ``investigate``."""
    iv = _iv()
    plan_overrides = plan_overrides or {}
    claim = str(job["claim"])
    skeleton = {"id": job["id"], "claim": claim, "search_status": "not_run", "fetch_status": "not_run", "judge_status": "not_run"}
    if _missing_event_context(claim):
        out = {"version": iv.VERSION, "original_claim": claim,
               "outcome": {"status": "clarification_required", "label": None},
               "quotation_readings": {"clarification": {"question": "Who or what is involved, and which event or contest do you mean?",
                                                          "why": "The event is not specified."}}}
        record = to_record(out, skeleton, {})
        record["search_status"] = "not_run"
        return {"pipeline_version": iv.VERSION, "verifier": iv.VERSION, "paid_fallback": bool(app.allow_paid),
                "openrouter_fallback": bool(app.allow_openrouter), "claims": [record]}
    pages: dict[str, dict[str, Any]] = {}
    stage = {"name": None}

    def enter(name: str) -> Callable[[], None]:
        def hook() -> None:
            if stage["name"] != name and progress is not None:
                stage["name"] = name
                progress(name, dict(skeleton))
            stage["name"] = name
        return hook

    def keep_page(page: Any, args: tuple) -> None:
        if isinstance(page, dict):
            pages[str(args[0])] = {k: page.get(k) for k in ("url", "final_url", "fetch_status", "http_status", "error", "title",
                                                             "fetched_at", "document_kind", "source_id")}

    search_fn = plan_overrides.get("search", app.search)
    getter = plan_overrides.get("getter", app.getter)
    search = _Adapter(search_fn if search_fn is not None else iv.IntegratedSearch(), enter("search"))
    fetch = _Adapter(iv.IntegratedFetch(getter=getter) if getter is not None else iv.IntegratedFetch(), enter("fetch"), keep_page)
    complete = _Adapter(app.complete if app.complete is not None else _live_complete(app), enter("judge"))
    plan = ((job.get("meta") or {}).get("verification_plan") or {}).get("plan")
    try:
        out = iv.verify({"claim_id": job["id"], "claim": claim}, plan, search=search, fetch=fetch, complete=complete,
                        **({"input_source_url": input_source_url} if input_source_url else {}))
    except cancellation.Cancelled:
        raise
    except RuntimeError as exc:
        budget = getattr(exc, "factthread_budget_exhausted", None)
        if budget is None and not _is_model_error(exc):
            raise
        record = _failed_record(skeleton, pages, search, exc, budget, version=iv.VERSION)
    else:
        record = to_record(out, skeleton, pages)
        if input_source_url or (job.get("meta") or {}).get("article_context"):
            _apply_article_scope(record, str((job.get("meta") or {}).get("verification_scope") or "general"))
    return {"pipeline_version": iv.VERSION, "verifier": iv.VERSION, "paid_fallback": bool(app.allow_paid),
            "openrouter_fallback": bool(app.allow_openrouter), "claims": [record]}


def _apply_article_scope(record: dict[str, Any], scope: str) -> None:
    """Report source match and corroboration separately, using existing per-unit provenance."""
    integ = record.get("integrated") or {}
    verification = integ.get("verification") or {}
    rows = {s.get("source_id"): s for s in verification.get("sources") or []}
    suff = verification.get("unit_sufficiency") or {}
    units = verification.get("units") or {}
    material_suff = {uid: item for uid, item in suff.items() if not isinstance(units.get(uid), dict) or units[uid].get("material") is not False}
    cited = [rows[sid] for unit in material_suff.values() for sid in unit.get("direct_sources") or [] if sid in rows]
    input_groups = {row.get("group") for row in rows.values() if row.get("is_input") and row.get("group")}
    def independent_of_input(row: Mapping[str, Any]) -> bool:
        return bool(not row.get("is_input") and not row.get("republishes_original")
                    and row.get("class") != "republication" and row.get("group") not in input_groups)
    independent = {row.get("group") or row.get("reg_host") for row in cited if independent_of_input(row)}
    independent.discard(None)
    per_unit = []
    for unit in material_suff.values():
        direct = [rows[sid] for sid in unit.get("direct_sources") or [] if sid in rows]
        per_unit.append(any(independent_of_input(row) for row in direct))
    input_cited = any(row.get("is_input") for row in cited)
    all_independent = bool(per_unit) and all(per_unit)
    source_match = bool(material_suff) and all(
        any(rows.get(sid, {}).get("is_input") for sid in item.get("direct_sources") or [])
        and isinstance(units.get(uid), dict) and units[uid].get("relation") == "supported"
        and units[uid].get("consistency") not in {"scope_differs", "not_addressed"}
        for uid, item in material_suff.items())
    record["scope_diagnostics"] = {
        "requested_scope": scope, "input_source_cited": input_cited,
        "source_statement": "supported_by_cited_input" if source_match else "not_established",
        "primary_evidence": "not_established", "authority_scope": "not_established",
        "independent_groups": len(independent), "independent_corroboration": "present" if all_independent else "not_established",
        "independence_basis": "inferred from available provenance grouping; not guaranteed",
        "scope_satisfied": all_independent if scope == "independent" else source_match if scope == "source_confirmation" else None,
    }
    if scope == "source_confirmation" and source_match and record.get("verdict") == "supported":
        record["explanation"] = "The cited input source states the checked components. This confirms the source's statement, not the underlying facts independently."
    missing_scope = (scope == "independent" and not all_independent) or (scope == "source_confirmation" and not source_match)
    if missing_scope and record.get("verdict") in {"supported", "refuted"}:
        record["verdict"] = "insufficient_evidence"
        record.pop("sufficient_evidence_found", None)
        record["explanation"] = ("Independent evidence was not established for every material component; the source cannot corroborate itself."
                                 if scope == "independent" else "The cited source did not establish every material component of the requested source confirmation.")
        integ["label"] = "insufficient_evidence"
        integ["outcome"] = {**(integ.get("outcome") or {}), "label": "insufficient_evidence", "decisive": False, "withheld": True}
        adjudication = verification.get("adjudication") or {}
        adjudication.update(label="insufficient_evidence", decisive=False, withheld=True)
        adjudication.setdefault("reasons", []).append(record["explanation"])


def _is_model_error(exc: BaseException) -> bool:
    """A model-call failure raised through ``complete`` (provider error, rate limit, alpha guard refusal)."""
    return getattr(exc, "attempts", None) is not None or "llm" in type(exc).__module__.lower() or \
        type(exc).__name__ in {"RateLimited", "AlphaGuardError", "RequestTooLarge"}


def _fetch_rows(pages: Mapping[str, Mapping[str, Any]], spans: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    first_span = {}
    for s in spans:
        first_span.setdefault(str(s.get("source_id")), s)
    rows = []
    for url, p in pages.items():
        row = {"url": url, "final_url": p.get("final_url") or url, "fetch_status": p.get("fetch_status"),
               "http_status": p.get("http_status"), "error": p.get("error"), "title": p.get("title") or "",
               "fetched_at": p.get("fetched_at"), "document_kind": p.get("document_kind")}
        span = first_span.get(str(p.get("source_id")))
        if span:
            row["passage"] = {k: span.get(k) for k in ("source_id", "url", "start", "end", "quote")}
        rows.append(row)
    return rows


def _search_status(out: Mapping[str, Any]) -> str:
    queries = (out.get("search") or {}).get("queries") or []
    if queries:
        outs = [q.get("outcome") for q in queries]
        if "ok" in outs:
            return "ok"
        return "source_not_found" if all(o == "genuine_zero" for o in outs) else "search_unavailable"
    r1 = out.get("round1") or {}
    if r1.get("candidates"):
        return "ok"
    return "search_unavailable" if r1.get("search_errors") else "source_not_found"


def _fetch_status(pages: list[dict[str, Any]]) -> str:
    if not pages:
        return "not_run"
    if any(p.get("fetch_status") in {"ok", "truncated"} for p in pages):
        return "ok"
    return "empty_body" if all(p.get("fetch_status") == "empty_body" for p in pages) else "fetch_failed"


def to_record(out: Mapping[str, Any], skeleton: Mapping[str, Any], pages: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Map a 1.1 result into the existing record fields. Labels/evidence come only from ``out``; nothing is re-judged."""
    outcome = dict(out.get("outcome") or {})
    status = outcome.get("status")
    if status not in OUTCOMES:
        raise RuntimeError(f"unknown 1.1 outcome {status!r}")
    sem = dict(out.get("semantic") or {})
    spans = [dict(s) for s in out.get("evidence") or []]
    cited = set(sem.get("cited_evidence_ids") or [])
    fetches = _fetch_rows(pages, spans)
    v = dict(out.get("verification") or {})
    classes = {str(s.get("source_id")): s for s in v.get("sources") or []}
    titles = {str(p.get("source_id")): p.get("title") or "" for p in pages.values()}
    sources = []
    for sid in dict.fromkeys(str(s.get("source_id")) for s in spans):
        row = classes.get(sid) or {}
        url = next((s.get("url") for s in spans if str(s.get("source_id")) == sid), row.get("url"))
        sources.append({"source_id": sid, "url": url, "title": titles.get(sid, ""),
                        **({"source_role": "input_article", "independent": False} if row.get("is_input") else {"independent": True})})
    record: dict[str, Any] = {
        **skeleton,
        "pipeline_version": out.get("version") or VERSION,
        "verifier": out.get("version") or VERSION,
        "search_status": _search_status(out),
        "fetch_status": _fetch_status(fetches),
        "fetches": fetches,
        "sources": sources,
        "passages": [{k: s.get(k) for k in ("source_id", "url", "start", "end", "quote", "evidence_id")} for s in spans],
        "evidence_found": bool(spans),
        "limitations": list(sem.get("limitations") or []),
        "integrated": _stored(out),
    }
    if status == "completed":
        record.update(judge_status="completed", verdict=out.get("label"), citation_passed=True,
                      validation_status=sem.get("validation_status"), explanation=sem.get("explanation"),
                      evidence_refs=[{k: s.get(k) for k in ("source_id", "url", "start", "end", "quote", "evidence_id")}
                                     for s in spans if s.get("evidence_id") in cited])
        if out.get("label") in {"supported", "refuted"}:
            record["sufficient_evidence_found"] = True
    elif status == "clarification_required":
        record.update(judge_status="clarification_required", verdict=None, explanation=None, evidence_refs=[])
    elif status == "execution_failure":
        st = sem.get("status")
        record.update(judge_status="validation_failed" if st == "validation_failed" else "model_error", verdict=None,
                      evidence_refs=[], judge_error="; ".join(outcome.get("causes") or [])[:300] or None)
    else:   # no_evidence_acquired
        record.update(judge_status="not_run", verdict=None, evidence_refs=[])
    return record


def _stored(out: Mapping[str, Any]) -> dict[str, Any]:
    kept = {k: out.get(k) for k in STORED_KEYS if k in out}
    sem = dict(out.get("semantic") or {})
    sem["prompts"] = [{k: p.get(k) for k in ("system_sha256", "user_sha256", "reservation")} for p in sem.get("prompts") or []]
    kept["semantic"] = sem
    v = dict(out.get("verification") or {})
    kept["verification"] = {k: v.get(k) for k in ("adjudication", "units", "sources", "unit_sufficiency", "questions",
                                                    "components", "established_evidence_ids", "ledger_events")}
    return kept


def _failed_record(skeleton: Mapping[str, Any], pages: Mapping[str, Mapping[str, Any]], search: Any,
                   exc: BaseException, budget: Mapping[str, Any] | None, *, version: str = VERSION) -> dict[str, Any]:
    """``verify`` stopped inside a model call (budget, persisted stop, provider error). No label; nothing is guessed."""
    fetches = _fetch_rows(pages, [])
    cause = (f"budget: {dict(budget).get('kind')}" if budget else f"model call failed ({type(exc).__name__})")
    record: dict[str, Any] = {
        **skeleton, "pipeline_version": version, "verifier": version,
        "search_status": "ok" if fetches else "not_run", "fetch_status": _fetch_status(fetches), "fetches": fetches,
        "verdict": None, "evidence_refs": [],
        "integrated": {"version": version, "outcome": {"status": "execution_failure", "label": None, "decisive": False,
                                                       "withheld": False, "clarification_required": False, "causes": [cause]},
                       "search": {"attempts": getattr(search, "attempts", None)}},
    }
    if budget:   # the shipped display: 预算已用尽 / 已停止, not retryable, not a rate limit
        record.update(judge_status="rate_limited", budget_exhausted=dict(budget))
    else:
        record.update(judge_status="model_error", judge_error=cause)
    return record


# ------------------------------------------------------------------------------------------------ view (public_view hooks)
def is_integrated(record: Mapping[str, Any]) -> bool:
    return isinstance(record.get("integrated"), dict) and record.get("verifier") in KNOWN_VERSIONS


def outcome_of(record: Mapping[str, Any]) -> str | None:
    return ((record.get("integrated") or {}).get("outcome") or {}).get("status")


def assessment(record: Mapping[str, Any], base: dict[str, Any], *, active: str | None = None) -> dict[str, Any]:
    """The shipped assessment with the 1.1 outcome applied. The shipped citation gates (R2 layer-1 re-audit, R10
    layer-2 enforce) still win over a 1.1 decisive label; budget / stop records keep the shipped display."""
    status = outcome_of(record)
    out = dict(base, verifier=record.get("verifier"), outcome=status, outcome_zh=OUTCOME_ZH.get(status or ""))
    if active or status is None or record.get("budget_exhausted"):
        return out
    integ = record.get("integrated") or {}
    adj = ((integ.get("verification") or {}).get("adjudication") or {})
    if status == "completed":
        if base.get("rule") in {"R2", "R10"}:
            return out
        label = integ.get("label") or record.get("verdict")
        reason = None
        if label == "insufficient_evidence":
            reason = "integrated_withheld" if adj.get("withheld") else "evidence_not_decisive"
        out.update(label=label, label_zh=_label_zh(label), rule="IV1.1", reason_code=reason,
                   workflow_state="completed", workflow_zh=OUTCOME_ZH["completed"])
        return out
    search_down = status == "no_evidence_acquired" and record.get("search_status") == "search_unavailable"
    out.update(label=None, label_zh=None, rule="IV1.1", reason_code="search_unavailable" if search_down else status,
               workflow_state="failed" if status == "execution_failure" else status,
               workflow_zh=SEARCH_UNAVAILABLE_ZH if search_down else OUTCOME_ZH[status])
    return out


def _label_zh(label: str | None) -> str | None:
    import verdicts

    return verdicts.LABEL_ZH.get(label or "")


def decorate(view: dict[str, Any], record: Mapping[str, Any]) -> dict[str, Any]:
    """Fill the existing view/card fields (verdict label, status note, q2 provenance labels, q5 uncertainty, q6 note)."""
    status = outcome_of(record)
    integ = record.get("integrated") or {}
    view["verifier"] = record.get("verifier")
    view["outcome"] = status
    if status is None or view.get("budget_exhausted") or (view.get("verdict_label") or "").startswith("判断：等待重试"):
        return view
    card = view.get("card") or {}
    v = integ.get("verification") or {}
    classes = {str(s.get("url")): s for s in v.get("sources") or []}
    for item in [*(view.get("citations") or []), *((card.get("q2_evidence") or {}).get("items") or [])]:
        row = classes.get(str(item.get("url")))
        if row and row.get("class"):
            item["provenance_class"] = row["class"]
            extra = CLASS_ZH.get(row["class"], row["class"])
            if extra not in str(item.get("role_label") or ""):
                item["role_label"] = (str(item.get("role_label") or "") + " · " + extra).strip(" ·")
    q5 = card.setdefault("q5_uncertain", [])
    for unit_id, evaluation in (v.get("unit_sufficiency") or {}).items():
        for research in evaluation.get("research_scope_diagnostics") or []:
            kind = {"review_hint": "Review indicated", "preprint_hint": "Preprint indicated",
                    "research_article_hint": "Research article indicated", "unknown": "Article type unconfirmed"}.get(research.get("document_type_hint"), "Article type unconfirmed")
            publisher_type = research.get("publisher_article_type")
            if publisher_type and publisher_type != "unknown":
                kind += f"; publisher metadata: {publisher_type.replace('_', ' ')}"
            scope = "the model marked the claim component exact; this individual study's scope is not independently verified" if research.get("scope") == "model_marked_exact" else "matching scope has not been established"
            research_status = research.get("publication_status")
            notice = " A retraction notice was detected and this source was excluded from sufficiency." if research_status == "retraction_notice_present" else (" A concern or withdrawal notice was detected and this source was excluded from sufficiency." if research_status == "concern_or_withdrawal_notice_present" else " Retraction status is not verified.")
            claim_cues = (research.get("claim_scope_cues") or {}).get("population_or_setting") or []
            evidence_cues = (research.get("cited_scope_cues") or {}).get("population_or_setting") or []
            cues = (" Wording identified: claim " + (", ".join(claim_cues) or "not specified") + "; cited passage " + (", ".join(evidence_cues) or "not specified") + ".") if claim_cues or evidence_cues else ""
            q5.append({"kind": "source", "text": f"{unit_id}: {kind}; {scope}.{notice}{cues} Article type and scope are not independently verified."})
            for check in research.get("scope_checks") or []:
                q5.append({"kind": "source", "text": f"{unit_id} {check['dimension']}: model assessment {check['relation']}; claim wording: “{check['claim_quote']}”; cited wording: “{check['evidence_quote']}”. Exact text was checked; the comparison itself was not independently validated."})
    scope_info = record.get("scope_diagnostics")
    if scope_info:
        view["scope_diagnostics"] = dict(scope_info)
        note = ("The cited input article is a source for what it says; it is not independent corroboration. "
                "Whether it provides direct primary evidence within its authority has not been established.") if scope_info.get("input_source_cited") else "The input article was not cited as independent corroboration."
        note += (" Additional source groups were identified for every evaluated component; independence is inferred from available provenance, not guaranteed." if scope_info.get("independent_corroboration") == "present"
                 else " Independent corroboration was not established for every evaluated component.")
        if scope_info.get("requested_scope") == "source_confirmation" and scope_info.get("scope_satisfied") is True:
            note += " The cited input supports what the source says; this alone does not establish the underlying fact."
        q5.insert(0, {"kind": "source", "text": note})
        if scope_info.get("requested_scope") in {"independent", "source_confirmation"} and scope_info.get("scope_satisfied") is False:
            card["q6_rationale"] = {"text": record.get("explanation"), "grounded_in": [], "note": note}
        else:
            rationale = card.setdefault("q6_rationale", {})
            rationale["note"] = (str(rationale.get("note") or "") + " " + note).strip()
    adj = v.get("adjudication") or {}
    search_down = status == "no_evidence_acquired" and record.get("search_status") == "search_unavailable"
    if status != "completed":
        view["verdict"] = None
        view["verdict_label"] = "判断：" + (SEARCH_UNAVAILABLE_ZH if search_down else OUTCOME_ZH[status])
        view["status_note"] = SEARCH_UNAVAILABLE_NOTE_ZH if search_down else OUTCOME_NOTE_ZH[status]
        view["explanation"] = None
        q5.insert(0, {"kind": "retrieval" if status == "no_evidence_acquired" else "inference",
                      "text": SEARCH_UNAVAILABLE_NOTE_ZH if search_down else OUTCOME_NOTE_ZH[status]})
        for cause in (integ.get("outcome") or {}).get("causes") or []:
            q5.append({"kind": "retrieval" if status != "clarification_required" else "inference", "text": "原因：" + str(cause)[:300]})
        card["q6_rationale"] = {"text": None, "grounded_in": [], "note": SEARCH_UNAVAILABLE_NOTE_ZH if search_down else OUTCOME_NOTE_ZH[status]}
        if not view.get("citations"):   # the shipped source-grouping line speaks of citations; there are none here
            q5[:] = [u for u in q5 if not str(u.get("text") or "").startswith("已按转载和共同上游归并来源")]
    elif adj.get("withheld"):
        # The model's original rationale may assert the decisive label that the
        # evidence gate withheld. Never present it as the published rationale.
        reason = ("The available evidence did not meet the requirements for a decisive verdict. "
                  "The published conclusion is insufficient evidence; review the cited passages and limitations.")
        view["explanation"] = reason
        card["q6_rationale"] = {"text": reason, "grounded_in": [], "note": "The model's preliminary judgment was not published as the verdict."}
        q5.append({"kind": "inference", "text": "模型给出了“" + str(_label_zh(adj.get("latest_judge_verdict")) or "") +
                   "”，但 1.1 的确定性规则没有发布它：" + "；".join(str(r) for r in adj.get("reasons") or [])[:400]})
    for uid, u in _units(integ).items():
        parts = [RELATION_ZH.get(u.get("relation"), u.get("relation"))]
        if u.get("kind"):
            parts.append(KIND_ZH.get(u["kind"], u["kind"]))
        if u.get("consistency"):
            parts.append(CONSISTENCY_ZH.get(u["consistency"], u["consistency"]))
        ev = ", ".join(u.get("evidence_ids") or []) or "无引用"
        note = f"；{u['note']}" if u.get("note") else ""
        q5.append({"kind": "inference", "text": f"核查单元 {uid}（{' · '.join(p for p in parts if p)}）：{u.get('text') or ''}{note}（证据：{ev}）"})
    for key, zh in (("uncertainty", "不确定"), ("approximation", "近似"), ("source_discrepancies", "来源分歧")):
        for text in (adj.get("diagnostics") or {}).get(key) or []:
            q5.append({"kind": "inference", "text": f"{zh}：{text}"})
    readings = integ.get("quotation_readings") or {}
    if readings:
        qa = readings.get("quotation_authenticity") or {}
        at = readings.get("attribution") or {}
        q5.append({"kind": "inference", "text": "理解一（引语是否原话）：" + ("证据中有逐字原文" if qa.get("status") == "verbatim_in_evidence"
                                                                     else "证据中没有找到逐字原文") +
                   (f"（证据：{', '.join(qa.get('evidence_ids') or [])}）" if qa.get("evidence_ids") else "")})
        q5.append({"kind": "inference", "text": "理解二（引语出自谁）：" + ("证据中提到的说话者：" + "、".join(at.get("speaker_cues_in_evidence") or [])
                                                                    if at.get("speaker_cues_in_evidence") else "证据中没有说话者线索")})
        for uid, u in (readings.get("underlying_proposition") or {}).items():
            q5.append({"kind": "inference", "text": f"理解三（引语内容是否属实）{uid}：{RELATION_ZH.get(u.get('relation'), u.get('relation'))} — {u.get('text') or ''}"})
        clar = readings.get("clarification") or {}
        if status == "clarification_required" and clar.get("question"):
            q5.insert(1, {"kind": "inference", "text": "需要你澄清：" + re.sub(r"\.,", ",", str(clar["question"]))})
    view["integrated_accounting"] = dict(integ.get("accounting") or {})
    if status == "clarification_required":
        view["clarification"] = clarification_options(record)
    _claim_understanding(card, integ)
    _evidence_inspection(view, card, record, integ)
    return view


# ------------------------------------------------------------------------------------------------ clarification (t245u)
_QUOTED = re.compile(r'[\u201c"\u2018\'](.+?)(?:[\u201d"\u2019\']|$)', re.S)
MAX_SPEAKER_WORDS = 6


def _quoted(claim: str) -> str | None:
    m = _QUOTED.search(claim or "")
    q = (m.group(1) if m else "").strip().rstrip(".,;: ")
    return q or None


def clarification_options(record: Mapping[str, Any]) -> dict[str, Any] | None:
    """What the user can answer for a ``clarification_required`` run. Each option is a rewritten claim that states the
    reading explicitly (built deterministically from the claim text and the speaker the plan or the evidence named);
    the user may also answer in their own words. Nothing is inferred: choosing is the user's decision."""
    if outcome_of(record) != "clarification_required":
        return None
    integ = record.get("integrated") or {}
    readings = integ.get("quotation_readings") or {}
    clar = readings.get("clarification") or {}
    claim = str(integ.get("original_claim") or record.get("claim") or "")
    quote = _quoted(claim)
    at = readings.get("attribution") or {}
    speaker = at.get("plan_speaker") or next(iter(at.get("speaker_cues_in_evidence") or []), None)
    options = []
    if quote and speaker:
        options.append({"id": "attribution", "label": f"Check it as a quotation by {speaker}",
                        "claim": f'{speaker} said "{quote}."'})
    if quote:
        options.append({"id": "proposition", "label": "Check whether what the quotation says is true",
                        "claim": quote[0].upper() + quote[1:] + "."})
    question = re.sub(r"\.,", ",", str(clar.get("question") or "")) or "What exactly should this claim be checked as?"
    return {"question": question,
            "why": clar.get("why"), "original_claim": claim, "quotation": quote, "options": options,
            "answer_hint": ("Name who said it, or rewrite the claim the way you mean it." if quote
                            else "Rewrite the claim the way you mean it.")}


def clarified_claim(record: Mapping[str, Any], choice: str, answer: str = "") -> str:
    """The claim to resubmit for a clarification answer. ``choice`` is an option id, or ``answer``: a short answer (at
    most MAX_SPEAKER_WORDS words) to a quotation claim names the speaker; anything longer is the user's own wording."""
    opts = clarification_options(record)
    if opts is None:
        raise ValueError("This check does not need clarification.")
    if choice != "answer":
        for o in opts["options"]:
            if o["id"] == choice:
                return o["claim"]
        raise ValueError("Unknown clarification option.")
    answer = " ".join(str(answer or "").split())
    if not answer:
        raise ValueError("Write an answer first.")
    if opts["quotation"] and len(answer.split()) <= MAX_SPEAKER_WORDS and not answer.endswith((".", "?", "!")):
        return f'{answer} said "{opts["quotation"]}."'
    return answer


def _units(integ: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The verification units: the adjudicated map when 1.1 kept one, else the judge's own unit list (kept in ``semantic``,
    also when the unit block failed validation, so the user can still see how the claim was split)."""
    kept = ((integ.get("verification") or {}).get("units") or {})
    if kept:
        return {str(k): dict(v) for k, v in kept.items()}
    listed = (((integ.get("semantic") or {}).get("units") or {}).get("units")) or []
    return {str(u.get("id")): dict(u) for u in listed if isinstance(u, dict) and u.get("id")}


def _claim_understanding(card: dict[str, Any], integ: Mapping[str, Any]) -> None:
    """q1: the claim split into its parts (the judge's verification units) and the code-extracted key terms (diagnostics)."""
    q1 = card.setdefault("q1_claimed", {})
    sem = integ.get("semantic") or {}
    block = sem.get("units") or {}
    q1["components"] = [{
        "id": uid, "text": u.get("text") or "", "kind": u.get("kind"), "kind_zh": KIND_ZH.get(u.get("kind") or "", u.get("kind")),
        "material": u.get("material"), "relation": u.get("relation"), "relation_zh": RELATION_ZH.get(u.get("relation") or "", u.get("relation")),
        "consistency": u.get("consistency"), "consistency_zh": CONSISTENCY_ZH.get(u.get("consistency") or "", u.get("consistency")),
        "evidence_ids": list(u.get("evidence_ids") or []), "note": u.get("note") or "",
    } for uid, u in _units(integ).items()]
    q1["components_source"] = "judge_verification_units"
    q1["components_validation"] = {"status": block.get("status"), "errors": [str(e)[:200] for e in block.get("errors") or []],
                                   "covers_complete_claim": block.get("covers_complete_claim")}
    adj = ((integ.get("verification") or {}).get("adjudication") or {})
    cov = adj.get("coverage") or {}
    missing = set(cov.get("missing") or [])
    q1["key_terms"] = [{"id": c.get("id"), "kind": c.get("kind"), "text": c.get("text"), "blocking": bool(c.get("blocking")),
                        "covered": c.get("id") not in missing if cov else None}
                       for c in ((integ.get("verification") or {}).get("components") or []) if isinstance(c, dict)]
    q1["key_terms_note"] = "关键词由程序从论点文字中提取，只作诊断参考，不决定结论。"


def _evidence_inspection(view: dict[str, Any], card: dict[str, Any], record: Mapping[str, Any], integ: Mapping[str, Any]) -> None:
    """Each shown passage gets its Evidence ID, the parts that cite it and its provenance class; the raw model judgment is
    shown next to the published one so a withheld label is visible."""
    ids = {(str(p.get("url") or ""), str(p.get("quote") or "")): p.get("evidence_id") for p in record.get("passages") or []}
    cites: dict[str, list[str]] = {}
    for uid, u in _units(integ).items():
        for e in u.get("evidence_ids") or []:
            cites.setdefault(str(e), []).append(uid)
    for item in [*(view.get("citations") or []), *((card.get("q2_evidence") or {}).get("items") or [])]:
        eid = ids.get((str(item.get("url") or ""), str(item.get("quote") or "")))
        if eid:
            item["evidence_id"] = eid
            item["cited_by_units"] = cites.get(str(eid), [])
    adj = ((integ.get("verification") or {}).get("adjudication") or {})
    sem = integ.get("semantic") or {}
    view["judgment_trace"] = {
        "raw_model_verdict": adj.get("latest_judge_verdict") or sem.get("verdict"),
        "merged_unit_verdict": adj.get("merged_unit_verdict"),
        "published_label": integ.get("label") if (integ.get("outcome") or {}).get("status") == "completed" else None,
        "withheld": bool(adj.get("withheld")),
        "gate_reasons": [str(r)[:300] for r in adj.get("reasons") or []],
    }



# ------------------------------------------------------------------------------------------------ user-facing explanation (display only)
# Six cases built from the run's verification state. Verdict labels (supported / refuted / insufficient_evidence) are
# never changed here. A claim with some supported parts must not be described as having no supporting evidence.
EXPLANATION_CASES = (
    "no_relevant_evidence", "evidence_insufficient", "partial", "conflict",
    "clarification_required", "execution_failure",
)
AUTHORITY_MARKERS = ("no authoritative", "independent provenance", "independent group", "权威", "独立")


def _part_name(uid: str, unit: Mapping[str, Any] | None) -> str:
    text = str((unit or {}).get("text") or "").strip()
    return f"{uid}（{text}）" if text else uid


def _authority_shortfall(suff: Mapping[str, Any], units: Mapping[str, Mapping[str, Any]]) -> list[str]:
    out = []
    for uid, row in (suff or {}).items():
        if row.get("sufficient"):
            continue
        basis = str(row.get("basis") or "")
        if any(m in basis.lower() or m in basis for m in AUTHORITY_MARKERS):
            out.append(_part_name(str(uid), units.get(str(uid))))
    return out


def user_explanation(record: Mapping[str, Any], view: Mapping[str, Any] | None = None) -> dict[str, str] | None:
    """A display-only explanation of the run, or None when a published supported/refuted verdict needs no extra case."""
    view = view or {}
    status = outcome_of(record) if is_integrated(record) else None
    if record.get("budget_exhausted") or str(view.get("verdict_label") or "").startswith("判断：等待重试"):
        return None
    if status == "clarification_required" or (not is_integrated(record) and False):
        return {"case": "clarification_required", "note": OUTCOME_NOTE_ZH["clarification_required"]}
    if status == "execution_failure":
        return {"case": "execution_failure", "note": OUTCOME_NOTE_ZH["execution_failure"]}
    search_down = status == "no_evidence_acquired" and record.get("search_status") == "search_unavailable"
    if search_down:
        return {"case": "no_relevant_evidence", "note": SEARCH_UNAVAILABLE_NOTE_ZH}
    if status == "no_evidence_acquired":
        return {"case": "no_relevant_evidence", "note": OUTCOME_NOTE_ZH["no_evidence_acquired"]}
    if not is_integrated(record):
        verdict = view.get("verdict") or record.get("verdict")
        if verdict == "insufficient_evidence":
            return {"case": "evidence_insufficient", "note": UNCERTAIN_NOTE_ZH}
        if not verdict and record.get("judge_status") not in {"completed", "rate_limited"}:
            if record.get("search_status") in {"search_unavailable", "search_rate_limited"} and not record.get("passages"):
                return {"case": "no_relevant_evidence", "note": SEARCH_UNAVAILABLE_NOTE_ZH}
            if (record.get("judge_status") or "not_run") == "not_run":
                return {"case": "no_relevant_evidence", "note": OUTCOME_NOTE_ZH["no_evidence_acquired"]}
            return {"case": "execution_failure", "note": OUTCOME_NOTE_ZH["execution_failure"]}
        return None

    if status != "completed":
        return None
    integ = record.get("integrated") or {}
    units = _units(integ)
    adj = ((integ.get("verification") or {}).get("adjudication") or {})
    suff = ((integ.get("verification") or {}).get("unit_sufficiency") or {})
    label = integ.get("label") or record.get("verdict") or view.get("verdict")
    reasons = [str(r) for r in adj.get("reasons") or []]
    diffs = [str(x) for x in (adj.get("diagnostics") or {}).get("source_discrepancies") or []]
    material = {uid: u for uid, u in units.items() if u.get("material", True)}
    supported = [uid for uid, u in material.items() if u.get("relation") == "supported" and (suff.get(uid) or {}).get("sufficient")]
    contradicted = [uid for uid, u in material.items() if u.get("relation") == "contradicted"]
    unverified = [uid for uid, u in material.items() if u.get("relation") == "unverified" or (u.get("relation") == "supported" and not (suff.get(uid) or {}).get("sufficient"))]
    names = lambda ids: "；".join(_part_name(i, units.get(i)) for i in ids)

    # A model's free-text "conflict" can mean evidence contradicts the claim, not that
    # two sources disagree. Only an explicit conflict state supports that stronger wording.
    record_adj = record.get("adjudication") or {}
    conflict = (label == "disputed" or adj.get("conflict") is True
                or adj.get("reason_code") == "unresolved_conflict"
                or record_adj.get("reason_code") == "unresolved_conflict")
    if conflict and label == "insufficient_evidence":
        parts = names(supported + contradicted) or "、".join(diffs[:3])
        note = ("可信来源之间存在冲突" + (f"：{parts}" if parts else "") +
                "，所以没有把其中一方当作已经落实的结论。“证据不足”是正式结论，不是故障；它不代表论点为假，也不代表论点为真。")
        return {"case": "conflict", "note": note}

    if supported and unverified and label == "insufficient_evidence":
        note = (f"部分内容已核实（{names(supported)}），但还有关键部分尚未核实：{names(unverified)}。"
                "所以不能把整条论点当作已证实或已反驳。“证据不足”是正式结论，不是故障；它不代表论点为假，也不代表论点为真。")
        return {"case": "partial", "note": note}

    if label == "insufficient_evidence":
        short = _authority_shortfall(suff, units)
        if units and supported and not contradicted and not unverified and short:
            note = ("各部分看起来都得到了支持，但并非每一部分都有权威或独立的来源。"
                    f"来源不足的部分：{'；'.join(short)}。"
                    "“证据不足”是正式结论，不是故障；它不代表论点为假，也不代表论点为真。")
            return {"case": "evidence_insufficient", "note": note, "parts": "；".join(short)}
        if not supported and not contradicted:
            return {"case": "evidence_insufficient", "note": UNCERTAIN_NOTE_ZH}
        if supported:
            named = names(supported)
            note = (f"已有相关证据支持部分内容（{named}），但这些证据还不足以落实整条论点。"
                    "“证据不足”是正式结论，不是故障；它不代表论点为假，也不代表论点为真。")
            return {"case": "evidence_insufficient", "note": note}
        return {"case": "evidence_insufficient", "note": UNCERTAIN_NOTE_ZH}
    return None


# ------------------------------------------------------------------------------------------------ one UI state per run
STATE_KINDS = ("verdict", "uncertain", "no_evidence_acquired", "search_unavailable", "execution_failure",
               "clarification_required", "budget_exhausted", "stopped", "rate_limited")
STATE_ZH = {
    "verdict": "已完成",
    "uncertain": "证据不足（正式结论）",
    "no_evidence_acquired": OUTCOME_ZH["no_evidence_acquired"],
    "search_unavailable": SEARCH_UNAVAILABLE_ZH,
    "execution_failure": OUTCOME_ZH["execution_failure"],
    "clarification_required": OUTCOME_ZH["clarification_required"],
    "budget_exhausted": "预算已用尽（未发送请求）",
    "stopped": "已停止（未发送请求）",
    "rate_limited": "等待重试（模型限流）",
}


def ui_state(record: Mapping[str, Any], view: Mapping[str, Any]) -> dict[str, Any]:
    """One display state for a finished run, for both verifiers (the 1.1 outcome, or the shipped record's statuses). It only
    reads what the run already decided; it never changes a label."""
    budget = view.get("budget_exhausted") or {}
    verdict = view.get("verdict")
    causes: list[str] = []
    if budget:
        kind = "stopped" if budget.get("kind") == "stopped" else "budget_exhausted"
    elif str(view.get("verdict_label") or "").startswith("判断：等待重试"):
        kind = "rate_limited"
    elif is_integrated(record):
        status = outcome_of(record)
        causes = [str(c)[:300] for c in ((record.get("integrated") or {}).get("outcome") or {}).get("causes") or []]
        if status == "completed":
            kind = "uncertain" if verdict == "insufficient_evidence" else "verdict"
        elif status == "no_evidence_acquired":
            kind = "search_unavailable" if record.get("search_status") == "search_unavailable" else "no_evidence_acquired"
            if kind == "search_unavailable":   # what each search backend answered (detail strings carry no key)
                seen = []
                for q in ((record.get("integrated") or {}).get("search") or {}).get("queries") or []:
                    for e in q.get("engines") or []:
                        if e.get("outcome") not in (None, "ok", "genuine_zero"):
                            line = f"search {e.get('backend') or '?'}: {str(e.get('detail') or e.get('outcome'))[:200]}"
                            if line not in seen:
                                seen.append(line)
                if not seen:   # a plain search callable keeps no per-call record: use round 1's error strings
                    for err in ((record.get("integrated") or {}).get("round1") or {}).get("search_errors") or []:
                        line = "search: " + str(err.get("error") if isinstance(err, dict) else err)[:200]
                        if line not in seen:
                            seen.append(line)
                causes = seen[:4] + causes
        else:
            kind = status or "execution_failure"
    else:
        judge = record.get("judge_status") or "not_run"
        if verdict:
            kind = "uncertain" if verdict == "insufficient_evidence" else "verdict"
        elif record.get("search_status") in {"search_unavailable", "search_rate_limited"} and not record.get("passages"):
            kind = "search_unavailable"
        elif judge == "not_run":
            kind = "no_evidence_acquired"
        else:
            kind = "execution_failure"
            if record.get("judge_error"):
                causes = [str(record["judge_error"])[:300]]
    sp = record.get("search_provider")
    benched = sp.get("benched") if isinstance(sp, dict) else None
    search_cap = isinstance(benched, dict) and any("cap_reached" in str(v) for v in benched.values())
    if search_cap and kind in {"no_evidence_acquired", "search_unavailable"}:
        kind = "search_unavailable"
    expl = user_explanation(record, view)
    note = (expl or {}).get("note") or {"uncertain": UNCERTAIN_NOTE_ZH, "search_unavailable": SEARCH_UNAVAILABLE_NOTE_ZH}.get(kind) \
        or OUTCOME_NOTE_ZH.get(kind) or view.get("status_note")
    out = {"kind": kind, "title_zh": STATE_ZH[kind], "note_zh": note, "causes": causes,
           "verifier": record.get("verifier") if is_integrated(record) else "baseline"}
    if expl:
        out["explanation_case"] = expl["case"]
        out["note_en"] = {
            "partial": "Some material components are supported by sufficient evidence, while others remain unverified. The claim as a whole is not established.",
            "conflict": "The verification state records conflicting evidence that remains unresolved.",
            "evidence_insufficient": "Relevant evidence was considered, but it is insufficient to establish the claim.",
            "no_relevant_evidence": "No readable relevant evidence was acquired, so no conclusion was published.",
            "clarification_required": "Please clarify the claim before verification can be completed.",
            "execution_failure": "Verification could not be completed due to an execution failure; no conclusion was published.",
        }.get(expl["case"])
        if expl.get("parts"):
            out["parts_short"] = expl["parts"]
    if search_cap and kind == "search_unavailable":
        out["note_en"] = "The search request was not sent because the configured search limit was reached. No conclusion was published."
    if isinstance(sp, dict) and sp.get("benched"):
        out["search_benched"] = {k: str(v)[:200] for k, v in sp["benched"].items()}
    return out
