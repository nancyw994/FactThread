"""Claim Intelligence Engine (CIE) — experimental, default OFF (FACTTHREAD_CLAIM_INTELLIGENCE).

Architecture (adopted t193u): LLM-first planning + deterministic guardrails.
  * The model plans from the claim and its sent context only. No rule draft is put into the prompt.
  * Deterministic code is used for: signals (attribution, quotation, research, relations, statistics, time, formal
    acts), simple-claim handling without a model call, validation/repair of the model plan (claim_intelligence_guard),
    and fallback (field-level first; whole-plan only when the core intent is wrong or the plan is unusable).
  * Output: a "cie-verification-plan-1" object per claim that a retrieval step can consume directly (primary object
    with its three formal verdict conditions, optional further-investigation objects that never decide the verdict,
    ordered questions with evidence roles and must-match terms). It is stored next to a claim/run and never changes a
    check, its evidence or its verdict.

Flag values: off (default) | rules (deterministic plans only, no model call) | llm (LLM-first; simple claims stay
deterministic). Nothing in this module sends a request by itself: the caller injects complete(system, user, budget).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping

import claim_understanding as cu

ROOT = Path(__file__).resolve().parents[1]
ENV = "FACTTHREAD_CLAIM_INTELLIGENCE"
MODES = ("off", "rules", "llm")
PROMPT_PATH = ROOT / "config/prompts/claim_intelligence_plan.md"
PROMPT_VERSION = "cie-plan-2"
PLAN_SCHEMA = "cie-verification-plan-1"
MODEL_SCHEMA = "cie-plan-2"
OBJECT_TYPES = ("source_statement", "quotation", "research_finding", "world_fact", "prediction")
VERDICTS = ("supported", "refuted", "insufficient_evidence")
TIERS = ("simple", "multi_part", "inferential")
# reasoning budget by complexity: (reasoning_effort, completion tokens per claim incl. reasoning allowance, max questions)
BUDGET = {"simple": ("low", 900, 3), "multi_part": ("medium", 1700, 6), "inferential": ("medium", 2300, 8)}
MAX_CLAIMS_PER_REQUEST = 4
MAX_COMPLETION_PER_REQUEST = 9200


def mode(env: Mapping[str, str] | None = None) -> str:
    v = str((os.environ if env is None else env).get(ENV) or "off").strip().lower()
    return v if v in MODES else "off"


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return mode(env) != "off"


# ------------------------------------------------------------------------------------------------ signals
_QUOTE_OPEN = re.compile(r'^\s*[\u201c"]')
_SPEECH = re.compile(
    r"(?P<speaker>\b[A-Z][\w.&'-]*(?:\s+(?:of\s+)?[A-Z][\w.&'-]*)*)(?:,[^,]{0,80},)?\s+(?:on\s+\w+\s+|in\s+[A-Z]\w+\s+)?"
    r"(?:sought to assure|assured|insisted|denied|warned|argued|asserted|confirmed|acknowledged|explained|"
    r"predicted|projected|forecast|believes|believed)\b")
_RESEARCH = re.compile(r"\b(stud(?:y|ies)|researchers?|scientists|analysis|trial|survey|meta-analysis|cohort|"
                       r"findings?|the (?:paper|report) (?:found|finds|shows))\b", re.I)
_RESEARCH_ATTR = re.compile(r"\b(stud(?:y|ies)|research|researchers|analyses|scientists|experts)\s+"
                            r"(?:show|shows|found|find|suggest|suggests|indicate|indicates|link|links)\b", re.I)
_CAUSAL = re.compile(r"\b(because|caused by|cause[sd]?|due to|led to|leads to|result(?:ed|s)? in|drives?|driven by|"
                     r"links?|linked to|associated with|association)\b", re.I)
_PREDICT = re.compile(r"\b(will|would|could|may|might|is likely to|are likely to|projected|forecast|expected to|"
                      r"is set to|plans? to)\b", re.I)
_CONCESSION = re.compile(r"\b(although|though|even though|while|despite|whereas)\b", re.I)
_STAT = re.compile(r"(\d[\d,.]*\s*(?:%|percent|per cent)|\b(rate|risk|odds|ratio|likely|average|median|mean|share|"
                   r"proportion|incidence|per capita|times as|twice|half|in \w+ (?:ten|five))\b)", re.I)
_OVERALL = re.compile(r"\b(overall|in general|across all|all [a-z]+ combined|total|any (?:type|kind))\b", re.I)
_SUBGROUP = re.compile(r"\b(among|subgroup|subtype|those (?:who|with|aged)|women|men|children|adults|patients|"
                       r"first-time|aged \d)\b", re.I)
_FORMAL = re.compile(r"\b(formal(?:ly)?|official(?:ly)?|adopted|decision|resolution|agreement|treaty|law|statute|"
                     r"ruling|communiqu\w+|declaration|accord|final text)\b", re.I)
_RELTIME = re.compile(r"\b(today|yesterday|tomorrow|last (?:week|month|year)|this (?:week|month|year)|"
                      r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|on record|record|since|so far|"
                      r"recent(?:ly)?|currently|now|the next day|the same day|earlier)\b", re.I)
_COMPARE = re.compile(r"\b(more|less|fewer|higher|lower|larger|smaller|greater|faster|slower|than|compared with|"
                      r"versus|vs\.?|third-|second-|first-|warmest|largest|highest|lowest|record)\b", re.I)


def attribution(claim: str) -> dict[str, Any] | None:
    a = cu.attribution(claim)
    if a.get("status") == "attributed":
        return {"speaker": a["speaker"], "cue": a["cue"], "kind": "according_to" if a["cue"].lower().startswith("according") else "said"}
    m = _SPEECH.search(claim)
    if m:
        return {"speaker": m.group("speaker").strip(), "cue": m.group(0), "kind": "speech_act"}
    m = _RESEARCH_ATTR.search(claim)
    if m:
        return {"speaker": m.group(1), "cue": m.group(0), "kind": "research"}
    return None


def signals(claim: str) -> dict[str, Any]:
    attr = attribution(claim)
    quote = bool(_QUOTE_OPEN.match(claim))
    nums = [q["text"] for q in cu.quantities(claim)]
    rel = []
    for kind, pat in (("comparison", _COMPARE), ("causal", _CAUSAL), ("prediction", _PREDICT), ("concession", _CONCESSION)):
        hits = [m.group(0) for m in pat.finditer(claim)]
        if hits:
            rel.append({"type": kind, "cues": sorted(set(h.lower() for h in hits))[:4]})
    s = {"attribution": attr, "quotation": quote, "research": bool(_RESEARCH.search(claim)), "numbers": nums,
         "relations": rel,
         "patterns": {"formal_act": bool(_FORMAL.search(claim)),
                      "overall_vs_subgroup": bool(_OVERALL.search(claim) or (_SUBGROUP.search(claim) and _STAT.search(claim))),
                      "statistical_scope": bool(_STAT.search(claim)),
                      "time_range": bool(_RELTIME.search(claim)),
                      "attribution_vs_truth": bool(attr or quote)}}
    s["expected_object_types"] = expected_object_types(s)
    s["tier"] = tier(claim, s)
    return s


def expected_object_types(s: Mapping[str, Any]) -> tuple[str, ...]:
    a = s.get("attribution")
    if s.get("quotation"):
        return ("quotation", "source_statement")
    if a and a["kind"] in ("said", "speech_act"):
        return ("source_statement", "quotation")
    if a and a["kind"] == "research":
        return ("research_finding", "source_statement")
    if a and a["kind"] == "according_to":
        return ("source_statement", "research_finding", "world_fact")
    return OBJECT_TYPES


def tier(claim: str, s: Mapping[str, Any]) -> str:
    kinds = {r["type"] for r in s["relations"]}
    clauses = len([c for c in re.split(r"[,;]\s+(?:and|but|while|with)\s+|;\s*", claim) if c.strip()])
    p = s["patterns"]
    load = (len(s["numbers"]) > 2) + bool(kinds & {"causal", "concession"}) * 2 + ("comparison" in kinds) + \
        ("prediction" in kinds) + (clauses > 1) + p["formal_act"] + p["overall_vs_subgroup"] + p["time_range"]
    if kinds & {"causal", "concession"} and (clauses > 1 or "comparison" in kinds) and load >= 4:
        return "inferential"
    return "simple" if load == 0 and len(s["numbers"]) <= 2 else "multi_part"


# ------------------------------------------------------------------------------------------------ prompt / request
def prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def claim_input(item: Mapping[str, Any]) -> dict[str, Any]:
    """item: {claim_id, claim, document?: {title, publisher, date}, passages?: [{id, text}]} — nothing else is sent."""
    doc = item.get("document") or {}
    out = {"claim_id": item["claim_id"], "claim": item["claim"]}
    out["document"] = ({k: doc.get(k) for k in ("title", "publisher", "date") if doc.get(k)} or {"standalone": True})
    if item.get("passages"):
        out["passages"] = [{"id": p["id"], "text": re.sub(r"\s+", " ", p["text"]).strip()} for p in item["passages"]]
    return out


def batches(items: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Group model-planned claims by tier; reasoning effort and completion cap follow the tier (not one size)."""
    groups: dict[str, list] = {}
    for it in items:
        groups.setdefault(it["_tier"], []).append(it)
    out = []
    for t in ("inferential", "multi_part", "simple"):
        g = groups.get(t) or []
        for i in range(0, len(g), MAX_CLAIMS_PER_REQUEST):
            chunk = g[i:i + MAX_CLAIMS_PER_REQUEST]
            effort, per, _ = BUDGET[t]
            out.append({"tier": t, "claim_ids": [c["claim_id"] for c in chunk], "reasoning_effort": effort,
                        "max_completion_tokens": min(MAX_COMPLETION_PER_REQUEST, 600 + per * len(chunk)),
                        "user": json.dumps({"task": PROMPT_VERSION, "claims": [claim_input(c) for c in chunk]},
                                           ensure_ascii=False, separators=(",", ":"))})
    return out


