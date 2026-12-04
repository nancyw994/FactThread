"""Evidence Retrieval & Reasoning (``evidence-reasoning-0``). EXPERIMENTAL, isolated, default OFF.

Flag ``FACTTHREAD_EVIDENCE_REASONING`` = off (default) | offline. Nothing in the shipped path imports this module.
``offline`` runs over a caller-supplied corpus of already-acquired documents (cached page bodies / input documents);
it makes no network request and no model call. A live search adapter is deliberately not wired here.

The ORIGINAL CLAIM (application data) is the verification target throughout. A Claim Intelligence plan is guidance
only: its T0 primary questions add search tasks and primary-source hints; its optional targets are searched and
reported separately and never reach coverage, the gate or the verdict. A plan gate of ``no_known_blocker`` proves
nothing; material unresolved plan issues block a decisive verdict.

Reused, not rebuilt: search_evidence.build_queries / named_sources (queries), passages.select (BM25 + RRF exact
slices), evidence_ids.build_spans (immutable evidence IDs bound to body hashes), citation_audit.audit (relevance),
judge_evidence.judge_one fixed rules (stance and the baseline adjudication), compound.coverage (part coverage),
iterative.missing_anchors (missing information), claim_evidence_map.build (claim-to-evidence mapping),
config/source_tiers.yaml (source tiers + independence policy, same rule as source_verification.sufficient_evidence).
A recorded assessment from the existing pipeline (verdicts.assess output) can be passed in; this module only gates it.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

import yaml

import citation_audit
import claim_evidence_map
import compound
import evidence_ids
import iterative
import judge_evidence
import passages
import search_evidence

VERSION = "evidence-reasoning-0"
ENV = "FACTTHREAD_EVIDENCE_REASONING"
MODES = ("off", "offline")
DECISIVE = ("supported", "refuted", "disputed")
POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "source_tiers.yaml"
K_CLAIM, K_TASK = 3, 2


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
    """Verification-task-aware tasks. S0 is always the original claim. Plan questions add tasks; T0 primary questions
    may affect the verdict through the claim's own coverage, optional ones never."""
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


# ------------------------------------------------------------------------------------------------ 2-3. retrieval
def _input_identity(item: Mapping[str, Any]) -> dict[str, str]:
    d = item.get("document") or {}
    return {k: str(d[k]).strip().lower() for k in ("url", "title", "source_id") if d.get(k)}


def _is_input(doc: Mapping[str, Any], ident: Mapping[str, str]) -> bool:
    if doc.get("provenance") == "input_document":
        return True
    return any(str(doc.get(k) or "").strip().lower() == v for k, v in ident.items())


def retrieve(claim: str, tasks: list[dict[str, Any]], corpus: Iterable[Mapping[str, Any]], item: Mapping[str, Any],
             policy: Mapping[str, Any]) -> dict[str, Any]:
    ident = _input_identity(item)
    speaker_hosts = {_reg_host(s.get("url")) for t in tasks for s in t.get("named_sources") or [] if s.get("url")}
    docs, raw = [], {}
    for d in corpus:
        sid, body = d["source_id"], d.get("body") or ""
        if not body:
            continue
        tier, can_support, tname = classify_tier(d.get("url"), policy)
        is_input = _is_input(d, ident)
        docs.append({"source_id": sid, "url": d.get("url"), "title": d.get("title"), "publisher": d.get("publisher"),
                     "provenance": d.get("provenance"), "is_input": is_input, "tier": tier, "tier_name": tname,
                     "can_support": can_support, "reg_host": _reg_host(d.get("url")) or f"doc:{sid}",
                     "primary_candidate": (not is_input) and (tier <= 2 or _reg_host(d.get("url")) in speaker_hosts),
                     "body": body})
        hits = [(s, "S0") for s in passages.select(claim, sid, body, k=K_CLAIM)]
        for t in tasks[1:]:
            for qtext in t["queries"]:
                hits += [(s, t["id"]) for s in passages.select(qtext, sid, body, k=K_TASK)]
        for s, tid in hits:
            key = (sid, s["start"], s["end"])
            raw.setdefault(key, {**{k: s[k] for k in ("source_id", "quote", "start", "end")}, "tasks": []})
            if tid not in raw[key]["tasks"]:
                raw[key]["tasks"].append(tid)
    bodies = {d["source_id"]: d["body"] for d in docs}
    pages = [{"source_id": d["source_id"], "url": d["url"], "title": d["title"]} for d in docs]
    spans, rejected = evidence_ids.build_spans(list(raw.values()), bodies, pages=pages)
    for s in spans:
        s["tasks"] = raw[(s["source_id"], s["start"], s["end"])]["tasks"]
    return {"documents": docs, "spans": spans, "rejected_spans": rejected, "bodies": bodies}


