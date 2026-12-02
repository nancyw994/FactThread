"""Claim-Evidence Mapping (``claim-evidence-mapping-1``). OFFLINE PROTOTYPE: schema, validator, risk flags.

Design: docs/CLAIM_EVIDENCE_MAPPING_DESIGN.md (revised 2026-12-01 per Nancy t133u). Default OFF
(``FACTTHREAD_CLAIM_EVIDENCE_MAP``), DISPLAY ONLY: nothing here changes a verdict, a label or any existing record
field. No shipped module imports this file; it makes no model call (the mapping would come from the existing Judge
reply, parsed by the caller).

What the Judge would return (extra keys of the same JSON reply):
    logical_structure           conjunction | disjunction | negation | conditional | unknown
    decomposition_completeness  complete | partial | unknown  (model-declared; code can only downgrade it)
    subclaims   [{id, text, material?, claim_span?, claim_start?}]   one independently checkable fact each
    edges       [{subclaim_id, evidence_id, relation, mismatch_types, explanation, evidence_quote?, quote_start?}]
                one per (subclaim, evidence item) pair: many-to-many. relation = supported | contradicted |
                unverified. A subclaim with no edge is unverified with no evidence (no quote needed).

What code adds (``build``): status (valid | invalid | incomplete | absent) and ``display_state`` ("mapping
unavailable" unless valid), resolved references copied from the stored Evidence-ID span (source, document hash,
absolute document offsets: never from the model), per-subclaim internal status (supported | contradicted |
conflicting | unverified; ``conflicting`` is internal only, never a verdict), the three coverage dimensions,
simple-conjunction aggregation checks against the published verdict (warnings only), and lexical risk flags.

Risk flags are LEXICAL heuristics: a flag means "a human should check this edge", never "contradicted" or
"not entailed"; the absence of a flag verifies nothing. See ``RISK_NOTE``.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Iterable, Mapping

import citation_audit as ca
import citation_quality as cq
import recovery

VERSION = "claim-evidence-mapping-1"
ENV = "FACTTHREAD_CLAIM_EVIDENCE_MAP"
UNAVAILABLE = "mapping unavailable"
RISK_NOTE = ("Lexical risk signals only. A flag asks a human to check one subclaim-evidence link; it does not show "
             "a contradiction, and no flag does not show entailment.")
MAX_SUBCLAIMS = 8
MAX_EDGES = 32

STRUCTURES = ("conjunction", "disjunction", "negation", "conditional", "unknown")
COMPLETENESS = ("complete", "partial", "unknown")
RELATIONS = ("supported", "contradicted", "unverified")
MISMATCH_TYPES = (
    "entity",            # a different person / organisation / place / object
    "predicate",         # same entities, a different relation verb ("last played" vs "recorded")
    "event_type",        # a different kind of event ("nominated" vs "won", "semi-final" vs "final")
    "temporal",          # a different date, period or order
    "temporal_scope",    # a time qualifier narrows/widens ("highest since 1990" vs "highest ever")
    "numerical_value",   # a different value / unit / rounding beyond tolerance / range vs point
    "numerical_role",    # the same number in a different role ("172 required" vs "won 172")
    "scope",             # a non-temporal qualifier (region, population, comparison class)
    "attribution",       # a report or opinion read as the fact ("X said it is" vs "it is")
    "quantifier",        # all / some / only / first / "one of the" differ
)
# The Semantic Relation Mismatch family: entities and dates can match while the event relation does not.
SEMANTIC_RELATION = frozenset({"predicate", "event_type", "numerical_role", "temporal_scope", "attribution"})
SUBCLAIM_STATUSES = ("supported", "contradicted", "conflicting", "unverified")

# JSON schema of the model-facing part (documentation and future prompt; the validator below is authoritative).
JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "logical_structure": {"enum": list(STRUCTURES)},
        "decomposition_completeness": {"enum": list(COMPLETENESS)},
        "subclaims": {"type": "array", "minItems": 1, "maxItems": MAX_SUBCLAIMS, "items": {
            "type": "object", "required": ["id", "text"],
            "properties": {"id": {"type": "string"}, "text": {"type": "string"}, "material": {"type": "boolean"},
                           "claim_span": {"type": "string"}, "claim_start": {"type": "integer", "minimum": 0}}}},
        "edges": {"type": "array", "maxItems": MAX_EDGES, "items": {
            "type": "object", "required": ["subclaim_id", "evidence_id", "relation", "mismatch_types", "explanation"],
            "properties": {"subclaim_id": {"type": "string"}, "evidence_id": {"type": "string"},
                           "relation": {"enum": list(RELATIONS)},
                           "mismatch_types": {"type": "array", "uniqueItems": True,
                                              "items": {"enum": list(MISMATCH_TYPES)}},
                           "explanation": {"type": "string"}, "evidence_quote": {"type": "string"},
                           "quote_start": {"type": "integer", "minimum": 0}}}},
    },
    "required": ["subclaims"],
}

_ID = re.compile(r"^ev_[0-9a-f]{16}$")


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return recovery._flag(ENV, env)


def _int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _occurrences(text: str, needle: str) -> list[int]:
    out, i = [], text.find(needle)
    while i != -1:
        out.append(i)
        i = text.find(needle, i + 1)
    return out


def _locate(text: str, quote: str, start: Any, code_prefix: str) -> tuple[int | None, str | None]:
    """Exact local offset of ``quote`` in ``text``. A repeated quote needs its start; a given start must match."""
    if not isinstance(quote, str) or not quote.strip():
        return None, f"{code_prefix}_empty"
    hits = _occurrences(text, quote)
    if not hits:
        return None, f"{code_prefix}_not_exact_substring"
    if start is not None:
        if not _int(start) or text[start:start + len(quote)] != quote:
            return None, f"{code_prefix}_offset_mismatch"
        return start, None
    if len(hits) > 1:
        return None, f"{code_prefix}_ambiguous_repeated_text"
    return hits[0], None


def _err(code: str, **where: Any) -> dict[str, Any]:
    return {"code": code, **{k: v for k, v in where.items() if v is not None}}


# ------------------------------------------------------------------ validation
def validate(claim: str, mapping: Mapping[str, Any] | None, spans: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Structure and reference checks (fail closed). Returns {status, errors, warnings, subclaims, edges,
    logical_structure, decomposition_completeness_declared}. Resolved edges carry the stored span's reference."""
    claim = str(claim or "")
    by_id = {str(s.get("evidence_id")): s for s in spans or [] if isinstance(s, Mapping)}
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    out: dict[str, Any] = {"status": "valid", "errors": errors, "warnings": warnings, "subclaims": [], "edges": []}
    if not isinstance(mapping, Mapping) or ("subclaims" not in mapping and "edges" not in mapping):
        out["status"] = "absent"
        return out
    raw_subs, raw_edges = mapping.get("subclaims"), mapping.get("edges", [])
    if not isinstance(raw_subs, list) or not raw_subs:
        errors.append(_err("subclaims_missing_or_empty"))
        out["status"] = "incomplete"
        return out
    if not isinstance(raw_edges, list):
        errors.append(_err("edges_not_a_list"))
        out["status"] = "incomplete"
        return out
    if len(raw_subs) > MAX_SUBCLAIMS:
        errors.append(_err("too_many_subclaims", count=len(raw_subs)))
    if len(raw_edges) > MAX_EDGES:
        errors.append(_err("too_many_edges", count=len(raw_edges)))

    structure = mapping.get("logical_structure", "unknown")
    if structure not in STRUCTURES:
        errors.append(_err("bad_logical_structure", value=str(structure)[:40]))
        structure = "unknown"
    declared = mapping.get("decomposition_completeness", "unknown")
    if declared not in COMPLETENESS:
        errors.append(_err("bad_decomposition_completeness", value=str(declared)[:40]))
        declared = "unknown"
    out["logical_structure"], out["decomposition_completeness_declared"] = structure, declared

    seen_sub: set[str] = set()
    for i, sub in enumerate(raw_subs):
        if not isinstance(sub, Mapping):
            errors.append(_err("subclaim_not_an_object", index=i))
            continue
        sid, text = sub.get("id"), sub.get("text")
        if not isinstance(sid, str) or not sid.strip():
            errors.append(_err("subclaim_missing_id", index=i))
            continue
        if sid in seen_sub:
            errors.append(_err("duplicate_subclaim_id", subclaim_id=sid))
            continue
        seen_sub.add(sid)
        if not isinstance(text, str) or not text.strip():
            errors.append(_err("subclaim_missing_text", subclaim_id=sid))
            continue
        material = sub.get("material", True)
        if not isinstance(material, bool):
            errors.append(_err("subclaim_material_not_bool", subclaim_id=sid))
            material = True
        item: dict[str, Any] = {"id": sid, "text": text, "material": material}
        if sub.get("claim_span") is not None:
            pos, code = _locate(claim, sub.get("claim_span"), sub.get("claim_start"), "claim_span")
            if code:
                errors.append(_err(code, subclaim_id=sid))
            else:
                item.update(claim_span=sub["claim_span"], claim_start=pos, claim_end=pos + len(sub["claim_span"]))
        out["subclaims"].append(item)

    seen_edge: set[tuple[str, str]] = set()
    for i, edge in enumerate(raw_edges):
        if not isinstance(edge, Mapping):
            errors.append(_err("edge_not_an_object", index=i))
            continue
        sid, eid, rel = edge.get("subclaim_id"), edge.get("evidence_id"), edge.get("relation")
        where = {"subclaim_id": sid if isinstance(sid, str) else None, "evidence_id": eid if isinstance(eid, str) else None}
        if sid not in seen_sub:
            errors.append(_err("edge_unknown_subclaim", index=i, **where))
            continue
        if not isinstance(eid, str) or not _ID.match(eid):
            errors.append(_err("edge_malformed_evidence_id", index=i, **where))
            continue
        span = by_id.get(eid)
        if span is None:
            errors.append(_err("edge_unknown_evidence_id", **where))
            continue
        if (sid, eid) in seen_edge:
            errors.append(_err("duplicate_edge", **where))
            continue
        seen_edge.add((sid, eid))
        if rel not in RELATIONS:
            errors.append(_err("edge_bad_relation", **where))
            continue
        types = edge.get("mismatch_types", [])
        if not isinstance(types, list) or any(t not in MISMATCH_TYPES for t in types) or len(set(types)) != len(types):
            errors.append(_err("edge_bad_mismatch_types", **where))
            continue
        explanation = edge.get("explanation", "")
        if not isinstance(explanation, str) or (rel != "unverified" and not explanation.strip()):
            errors.append(_err("edge_missing_explanation", **where))
            continue
        resolved: dict[str, Any] = {"subclaim_id": sid, "evidence_id": eid, "relation": rel,
                                    "mismatch_types": list(types), "explanation": explanation}
        quote = edge.get("evidence_quote")
        if quote is None and rel != "unverified":
            errors.append(_err("edge_missing_evidence_quote", **where))
            continue
        if quote is not None:
            text = str(span.get("quote") or "")
            pos, code = _locate(text, quote, edge.get("quote_start"), "evidence_quote")
            if code:
                errors.append(_err(code, **where))
                continue
            base = span.get("start") if _int(span.get("start")) else None
            resolved["reference"] = {   # copied from the stored span; the model supplies only the local quote
                "evidence_id": eid, "source_id": span.get("source_id"), "url": span.get("url"),
                "content_sha256": span.get("content_sha256"), "quote": quote,
                "item_start": pos, "item_end": pos + len(quote),
                "doc_start": None if base is None else base + pos,
                "doc_end": None if base is None else base + pos + len(quote)}
        if rel == "supported" and types:
            warnings.append(_err("supported_edge_with_mismatch", subclaim_id=sid, evidence_id=eid, types=list(types)))
        out["edges"].append(resolved)

    if errors:
        out["status"] = "invalid"
    return out


