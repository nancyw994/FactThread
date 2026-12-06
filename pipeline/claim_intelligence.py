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

import hashlib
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
_OVERALL = re.compile(r"\b(overall|in general|across all|all [a-z]+ combined|any (?:type|kind))\b", re.I)   # not "total"
_SUBGROUP = re.compile(r"\b(among|subgroup|subtype|those (?:who|with|aged)|women|men|children|adults|patients|"
                       r"first-time|aged \d)\b", re.I)
_FORMAL = re.compile(r"\b(formal(?:ly)?|official(?:ly)?|adopted|decision|resolution|agreement|treaty|law|statute|"
                     r"ruling|communiqu\w+|declaration|accord|final text)\b", re.I)
_RELTIME = re.compile(r"\b(today|yesterday|tomorrow|last (?:week|month|year)|this (?:week|month|year)|"
                      r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|on record|record|since|so far|"
                      r"recent(?:ly)?|currently|now|the next day|the same day|earlier)\b", re.I)
_COMPARE = re.compile(r"\b(more|less|fewer|higher|lower|larger|smaller|greater|faster|slower|than|compared with|"
                      r"versus|vs\.?|third-|second-|first-|warmest|largest|highest|lowest|record)\b", re.I)


_QSPAN = re.compile(r'[\u201c"]([^\u201d"]*)(?:[\u201d"]|$)')
_LAYER = re.compile(
    r"(?P<speaker>[Tt]he\s+[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?|(?:[Tt]he\s+)?(?:[A-Z][\w.&'-]*\s+){0,4}(?:[A-Z][\w.&'-]*|"
    r"government|officials?|agency|ministry|company|researchers|scientists|experts|studies|study|authorities|police|"
    r"spokes(?:man|woman|person)))"
    r"(?:,[^,]{0,80},)?\s+(?:on\s+\w+\s+)?(?:said|says|told|stated|believes?|believed|thinks?|claimed|claims|argued|insisted|"
    r"denied|warned|explained|sought to assure|assured|maintains?|contends?|acknowledged|confirmed)\b")
_SPEAKER_STOP = {"the", "and", "said", "says", "this", "that", "with", "from", "secretary", "state", "chief", "minister",
                 "president", "spokesman", "spokeswoman", "spokesperson", "official", "officials"}


def quoted_spans(claim: str) -> list[tuple[int, int]]:
    """Character ranges inside quotation marks (an unclosed opening quote runs to the end of the claim)."""
    return [(m.start(), m.end()) for m in _QSPAN.finditer(claim)]


def _outside(pos: int, spans: list[tuple[int, int]]) -> bool:
    return not any(a <= pos < b for a, b in spans)


def speaker_keys(speaker: str | None) -> list[str]:
    """Distinctive words of a speaker name (titles and function words removed) for consistency checks."""
    words = [w.lower().strip(".") for w in re.findall(r"[A-Za-z][A-Za-z.'-]{2,}", re.sub(r"\([^)]*\)", " ", speaker or ""))]
    return [w for w in words if w not in _SPEAKER_STOP and len(w) >= 3]


def _full_name(claim: str, speaker: str) -> str:
    """Extend a speaker span to the whole name as written in the claim ("Labor Statistics" -> "U.S. Bureau of Labor
    Statistics"); the claim text is the only source, nothing is added."""
    i = claim.find(speaker)
    if i < 0:
        return speaker
    toks = claim[:i].split()
    keep: list[str] = []
    while toks:
        t = toks[-1]
        if t.endswith(",") or not (t[:1].isupper() or t in ("of", "for", "and", "&")):
            break
        keep.insert(0, toks.pop())
    while keep and keep[0] in ("of", "for", "and", "&"):
        keep.pop(0)
    return " ".join(keep + [speaker]).strip()