# ------------------------------------------------------------------------------------------------ 4. relevance/stance
def _judge(text: str, refs: list[dict[str, Any]], bodies: Mapping[str, str], src: Mapping[str, Any]) -> str:
    if not refs:
        return "insufficient_evidence"
    row = {"claim_id": "er", "status": "ready", "normalized_claim": text, "source": {"source_id": src["source_id"], "url": src["url"]},
           "passages": [{k: r[k] for k in ("source_id", "quote", "start", "end")} for r in refs]}
    return judge_evidence.judge_one(row, dict(bodies))["verdict"] or "insufficient_evidence"


def assess_evidence(claim: str, ret: Mapping[str, Any], verdict_tasks: set[str]) -> dict[str, Any]:
    by_src: dict[str, list] = {}
    for s in ret["spans"]:
        rel = citation_audit.audit(claim, "supported", [s])["per_ref"][0]
        s["relevance"] = {"bears_on": rel["bears_on"], "name_share": rel["name_share"], "content_share": rel["content_share"],
                          "number_hits": rel["number_hits"]}
        s["for_verdict"] = bool(set(s["tasks"]) & verdict_tasks)
        if rel["bears_on"] and s["for_verdict"]:
            by_src.setdefault(s["source_id"], []).append(s)
    sources = []
    for d in ret["documents"]:
        refs = by_src.get(d["source_id"], [])
        stance = {"supported": "supporting", "refuted": "counter"}.get(_judge(claim, refs, ret["bodies"], d), "neutral") if refs else "not_relevant"
        sources.append({k: d[k] for k in ("source_id", "url", "title", "publisher", "provenance", "is_input", "tier", "tier_name",
                                          "can_support", "reg_host", "primary_candidate")} |
                       {"stance": stance, "relevant_evidence_ids": [r["evidence_id"] for r in refs],
                        "eligible": (not d["is_input"]) and d["can_support"] and bool(refs)})
    return {"sources": sources, "relevant": by_src}


# ------------------------------------------------------------------------------------------------ 5. mapping + coverage
def map_claim(claim: str, ret: Mapping[str, Any], ev: Mapping[str, Any]) -> dict[str, Any]:
    eligible = {s["source_id"]: s for s in ev["sources"] if s["eligible"]}
    refs = [r for sid in eligible for r in ev["relevant"][sid]]
    cov = compound.coverage(claim, refs)
    subclaims = [{"id": f"C{i}", "text": p["text"], "material": True} for i, p in enumerate(cov["parts"], 1)]
    edges = []
    for sc in subclaims:
        for sid, src in eligible.items():
            best = ev["relevant"][sid][0]
            v = _judge(sc["text"], ev["relevant"][sid], ret["bodies"], src)
            rel = {"supported": "supported", "refuted": "contradicted"}.get(v, "unverified")
            edges.append({"subclaim_id": sc["id"], "evidence_id": best["evidence_id"], "relation": rel,
                          "mismatch_types": [], "explanation": f"fixed-rules judge on this part: {v}",
                          **({"evidence_quote": best["quote"], "quote_start": 0} if rel != "unverified" else {})})
    mapping = {"logical_structure": "conjunction" if cov["compound"] else "unknown", "decomposition_completeness": "unknown",
               "subclaims": subclaims, "edges": edges}
    cem = claim_evidence_map.build(claim, mapping, ret["spans"])
    return {"coverage": cov, "mapping": cem, "inputs": mapping}