# ------------------------------------------------------------------ aggregation and coverage
def subclaim_status(edges: Iterable[Mapping[str, Any]]) -> str:
    rels = {e.get("relation") for e in edges}
    if "supported" in rels and "contradicted" in rels:
        return "conflicting"
    if "contradicted" in rels:
        return "contradicted"
    if "supported" in rels:
        return "supported"
    return "unverified"


def _uncovered_claim_words(claim: str, subclaims: list[dict[str, Any]]) -> list[str]:
    have: set[str] = set()
    for s in subclaims:
        have |= set(ca.content_words(s["text"])) | set(ca.names(s["text"]))
    wanted = [w for w in ca.content_words(claim) + ca.names(claim) if w not in have]
    numbers = {m["text"] for m in ca._numeric_mentions(claim)}
    sub_values: set[float] = set()
    for s in subclaims:
        sub_values |= ca._value_set(s["text"])
    wanted += sorted(n for n in numbers if not ca._matches({"values": ca._value_set(n)}, sub_values))
    return list(dict.fromkeys(wanted))


def coverage(claim: str, structure: str, declared: str, subclaims: list[dict[str, Any]]) -> dict[str, Any]:
    """Decomposition completeness, evidence coverage and verdict sufficiency are separate dimensions."""
    uncovered = _uncovered_claim_words(claim, subclaims)
    completeness, reason = declared, None
    if declared == "complete" and uncovered:
        completeness, reason = "unknown", "claim words not in any subclaim: " + ", ".join(uncovered[:8])
    material = [s for s in subclaims if s["material"]]
    counts = {k: sum(1 for s in material if s["status"] == k) for k in SUBCLAIM_STATUSES}
    n = len(material)
    fully = structure == "conjunction" and completeness == "complete" and n > 0 and counts["supported"] == n
    if structure != "conjunction":
        sufficiency = "judge_only"   # not checked by code
    elif counts["contradicted"]:
        sufficiency = "contradiction_present"
    elif fully:
        sufficiency = "all_parts_supported"
    else:
        sufficiency = "insufficient"
    if fully:
        summary = f"All {n} identified parts supported (decomposition marked complete)"
    else:
        parts = [f"{counts['supported']} of {n} identified parts supported"]
        for key in ("contradicted", "conflicting", "unverified"):
            if counts[key]:
                parts.append(f"{counts[key]} {key}")
        tail = {"complete": "", "partial": " (decomposition partial)",
                "unknown": " (decomposition completeness unknown: not a full verification)"}[completeness]
        summary = ", ".join(parts) + tail
    return {
        "decomposition_completeness": completeness, "decomposition_declared": declared,
        "decomposition_downgrade_reason": reason, "uncovered_claim_words": uncovered,
        "evidence_coverage": {"material_subclaims": n, **counts,
                              "share_supported": round(counts["supported"] / n, 3) if n else None},
        "verdict_sufficiency_pre_rating": sufficiency,   # a machine hint; a human confirms
        "fully_verified": fully, "summary": summary,
    }


