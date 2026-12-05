"""Slice 15: the article report — a header that says what was and was not checked, plus Markdown/JSON.

Built only from what the article snapshot already shows. It adds no verdict, no score and no overall
"truth percentage": a number over claims of different kinds, checked to different depths, would say
more than the evidence does.
"""

from __future__ import annotations

from typing import Any

REPORT_VERSION = "article-report-1"
NOT_CHECKABLE = {"opinion": "观点", "prediction": "预测", "intention": "意图", "needs_context": "缺少上下文"}
VERDICT_ZH = {
    "supported": "支持", "refuted": "反驳", "insufficient_evidence": "证据不足", "disputed": "证据冲突",
    "not_verifiable": "无法核查",
}
STATE_ZH = {"checked": "已核查", "pending": "等待处理", "failed": "未完成", "skipped": "未选择核查"}


def _state(claim: dict[str, Any] | None) -> str:
    """checked | pending | failed | skipped for one candidate (skipped = not selected, or no result at all)."""
    if claim is None:
        return "skipped"
    assessment = claim.get("assessment") or {}
    workflow = assessment.get("workflow_state")
    if claim.get("verdict") or workflow == "completed":
        return "checked"
    if workflow == "failed":
        return "failed"
    return "pending"  # not started yet, running, or waiting for a rate limit to clear


def build(view: dict[str, Any]) -> dict[str, Any]:
    candidates = list(view.get("candidates") or [])
    by_candidate = {c.get("candidate_id"): c for c in view.get("claims") or []}
    rows: list[dict[str, Any]] = []
    counts = {"checked": 0, "pending": 0, "failed": 0, "skipped": 0}
    verdicts: dict[str, int] = {}
    budget_exhausted = 0
    skipped_reasons: dict[str, int] = {}
    for candidate in candidates:
        claim = by_candidate.get(candidate.get("id"))
        state = _state(claim)
        counts[state] += 1
        label = None
        if state == "checked":
            label = ((claim.get("assessment") or {}).get("label")) or claim.get("verdict") or "insufficient_evidence"
            verdicts[label] = verdicts.get(label, 0) + 1
        reason = None
        if state == "skipped":
            fact_type = candidate.get("fact_type") or ""
            reason = NOT_CHECKABLE.get(fact_type) or "未选择"
            skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
        elif state == "failed":
            reason = ((claim or {}).get("assessment") or {}).get("reason_code") or "retrieval_failed"
        elif state == "pending" and (claim or {}).get("budget_exhausted"):
            reason = "budget_exhausted"
            budget_exhausted += 1
        rows.append({
            "candidate_id": candidate.get("id"),
            "state": state,
            "state_label": "预算已用尽" if reason == "budget_exhausted" else STATE_ZH[state],
            "reason": reason,
            "fact_type": candidate.get("fact_type"),
            "fact_type_label": candidate.get("fact_type_label"),
            "source_quote": candidate.get("source_quote"),
            "source_locator": (claim or {}).get("source_locator") or candidate.get("source_locator"),
            "claim": (claim or {}).get("claim") or candidate.get("normalized_claim"),
            "verdict": label,
            "verdict_label": VERDICT_ZH.get(label) if label else None,
            "pending_label": (claim or {}).get("verdict_label") if state == "pending" else None,
            "explanation": (claim or {}).get("explanation") if state == "checked" else None,
            "support_scope_label": (claim or {}).get("support_scope_label") if claim else None,
            "citations": [
                {"url": c.get("url") or "", "quote": c.get("quote") or c.get("excerpt") or "", "role_label": c.get("role_label"),
                 "source_locator": c.get("source_locator")}
                for c in ((claim or {}).get("citations") or [])
            ] if state == "checked" else [],
            "followups": list((claim or {}).get("followups") or []),
        })
    header = {
        "detected": len(candidates),
        "checked": counts["checked"],
        "skipped": counts["skipped"],
        "failed": counts["failed"],
        "pending": counts["pending"],
        "by_verdict": verdicts,
        "skipped_by_reason": skipped_reasons,
        "mode": view.get("mode"),
        "cancelled": bool(view.get("cancelled")),
        "overall_score": None,  # deliberate: no single number for a whole article
    }
    if budget_exhausted:
        header["budget_exhausted"] = budget_exhausted
    return {
        "report_version": REPORT_VERSION,
        "article_id": view.get("id"),
        "article_source_url": view.get("article_source_url"),
        "source_fetch": view.get("source_fetch"),
        "source_document": view.get("source_document"),
        "text_sha": view.get("text_sha"),
        "extraction_status": view.get("extraction_status"),
        "header": header,
        "caveats": caveats(view, header, rows),
        "claims": rows,
    }


