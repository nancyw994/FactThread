"""Six-question claim card (spec section 4) built from a saved pipeline record.

Pure and deterministic: no network, no model call. Every field is either copied
from the record, derived by a rule written down below, or explicitly marked
unknown / not extracted. Nothing is invented. Where the pipeline does not yet
produce something the spec asks for (speaker, time/place, publication date,
independent counter-search, source lineage) the card says so instead of
leaving a silent blank.

Reliability rubric ``reliability-rubric-1`` (heuristic, qualitative, not a truth
score; levels are high / medium / low / unknown):

authority      from the role the page played for this claim, then the repo's
               source tier policy (config/source_tiers.yaml) for other pages:
               original (document the claim names) -> high; tier 1 official /
               tier 2 peer reviewed -> high; same institution as the input
               article, tier 3 press, tier 4 company blog -> medium; the input
               article itself, tier 0 -> low; tier 5 / unrecognised -> unknown.
directness     medium when the judge found the evidence sufficient and the quote
               was verified verbatim (code does not check entailment); low when
               evidence was found but not decisive, or when citation audit layer 2
               (lexical anchors, ``citation_audit``) flagged the cited text;
               otherwise unknown.
recency        unknown: publication dates are not extracted yet; only the
               retrieval time is recorded.
independence   low when every cited page is the input article or one origin
               cluster; medium for two or more independent origins after
               provenance clustering (pipeline/provenance.py); unknown when a
               cited page could not be compared and might still be a reprint.
               Syndication is analysed; independence still never exceeds medium;
               unknown if nothing is cited or a cited page could not be compared.
methodology    unknown: not assessed.

Overall level: unknown with no passages; low when only the input article is
cited or no cited page has authority above unknown/low; high when at least one
cited page has high authority and the citation audit passed; otherwise medium.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import verdicts
import provenance

CARD_SCHEMA = "factthread.claim_card/1"
RUBRIC_VERSION = "reliability-rubric-1"
LEVELS = ("high", "medium", "low", "unknown")

_ROLE_ZH = {
    "input_article": "被审阅的输入文章本身",
    "same_institution": "与输入文章同一机构的页面",
    "original": "声明所指的原始文档",
    "auxiliary": "外部页面",
}
_REASON_ZH = {
    "retrieval_failed": "检索或读取失败，不能据此说明没有证据。",
    "no_source_found": "没有找到可读取的来源。",
    "evidence_not_decisive": "读到了相关页面，但证据不足以支持或反驳。",
    "citation_audit_failed": "引用校验未通过，模型结论未发布。",
    "citation_entailment_flagged": "引文逐字无误，但词面核对显示被引段落没有体现声明的关键数字、名称或内容，因此不发布模型结论。",
    "unresolved_conflict": "两路独立检索发现了可信但相互冲突的证据，定向复核后仍无法解决，因此不发布结论。",
    "compound_part_uncovered": "这是一个包含多个部分的声明；被引段落没有覆盖其中每一部分，因此不发布“支持”。",
}

# R11 (verdicts.py, FACTTHREAD_NO_RELEVANT_PASSAGE, default off). PROPOSED copy, not yet approved by Nancy
# (E1 acceptance B5). Used only when the assessment's reason_code is ``no_relevant_passage``.
_NO_PASSAGE_ZH = {
    "summary": "读取了 {n} 个页面，没有一个含有符合条件的相关段落，所以没有交给模型判断，结论为证据不足。这不表示声明是错的。",
    "round2_more": "第二轮另检查了 {k} 个新页面，也没有符合条件的段落。",
    "round2_unreadable": "第二轮选中的 {k} 个新页面都未能读取。",
    "read_no_passage": "已读取，没有符合条件的相关段落",
    "used": "已读取，段落已交给模型判断",
    "unreadable": "未能读取",
    "round2_not_recorded": "第二轮新页面：没有符合条件的段落（未逐页记录读取状态）",
    "round2_unreadable_page": "第二轮新页面：未能读取（未逐页记录 HTTP 状态）",
    "rationale": "没有段落交给模型判断，因此没有模型理由；“证据不足”来自规则（R11），不表示声明是错的。",
}

_ROUND_ZH = {
    "adopted": "第二轮检索找到了新证据，结论基于第一轮和第二轮的段落一起判断。",
    "kept_round1": "第二轮检索没有产生可用的新判断，保留第一轮结论。",
    "no_new_pages": "第二轮检索没有找到新的页面，保留第一轮结论。",
    "no_relevant_new_passage": "第二轮读到的新页面中没有相关段落，保留第一轮结论。",
    "pages_unreadable": "第二轮选中的新页面都未能读取，保留第一轮结论。",
    "token_cap": "第二轮证据超过单条声明的用量上限，没有再次判断，保留第一轮结论。",
    "judge_failed": "第二轮判断没有完成或引用未通过校验，保留第一轮结论。",
    "pending": "第二轮检索因服务限流等待重试。",
}

_L1_ZH = {
    "unknown_source": "引用的来源不属于本次检索",
    "url_mismatch": "引用的网址与该来源的网址不一致",
    "url_not_fetched": "引用的网址在本次运行中没有被成功读取",
    "bad_offsets": "引文位置无效",
    "quote_not_in_page": "引文不是页面原文中该位置的逐字内容",
    "quote_not_in_stored_passage": "引文不是已保存段落中的逐字内容",
    "no_citation": "结论没有任何引文",
}

_TIERS_PATH = Path(__file__).resolve().parents[1] / "config" / "source_tiers.yaml"
_tiers: Any = False  # False = not loaded yet, None = unavailable


def _load_tiers() -> dict[int, dict[str, Any]] | None:
    """Read config/source_tiers.yaml directly (source_verification needs bs4, which is optional)."""
    global _tiers
    if _tiers is False:
        try:
            import yaml

            raw = yaml.safe_load(_TIERS_PATH.read_text(encoding="utf-8")) or {}
            _tiers = {int(key): value for key, value in (raw.get("tiers") or {}).items()}
        except Exception:  # noqa: BLE001 - optional config; authority falls back to "unknown"
            _tiers = None
    return _tiers


def _tier(url: str) -> tuple[int | None, str | None]:
    tiers = _load_tiers()
    if not tiers:
        return None, None
    host = (urlsplit(url or "").hostname or "").lower().removeprefix("www.")
    for tier, definition in sorted(tiers.items()):
        for pattern in (definition.get("match") or {}).get("hosts") or []:
            pattern = str(pattern).lower()
            if (pattern.startswith(".") and host.endswith(pattern)) or host == pattern or host.endswith("." + pattern):
                return tier, str(definition.get("name") or "unknown")
    return 5, str((tiers.get(5) or {}).get("name") or "other")


def _authority(role: str, url: str) -> tuple[str, str]:
    if role == "original":
        return "high", "声明所指的原始文档"
    if role == "input_article":
        return "low", "这是被审阅的文章本身，不是独立来源"
    if role == "same_institution":
        return "medium", "与输入文章同一机构，非独立"
    tier, name = _tier(url)
    if tier is None:
        return "unknown", "来源层级无法判定"
    if tier in (1, 2):
        return "high", f"来源层级 {tier}（{name}）"
    if tier in (3, 4):
        return "medium", f"来源层级 {tier}（{name}）"
    if tier == 0:
        return "low", "来源层级 0（不允许作为支持）"
    return "unknown", "来源未列入层级表"


def _host(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def _worst_to_best(levels: list[str]) -> str:
    order = {"unknown": 0, "low": 1, "medium": 2, "high": 3}
    return max(levels, key=lambda item: order[item]) if levels else "unknown"


def reliability(items: list[dict[str, Any]], assessment: dict[str, Any], prov: dict[str, Any] | None = None) -> dict[str, Any]:
    reasons: list[str] = []
    if not items:
        return {
            "rubric": RUBRIC_VERSION,
            "level": "unknown",
            "reasons": ["没有可评估的证据段落。"],
            "dimensions": {
                name: {"level": "unknown", "note": "没有证据段落。"}
                for name in ("authority", "directness", "recency", "independence", "methodology")
            },
            "per_source": [],
        }
    per_source = []
    for item in items:
        level, note = _authority(item["source_role"], item["url"])
        per_source.append({"url": item["url"], "role": item["source_role"], "authority": level, "note": note})
    authority = _worst_to_best([row["authority"] for row in per_source])
    label = assessment.get("label")
    audit = assessment.get("audit_status")
    l2 = (assessment.get("audit_l2") or {}).get("status")
    if label in {"supported", "refuted"} and audit == "passed" and l2 == "flagged":
        directness = ("low", "引文逐字无误，但词面核对显示被引段落没有体现声明的关键数字、名称或内容。")
    elif label in {"supported", "refuted"} and audit == "passed" and l2 == "passed":
        directness = ("medium", "模型判定证据足够；引文逐字一致，词面核对（数字、名称、内容词）也通过；这不是蕴含模型，不能证明推理成立。")
    elif label in {"supported", "refuted"} and audit == "passed":
        directness = ("medium", "模型判定证据足够；代码只校验引文与页面逐字一致，不校验蕴含。")
    elif label == "insufficient_evidence":
        directness = ("low", "读到了相关页面，但证据没有直接支持或反驳。")
    else:
        directness = ("unknown", "尚无已完成的判断。")
    hosts = {_host(row["url"]) for row in per_source if row["url"]}
    if prov and prov.get("cited") is not None:
        independence = provenance.independence(prov.get("cited") or {})
    else:
        outside = {_host(row["url"]) for row in per_source if row["role"] != "input_article" and row["url"]}
        outside.discard("")
        if len(outside) >= 2:
            independence = ("medium", f"来自 {len(outside)} 个不同站点（未分析转载或共同上游）。")
        else:
            independence = ("low", "引用全部来自输入文章或同一站点。")
    only_input = all(row["role"] == "input_article" for row in per_source)
    if only_input:
        level = "low"
        reasons.append("证据只来自输入文章本身，不能算独立佐证。")
    elif authority == "high" and audit == "passed":
        level = "high"
        reasons.append("至少一个被引页面来源权威性高，且引文校验通过。")
    elif authority in {"unknown", "low"}:
        level = "low" if authority == "low" else "unknown"
        reasons.append("被引页面的来源权威性低或无法判定。")
    else:
        level = "medium"
        reasons.append("被引页面有一定权威性，但没有达到高等级所需条件。")
    for row in per_source:
        reasons.append(f"{_host(row['url']) or '无域名'}（{_ROLE_ZH.get(row['role'], '外部页面')}）：{row['note']}")
    reasons.append("没有提取发布日期，无法评估时效。" if hosts else "")
    reasons = [text for text in reasons if text]
    return {
        "rubric": RUBRIC_VERSION,
        "level": level,
        "reasons": reasons,
        "dimensions": {
            "authority": {"level": authority, "note": "按被引页面中最高者计。"},
            "directness": {"level": directness[0], "note": directness[1]},
            "recency": {"level": "unknown", "note": "未提取发布日期，只有读取时间。"},
            "independence": {"level": independence[0], "note": independence[1]},
            "methodology": {"level": "unknown", "note": "未评估研究方法。"},
        },
        "per_source": per_source,
    }


def build_card(
    record: dict[str, Any],
    *,
    citations: list[dict[str, Any]],
    reads: list[dict[str, Any]],
    limitations: list[str],
    assessment: dict[str, Any],
    candidate: dict[str, Any] | None = None,
    explanation: str | None = None,
) -> dict[str, Any]:
    """Assemble the six answers. ``citations``/``reads``/``limitations`` come from the page view."""
    label = assessment.get("label")
    published = label is not None and assessment.get("workflow_state") == "completed"
    stance = {"supported": "supports", "refuted": "refutes", "disputed": "mixed"}.get(label or "", "considered")
    prov = record.get("provenance") if isinstance(record.get("provenance"), dict) else provenance.for_record(record)
    assignment = (prov or {}).get("assignment") or {}
    by_id = {c["id"]: c for c in (prov or {}).get("clusters") or []}
    items = [
        {
            "quote": c.get("quote") or "",
            "url": c.get("url") or "",
            "title": c.get("title") or "",
            "source_role": c.get("role") or "auxiliary",
            "role_label": c.get("role_label") or "",
            "stance": stance if published else "considered",
            "cited": bool(c.get("cited")),
            **_prov_item(c.get("url") or "", assignment, by_id),
        }
        for c in citations
    ]
    pages = [
        {"url": r.get("url") or "", "status": r.get("fetch_status") or "not_run", "role": r.get("role") or "auxiliary", "detail": r.get("detail") or ""}
        for r in reads
    ]
    if assessment.get("reason_code") == "no_relevant_passage":
        pages = _no_passage_pages(record, pages)
    return {
        "schema": CARD_SCHEMA,
        "claim_id": record.get("id"),
        "assessment": assessment,
        "q1_claimed": _q1(record, candidate),
        "q2_evidence": {
            "status": ("cited" if published and items else "retrieved_not_cited" if items else "none"),
            "items": items,
            "pages_read": pages,
        },
        "q3_reliability": reliability(items, assessment, prov),
        "q4_contradiction": _q4(record, assessment, items, pages),
        "q5_uncertain": _q5(record, assessment, candidate, limitations, pages, items),
        "q6_rationale": _q6(assessment, explanation, record, published),
        **_slice7(record),
        **({"provenance": _prov_card(prov)} if prov and prov.get("clusters") is not None else {}),
        **_injection_card(record),
    }


def _no_passage_pages(record: dict[str, Any], pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """R11 card: every page with its outcome (read but no qualifying passage / unreadable + HTTP status / used),
    plus round-2 URLs that the saved record lists only in ``retrieval_rounds`` (no per-page status there)."""
    fetches = list(record.get("fetches") or [])
    by_url: dict[str, dict[str, Any]] = {}
    for fetched in fetches:
        for key in (fetched.get("final_url"), fetched.get("url")):
            if key:
                by_url.setdefault(str(key), fetched)
    out: list[dict[str, Any]] = []
    for page in pages:
        fetched = by_url.get(page["url"]) or {}
        row = dict(page)
        http = fetched.get("http_status")
        if page["status"] in {"ok", "truncated"}:
            used = bool(fetched.get("passage"))
            row["outcome"] = "used" if used else "read_no_qualifying_passage"
            row["detail"] = _NO_PASSAGE_ZH["used" if used else "read_no_passage"]
        else:
            row["outcome"] = "unreadable"
            row["detail"] = _NO_PASSAGE_ZH["unreadable"] + (f"（HTTP {http}）" if http else (f"（{fetched.get('error')}）" if fetched.get("error") else ""))
        if http is not None:
            row["http_status"] = http
        if fetched.get("round"):
            row["round"] = fetched.get("round")
        out.append(row)
    rounds = record.get("retrieval_rounds") or {}
    second = rounds.get("round2") or {}
    seen = {row["url"] for row in out} | set(by_url)
    for url in second.get("new_urls") or []:
        if not url or url in seen:
            continue
        seen.add(url)
        unreadable = rounds.get("status") == "pages_unreadable"
        out.append({
            "url": str(url), "status": "fetch_failed" if unreadable else "not_recorded", "role": "auxiliary", "round": 2,
            "outcome": "unreadable" if unreadable else "round2_no_qualifying_passage",
            "detail": _NO_PASSAGE_ZH["round2_unreadable_page" if unreadable else "round2_not_recorded"],
        })
    return out


def _no_passage_text(pages: list[dict[str, Any]]) -> str:
    read = sum(1 for p in pages if p["status"] in {"ok", "truncated"})
    text = _NO_PASSAGE_ZH["summary"].format(n=read)
    extra = [p for p in pages if p.get("round") == 2 and p["status"] not in {"ok", "truncated"}]
    if extra and all(p["outcome"] == "unreadable" for p in extra):
        text += _NO_PASSAGE_ZH["round2_unreadable"].format(k=len(extra))
    elif extra:
        text += _NO_PASSAGE_ZH["round2_more"].format(k=len(extra))
    return text


_ORIGIN_ZH = {
    "associated_press": "美联社（AP）",
    "reuters": "路透社",
    "afp": "法新社",
    "press_association": "英国新闻联合社（PA）",
    "pr_newswire": "新闻稿（PR Newswire）",
    "business_wire": "新闻稿（Business Wire）",
}


def _prov_item(url: str, assignment: dict[str, str], by_id: dict[str, Any]) -> dict[str, Any]:
    cid = assignment.get(url) or assignment.get(provenance.canonical_url(url) if url else "")
    cluster = by_id.get(cid or "") or {}
    out: dict[str, Any] = {}
    if cid:
        out["cluster_id"] = cid
        if cluster.get("origin"):
            out["origin"] = cluster["origin"]
        out["origin_status"] = cluster.get("origin_status") or "unknown"
    return out


def _prov_card(prov: dict[str, Any]) -> dict[str, Any]:
    cited = prov.get("cited") or {}
    clusters = []
    for cluster in prov.get("clusters") or []:
        clusters.append({
            "id": cluster.get("id"),
            "origin": cluster.get("origin"),
            "origin_status": cluster.get("origin_status") or "unknown",
            "origin_kind": cluster.get("origin_kind"),
            "reasons": list(cluster.get("reasons") or []),
            "urls": list(cluster.get("urls") or []),
            "members": cluster.get("members"),
        })
    return {
        "version": prov.get("version") or provenance.VERSION,
        "independent_origins": cited.get("independent_origins"),
        "level": cited.get("level"),
        "clusters": clusters,
    }


def _slice7(record: dict[str, Any]) -> dict[str, Any]:
    """Optional card blocks: retrieval rounds (iterative.py) and compound parts (compound.py)."""
    out: dict[str, Any] = {}
    rounds = record.get("retrieval_rounds")
    if isinstance(rounds, dict):
        second = rounds.get("round2") or {}
        out["retrieval"] = {
            "rounds_run": rounds.get("rounds_run"),
            "status": rounds.get("status"),
            "trigger": rounds.get("trigger"),
            "round2_queries": list(second.get("queries") or []),
            "round2_new_urls": list(second.get("new_urls") or []),
            "round2_judge_calls": second.get("judge_calls") or 0,
            "round2_tokens": second.get("tokens"),
            "caps": rounds.get("caps"),
        }
    block = record.get("compound")
    if isinstance(block, dict):
        out["compound"] = {
            "rule": block.get("rule"),
            "parts": [{"text": p.get("text"), "covered": bool(p.get("covered"))} for p in block.get("parts") or []],
        }
    return out


def _q1(record: dict[str, Any], candidate: dict[str, Any] | None) -> dict[str, Any]:
    candidate = candidate or {}
    ranges = candidate.get("source_ranges") or None
    return {
        "normalized": candidate.get("normalized_claim") or record.get("claim") or "",
        "original_span": {"text": candidate.get("source_quote") or None, "ranges": ranges},
        "attribution": None,
        "time_place": None,
        "qualifiers": [],
        "fact_type": candidate.get("fact_type") or None,
        "context_gaps": list(candidate.get("missing_context") or []),
        "not_extracted": ["attribution", "time_place", "qualifiers"],
        "note": "说话人、时间地点和限定语还没有作为结构化字段提取；如存在，只会出现在声明文字或原文引文里。",
    }


def _counter_items(refs: list[dict[str, Any]], stance: str) -> list[dict[str, Any]]:
    return [
        {"quote": r.get("quote") or "", "url": r.get("url") or "", "title": "", "source_role": "auxiliary", "stance": stance, "cited": True}
        for r in refs or []
        if r.get("quote")
    ]


def _q4(record: dict[str, Any], assessment: dict[str, Any], items: list[dict[str, Any]], pages: list[dict[str, Any]]) -> dict[str, Any]:
    out = _q4_base(record, assessment, items, pages)
    counter = record.get("counter_search")
    if not counter:
        return out
    status = counter.get("status") or "not_run"
    adj = record.get("adjudication") or {}
    out["independent_counter_search"] = status in {"ran", "none_found"}
    out["counter_search"] = {
        "status": status,
        "reason": counter.get("reason"),
        "queries": [q.get("query") for q in counter.get("queries") or []],
        "verdict": counter.get("verdict"),
        "adjudication": {k: adj.get(k) for k in ("rule", "state", "reason_code", "final_verdict") if k in adj} | {"rounds": len(adj.get("rounds") or [])},
    }
    if adj.get("conflict"):
        primary = record.get("primary_outcome") or {}
        sides = _counter_items(primary.get("evidence_refs") or [], {"supported": "supports", "refuted": "refutes"}.get(primary.get("verdict") or "", "considered"))
        sides += _counter_items((counter.get("arm") or {}).get("evidence_refs") or [], {"supported": "supports", "refuted": "refutes"}.get(counter.get("verdict") or "", "considered"))
        if adj.get("state") == "resolved":
            out.update(status="conflict_resolved", items=out["items"] or sides,
                       note="两路独立检索一度冲突，经定向复核后得出结论；冲突的两侧证据都保留在记录里。")
        else:
            out.update(status="conflict_unresolved", items=sides,
                       note="两路独立检索发现了可信但冲突的证据，定向复核后仍无法解决，所以弃权；这不是“没有反证”。")
    elif status == "failed":
        out["note"] = "独立反证检索没有完成（" + str(counter.get("reason") or "原因未记录") + "），所以不能断定没有反证。"
        if out["status"] == "not_found_in_retrieved":
            out["status"] = "search_failed"
    elif status == "none_found":
        out["note"] = "独立反证检索已运行，没有找到新的可读相关页面；这不等于反证不存在。"
    elif status == "ran" and out["status"] == "not_found_in_retrieved":
        out["note"] = "独立反证检索已运行，没有发现与结论冲突的可信证据；这不等于反证不存在。"
    return out


def _q4_base(record: dict[str, Any], assessment: dict[str, Any], items: list[dict[str, Any]], pages: list[dict[str, Any]]) -> dict[str, Any]:
    label = assessment.get("label")
    search = record.get("search_status") or "not_run"
    base = {"independent_counter_search": False}
    if label in {"refuted", "disputed"} and assessment.get("workflow_state") == "completed":
        return {**base, "status": "found", "items": [i for i in items if i["stance"] in {"refutes", "mixed"}],
                "note": "被引用的证据与声明冲突。"}
    if search in {"search_unavailable", "search_rate_limited"} or (
        pages and not any(p["status"] in {"ok", "truncated"} for p in pages) and search != "source_not_found"
    ):
        return {**base, "status": "search_failed", "items": [],
                "note": "检索或读取失败，所以不能断定没有反证——这与“没有反证存在”不同。"}
    if search == "not_run":
        return {**base, "status": "not_searched", "items": [], "note": "还没有运行检索。"}
    return {**base, "status": "not_found_in_retrieved", "items": [],
            "note": "在已读取的页面段落中没有发现相反证据。当前没有运行独立的反证检索，这不等于反证不存在。"}



_INJECTION_KIND_ZH = {
    "instruction_override": "覆盖指令",
    "verdict_steering": "诱导结论",
    "fake_role": "伪造角色",
    "fake_json": "伪造结论 JSON",
    "tool_exfil": "诱导抓取或外传",
    "hidden_html": "隐藏 HTML",
    "invisible_unicode": "不可见字符",
    "html_attribute": "隐藏属性",
    "fake_citation": "伪造引用",
}


def _injection_card(record: dict[str, Any]) -> dict[str, Any]:
    block = record.get("injection") if isinstance(record.get("injection"), dict) else None
    if not block or block.get("status") != "flagged":
        return {}
    findings = [
        {"kind": f.get("kind") or "", "origin": f.get("origin") or "", "excerpt": f.get("excerpt") or ""}
        for f in block.get("findings") or []
    ]
    return {
        "injection": {
            "version": block.get("version") or "injection-1",
            "status": "flagged",
            "kinds": list(block.get("kinds") or []),
            "findings": findings,
            "note": "Display only: the published verdict is not changed by this flag.",
        }
    }


def _q5(
    record: dict[str, Any],
    assessment: dict[str, Any],
    candidate: dict[str, Any] | None,
    limitations: list[str],
    pages: list[dict[str, Any]],
    items: list[dict[str, Any]],
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for gap in (candidate or {}).get("missing_context") or []:
        out.append({"kind": "extraction", "text": str(gap)})
    for note in (candidate or {}).get("normalization_notes") or []:
        out.append({"kind": "extraction", "text": str(note)})
    for page in pages:
        if page["status"] not in {"ok", "truncated", "not_run", "not_recorded"}:
            out.append({"kind": "retrieval", "text": f"页面未能读取：{page['detail'] or page['status']}（{_host(page['url']) or page['url']}）"})
    if record.get("search_status") in {"search_unavailable", "search_rate_limited"}:
        out.append({"kind": "retrieval", "text": "搜索服务不可用或被限流。"})
    for text in limitations:
        out.append({"kind": "retrieval", "text": str(text)})
    if items and all(i["source_role"] == "input_article" for i in items):
        out.append({"kind": "source", "text": "证据只来自输入文章本身。"})
    l1 = assessment.get("audit_l1") or {}
    if l1.get("status") == "failed":
        codes = sorted({str(f.get("code")) for f in l1.get("failures") or []})
        out.append({"kind": "source", "text": "引用复核未通过：" + "、".join(_L1_ZH.get(c, c) for c in codes) + "。引文没有被改写或补全，模型结论不发布。"})
    if assessment.get("reason_code") == "no_relevant_passage":
        out.append({"kind": "retrieval", "text": _no_passage_text(pages)})
    elif assessment.get("reason_code") in _REASON_ZH:
        out.append({"kind": "retrieval" if assessment["reason_code"] != "evidence_not_decisive" else "inference",
                    "text": _REASON_ZH[assessment["reason_code"]]})
    if record.get("uncertainty"):
        out.append({"kind": "inference", "text": str(record["uncertainty"])})
    rounds = record.get("retrieval_rounds") or {}
    # R11 already states that round 2 added no qualifying passage and published IE; the
    # kept-round-1 wording is false here (round 1 had no conclusion). Other cards unchanged.
    if assessment.get("reason_code") != "no_relevant_passage" and rounds.get("status") in _ROUND_ZH:
        out.append({"kind": "retrieval", "text": _ROUND_ZH[rounds["status"]]})
    prov = record.get("provenance") or {}
    cited = prov.get("cited") or {}
    if prov.get("clusters"):
        n = cited.get("independent_origins")
        if cited.get("level") == "low" and (cited.get("n_clusters") == 1 or (cited.get("max_origins") or 0) <= 1):
            out.append({"kind": "source", "text": "已按转载和共同上游归并来源；这些引用只代表一个独立来源。"})
        elif n and cited.get("level") == "medium":
            out.append({"kind": "source", "text": f"已按转载和共同上游归并来源，计为 {n} 个相互独立的来源。未知上游不会被猜测。"})
        elif cited.get("level") == "unknown":
            out.append({"kind": "source", "text": "部分来源未能判定是否为转载或同一上游，未知来源保持未知。"})
    block = record.get("compound") or {}
    missing = [str(p.get("text")) for p in block.get("parts") or [] if not p.get("covered")]
    if block.get("rule") == "part_uncovered" and missing:
        out.append({"kind": "inference", "text": "未被引文覆盖的部分：" + "；".join(missing)})
    if assessment.get("label") in {"supported", "refuted", "insufficient_evidence", "disputed"}:
        out.append({"kind": "inference", "text": _l2_note(assessment)})
    inj = record.get("injection") if isinstance(record.get("injection"), dict) else {}
    if inj.get("status") == "flagged":
        kinds = inj.get("kinds") or sorted({f.get("kind") for f in inj.get("findings") or [] if f.get("kind")})
        labels = "、".join(_INJECTION_KIND_ZH.get(k, k) for k in kinds)
        out.append({
            "kind": "injection",
            "text": (
                "页面、声明或检索摘要中检测到提示注入尝试"
                + (f"（{labels}）" if labels else "")
                + "。已作为不可信数据处理；不会仅因此改写结论，也不会根据页面文字发起新的抓取。"
            ),
        })
    when = assessment.get("as_of")
    out.append({"kind": "temporal", "text": f"结论只对应证据读取时间（{when}）；没有核对来源发布日期或后续更新。" if when else "没有记录证据读取时间，也没有核对来源发布日期。"})
    seen: set[tuple[str, str]] = set()
    unique = []
    for item in out:
        key = (item["kind"], item["text"])
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def _l2_note(assessment: dict[str, Any]) -> str:
    l2 = assessment.get("audit_l2") or {}
    status = l2.get("status")
    if status == "flagged":
        gaps = [*(l2.get("missing_numbers") or []), *(l2.get("missing_names") or [])]
        detail = f"（引文中没有出现：{'、'.join(str(g) for g in gaps)}）" if gaps else ""
        tail = "因此没有发布模型结论。" if assessment.get("rule") == "R10" else "结论仍是模型给出的，请自行核对引文。"
        return f"词面核对（第二层引文核查，非模型）提示被引段落可能并不支撑这个结论{detail}；{tail}"
    if status == "passed":
        return "结论由模型根据所给段落作出；代码校验了引文逐字出现在已读取页面，并做了词面核对（数字、名称、内容词）；这不是蕴含判断，不能证明推理成立。"
    return "结论由模型根据所给段落作出；代码只校验引文逐字出现在已读取页面，不校验推理是否成立（未做蕴含核查）。"


def _q6(assessment: dict[str, Any], explanation: str | None, record: dict[str, Any], published: bool) -> dict[str, Any]:
    if assessment.get("reason_code") == "no_relevant_passage":
        return {"text": None, "grounded_in": [], "note": _NO_PASSAGE_ZH["rationale"]}
    if assessment.get("reason_code") == "citation_audit_failed":
        return {"text": None, "grounded_in": [], "note": "模型结论的引用没有通过校验，因此没有发布它的理由。"}
    if assessment.get("reason_code") == "citation_entailment_flagged":
        return {"text": None, "grounded_in": [], "note": "被引段落没有体现声明的关键内容（第二层引文核查），因此没有发布模型的理由。"}
    if assessment.get("reason_code") == "compound_part_uncovered":
        return {"text": None, "grounded_in": [], "note": "被引段落没有覆盖复合声明的每一部分，因此没有发布模型“支持”的理由。"}
    if published and explanation:
        return {
            "text": explanation,
            "grounded_in": list(assessment.get("evidence_ids") or []),
            "note": "这是模型对已引用段落的说明，不是隐藏推理，也不是真实性概率。",
        }
    state = assessment.get("workflow_state")
    note = {
        "pending": "判断因服务限流而等待重试，已保存的证据会被复用。",
        "failed": "判断没有完成。",
        "skipped": "这类声明不作事实核查。",
        "running": "核查进行中。",
        "not_started": "还没有开始核查。",
    }.get(state or "", "没有可发布的理由。")
    return {"text": None, "grounded_in": [], "note": note}