def attribution(claim: str) -> dict[str, Any] | None:
    """Who the claim attributes its content to. Cues inside quoted words belong to the quoted speaker's statement,
    not to the claim's attribution, and are ignored."""
    spans = quoted_spans(claim)
    a = cu.attribution(claim)
    if a.get("status") == "attributed":
        pos = claim.find(a["cue"])
        if pos < 0 or _outside(pos, spans):
            return {"speaker": _full_name(claim, a["speaker"]), "cue": a["cue"],
                    "kind": "according_to" if a["cue"].lower().startswith("according") else "said"}
    for pat, kind in ((_SPEECH, "speech_act"), (_RESEARCH_ATTR, "research")):
        for m in pat.finditer(claim):
            if _outside(m.start(), spans):
                sp = m.group("speaker").strip() if kind == "speech_act" else m.group(1)
                return {"speaker": sp, "cue": m.group(0), "kind": kind}
    for m in _LAYER.finditer(claim):     # '"...," the mayor said.' / 'X told reporters'
        if _outside(m.start(), spans) and speaker_keys(m.group("speaker")):
            return {"speaker": m.group("speaker").strip(), "cue": m.group(0), "kind": "said"}
    return None


def attribution_layers(claim: str) -> list[str]:
    """Outer-to-inner speakers outside quotes, e.g. 'X said ... Y believes ...' -> [X, Y]."""
    spans = quoted_spans(claim)
    out: list[str] = []
    first = attribution(claim)
    if first:
        out.append(first["speaker"])
    for m in _LAYER.finditer(claim):
        sp = m.group("speaker").strip()
        if not _outside(m.start(), spans) or not speaker_keys(sp):
            continue
        if not any(set(speaker_keys(sp)) & set(speaker_keys(o)) for o in out):
            out.append(sp)
    return out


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
         "layers": attribution_layers(claim),
         "patterns": {"formal_act": bool(_FORMAL.search(claim)),
                      "overall_vs_subgroup": bool(_OVERALL.search(claim) or (_SUBGROUP.search(claim) and _STAT.search(claim))),
                      "statistical_scope": bool(_STAT.search(claim)),
                      "time_range": bool(_RELTIME.search(claim)),
                      "attribution_vs_truth": bool(attr or quote),
                      "comparison_scope": any(r["type"] == "comparison" for r in rel)}}
    s["patterns"]["attribution_layers"] = len(s["layers"]) >= 2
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


# ------------------------------------------------------------------------------------------------ targets / baseline
# Deterministic code does not decide semantic coverage. Lexical cues for implicit relations are reported as
# unresolved hints for the model/retrieval step; nothing here claims a relation is present, covered or verified.
_STATEMENT_TYPES = ("source_statement", "quotation")
PRIMARY_TARGET = "T0"
_HINT_PATTERNS = {"formal_act": _FORMAL, "statistical_scope": _STAT, "time_range": _RELTIME, "comparison_scope": _COMPARE}


