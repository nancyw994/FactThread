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


def attribution(claim: str) -> dict[str, Any] | None:
    """Who the claim attributes its content to. Cues inside quoted words belong to the quoted speaker's statement,
    not to the claim's attribution, and are ignored."""
    spans = quoted_spans(claim)
    a = cu.attribution(claim)
    if a.get("status") == "attributed":
        pos = claim.find(a["cue"])
        if pos < 0 or _outside(pos, spans):
            return {"speaker": a["speaker"], "cue": a["cue"], "kind": "according_to" if a["cue"].lower().startswith("according") else "said"}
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


# ------------------------------------------------------------------------------------------------ deterministic plans
def _primary_sources(otype: str, s: Mapping[str, Any]) -> list[str]:
    return {"quotation": ["original record of the remark (transcript, video/audio, the speaker's own release)"],
            "source_statement": ["the named source's own statement or publication (release, transcript, official post)"],
            "research_finding": ["the original study publication (paper, results tables, methods)"],
            "prediction": ["the original forecast/projection document and its stated assumptions"],
            }.get(otype, ["primary record from the body that produces the fact (official data, filing, decision text)"])


# Implicit-logic coverage. A model question counts as a candidate cover only when ONE question names every facet of
# the relation (e.g. the overall side, the subgroup side and the contrast). Lexical facets are not semantic proof, so
# every cover is recorded with semantic_check "unresolved"; nothing here claims a relation was verified.
_STATEMENT_TYPES = ("source_statement", "quotation")
_CONTENT_PATTERNS = ("overall_vs_subgroup", "comparison_scope", "statistical_scope", "formal_act")
_FACETS = {
    "overall_vs_subgroup": [r"\b(overall|all\b|whole|entire|total|combined|general population|any type)",
                            r"\b(subgroups?|sub-groups?|subtypes?|sub-types?|subpopulations?|stratif\w*|specific (?:group|type)s?|"
                            r"particular (?:group|type)s?|by (?:age|sex|type|group)|among|each group|tumou?r types?)",
                            r"\b(vs\.?|versus|compared|differ\w*|other|separately|rather than|whether|as well as|both|while)\b"],
    "formal_act": [r"\b(adopted|official|formal|final|negotiated|decision text|agreed text|text itself)\b",
                   r"\b(separate|side|announcements?|pledges?|initiatives?|coalition|unilateral|outside|participants?)\b",
                   r"\b(or|versus|vs\.?|rather than|instead|only|distinct|not)\b"],
    "time_range": [r"\b(date|period|day|when|time range|as of|year|month|timeframe|time frame)\b"],
}
_STAT_FACETS = [r"\b(population|participants|sample|cohort|group)\b", r"\b(relative|absolute|measure|metric|rate|ratio|risk)\b",
                r"\b(comparison group|baseline|reference|control|compared)\b", r"\b(period|year|follow-up|time)\b",
                r"\b(confiden\w*|significan\w*|p-?value|interval)\b"]
_BASIS = r"\b(same|comparable|measured|measure|basis|definition|scope|period|baseline|unit|method|like-for-like|denominator)\b"
_COMPARAND = re.compile(r"\b(?:than|compared (?:with|to)|versus|vs\.?|relative to)\s+((?:[\w'-]+\s*){1,5})", re.I)
_SMALL = set("the a an of to in on for and or by with from that this those these who which was were is are be as at it".split())


def _comparands(claim: str) -> list[str]:
    return [w for m in _COMPARAND.finditer(claim) for w in re.findall(r"[a-z][a-z'-]{2,}", m.group(1).lower()) if w not in _SMALL]


def _facets(pattern: str, claim: str, s: Mapping[str, Any]) -> list[str]:
    if pattern == "comparison_scope":
        comp = _comparands(claim)
        first = r"\b(" + "|".join(map(re.escape, comp)) + r")" if comp else r"\b(rank\w*|compared|than|versus|relative|other)\b"
        return [first, _BASIS]
    if pattern == "attribution_layers":
        return [r"\b(" + "|".join(map(re.escape, speaker_keys(sp))) + r")" for sp in s.get("layers") or [] if speaker_keys(sp)]
    return _FACETS.get(pattern, [])


def _matches(pattern: str, claim: str, s: Mapping[str, Any], text: str) -> bool:
    t = text.lower()
    if pattern == "statistical_scope":
        return sum(bool(re.search(f, t)) for f in _STAT_FACETS) >= 2
    facets = _facets(pattern, claim, s)
    return bool(facets) and all(re.search(f, t) for f in facets)


