"""Evidence Retrieval & Reasoning (``evidence-reasoning-1``). EXPERIMENTAL, isolated, default OFF.

Flag ``FACTTHREAD_EVIDENCE_REASONING`` = off (default) | offline. Nothing in the shipped path imports this module.
``offline`` reads a caller-supplied set of already-acquired pages; it makes no network request and NO model call.

The ORIGINAL CLAIM (application data) is the verification target. A Claim Intelligence plan is guidance only: a plan
whose ``original_claim`` differs from the claim is ignored; its questions become listed search tasks; optional
targets never reach the packet, the gate or the verdict; ``no_known_blocker`` proves nothing; material unresolved
plan issues block a decisive verdict.

Pipeline (all existing components, reused unchanged):
1. reading      ``adaptive_reading.packet_if_enabled`` with the shipped D6k configuration (``PRODUCT``), its flag
                passed explicitly in a private env mapping, over the cached pages in fetch order;
2. identity     ``evidence_ids.build_spans`` (immutable ``ev_`` IDs bound to page hashes);
3. semantics    ``evidence_ids.judge_with_ids`` = the existing LLM judge path (Evidence-ID prompt, packet scope,
                exact-slice gate, attribution/omission checks, repair budget) with ``complete`` answered ONLY from
                RECORDED replies of a real earlier run. A replayed request whose prompt differs from the recorded
                prompt, or a request with no recorded reply, gets no semantic judgment (nothing is invented);
4. mapping      ``claim_evidence_map.build``: the original claim as one subclaim, edges = the judge's cited
                evidence IDs with the judge's relation and explanation (whole-claim granularity);
5. gate         decisive only if: the semantic judgment exists and replays exactly, the existing pipeline's
                recorded adjudication agrees with it, the judge did not fail attribution or content, no material
                plan issue, and the cited non-input evidence meets the existing source policy
                (config/source_tiers.yaml, same rule as source_verification.sufficient_evidence).
No keyword or fixed-rule stance decides anything here. ``compound.coverage`` is reported as a diagnostic only.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

import yaml

import hashlib
import json

import adaptive_reading
import claim_evidence_map
import compound
import evidence_ids
import search_evidence

VERSION = "evidence-reasoning-1"
ENV = "FACTTHREAD_EVIDENCE_REASONING"
MODES = ("off", "offline")
DECISIVE = ("supported", "refuted", "disputed")
POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "source_tiers.yaml"


def mode(env: Mapping[str, str] | None = None) -> str:
    v = str((os.environ if env is None else env).get(ENV) or "off").strip().lower()
    return v if v in MODES else "off"


# ------------------------------------------------------------------------------------------------ source policy
def _policy() -> dict[str, Any]:
    return yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8")) or {}


def _host(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def _reg_host(url: str | None) -> str:
    h = _host(url).split(".")
    return ".".join(h[-3:]) if len(h) > 2 and len(h[-1]) == 2 and h[-2] in ("co", "gov", "ac", "com", "org") else ".".join(h[-2:])


def classify_tier(url: str | None, policy: Mapping[str, Any]) -> tuple[int, bool, str]:
    """Same matching rule as source_verification.SourcePolicy.classify (that module needs ``requests``)."""
    host = _host(url)
    tiers = {int(k): v for k, v in (policy.get("tiers") or {}).items()}
    for tier, d in sorted(tiers.items()):
        for pat in (d.get("match") or {}).get("hosts") or []:
            pat = str(pat).lower()
            if host and ((pat.startswith(".") and host.endswith(pat)) or host == pat or host.endswith("." + pat)):
                return tier, bool(d.get("can_support")), str(d.get("name") or "unknown")
    d = tiers.get(5, {})
    return 5, bool(d.get("can_support", False)), str(d.get("name") or "other")


def sufficient(independent: list[dict[str, Any]], policy: Mapping[str, Any]) -> bool:
    """source_verification.sufficient_evidence: >= min_sources independent sources, or one at a trusted tier."""
    ind = policy.get("independence") or {}
    if len(independent) >= int(ind.get("min_sources", 2)):
        return True
    t = ind.get("single_source_min_tier")
    return t is not None and len(independent) == 1 and independent[0]["tier"] <= int(t)


# ------------------------------------------------------------------------------------------------ 1. search plan
def search_plan(claim: str, plan: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Verification-task-aware tasks (proposed searches; offline they are listed, not executed). S0 is always the
    original claim and is the only task that shapes the evidence packet; optional tasks never affect the verdict."""
    tasks = [{"id": "S0", "origin": "original_claim", "target_id": "T0", "question_id": None, "affects_verdict": True,
              "queries": search_evidence.build_queries(claim), "seek": ["primary", "independent", "supporting", "counter"],
              "named_sources": search_evidence.named_sources(claim), "primary_hints": [], "counter_hints": []}]
    for q in (plan or {}).get("questions") or []:
        ev = q.get("evidence") or {}
        if q.get("role") == "context":
            continue
        tasks.append({"id": f"S_{q['id']}", "origin": q.get("origin") or "plan", "target_id": q.get("target_id"),
                      "question_id": q["id"], "affects_verdict": bool(q.get("affects_verdict")),
                      "queries": search_evidence.build_queries(q["question"], limit=1),
                      "seek": ["primary", "counter"] if ev.get("counter") else ["primary"],
                      "primary_hints": list(ev.get("primary") or []), "counter_hints": list(ev.get("counter") or [])})
    return tasks