# ------------------------------------------------------------------------------------------------ 6. missing + follow-up
def missing_and_follow_up(claim: str, plan: Mapping[str, Any] | None, ev: Mapping[str, Any], cm: Mapping[str, Any],
                          tasks: list[dict[str, Any]]) -> dict[str, Any]:
    eligible = [s for s in ev["sources"] if s["eligible"]]
    texts = [r["quote"] for s in eligible for r in ev["relevant"][s["source_id"]]]
    anchors = iterative.missing_anchors(claim, texts)
    uncovered = [p["text"] for p in cm["coverage"]["parts"] if not p["covered"]]
    gaps = []
    if not eligible:
        rel = [s for s in ev["sources"] if s["relevant_evidence_ids"]]
        if any(s["is_input"] for s in rel):
            gaps.append("relevant_text_only_in_the_input_document (not evidence for itself)")
        if any(not s["is_input"] and not s["can_support"] for s in rel):
            gaps.append("relevant_text_only_in_sources_the_source_policy_does_not_allow_to_support")
        if not rel:
            gaps.append("no_relevant_evidence_in_corpus")
    if not any(s["primary_candidate"] and s["eligible"] for s in ev["sources"]):
        gaps.append("no_primary_source_found")
    if not any(s["stance"] == "counter" for s in ev["sources"]):
        gaps.append("no_counter_evidence_found (absence in a cached corpus is not evidence of none)")
    if any(s["stance"] == "counter" for s in eligible) and any(s["stance"] == "supporting" for s in eligible):
        gaps.append("supporting_and_counter_evidence_conflict")
    follow = []
    for part in uncovered:
        follow.append({"why": "uncovered_claim_part", "part": part, "queries": search_evidence.build_queries(part, limit=1)})
    if anchors:
        follow.append({"why": "missing_anchors", "anchors": anchors,
                       "queries": [" ".join(dict.fromkeys(anchors + search_evidence.build_queries(claim, limit=1)[0].split()[:6]))]})
    for t in tasks[1:]:
        if t["affects_verdict"] and t["primary_hints"] and "no_primary_source_found" in gaps:
            follow.append({"why": "primary_source_not_found", "question_id": t["question_id"], "seek": t["primary_hints"],
                           "queries": t["queries"]})
    for u in (plan or {}).get("unresolved_issues") or []:
        if u.get("material"):
            follow.append({"why": "resolve_plan_issue", "issue": u["code"], "detail": u.get("detail"),
                           "queries": search_evidence.build_queries(claim, limit=1)})
    return {"missing_anchors": anchors, "uncovered_parts": uncovered, "gaps": gaps,
            "follow_up": [{**f, "status": "proposed_not_executed"} for f in follow]}