def implicit_relations(claim: str, s: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for key, on in s["patterns"].items():
        if not on or key == "attribution_vs_truth":
            continue
        if key == "overall_vs_subgroup":
            m = _OVERALL.search(claim) or _SUBGROUP.search(claim)
            cue = m.group(0) if m else ""
        elif key == "attribution_layers":
            cue = " > ".join(s.get("layers") or [])
        else:
            m = _HINT_PATTERNS[key].search(claim)
            cue = m.group(0) if m else ""
        out.append({"relation": key, "lexical_cue": cue, "status": "unresolved",
                    "note": "lexical cue only; deterministic code neither confirms nor covers this relation"})
    return out


def statement_question(speaker: str | None) -> str:
    return (f"Did {speaker} make this statement, in these words or this meaning, and where/when?" if speaker
            else "Who made this statement, and did they make it in these words or this meaning?")


def judgment_template(otype: str, pids: list[str], speaker: str | None = None) -> dict[str, str]:
    """Baseline verdict conditions for the primary target T0 over its primary questions only."""
    ids = ", ".join(pids) or "The primary questions"
    if otype in _STATEMENT_TYPES:
        who = speaker or "the speaker"
        return {"supported_if": f"{ids} show {who} made the statement as the claim attributes it.",
                "refuted_if": f"{ids} show {who} did not make it, or made a materially different statement.",
                "insufficient_evidence_if": "No original or reliable record of the statement is found."}
    if otype == "research_finding":
        return {"supported_if": f"{ids} show the cited research reports the finding as the claim states it.",
                "refuted_if": f"{ids} show the cited research reports something materially different.",
                "insufficient_evidence_if": "The cited research cannot be found or does not address the finding."}
    return {"supported_if": f"{ids} show the claim holds as stated, with its qualifiers, figures and scope.",
            "refuted_if": f"{ids} show an element of the claim is contradicted for the same scope.",
            "insufficient_evidence_if": "Primary or corroborating evidence does not settle the claim as stated."}


def _default_type(s: Mapping[str, Any]) -> str:
    """Baseline target type, only from what the claim text itself shows (quote marks, an explicit attribution)."""
    a = s["attribution"]
    if s.get("quotation"):
        return "quotation"
    if a and a["kind"] in ("said", "speech_act"):
        return "source_statement"
    if a and a["kind"] == "research":
        return "research_finding"
    return "claim_as_stated"


def _primary_sources(otype: str, s: Mapping[str, Any] | None = None) -> list[str]:
    return {"quotation": ["original record of the remark (transcript, video/audio, the speaker's own release)"],
            "source_statement": ["the named source's own statement or publication"],
            "research_finding": ["the original research publication"],
            }.get(otype, ["primary record for the claim as stated"])


def rule_plan(item: Mapping[str, Any], s: Mapping[str, Any] | None = None, status: str = "rules_simple",
              reason: str | None = None, risks: list[str] | None = None, speaker: str | None = None,
              speaker_basis: str | None = None) -> dict[str, Any]:
    """Baseline verification (simple claims; fallback when no reliable fine-grained plan exists): the original claim
    is the primary target T0, one question on the whole claim. Speaker only from the claim text; no time range,
    statistical condition, new object or implicit check is added."""
    claim = item["claim"]
    s = s or signals(claim)
    otype = _default_type(s)
    a = s["attribution"]
    if a and otype in _STATEMENT_TYPES:           # the claim's own attribution always wins
        speaker, speaker_basis = a["speaker"], "claim_text"
    elif otype not in _STATEMENT_TYPES or speaker_basis not in ("context",):
        speaker, speaker_basis = None, None        # only a name grounded in the claim or sent context is used
    if otype in _STATEMENT_TYPES:
        q1 = statement_question(speaker)
    elif otype == "research_finding":
        q1 = "What does the cited research report for the finding as the claim states it?"
    else:
        q1 = "What does primary evidence show for the claim as stated, with all its qualifiers, figures, scope and time references?"
    qs = [{"id": "Q1", "target_id": PRIMARY_TARGET, "role": "primary", "kind": "literal", "question": q1, "serves": [claim],
           "depends_on": [], "origin": "baseline", "evidence": {"primary": _primary_sources(otype), "corroborating": [], "counter": [],
                                                                  "input_source": []}}]
    targets = [{"id": PRIMARY_TARGET, "role": "primary", "object_type": otype, "proposition": claim, "speaker": speaker,
                "speaker_basis": (speaker_basis or "unresolved") if otype in _STATEMENT_TYPES else "not_applicable",
                "question_ids": ["Q1"], "judgment": judgment_template(otype, ["Q1"], speaker), "affects_verdict": True}]
    if otype in _STATEMENT_TYPES:
        targets.append({"id": "T1", "role": "optional", "object_type": "content_of_statement", "proposition": None,
                        "question_ids": [], "status": "not_planned", "judgment": None, "affects_verdict": False})
    fb = status in ("rules_fallback", "baseline_fallback")
    return finalize(item, s, targets, qs, {"claim_facts": [claim], "context_inferences": [], "assumptions": []},
                    status=status, guard={"repairs": [], "dropped": [], "risks": list(risks or []), "reason": reason,
                                          "fallback": "baseline" if fb else "none", "outcome": "baseline_fallback" if fb else "baseline"},
                    input_source=input_source_role(item, otype, speaker))


def input_source_role(item: Mapping[str, Any], otype: str, speaker: str | None) -> dict[str, Any]:
    """Identity of the checked document (title / publisher / URL / source id as given by the caller). It may resolve
    context and show what it itself says; it is never independent proof of the world facts it describes. It is a
    direct source of a statement only when the claim's speaker is the document's publisher by name."""
    doc = item.get("document") or {}
    ident = {k: doc.get(k) for k in ("title", "publisher", "url", "source_id") if doc.get(k)}
    if not ident:
        return {"present": False, "role": "none"}
    pub = set(speaker_keys(doc.get("publisher")))
    if otype in _STATEMENT_TYPES:
        sk = set(speaker_keys(speaker))
        role = "direct_source_of_statement" if pub and sk and (sk <= pub or pub <= sk) else "report_of_statement"
    else:
        role = "input_only"
    return {"present": True, **ident, "role": role,
            "may_be_used_for": ["context_resolution", "input_fidelity"] + (["statement_proof"] if role.startswith("direct") else []),
            "never_used_for": ["independent proof of the world facts it describes"]}


def finalize(item, s, targets, questions, grounding, status, guard, effort=None, input_source=None) -> dict[str, Any]:
    order = topo_order(questions)
    must = sorted(set(s["numbers"]))
    t0 = targets[0]
    for q in questions:
        q.setdefault("retrieval", {"must_match": [n for n in must if any(n in sp for sp in q.get("serves") or [])]})
        q["affects_verdict"] = q.get("role") == "primary" and q.get("target_id") == PRIMARY_TARGET
    primary = {k: t0.get(k) for k in ("object_type", "speaker", "speaker_basis", "proposition", "judgment")}
    primary.update({"target_id": t0["id"], "relations": t0.get("relations") or s["relations"],
                    "misleading": t0.get("misleading") or {"risk": "unknown", "conditions": ""},
                    "ambiguities": t0.get("ambiguities") or []})
    unresolved = list(guard.get("unresolved") or [])
    material = [u["code"] for u in unresolved if u.get("material")]
    claim = item["claim"]
    return {"schema": PLAN_SCHEMA, "claim_id": item["claim_id"],
            # application data: the claim exactly as the caller gave it (never the model's copy)
            "original_claim": claim, "original_claim_source": "application_input",
            "original_claim_sha256": hashlib.sha256(claim.encode("utf-8")).hexdigest(), "status": status,
            "unresolved_issues": unresolved, "warnings": list(guard.get("risks") or []),
            # material unresolved issues must be resolved before a decisive verdict; "no_known_blocker" is NOT a correctness signal
            "verdict_gate": {"state": "requires_resolution" if material else "no_known_blocker", "blocking": material,
                             "semantic_review": "not_performed_by_guard"},
            "targets": targets, "primary": primary,
            "further": [t for t in targets[1:]], "grounding": grounding,
            "questions": questions, "order": order, "implicit_relations": implicit_relations(item["claim"], s),
            "input_source": input_source or {"present": False, "role": "none"},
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
                                              else "baseline_fallback", reason=None if m == "rules" or s["tier"] == "simple"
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
                plans[cid] = rule_plan(it, it["_signals"], status="baseline_fallback", reason=err or "plan_missing")
            else:
                plans[cid] = guard.validate(raw, it, it["_signals"], effort=b["reasoning_effort"])
    return {"mode": m, "prompt_version": PROMPT_VERSION, "plans": plans, "requests": reqs}