def _check_question(pattern: str, claim: str, s: Mapping[str, Any], speaker: str | None) -> str:
    if pattern == "overall_vs_subgroup":
        return ("Does the stated result hold for exactly the population or subgroup the claim names, and does the overall "
                "result differ from the result for any subgroup or subtype (or vice versa) in a way that changes how the "
                "claim should be read?")
    if pattern == "comparison_scope":
        return ("Are both sides of the comparison measured on the same basis (same measure, definition, population and "
                "period), so the stated comparison holds as worded?")
    if pattern == "statistical_scope":
        return "What population, measure (relative or absolute), comparison group and period does each figure refer to?"
    if pattern == "formal_act":
        return ("Is the content in the formal act's adopted/official text itself, or only in a separate announcement, side "
                "initiative or participant statement?")
    if pattern == "time_range":
        return "Which exact date or period does the claim's time reference denote?"
    layers = s.get("layers") or []
    return (f"Does the original record attribute the statement to {layers[0]} and, within it, the stated view to "
            f"{', '.join(layers[1:])}, exactly as the claim layers them?") if len(layers) >= 2 else ""


def coverage(claim: str, s: Mapping[str, Any], questions: list[Mapping[str, Any]], otype: str,
             speaker: str | None = None, next_id: int = 1) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """-> (rule checks to add, coverage records). For a source_statement/quotation target, content patterns are an
    optional further investigation (they never decide the verdict); time and attribution layers stay primary."""
    add, records = [], []
    for pattern in ("attribution_layers", "formal_act", "overall_vs_subgroup", "comparison_scope", "statistical_scope", "time_range"):
        if not s["patterns"].get(pattern):
            continue
        role = "further" if otype in _STATEMENT_TYPES and pattern in _CONTENT_PATTERNS else "primary"
        by = [q["id"] for q in questions if q.get("role") in ("primary", "further") and _matches(pattern, claim, s, q["question"])]
        if by:
            records.append({"pattern": pattern, "status": "model_question_names_all_facets", "question_ids": by,
                            "semantic_check": "unresolved"})
            continue
        q = _check_question(pattern, claim, s, speaker)
        if not q:
            records.append({"pattern": pattern, "status": "not_checkable", "question_ids": [], "semantic_check": "unresolved"})
            continue
        qid = f"R{next_id + len(add)}"
        add.append({"id": qid, "role": role, "kind": "implied", "question": q, "serves": [], "depends_on": [],
                    "origin": "rule_augment", "pattern": pattern,
                    "evidence": {"primary": _primary_sources(otype if role == "primary" else _content_type(s), s),
                                 "corroborating": [], "counter": []}})
        records.append({"pattern": pattern, "status": "rule_check_added", "question_ids": [qid], "role": role,
                        "semantic_check": "pending_evidence"})
    return add, records


def augment_questions(claim: str, s: Mapping[str, Any], existing_text: str, next_id: int) -> list[dict[str, Any]]:
    """Back-compatible wrapper: checks for patterns no single existing question covers."""
    qs = [{"id": f"X{i}", "role": "primary", "question": t} for i, t in enumerate([existing_text])]
    return coverage(claim, s, qs, _default_type(s), None, next_id)[0]


def _content_type(s: Mapping[str, Any]) -> str:
    return "research_finding" if s.get("research") else "world_fact"


def statement_question(speaker: str | None) -> str:
    return (f"Did {speaker} make this statement, in these words or this meaning, and where/when?" if speaker
            else "Who made this statement, and did they make it in these words or this meaning, where and when?")


def judgment_template(otype: str, pids: list[str], speaker: str | None = None) -> dict[str, str]:
    """Verdict conditions over the PRIMARY target only; further/context questions never appear here."""
    ids = ", ".join(pids) or "The primary questions"
    if otype in _STATEMENT_TYPES:
        who = speaker or "the speaker the claim names"
        return {"supported_if": f"{ids} show {who} made the statement as the claim attributes it (words or meaning, context, time).",
                "refuted_if": f"{ids} show {who} did not make it, or made a materially different statement.",
                "insufficient_evidence_if": "No original or reliable record of the statement can be found."}
    if otype == "research_finding":
        return {"supported_if": f"{ids} show the original study reports the finding as stated (population, measure, comparison, qualifiers).",
                "refuted_if": f"{ids} show the original study reports something materially different for the same scope.",
                "insufficient_evidence_if": "The original study or its results cannot be found or do not address the finding."}
    return {"supported_if": f"{ids} establish every element of the claim as stated (qualifiers, scope, attribution kept).",
            "refuted_if": f"{ids} show an element contradicted for the same scope, period and source.",
            "insufficient_evidence_if": "A primary question cannot be answered from primary or corroborating evidence."}