# ------------------------------------------------------------------------------------------------ deterministic plans
def _primary_sources(otype: str, s: Mapping[str, Any]) -> list[str]:
    return {"quotation": ["original record of the remark (transcript, video/audio, the speaker's own release)"],
            "source_statement": ["the named source's own statement or publication (release, transcript, official post)"],
            "research_finding": ["the original study publication (paper, results tables, methods)"],
            "prediction": ["the original forecast/projection document and its stated assumptions"],
            }.get(otype, ["primary record from the body that produces the fact (official data, filing, decision text)"])


def augment_questions(claim: str, s: Mapping[str, Any], existing_text: str, next_id: int) -> list[dict[str, Any]]:
    """General implicit checks; added only when the plan has nothing covering that pattern."""
    t = existing_text.lower()
    out = []
    checks = [
        ("formal_act", r"side (initiative|deal|agreement|pledge)|separate (announcement|initiative|statement|pledge)|"
         r"outside the (formal|official|negotiated)|unilateral|participant statement|(adopted|negotiated|final|official) "
         r"(text|decision text|agreement text)|(in|by) the (formal|official) (decision|text|agreement) itself",
         "Is the content attributed to the formal act in the adopted/official text itself, or only in a separate "
         "announcement, side initiative or participant statement?", "primary"),
        ("overall_vs_subgroup", r"overall|subgroup|subtype|sub-group|whole population|all .{0,20}combined|population",
         "Does the result hold for exactly the population or subgroup the claim names, and does a different result "
         "for the overall population or another subgroup change how the claim should be read?", "primary"),
        ("statistical_scope", r"relative|absolute|baseline|comparison group|denominator|population|period|measure|"
         r"confiden|significan|sample|definition",
         "What population, measure (relative or absolute), comparison group and period does each figure refer to?", "primary"),
        ("time_range", r"\bdate\b|period|\bwhen\b|which day|time range|as of|year",
         "Which exact date or period does the claim's time reference denote?", "primary"),
    ]
    for key, cover, q, role in checks:
        if s["patterns"].get(key) and not re.search(cover, t):
            out.append({"id": f"R{next_id + len(out)}", "role": role, "kind": "implied", "question": q,
                        "serves": [], "depends_on": [], "origin": "rule_augment", "pattern": key,
                        "evidence": {"primary": _primary_sources(_default_type(s), s), "corroborating": [], "counter": []}})
    return out