def caveats(view: dict[str, Any], header: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
    out = ["这份报告没有给整篇文章打总分：每条论点单独核查，类型和核查深度不同，不能折成一个数字。"]
    if header["detected"] == 0:
        out.append("没有提取到可核查的论点。")
    if header["skipped"]:
        out.append(f"{header['skipped']} 条候选论点没有被核查（观点、预测等不可核查类型，或你没有选择它们）；没有核查不代表它们是真的或假的。")
    if header["failed"]:
        out.append(f"{header['failed']} 条核查没有完成（检索或读取失败），这不是对论点的判断。")
    if header.get("budget_exhausted"):
        out.append(f"{header['budget_exhausted']} 条核查因本次 Alpha 的请求或令牌预算已用尽而没有完成：没有发出模型请求，也没有结论；这不是限流，也不是对论点的判断。")
    if header["pending"] - header.get("budget_exhausted", 0):
        out.append(f"{header['pending'] - header.get('budget_exhausted', 0)} 条核查还在进行或在等待模型限流结束，结果还不完整。")
    if header["cancelled"]:
        out.append("这次核查被取消过：已完成的条目保留结果，其余没有判断。")
    if view.get("extraction_status") == "incomplete":
        out.append("论点提取没有完整结束，候选可能不全。")
    uncovered = view.get("uncovered_sentences") or []
    if uncovered:
        out.append(f"有 {len(uncovered)} 句没有被任何候选覆盖（不代表都需要核查）。论点提取的召回率尚未在更多文章上测量。")
    else:
        out.append("论点提取的召回率尚未在更多文章上测量，可能漏掉论点。")
    if any(r["state"] == "checked" and "仅由输入文章" in str(r.get("support_scope_label") or "") for r in rows):
        out.append("有些结论只由输入文章自己的来源支持，不算独立佐证。")
    document = view.get("source_document")
    if document and (document.get("review_required") or document.get("parse_status") in {"ocr", "ocr_low_confidence", "partial"}):
        out.append("文章文字来自 OCR 或只读出了部分页面，识别可能有误，引文位置请对照原文件核对。")
    fetch = view.get("source_fetch") or {}
    if fetch.get("paywall_suspected"):
        out.append("抓取的网页疑似有订阅墙，可能只有文章的一部分。")
    if fetch.get("truncated"):
        out.append("网页正文超过上限，后面的段落没有放进来。")
    uploads = [f for r in rows for f in r["followups"] if f.get("evidence_scope") == "user_upload"]
    if uploads:
        out.append("追问里用了你上传的文件作证据：它们不是独立来源，也没有改变网页核查的结论。")
    if any(f.get("stale") for r in rows for f in r["followups"]):
        out.append("有追问针对的是论点被重新核查之前的结果（已标记为旧）。")
    return out


def markdown(report: dict[str, Any], *, english: bool = False) -> str:
    head = report["header"]
    lines = ["# FactThread 文章核查报告", ""]
    if report.get("article_source_url"):
        lines.append(f"- 来源网址：{report['article_source_url']}")
    fetch = report.get("source_fetch") or {}
    if fetch:
        lines.append(f"- 网页读取时间（UTC）：{fetch.get('fetched_at') or '未知'}；页面指纹 sha256：{(fetch.get('content_sha256') or '')[:16]}")
    document = report.get("source_document") or {}
    if document:
        lines.append(f"- 上传的文件：{document.get('filename') or ''}（{document.get('parse_status') or ''}）")
    lines += [f"- 文章文本指纹：{report.get('text_sha') or ''}", f"- 核查深度：{head.get('mode') or ''}", "",
              "## 概况", "",
              f"- 提取到 {head['detected']} 条候选；已核查 {head['checked']}；未选择/跳过 {head['skipped']}；"
              f"未完成 {head['failed']}；进行中或等待 {head['pending']}"]
    if head["by_verdict"]:
        lines.append("- 已核查的结果：" + "、".join(f"{VERDICT_ZH.get(k, k)} {v}" for k, v in sorted(head["by_verdict"].items())))
    lines += ["", "## 说明与限制", ""] + [f"- {c}" for c in report["caveats"]] + ["", "## 逐条结果", ""]
    for index, row in enumerate(report["claims"], 1):
        lines.append(f"### {index}. {row.get('claim') or ''}")
        lines.append(f"- 状态：{row['state_label']}" + (f"（{row['reason']}）" if row.get("reason") else ""))
        if row.get("verdict_label"):
            lines.append(f"- 结论：{row['verdict_label']}")
        elif row.get("pending_label"):
            lines.append(f"- 结论：{row['pending_label']}")
        locator = row.get("source_locator")
        if locator:
            lines.append(f"- 原文位置：{locator.get('label') if locator.get('located') else (locator.get('reason') or '无法定位')}")
        lines.append(f"- 原文引文：“{row.get('source_quote') or ''}”")
        if row.get("explanation"):
            lines += ["", str(row["explanation"])]
        for cite in row["citations"]:
            where = cite.get("url") or ((cite.get("source_locator") or {}).get("label")) or cite.get("role_label") or ""
            lines.append(f"- 引用 {where}：“{cite.get('quote') or ''}”")
        for fu in row["followups"]:
            tag = "（旧结果）" if fu.get("stale") else ""
            lines.append(f"- 追问 {fu.get('label') or fu.get('type')}{tag}：{fu.get('verdict_label') or (fu.get('answer') or {}).get('summary') or fu.get('status')}")
            if fu.get("evidence_scope") == "user_upload":
                lines.append("  - 只用了上传的文件，不是独立来源")
        lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    if not english:
        return text
    import ui_text_en
    def translate_line(line: str) -> str:
        # Source text is data: never pass quotations or claim headings through the UI translator.
        if line.startswith("### "):
            return line
        if line.startswith("- 原文引文："):
            return "- Source quotation: " + line.removeprefix("- 原文引文：")
        if line.startswith("- 引用 ") and "：“" in line:
            where, quote = line.removeprefix("- 引用 ").split("：“", 1)
            return f'- Citation {where}: “{quote}'
        return ui_text_en.text(line) if line else line
    return "\n".join(translate_line(line) for line in text.split("\n"))