# ------------------------------------------------------------------------------------------------ 2. reading + IDs
def _input_identity(item: Mapping[str, Any]) -> dict[str, str]:
    d = item.get("document") or {}
    return {k: str(d[k]).strip().lower() for k in ("url", "title", "source_id") if d.get(k)}


def _is_input(doc: Mapping[str, Any], ident: Mapping[str, str]) -> bool:
    if doc.get("provenance") == "input_document":
        return True
    return any(str(doc.get(k) or "").strip().lower() == v for k, v in ident.items())


def _page(d: Mapping[str, Any]) -> dict[str, Any]:
    """A cached page in the page-cache shape adaptive_reading / document_reading read (hash recomputed if absent)."""
    body = d.get("body") or ""
    return {**d, "source_id": d["source_id"], "body": body,
            "final_url": d.get("final_url") or d.get("url"), "original_url": d.get("original_url") or d.get("url"),
            "content_sha256": d.get("content_sha256") or evidence_ids.sha256_text(body),
            "fetch_status": d.get("fetch_status") or "ok", "truncated": bool(d.get("truncated"))}


def read_evidence(claim: str, corpus: Iterable[Mapping[str, Any]], item: Mapping[str, Any],
                  policy: Mapping[str, Any]) -> dict[str, Any]:
    """Adaptive Evidence Reading (shipped D6k config) over the cached pages, then Evidence IDs. Same packet the
    product builds in search_evidence._adaptive_packet; input documents are marked non-independent as there."""
    ident = _input_identity(item)
    pages = [_page(d) for d in corpus]
    by_id = {p["source_id"]: p for p in pages}
    packet = adaptive_reading.packet_if_enabled(claim, pages, env={adaptive_reading.ENV: "1"}) if pages else None
    passages = adaptive_reading.judge_passages(packet) if packet else []
    sources = []
    for sid in dict.fromkeys(x["source_id"] for x in passages):
        pg = by_id[sid]
        url = pg["final_url"]
        is_input = _is_input(pg, ident)
        tier, can_support, tname = classify_tier(url, policy)
        sources.append({"source_id": sid, "url": url, "title": pg.get("title") or "", "is_input": is_input,
                        **({"source_role": "input_article", "independent": False} if is_input else {"independent": True}),
                        "tier": tier, "tier_name": tname, "can_support": can_support,
                        "reg_host": _reg_host(url) or f"doc:{sid}"})
        if is_input:
            for x in passages:
                if x["source_id"] == sid:
                    x["source_role"], x["independent"] = "input_article", False
    bodies = {p["source_id"]: p["body"] for p in pages}
    meta = [{k: p.get(k) for k in ("source_id", "content_sha256", "final_url")} for p in pages]
    spans, rejected = evidence_ids.build_spans(passages, bodies, pages=meta)
    return {"packet": packet, "passages": passages, "sources": sources, "spans": spans, "rejected_spans": rejected,
            "bodies": bodies, "page_meta": meta, "pages_read": len(pages),
            "reading": None if not packet else {"version": packet["version"], "config": dict(adaptive_reading.PRODUCT),
                                                 "pieces": len(passages), "evidence_chars": packet["evidence_chars"],
                                                 "estimated_tokens": packet["estimated_tokens"], "omitted": len(packet["omitted"]),
                                                 "packet_digest": evidence_ids.packet_digest(spans) if spans else None}}