def _default_type(s: Mapping[str, Any]) -> str:
    e = s["expected_object_types"]
    if e != OBJECT_TYPES:
        return e[0]
    if s.get("research"):
        return "research_finding"
    return "prediction" if any(r["type"] == "prediction" for r in s["relations"]) and not s["numbers"] else "world_fact"


def rule_plan(item: Mapping[str, Any], s: Mapping[str, Any] | None = None, status: str = "rules_simple",
              reason: str | None = None, speaker: str | None = None, speaker_basis: str | None = None) -> dict[str, Any]:
    """Deterministic plan: simple claims (no model) and whole-plan fallback. Obeys the same target rules as the guard:
    one primary question on the whole claim for the claim's own verification object and speaker, general implicit
    checks (content checks are further for attributed claims), judgment over primary questions only."""
    claim = item["claim"]
    s = s or signals(claim)
    otype = _default_type(s)
    a = s["attribution"]
    if speaker is None and a:
        speaker, speaker_basis = a["speaker"], "claim_text"
    if otype in _STATEMENT_TYPES:
        q1 = statement_question(speaker)
    elif otype == "research_finding":
        q1 = "What does the original study report for the finding stated in the claim?"
    else:
        q1 = "What does the primary record show for each element stated in the claim?"
    qs = [{"id": "Q1", "role": "primary", "kind": "literal", "question": q1, "serves": [claim], "depends_on": [],
           "origin": "rule", "evidence": {"primary": _primary_sources(otype, s), "corroborating": ["independent reports citing the primary source"],
                                          "counter": ["primary records or official corrections that state otherwise"]}}]
    add, cov = coverage(claim, s, qs, otype, speaker, 2)
    qs += add
    further = []
    if otype in _STATEMENT_TYPES:
        further.append({"object": "whether the content of the statement is true",
                        "question_ids": [q["id"] for q in qs if q["role"] == "further"], "affects_verdict": False,
                        "note": "separate investigation; the verdict is about what was said"})
    pids = [q["id"] for q in qs if q["role"] == "primary"]
    target = {"object_type": otype, "speaker": speaker if otype in _STATEMENT_TYPES else None,
              "speaker_basis": (speaker_basis or ("unresolved" if not speaker else "claim_text")) if otype in _STATEMENT_TYPES else "not_applicable"}
    return finalize(item, s, {
        "object_type": otype, "speaker": target["speaker"], "proposition": claim, "target": target,
        "relations": s["relations"], "judgment": judgment_template(otype, pids, target["speaker"]),
        "misleading": {"risk": "unknown", "conditions": ""}}, qs, further, {"claim_facts": [claim], "context_inferences": [], "assumptions": []},
        status=status, guard={"hard": [], "repairs": [], "dropped": [], "fallback": "whole" if status == "rules_fallback" else "none",
                              "reason": reason, "outcome": "whole_fallback" if status == "rules_fallback" else "rules"},
        coverage=cov, input_source=input_source_role(item, otype, target["speaker"]))


def input_source_role(item: Mapping[str, Any], otype: str, speaker: str | None) -> dict[str, Any]:
    """What the checked document may prove. It can resolve context and show what it itself says; it is never
    independent proof of the world facts it describes. It is direct proof of a statement only when the claim's speaker
    is the document's own publisher; otherwise it is a report of the statement (direct-source status unresolved)."""
    doc = item.get("document") or {}
    if not any(doc.get(k) for k in ("title", "publisher")):
        return {"present": False, "role": "none"}
    pub = set(speaker_keys(doc.get("publisher")))
    if otype in _STATEMENT_TYPES:
        role = "direct_source_of_statement" if pub and pub & set(speaker_keys(speaker)) else "report_of_statement(direct_source_unresolved)"
    else:
        role = "context_only(not_proof_of_described_facts)"
    return {"present": True, "title": doc.get("title"), "publisher": doc.get("publisher"), "role": role,
            "may_be_used_for": ["context_resolution", "input_fidelity"] + (["statement_proof"] if role.startswith("direct") else []),
            "never_used_for": ["independent proof of the world facts it describes"]}


def finalize(item, s, primary, questions, further, grounding, status, guard, effort=None, coverage=None,
             input_source=None) -> dict[str, Any]:
    order = topo_order(questions)
    must = sorted(set(s["numbers"]))
    for q in questions:
        q.setdefault("retrieval", {"must_match": [n for n in must if any(n in sp for sp in q.get("serves") or [])]})
        q["affects_verdict"] = q.get("role") == "primary"
    return {"schema": PLAN_SCHEMA, "claim_id": item["claim_id"], "original_claim": item["claim"], "status": status,
            "primary": primary, "further": further, "grounding": grounding,
            "questions": questions, "order": order,
            "implicit_coverage": coverage or [], "input_source": input_source or {"present": False, "role": "none"},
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