def _default_type(s: Mapping[str, Any]) -> str:
    e = s["expected_object_types"]
    if e != OBJECT_TYPES:
        return e[0]
    if s.get("research"):
        return "research_finding"
    return "prediction" if any(r["type"] == "prediction" for r in s["relations"]) and not s["numbers"] else "world_fact"


def rule_plan(item: Mapping[str, Any], s: Mapping[str, Any] | None = None, status: str = "rules_simple",
              reason: str | None = None) -> dict[str, Any]:
    """Deterministic plan: simple claims (no model) and whole-plan fallback. One literal question on the whole claim
    (attribution kept), general implicit checks, three formal verdict conditions over the original claim."""
    claim = item["claim"]
    s = s or signals(claim)
    otype = _default_type(s)
    a = s["attribution"]
    speaker = a["speaker"] if a else None
    if otype in ("source_statement", "quotation"):
        q1 = (f"Did {speaker} make this statement, in these words or this meaning, and where/when?" if speaker
              else "Who made this statement, and did they make it in these words, where and when?")
    elif otype == "research_finding":
        q1 = "What does the original study report for the finding stated in the claim?"
    else:
        q1 = "What does the primary record show for each element stated in the claim?"
    qs = [{"id": "Q1", "role": "primary", "kind": "literal", "question": q1, "serves": [claim], "depends_on": [],
           "origin": "rule", "evidence": {"primary": _primary_sources(otype, s), "corroborating": ["independent reports citing the primary source"],
                                          "counter": ["primary records or official corrections that state otherwise"]}}]
    qs += augment_questions(claim, s, q1, 2)
    further = []
    if otype in ("source_statement", "quotation"):
        further.append({"object": "whether the content of the statement is true", "question_ids": [], "affects_verdict": False,
                        "note": "separate investigation; the verdict is about what was said"})
    return finalize(item, s, {
        "object_type": otype, "speaker": speaker, "proposition": claim,
        "relations": s["relations"],
        "judgment": {"supported_if": "Q1 shows the claim as stated (all elements, qualifiers and attribution) holds.",
                     "refuted_if": "Q1 shows a stated element is contradicted for the same scope, period and source.",
                     "insufficient_evidence_if": "The primary source for Q1 cannot be found or does not address the claim."},
        "misleading": {"risk": "unknown", "conditions": ""}}, qs, further, {"claim_facts": [claim], "context_inferences": [], "assumptions": []},
        status=status, guard={"hard": [], "repairs": [], "dropped": [], "fallback": "whole" if status == "rules_fallback" else "none",
                              "reason": reason})