# ------------------------------------------------------------------------------------------------ 3. semantic judge
def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _NoRecordedReply(RuntimeError):
    pass


def _row(claim_id: str, claim: str, rd: Mapping[str, Any]) -> dict[str, Any]:
    """The judge row search_evidence._judge_record builds for an adaptive packet (fields copied, not reinterpreted)."""
    src = [{k: s[k] for k in ("source_id", "url", "title") } | ({"source_role": s["source_role"]} if s.get("source_role") else {})
           | {"independent": s["independent"]} for s in rd["sources"]]
    return {"claim_id": claim_id, "normalized_claim": claim, "fact_type": "checkable_fact",
            "verification_scope": "external_fact", "status": "ready",
            "source": {"source_id": src[0]["source_id"], "document_type": "webpage", "document_ref": src[0]["url"], "is_complete": False},
            "sources": src, "passages": rd["passages"], "document": None, "evidence_packet": adaptive_reading.VERSION}


def semantic_judgment(claim_id: str, claim: str, rd: Mapping[str, Any],
                      recorded: Mapping[str, Any] | None) -> dict[str, Any]:
    """Existing LLM judge (evidence_ids.judge_with_ids) answered only from recorded replies.
    ``recorded`` = {"claim", "calls": [{"system", "user", "reply"}], "source"}. No recorded output -> not_available."""
    if not rd["spans"]:
        return {"status": "not_available", "reason": "no evidence packet (nothing readable cached)"}
    if not recorded or not recorded.get("calls"):
        return {"status": "not_available", "reason": "no recorded LLM judge output for this claim; no semantic judgment invented"}
    if recorded.get("claim") != claim:
        return {"status": "not_available", "reason": "recorded judge output is for a different claim text"}
    calls, used, checks = list(recorded["calls"]), [0], []

    def replay(system: str, user: str) -> str:
        i = used[0]
        if i >= len(calls):
            raise _NoRecordedReply(f"request {i + 1} has no recorded reply")
        rec = calls[i]
        checks.append({"request": i + 1, "user_prompt_identical": _sha(user) == _sha(rec["user"]),
                       "system_prompt_identical": _sha(system) == _sha(rec["system"]),
                       "user_sha256": _sha(user)[:16], "recorded_user_sha256": _sha(rec["user"])[:16]})
        used[0] += 1
        if not checks[-1]["user_prompt_identical"]:
            raise _NoRecordedReply(f"request {i + 1}: replayed evidence packet differs from the recorded one")
        return rec["reply"]

    try:
        judged = evidence_ids.judge_with_ids(_row(claim_id, claim, rd), dict(rd["bodies"]), complete=replay, pages=rd["page_meta"])
    except _NoRecordedReply as exc:
        return {"status": "not_available", "reason": f"{exc}; no semantic judgment invented", "replay_checks": checks}
    refs = judged.get("evidence_refs") or []
    return {"status": "replayed" if judged.get("validation_status") == "passed" else "validation_failed",
            "source": recorded.get("source"), "replay_checks": checks, "recorded_replies_used": used[0],
            "verdict": judged.get("verdict"), "validation_status": judged.get("validation_status"),
            "attribution_check": judged.get("attribution_check"), "content_check": judged.get("content_check"),
            "explanation": judged.get("explanation"), "limitations": list(judged.get("limitations") or []),
            "document_scope": judged.get("document_scope"),
            "cited_evidence_ids": [r.get("evidence_id") for r in refs], "cited_sources": list(dict.fromkeys(r["source_id"] for r in refs))}


# ------------------------------------------------------------------------------------------------ 4. mapping
RELATION = {"supported": "supported", "refuted": "contradicted"}