# ------------------------------------------------------------------------------------------------ 7. adjudication
def adjudicate(claim: str, plan: Mapping[str, Any] | None, ret: Mapping[str, Any], ev: Mapping[str, Any],
               cm: Mapping[str, Any], gaps: Mapping[str, Any], policy: Mapping[str, Any],
               recorded: Mapping[str, Any] | None = None) -> dict[str, Any]:
    eligible = [s for s in ev["sources"] if s["eligible"]]
    independent = list({s["reg_host"]: s for s in eligible}.values())
    if recorded is not None:
        base, base_src = recorded.get("label"), "recorded_existing_pipeline_assessment"
    else:
        refs = [r for s in eligible for r in ev["relevant"][s["source_id"]]]
        base = _judge(claim, refs, ret["bodies"], eligible[0]) if refs else "insufficient_evidence"
        base_src = "judge_evidence_fixed_rules"
    reasons = []
    material = [u["code"] for u in (plan or {}).get("unresolved_issues") or [] if u.get("material")]
    if material:
        reasons.append(f"material_plan_issues:{material}")
    if not sufficient(independent, policy):
        reasons.append(f"evidence_not_sufficient_under_source_policy(independent={len(independent)})")
    if base == "supported" and not cm["coverage"]["all_covered"]:
        reasons.append(f"claim_parts_not_covered:{gaps['uncovered_parts']}")
    if base == "supported" and any(s["stance"] == "counter" for s in eligible):
        reasons.append("counter_evidence_present")
    if base == "supported" and not any(e["relation"] == "supported" for e in cm["inputs"]["edges"]):
        reasons.append("no_eligible_supporting_edge")
    if base == "refuted" and not any(e["relation"] == "contradicted" for e in cm["inputs"]["edges"]):
        reasons.append("no_eligible_contradicting_edge")
    withheld = base in DECISIVE and bool(reasons)
    label = "insufficient_evidence" if withheld else (base or "insufficient_evidence")
    return {"base_label": base, "base_source": base_src, "label": label, "decisive": label in DECISIVE,
            "withheld": withheld, "withheld_reasons": reasons if withheld else [], "gate_reasons": reasons,
            "independent_sources": [s["reg_host"] for s in independent],
            "note": "a decisive label needs: no material plan issue, sufficient independent non-input evidence, all claim parts covered, and an eligible edge in the same direction"}


def apply_to_assessment(assessment: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
    """Integration point with verdicts.assess output: returns a copy; the original assessment is kept unchanged."""
    out = dict(assessment)
    adj = result["adjudication"]
    if adj["withheld"]:
        out.update(label="insufficient_evidence", evidence_gate={"withheld_from": assessment.get("label"), "reasons": adj["withheld_reasons"]})
    else:
        out["evidence_gate"] = {"withheld_from": None, "reasons": []}
    out["assessment_before_evidence_gate"] = dict(assessment)
    return out


# ------------------------------------------------------------------------------------------------ entry point
def run(item: Mapping[str, Any], plan: Mapping[str, Any] | None, corpus: Iterable[Mapping[str, Any]], *,
        recorded_assessment: Mapping[str, Any] | None = None, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    if mode(env) != "offline":
        raise RuntimeError(f"{ENV} is not 'offline'; the experimental evidence path is off")
    claim = item["claim"]
    notes = []
    if plan is not None and plan.get("original_claim") != claim:
        notes.append("plan_ignored: its original_claim is not the application claim")
        plan = None
    policy = _policy()
    tasks = search_plan(claim, plan)
    verdict_tasks = {t["id"] for t in tasks if t["affects_verdict"]}
    ret = retrieve(claim, tasks, corpus, item, policy)
    ev = assess_evidence(claim, ret, verdict_tasks)
    cm = map_claim(claim, ret, ev)
    gaps = missing_and_follow_up(claim, plan, ev, cm, tasks)
    adj = adjudicate(claim, plan, ret, ev, cm, gaps, policy, recorded_assessment)
    optional = [{"task": t["id"], "question_id": t["question_id"], "affects_verdict": False,
                 "evidence_ids": [s["evidence_id"] for s in ret["spans"] if t["id"] in s["tasks"]]}
                for t in tasks if not t["affects_verdict"] and t["id"] != "S0"]
    return {"version": VERSION, "claim_id": item.get("claim_id"), "original_claim": claim, "verification_target": "original_claim",
            "plan_used_as_guidance": bool(plan), "plan_gate": (plan or {}).get("verdict_gate"), "notes": notes,
            "search_plan": tasks, "sources": ev["sources"],
            "evidence": [{k: s[k] for k in ("evidence_id", "source_id", "start", "end", "quote", "tasks", "relevance", "for_verdict")} for s in ret["spans"]],
            "rejected_spans": ret["rejected_spans"], "coverage": cm["coverage"], "mapping": cm["mapping"],
            "missing": gaps, "optional_findings": optional, "adjudication": adj,
            "network_requests": 0, "model_calls": 0}