def finalize(item, s, primary, questions, further, grounding, status, guard, effort=None) -> dict[str, Any]:
    order = topo_order(questions)
    must = sorted(set(s["numbers"]))
    for q in questions:
        q.setdefault("retrieval", {"must_match": [n for n in must if any(n in sp for sp in q.get("serves") or [])]})
    return {"schema": PLAN_SCHEMA, "claim_id": item["claim_id"], "original_claim": item["claim"], "status": status,
            "primary": primary, "further": further, "grounding": grounding,
            "questions": questions, "order": order,
            "complexity": {"tier": s["tier"], "reasoning_effort": effort or BUDGET[s["tier"]][0],
                           "patterns": [k for k, v in s["patterns"].items() if v]},
            "guard": guard}


def topo_order(questions: list[Mapping[str, Any]]) -> list[str]:
    ids = [q["id"] for q in questions]
    deps = {q["id"]: [d for d in q.get("depends_on") or [] if d in ids and d != q["id"]] for q in questions}
    done, order = set(), []
    while len(order) < len(ids):
        ready = [i for i in ids if i not in done and all(d in done for d in deps[i])]
        if not ready:      # cycle: guard removes cycle edges before this; never loop forever
            ready = [next(i for i in ids if i not in done)]
        order.append(ready[0]); done.add(ready[0])
    return order


# ------------------------------------------------------------------------------------------------ orchestration
def plan_claims(items: list[Mapping[str, Any]], complete: Callable[[str, str, dict], Mapping[str, Any]] | None = None,
                env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """items: [{claim_id, claim, document?, passages?}]. complete(system, user, request) -> {content, finish_reason}.
    Returns {"mode", "plans": {claim_id: plan}, "requests": [...]}; never raises for a model failure."""
    import claim_intelligence_guard as guard
    m = mode(env)
    if m == "off":
        return {"mode": "off", "plans": {}, "requests": []}
    prepared, plans, reqs = [], {}, []
    for it in items:
        s = signals(it["claim"])
        if m == "rules" or s["tier"] == "simple" or complete is None:
            plans[it["claim_id"]] = rule_plan(it, s, status="rules_simple" if s["tier"] == "simple" or m == "rules"
                                              else "rules_fallback", reason=None if m == "rules" or s["tier"] == "simple"
                                              else "no model client")
        else:
            prepared.append({**it, "_tier": s["tier"], "_signals": s})
    by = {p["claim_id"]: p for p in prepared}
    for b in batches(prepared):
        rec = {k: b[k] for k in ("tier", "claim_ids", "reasoning_effort", "max_completion_tokens")}
        try:
            resp = complete(prompt(), b["user"], b) or {}
            rec.update(finish_reason=resp.get("finish_reason"), status="ok")
            reply, err = guard.parse(resp.get("content"))
            if err is None and resp.get("finish_reason") == "length":
                err = "truncated"
        except Exception as exc:  # noqa: BLE001 — recorded; claims fall back to rule plans, never retried
            rec.update(status="request_failed", error=type(exc).__name__)
            reply, err = None, "request_failed"
        rec["parse_error"] = err
        reqs.append(rec)
        got = {p.get("claim_id"): p for p in (reply or {}).get("plans", []) if isinstance(p, dict)}
        for cid in b["claim_ids"]:
            it = by[cid]
            raw = got.get(cid)
            if err or raw is None:
                plans[cid] = rule_plan(it, it["_signals"], status="rules_fallback", reason=err or "plan_missing")
            else:
                plans[cid] = guard.validate(raw, it, it["_signals"], effort=b["reasoning_effort"])
    return {"mode": m, "prompt_version": PROMPT_VERSION, "plans": plans, "requests": reqs}