def map_claim(claim: str, rd: Mapping[str, Any], sem: Mapping[str, Any]) -> dict[str, Any]:
    """Original claim as one subclaim; edges are the judge's own citations and relation (no lexical stance)."""
    by_id = {s["evidence_id"]: s for s in rd["spans"]}
    rel = RELATION.get(str(sem.get("verdict")), "unverified")
    edges = []
    for eid in sem.get("cited_evidence_ids") or []:
        span = by_id.get(eid)
        if span is None:
            continue
        edges.append({"subclaim_id": "C1", "evidence_id": eid, "relation": rel, "mismatch_types": [],
                      "explanation": (sem.get("explanation") or "recorded LLM judge")[:500],
                      **({"evidence_quote": span["quote"], "quote_start": 0} if rel != "unverified" else {})})
    mapping = {"logical_structure": "unknown", "decomposition_completeness": "complete",
               "subclaims": [{"id": "C1", "text": claim, "material": True}], "edges": edges}
    return claim_evidence_map.build(claim, mapping, rd["spans"])


# ------------------------------------------------------------------------------------------------ 5. gate + integration
def adjudicate(claim: str, plan: Mapping[str, Any] | None, rd: Mapping[str, Any], sem: Mapping[str, Any],
               policy: Mapping[str, Any], recorded_assessment: Mapping[str, Any] | None) -> dict[str, Any]:
    semantic = sem.get("verdict") if sem.get("status") == "replayed" else None
    existing = (recorded_assessment or {}).get("label")
    base = existing if existing is not None else (semantic or "insufficient_evidence")
    by_src = {s["source_id"]: s for s in rd["sources"]}
    cited = [by_src[sid] for sid in sem.get("cited_sources") or [] if sid in by_src]
    eligible = [s for s in cited if not s["is_input"] and s["can_support"]]
    independent = list({s["reg_host"]: s for s in eligible}.values())
    reasons = []
    material = [u["code"] for u in (plan or {}).get("unresolved_issues") or [] if u.get("material")]
    if material:
        reasons.append(f"material_plan_issues:{material}")
    if semantic is None:
        reasons.append(f"no_semantic_judgment({sem.get('reason') or sem.get('status')})")
    elif existing is not None and existing != semantic:
        reasons.append(f"existing_adjudication_disagrees_with_semantic_judgment({existing} vs {semantic})")
    if semantic and (sem.get("attribution_check") == "failed" or (sem.get("content_check") not in (None, semantic, "not_applicable"))):
        reasons.append(f"judge_checks(attribution={sem.get('attribution_check')}, content={sem.get('content_check')})")
    if cited and not any(not s["is_input"] for s in cited):
        reasons.append("cited_evidence_is_only_the_input_document")
    if not sufficient(independent, policy):
        reasons.append(f"cited_evidence_not_sufficient_under_source_policy(eligible_hosts={[s['reg_host'] for s in independent]})")
    withheld = base in DECISIVE and bool(reasons)
    label = "insufficient_evidence" if withheld else (base or "insufficient_evidence")
    return {"base_label": base, "base_source": "recorded_existing_pipeline_assessment" if existing is not None else
            ("recorded_llm_judge_replay" if semantic else "none"), "semantic_relation":
            {"supported": "support", "refuted": "contradict"}.get(str(semantic), "insufficient" if semantic else "not_available"),
            "label": label, "decisive": label in DECISIVE, "withheld": withheld,
            "withheld_reasons": reasons if withheld else [], "gate_reasons": reasons,
            "cited_sources_policy": [{k: s[k] for k in ("reg_host", "tier", "tier_name", "can_support", "is_input")} for s in cited],
            "independent_hosts": [s["reg_host"] for s in independent]}