def aggregation(structure: str, verdict: str | None, subclaims: list[dict[str, Any]],
                edges: list[dict[str, Any]], completeness: str) -> dict[str, Any]:
    """Deterministic consistency checks for SIMPLE CONJUNCTIONS only; other structures are left to the Judge.
    Returns warnings; never a new verdict."""
    if structure != "conjunction":
        return {"checked": False, "reason": f"{structure}: aggregation left to the Judge", "warnings": []}
    material = [s for s in subclaims if s["material"]]
    statuses = [s["status"] for s in material]
    warn: list[dict[str, Any]] = []
    v = str(verdict or "")
    if v == "supported" and any(st != "supported" for st in statuses):
        warn.append({"code": "cem_supported_with_unsupported_part",
                     "subclaims": [s["id"] for s in material if s["status"] != "supported"]})
    if v == "supported" and completeness != "complete":
        warn.append({"code": "cem_supported_decomposition_not_complete", "completeness": completeness})
    if v == "refuted" and "contradicted" not in statuses:
        warn.append({"code": "cem_refuted_without_contradicted_part",
                     "conflicting": [s["id"] for s in material if s["status"] == "conflicting"]})
    if v == "refuted":
        for s in material:
            if s["status"] != "contradicted":
                continue
            contra = [e for e in edges if e["subclaim_id"] == s["id"] and e["relation"] == "contradicted"]
            if contra and all(e["mismatch_types"] and set(e["mismatch_types"]) <= SEMANTIC_RELATION for e in contra):
                warn.append({"code": "cem_contradiction_rests_on_relation_mismatch", "subclaim_id": s["id"],
                             "note": "a relation/scope mismatch does not by itself contradict the subclaim"})
    if v == "insufficient_evidence" and material and all(st == "supported" for st in statuses) \
            and completeness == "complete":
        warn.append({"code": "cem_insufficient_despite_all_parts_supported"})
    return {"checked": True, "reason": "simple conjunction", "warnings": warn}


