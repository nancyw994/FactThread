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
from typing import Any, Callable, Mapping

import cancellation

FLAG = "FACTTHREAD_UI_INTEGRATED_VERIFICATION"
VERSION = "integrated-verification-1.1"     # must equal the frozen module's VERSION (checked in tests and at run time)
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


def expected_version(shipped_version: str) -> str:
    """The pipeline version a saved record must carry to be reused (a flag switch re-runs, never mixes paths)."""
    return VERSION if enabled() else shipped_version


def _iv():
    import integrated_verification   # frozen 1.1 module, imported unchanged and only when the flag is on

    if integrated_verification.VERSION != VERSION:
        raise RuntimeError(f"integrated module version {integrated_verification.VERSION!r} is not {VERSION!r}")
    return integrated_verification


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


def run(app: Any, job: Mapping[str, Any], *, plan_overrides: Mapping[str, Any] | None = None,
        progress: Callable[[str, dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """One typed claim through 1.1; returns a pipeline payload ``{"claims": [record], ...}`` like ``investigate``."""
    iv = _iv()
    plan_overrides = plan_overrides or {}
    claim = str(job["claim"])
    skeleton = {"id": job["id"], "claim": claim, "search_status": "not_run", "fetch_status": "not_run", "judge_status": "not_run"}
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
        out = iv.verify({"claim_id": job["id"], "claim": claim}, plan, search=search, fetch=fetch, complete=complete)
    except cancellation.Cancelled:
        raise
    except RuntimeError as exc:
        budget = getattr(exc, "factthread_budget_exhausted", None)
        if budget is None and not _is_model_error(exc):
            raise
        record = _failed_record(skeleton, pages, search, exc, budget)
    else:
        record = to_record(out, skeleton, pages)
    return {"pipeline_version": VERSION, "verifier": VERSION, "paid_fallback": bool(app.allow_paid),
            "openrouter_fallback": bool(app.allow_openrouter), "claims": [record]}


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
        "pipeline_version": VERSION,
        "verifier": VERSION,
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
                   exc: BaseException, budget: Mapping[str, Any] | None) -> dict[str, Any]:
    """``verify`` stopped inside a model call (budget, persisted stop, provider error). No label; nothing is guessed."""
    fetches = _fetch_rows(pages, [])
    cause = (f"budget: {dict(budget).get('kind')}" if budget else f"model call failed ({type(exc).__name__})")
    record: dict[str, Any] = {
        **skeleton, "pipeline_version": VERSION, "verifier": VERSION,
        "search_status": "ok" if fetches else "not_run", "fetch_status": _fetch_status(fetches), "fetches": fetches,
        "verdict": None, "evidence_refs": [],
        "integrated": {"version": VERSION, "outcome": {"status": "execution_failure", "label": None, "decisive": False,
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
    return isinstance(record.get("integrated"), dict) and record.get("verifier") == VERSION


def outcome_of(record: Mapping[str, Any]) -> str | None:
    return ((record.get("integrated") or {}).get("outcome") or {}).get("status")


def assessment(record: Mapping[str, Any], base: dict[str, Any], *, active: str | None = None) -> dict[str, Any]:
    """The shipped assessment with the 1.1 outcome applied. The shipped citation gates (R2 layer-1 re-audit, R10
    layer-2 enforce) still win over a 1.1 decisive label; budget / stop records keep the shipped display."""
    status = outcome_of(record)
    out = dict(base, verifier=VERSION, outcome=status, outcome_zh=OUTCOME_ZH.get(status or ""))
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
    out.update(label=None, label_zh=None, rule="IV1.1", reason_code=status,
               workflow_state="failed" if status == "execution_failure" else status, workflow_zh=OUTCOME_ZH[status])
    return out


def _label_zh(label: str | None) -> str | None:
    import verdicts

    return verdicts.LABEL_ZH.get(label or "")


def decorate(view: dict[str, Any], record: Mapping[str, Any]) -> dict[str, Any]:
    """Fill the existing view/card fields (verdict label, status note, q2 provenance labels, q5 uncertainty, q6 note)."""
    status = outcome_of(record)
    integ = record.get("integrated") or {}
    view["verifier"] = VERSION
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
    adj = v.get("adjudication") or {}
    if status != "completed":
        view["verdict"] = None
        view["verdict_label"] = "判断：" + OUTCOME_ZH[status]
        view["status_note"] = OUTCOME_NOTE_ZH[status]
        view["explanation"] = None
        q5.insert(0, {"kind": "retrieval" if status == "no_evidence_acquired" else "inference", "text": OUTCOME_NOTE_ZH[status]})
        for cause in (integ.get("outcome") or {}).get("causes") or []:
            q5.append({"kind": "retrieval" if status != "clarification_required" else "inference", "text": "原因：" + str(cause)[:300]})
        card["q6_rationale"] = {"text": None, "grounded_in": [], "note": OUTCOME_NOTE_ZH[status]}
        if not view.get("citations"):   # the shipped source-grouping line speaks of citations; there are none here
            q5[:] = [u for u in q5 if not str(u.get("text") or "").startswith("已按转载和共同上游归并来源")]
    elif adj.get("withheld"):
        q5.append({"kind": "inference", "text": "模型给出了“" + str(_label_zh(adj.get("latest_judge_verdict")) or "") +
                   "”，但 1.1 的确定性规则没有发布它：" + "；".join(str(r) for r in adj.get("reasons") or [])[:400]})
    for uid, u in (v.get("units") or {}).items():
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
            q5.insert(1, {"kind": "inference", "text": "需要你澄清：" + str(clar["question"])})
    view["integrated_accounting"] = dict(integ.get("accounting") or {})
    return view