def missing_and_follow_up(claim: str, plan: Mapping[str, Any] | None, rd: Mapping[str, Any], sem: Mapping[str, Any],
                          adj: Mapping[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Gaps from the judge's own limitations and the gate; follow-ups are proposals (offline: not executed)."""
    gaps, follow = [], []
    if not rd["spans"]:
        gaps.append("no_readable_cached_evidence")
    if sem.get("status") != "replayed":
        gaps.append("no_semantic_judgment: " + str(sem.get("reason") or sem.get("status")))
    gaps += [f"judge_limitation: {x}" for x in sem.get("limitations") or []]
    if sem.get("status") == "replayed" and sem.get("verdict") == "insufficient_evidence":
        gaps.append("judge: evidence does not settle the original claim")
    gaps += [f"gate: {r}" for r in adj["gate_reasons"] if not r.startswith("no_semantic_judgment")]
    if adj["gate_reasons"] or adj["label"] == "insufficient_evidence":
        s0 = tasks[0]
        follow.append({"why": "settle_original_claim", "queries": s0["queries"],
                       "named_sources": [x.get("url") or x.get("name") for x in s0.get("named_sources") or []],
                       "status": "proposed_not_executed"})
        for t in tasks[1:]:
            if t["affects_verdict"] and t["primary_hints"]:
                follow.append({"why": "primary_source_for_plan_question", "question_id": t["question_id"],
                               "seek": t["primary_hints"], "queries": t["queries"], "status": "proposed_not_executed"})
    for u in (plan or {}).get("unresolved_issues") or []:
        if u.get("material"):
            follow.append({"why": "resolve_plan_issue", "code": u.get("code"), "detail": u.get("detail"),
                           "status": "proposed_not_executed"})
    return {"gaps": gaps, "follow_up": follow}


def apply_to_assessment(assessment: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
    """Integration point with verdicts.assess output: returns a copy; the original assessment is kept unchanged."""
    out = dict(assessment)
    adj = result["adjudication"]
    if adj["withheld"]:
        out.update(label="insufficient_evidence", evidence_gate={"withheld_from": assessment.get("label"), "reasons": adj["withheld_reasons"]})
    else:
        out["evidence_gate"] = {"withheld_from": None, "reasons": []}
    out["semantic_evidence"] = {"relation": adj["semantic_relation"], "source": adj["base_source"]}
    out["assessment_before_evidence_gate"] = dict(assessment)
    return out


# ------------------------------------------------------------------------------------------------ entry point
def run(item: Mapping[str, Any], plan: Mapping[str, Any] | None, corpus: Iterable[Mapping[str, Any]], *,
        recorded_assessment: Mapping[str, Any] | None = None, recorded_judge: Mapping[str, Any] | None = None,
        env: Mapping[str, str] | None = None) -> dict[str, Any]:
    if mode(env) != "offline":
        raise RuntimeError(f"{ENV} is not 'offline'; the experimental evidence path is off")
    claim = item["claim"]
    notes = []
    if plan is not None and plan.get("original_claim") != claim:
        notes.append("plan_ignored: its original_claim is not the application claim")
        plan = None
    policy = _policy()
    tasks = search_plan(claim, plan)
    rd = read_evidence(claim, corpus, item, policy)
    sem = semantic_judgment(str(item.get("claim_id") or "c"), claim, rd, recorded_judge)
    cm = map_claim(claim, rd, sem)
    adj = adjudicate(claim, plan, rd, sem, policy, recorded_assessment)
    gaps = missing_and_follow_up(claim, plan, rd, sem, adj, tasks)
    refs = [s for s in rd["spans"] if s["evidence_id"] in set(sem.get("cited_evidence_ids") or [])]
    return {"version": VERSION, "claim_id": item.get("claim_id"), "original_claim": claim, "verification_target": "original_claim",
            "plan_used_as_guidance": bool(plan), "plan_gate": (plan or {}).get("verdict_gate"), "notes": notes,
            "search_plan": tasks, "reading": rd["reading"], "sources": rd["sources"],
            "evidence": [{k: s[k] for k in ("evidence_id", "source_id", "url", "start", "end", "quote") if k in s} for s in rd["spans"]],
            "rejected_spans": rd["rejected_spans"], "semantic": sem, "mapping": cm,
            "diagnostic_lexical_coverage": compound.coverage(claim, refs) if refs else None,
            "missing": gaps,
            "optional_tasks": [{"task": t["id"], "question_id": t["question_id"], "affects_verdict": False,
                                "status": "listed_only_not_executed_offline"} for t in tasks if not t["affects_verdict"]],
            "adjudication": adj, "network_requests": 0, "model_calls": 0}