# ------------------------------------------------------------------ lexical risk flags (risk, not proof)
_EVENT_VERBS = {   # stem -> event family; different families on one edge suggest a predicate/event-type shift
    "won": "win", "win": "win", "clinch": "win", "nominat": "nominate", "shortlist": "nominate",
    "play": "play", "appear": "play", "record": "record", "releas": "release", "score": "score",
    "sign": "sign", "found": "found", "establish": "found", "elect": "elect", "appoint": "appoint",
    "born": "born", "die": "die", "died": "die", "resign": "resign", "retir": "retire", "launch": "launch",
    "announc": "announce", "complet": "complete", "approv": "approve", "propos": "propose", "requir": "require", "need": "require", "lost": "lose",
    "los": "lose", "held": "hold", "hold": "hold",
}
_ROLE_WINDOW = 4
_REPORTING = re.compile(r"\b(?:said|says|claimed|claims|alleged|alleges|according to|reportedly|told|argued|"
                        r"believes|believed|suggested|predicted|estimated)\b", re.I)
_WORD = re.compile(r"[A-Za-z][A-Za-z'\u2019-]*|\d[\d,.]*")


_VERB_SUFFIXES = ("", "s", "es", "ed", "d", "e", "ing", "ion", "ions", "ation", "ned", "ning")


def _event_families(text: str) -> dict[str, str]:
    fams: dict[str, str] = {}
    for w in re.findall(r"[a-z]+", text.lower()):
        for stem, fam in _EVENT_VERBS.items():
            if w.startswith(stem) and w[len(stem):] in _VERB_SUFFIXES:
                fams.setdefault(fam, w)
                break
    return fams


_CLAUSE = re.compile(r"[;!?]|\.(?!\d)|,\s|\s(?:and|but|while|whereas)\s", re.I)


def _number_roles(text: str) -> dict[str, set[str]]:
    """number text -> event families of verbs within a few words of it, inside the same clause."""
    out: dict[str, set[str]] = {}
    for clause in _CLAUSE.split(text):
        tokens = _WORD.findall(clause)
        for i, tok in enumerate(tokens):
            if not tok[0].isdigit():
                continue
            key = tok.rstrip(".,").replace(",", "")
            window = " ".join(tokens[max(0, i - _ROLE_WINDOW): i + _ROLE_WINDOW + 1])
            out.setdefault(key, set()).update(_event_families(window))
    return out


def risk_flags(subclaims: list[dict[str, Any]], edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    text_of = {s["id"]: s["text"] for s in subclaims}
    flags: list[dict[str, Any]] = []

    def flag(code: str, edge: Mapping[str, Any], family: str, detail: str) -> None:
        flags.append({"code": code, "kind": "risk", "basis": "lexical", "mismatch_family": family,
                      "subclaim_id": edge["subclaim_id"], "evidence_id": edge["evidence_id"], "detail": detail})

    for e in edges:
        sub = text_of.get(e["subclaim_id"], "")
        quote = (e.get("reference") or {}).get("quote") or ""
        if not quote:
            continue
        rel = e["relation"]
        if rel == "contradicted" and e["mismatch_types"] and set(e["mismatch_types"]) <= SEMANTIC_RELATION:
            flag("cem_mismatch_not_contradiction", e, "semantic_relation",
                 "contradicted only by " + "/".join(e["mismatch_types"]) + "; a mismatch is not by itself a "
                 "contradiction (absence of the claimed event is unverified, not refuted)")
        if rel != "supported":
            continue
        sub_f, quote_f = _event_families(sub), _event_families(quote)
        if sub_f and quote_f and not (set(sub_f) & set(quote_f)):
            flag("cem_predicate_risk", e, "predicate/event_type",
                 f"subclaim verb '{next(iter(sub_f.values()))}' vs evidence verb '{next(iter(quote_f.values()))}'")
        sub_roles, quote_roles = _number_roles(sub), _number_roles(quote)
        for num, roles in sub_roles.items():
            q = quote_roles.get(num)
            if roles and q and not (roles & q):
                flag("cem_numerical_role_risk", e, "numerical_role",
                     f"{num}: subclaim role {sorted(roles)} vs evidence role {sorted(q)}")
        missing = [m["text"] for m in ca._numeric_mentions(sub) if not ca._matches(m, ca._value_set(quote))]
        if missing:
            flag("cem_value_absent_risk", e, "numerical_value", "not in the cited text: " + ", ".join(missing))
        absent_names = [n for n in ca.names(sub) if n not in ca._stems(quote)]
        other_names = [n for n in ca.names(quote) if n not in ca._stems(sub)]
        if absent_names and other_names:   # a claim name is missing AND the cited text names something else
            flag("cem_entity_risk", e, "entity", "claim names not in the cited text: " + ", ".join(absent_names)
                 + "; cited text names: " + ", ".join(other_names))
        if _REPORTING.search(quote) and not _REPORTING.search(sub):
            flag("cem_attribution_risk", e, "attribution", "the cited text reports what someone said")
        for w in cq.scope_warnings(sub, "supported", [{"quote": quote}]):
            qual = w["cited_qualifier"].lower()
            fam = "temporal_scope" if qual.startswith(("since", "in ", "so far")) else "quantifier/scope"
            flag("cem_scope_risk", e, fam, f"claim '{w['claim_scope']}' vs cited '{w['cited_qualifier']}'")
    return flags


# ------------------------------------------------------------------ entry point
def build(claim: str, mapping: Mapping[str, Any] | None, spans: Iterable[Mapping[str, Any]], *,
          verdict: str | None = None, cited_ids: Iterable[str] | None = None) -> dict[str, Any]:
    """Display record for one claim. Pure: inputs are not modified. ``verdict`` is only read for warnings."""
    spans = list(spans or [])
    v = validate(claim, copy.deepcopy(mapping) if isinstance(mapping, Mapping) else mapping, spans)
    base = {"version": VERSION, "status": v["status"], "risk_note": RISK_NOTE, "verdict_unchanged": verdict}
    if v["status"] != "valid":
        return {**base, "display_state": UNAVAILABLE, "errors": v["errors"]}
    subclaims = []
    for s in v["subclaims"]:
        mine = [e for e in v["edges"] if e["subclaim_id"] == s["id"]]
        subclaims.append({**s, "status": subclaim_status(mine), "evidence_ids": [e["evidence_id"] for e in mine]})
    cov = coverage(claim, v["logical_structure"], v["decomposition_completeness_declared"], subclaims)
    agg = aggregation(v["logical_structure"], verdict, subclaims, v["edges"], cov["decomposition_completeness"])
    warnings = list(v["warnings"])
    if cited_ids is not None:
        cited = set(cited_ids)
        for e in v["edges"]:
            if e["relation"] != "unverified" and e["evidence_id"] not in cited:
                warnings.append({"code": "edge_evidence_not_cited_by_verdict", "evidence_id": e["evidence_id"],
                                 "subclaim_id": e["subclaim_id"]})
    return {**base, "display_state": "mapping available", "logical_structure": v["logical_structure"],
            "subclaims": subclaims, "edges": v["edges"], "coverage": cov, "aggregation": agg,
            "warnings": warnings, "risk_flags": risk_flags(subclaims, v["edges"]), "errors": []}
