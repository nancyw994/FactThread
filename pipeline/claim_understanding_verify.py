"""Verification-Oriented Claim Understanding (Arm C architecture, revised generation task; switch default OFF).

Same architecture as Arm C (``claim_understanding_exp``): ONE independent batched request over claims that were
already extracted and validated; the claims are fixed and never changed. What changes is the model task:

* context first: every claim is sent with its extraction ``missing_context`` notes, and the entry lists each
  reference a fact-checker could not read alone as ``resolved`` (with an exact context quote) or ``unresolved``;
* verifiable fact units: every entry returns one or more ``fact_units`` (a simple claim has exactly one), or says
  explicitly ``unresolved`` / ``not_processed``. There is no "atomic" answer: an entry without fact units, such as
  the old ``{"logical_operator": "atomic", "subclaims": []}`` shortcut, counts as no answer.

Code derives the classification (single fact / several facts / unresolved / no answer) from the number of fact units
that pass the existing ``claim_understanding`` checks and from the logical operator; a model label is never taken as
correct understanding. Three things are reported separately:

  generated               the entry returned at least one fact unit
  structurally_validated  every unit's quotes / context quotes are exact slices, no check flagged it, no context open
  semantic_quality        always "unverified": nothing here checks meaning (no entailment, no verdict)

Unresolved context and facts the units do not cover are recorded per claim. Historical prompts and the Arm C
module are unchanged; this module reuses their input builder, limits and the semantic-1 validator.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping

import claim_understanding as cu
import claim_understanding_exp as cux

ROOT = Path(__file__).resolve().parents[1]
VERIFY_ENV = "FACTTHREAD_SCU_EXP_VERIFICATION_UNITS"
SCHEMA = "claim-understanding-verification-1"
PROMPT = ROOT / "config" / "prompts" / "claim_understanding_verification_exp1.md"
PROMPT_VERSION = "claim-understanding-verification-exp1"
LIMITS = dict(cux.BATCHED_LIMITS, max_missing_context_notes=4, max_missing_context_chars=200,
              max_context_items=6, max_units=4, max_context_refs=2)

OPERATORS = ("single", "and", "or", "if", "because", "compare")

# Per-claim states. Only STATE_VALIDATED counts as structurally validated; none of them is a quality verdict.
STATE_VALIDATED = "units_structurally_validated"
STATE_FLAGGED = "units_flagged_by_checks"
STATE_UNRESOLVED = "context_unresolved"            # units returned, but a reference is reported or found unresolved
STATE_UNRESOLVED_ONLY = "declared_unresolved"      # form B: context too thin, no unit
STATE_REJECTED = "units_rejected"                  # units failed the exact-quote / shape checks
STATE_NO_UNITS = "no_fact_units"                   # e.g. the old atomic shortcut: not an answer
STATE_NOT_PROCESSED = "declared_not_processed"
STATE_MISSING = "missing"
STATE_OVER_LIMIT = "not_sent_over_batch_limit"
STATES = (STATE_VALIDATED, STATE_FLAGGED, STATE_UNRESOLVED, STATE_UNRESOLVED_ONLY, STATE_REJECTED, STATE_NO_UNITS,
          STATE_NOT_PROCESSED, STATE_MISSING, STATE_OVER_LIMIT)
GENERATED_STATES = frozenset({STATE_VALIDATED, STATE_FLAGGED, STATE_UNRESOLVED, STATE_REJECTED})
_CLEAN_GROUNDING = frozenset({"directly_grounded", "context_resolved"})
_CLEAN_DECOMPOSITION = frozenset({"atomic", "decomposed_complete"})
_OPEN = frozenset({"unresolved", "ambiguous", "unsupported_resolution"})
_REF_KINDS = frozenset({"pronoun", "demonstrative", "definite_reference", "fragment", "temporal_anchor",
                        "comparison_baseline"})
_ENTRY_KEYS = frozenset({"id", "context", "logical_operator", "assertion_kind", "fact_units", "unresolved",
                         "not_processed"})
_UNIT_KEYS = frozenset({"text", "source_quotes", "role", "asserted", "context_refs"})

NOTE = ("structurally_validated means every quote and context quote is an exact source slice and the code checks "
        "found no dropped qualifier or open reference. Semantic quality is unverified: no entailment, no verdict.")


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """Off by default. Independent of the SCU flags and of the historical Arm B / Arm C switches."""
    return str((os.environ if env is None else env).get(VERIFY_ENV) or "off").strip().lower() in cux._ON


def prompt() -> str:
    return PROMPT.read_text(encoding="utf-8")


def _notes(candidate: Mapping[str, Any], limits: Mapping[str, int]) -> list[str]:
    raw = candidate.get("missing_context")
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    out = [str(n).strip()[: limits["max_missing_context_chars"]] for n in items if str(n or "").strip()]
    return out[: limits["max_missing_context_notes"]]


def build_input(text: str, candidates: list[Mapping[str, Any]], *,
                limits: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Arm C payload (same claims, passages and batch limits) plus each claim's extraction missing_context."""
    limits = dict(LIMITS, **(limits or {}))
    base = cux.batched_input(text, candidates, limits={k: limits[k] for k in cux.BATCHED_LIMITS})
    by_id = {str(c.get("id")): c for c in candidates}
    claims = [{"id": c["id"], "source_quote": c["source_quote"], "normalized_claim": c["normalized_claim"],
               "missing_context": _notes(by_id[c["id"]], limits), "context_ids": c["context_ids"]}
              for c in base["claims"]]
    return {"claims": claims, "context": base["context"], "not_sent": base["not_sent"]}


def user(payload: Mapping[str, Any]) -> str:
    import injection
    return injection.wrap_user({"claims": payload["claims"], "context": payload["context"]}, kind="claims")


def parse(raw: Any) -> tuple[Any, str | None]:
    """Last complete JSON object with this contract's schema, or None and an error."""
    if not isinstance(raw, str):
        return None, "reply has no text content"
    decoder, found, i = json.JSONDecoder(), None, 0
    while i < len(raw):
        if raw[i] != "{":
            i += 1
            continue
        try:
            value, end = decoder.raw_decode(raw[i:])
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(value, dict) and value.get("schema") == SCHEMA:
            found = value
        i += max(end, 1)
    return (found, None) if found is not None else (None, f"no complete JSON object with schema={SCHEMA!r}")


def intake(outcome: Mapping[str, Any] | None, limits: Mapping[str, int] | None = None) -> dict[str, Any]:
    """request_failed / truncated / missing / malformed / oversized / accepted (same rules as Arm C)."""
    limits = dict(LIMITS, **(limits or {}))
    outcome = outcome or {}
    row: dict[str, Any] = {"status": "accepted", "reason": None, "chars": None, "finish_reason": outcome.get("finish_reason")}
    if outcome.get("status") == "request_failed":
        row.update(status="request_failed", reason=str(outcome.get("error") or "request failed"))
        return row
    if outcome.get("finish_reason") == "length":
        row.update(status="truncated", reason="reply truncated (finish_reason=length); nothing from it is used")
        return row
    if outcome.get("content_source", "content") != "content":
        row.update(status="missing", reason="reply has no answer content; reasoning text is never used")
        return row
    block, error = parse(outcome.get("content"))
    if block is None:
        row.update(status="malformed" if str(outcome.get("content") or "").strip() else "missing", reason=error)
        return row
    row["chars"] = len(json.dumps(block, ensure_ascii=False))
    if not isinstance(block.get("claims"), list):
        row.update(status="malformed", reason="block has no claims list")
    elif row["chars"] > limits["max_chars"]:
        row.update(status="oversized", reason=f"{row['chars']} characters over {limits['max_chars']}; set aside whole")
    else:
        row["entries"] = block["claims"]
    return row


# --------------------------------------------------------------------------- entry -> semantic-1 for the existing checks
def _context_items(raw: Any, passages: list[str], limits: Mapping[str, int], problems: dict, rid: str) -> list[dict]:
    items: list[dict] = []
    for i, item in enumerate(raw if isinstance(raw, list) else []):
        if len(items) >= limits["max_context_items"]:
            problems["over_limit"].append({"id": rid, "field": "context"})
            break
        if not isinstance(item, dict) or not str(item.get("reference") or "").strip():
            problems["bad_context_items"].append({"id": rid, "index": i})
            items.append({"reference": "", "status": "unresolved", "reason": "malformed context item"})
            continue
        ref = str(item["reference"]).strip()
        if item.get("status") == "resolved":
            quote, target = str(item.get("quote") or ""), str(item.get("resolved_to") or "")
            why = None
            if not quote or not target:
                why = "resolved without a context quote and referent"
            elif not any(quote in p for p in passages):
                why = "context quote is not in this claim's passages"
            elif cu.canonical(target) not in cu.canonical(quote):
                why = "referent does not appear in its context quote"
            if why:                                    # never disguised as resolved
                problems["resolutions_not_accepted"].append({"id": rid, "reference": ref, "reason": why})
                items.append({"reference": ref, "status": "unresolved", "reason": why, "claimed_resolution": target})
            else:
                items.append({"reference": ref, "status": "resolved", "quote": quote, "resolved_to": target})
        else:
            items.append({"reference": ref, "status": "unresolved",
                          "reason": str(item.get("reason") or "")[:200] or "no reason given"})
    return items


def convert(entries: list[Any], payload: Mapping[str, Any], text: str,
            candidates_by_id: Mapping[str, Mapping[str, Any]], limits: Mapping[str, int] | None = None) -> dict[str, Any]:
    limits = dict(LIMITS, **(limits or {}))
    sent = {c["id"]: c for c in payload["claims"]}
    passage_text = {p["id"]: p["text"] for p in payload.get("context") or []}
    not_sent = {str(n["id"]) for n in payload.get("not_sent") or []}
    declared: dict[str, dict[str, Any]] = {}
    converted: list[dict[str, Any]] = []
    problems: dict[str, list[Any]] = {k: [] for k in (
        "unknown_ids", "not_sent_ids_answered", "duplicate_ids", "alteration_attempts", "bad_entries", "ignored_fields",
        "atomic_label_not_accepted", "operator_unit_mismatch", "bad_context_items", "resolutions_not_accepted",
        "bad_context_refs", "over_limit")}
    for index, raw in enumerate(entries):
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), (str, int)):
            problems["bad_entries"].append({"index": index, "reason": "entry is not an object with an id"})
            continue
        rid = str(raw["id"])
        if rid not in sent:
            problems["not_sent_ids_answered" if rid in not_sent else "unknown_ids"].append(rid)
            continue
        if rid in declared:
            problems["duplicate_ids"].append(rid)
            continue
        altered = sorted(set(raw) & cux._ALTERATION_KEYS)
        if altered:
            problems["alteration_attempts"].append({"id": rid, "fields": altered})
        extra = sorted(set(raw) - _ENTRY_KEYS - cux._ALTERATION_KEYS)
        if extra:
            problems["ignored_fields"].append({"id": rid, "fields": extra})
        if "not_processed" in raw:
            declared[rid] = {"form": "not_processed", "reason": str(raw.get("not_processed") or "")[:200]}
            continue
        passages = [passage_text[p] for p in sent[rid].get("context_ids") or [] if p in passage_text]
        context = _context_items(raw.get("context"), passages, limits, problems, rid)
        units = raw.get("fact_units")
        operator = raw.get("logical_operator")
        if operator == "atomic":
            problems["atomic_label_not_accepted"].append(rid)
        if not isinstance(units, list) or not units:
            if "unresolved" in raw and any(c["status"] == "unresolved" for c in context):
                declared[rid] = {"form": "unresolved", "reason": str(raw.get("unresolved") or "")[:200], "context": context}
            else:
                why = ("atomic label with no fact units" if operator == "atomic" else
                       "unresolved without an unresolved context item" if "unresolved" in raw else "no fact units")
                declared[rid] = {"form": "no_fact_units", "reason": why, "context": context}
            continue
        if len(units) > limits["max_units"]:
            problems["over_limit"].append({"id": rid, "field": "fact_units", "count": len(units)})
        resolved = [c for c in context if c["status"] == "resolved"]
        open_refs = [c["reference"] for c in context if c["status"] == "unresolved" and c["reference"]]
        subs = []
        for u in units:
            if not isinstance(u, dict):
                subs.append(u)
                continue
            bad = sorted(set(u) & cux._ALTERATION_KEYS)
            if bad:
                problems["alteration_attempts"].append({"id": rid, "fields": [f"fact_units.{k}" for k in bad]})
            refs = u.get("context_refs") if isinstance(u.get("context_refs"), list) else []
            ctx = []
            for r in refs[: limits["max_context_refs"]]:
                item = context[r] if isinstance(r, int) and 0 <= r < len(context) else None
                if item is None or item["status"] != "resolved":
                    problems["bad_context_refs"].append({"id": rid, "ref": r})
                    continue
                ctx.append({"quote": item["quote"], "resolves": item["reference"], "resolved_to": item["resolved_to"]})
            sub = {k: v for k, v in u.items() if k in _UNIT_KEYS and k != "context_refs"}
            sub["context"] = ctx
            sub["ambiguities"] = [{"text": ref, "candidates": []} for ref in open_refs]
            if len(units) == 1 and "role" not in sub:
                sub["role"] = "whole"
            subs.append(sub)
        if operator == "single":
            sem_operator = "atomic" if len(units) == 1 else cu.UNKNOWN
        elif operator in OPERATORS:
            sem_operator = operator if (len(units) > 1 or operator == "compare") else cu.UNKNOWN
        else:
            sem_operator = "atomic" if len(units) == 1 else cu.UNKNOWN
        if operator in OPERATORS and sem_operator == cu.UNKNOWN:
            problems["operator_unit_mismatch"].append({"id": rid, "operator": operator, "units": len(units)})
        declared[rid] = {"form": "units", "operator": operator, "units_returned": len(units), "context": context}
        quote = " ".join(text[a:b] for a, b in candidates_by_id[rid].get("source_ranges") or []) or \
            str(candidates_by_id[rid].get("source_quote") or "")
        converted.append({"candidate_id": rid, "source_quote": quote, "logical_operator": sem_operator,
                          "assertion_kind": raw.get("assertion_kind", cu.UNKNOWN), "subclaims": subs})
    return {"declared": declared, "response": {"schema": cu.SEMANTIC_SCHEMA, "claims": converted}, "problems": problems}


# --------------------------------------------------------------------------- code-derived classification
def _open_refs(record: Mapping[str, Any]) -> list[str]:
    units = record.get("atomic_subclaims") or []
    deps = [d for u in units for d in u["context_dependencies"]] if units else list(record["context_dependencies"])
    return sorted({d["text"] for d in deps if d["kind"] in _REF_KINDS and d["resolution"]["status"] in _OPEN})


def _structure_flags(record: Mapping[str, Any]) -> list[str]:
    """Two narrow interface checks on validated units (review signals, not verdicts):
    * a number in a unit must come from that unit's own source quotes or cited context, and a number in the unit's
      own source quotes must stay in the unit (catches numbers swapped between conditions);
    * a unit that repeats the words a negation in the source applies to must keep a negation;
    * a claim whose source has a disjunction cue must not be split into an "and" of asserted parts."""
    flags: list[str] = []
    for u in record.get("atomic_subclaims") or []:
        unit_vals = {q["value"] for q in cu.quantities(u["text"])}
        quote_vals = {q["value"] for q in cu.quantities(u["source_text"])}
        cited_vals = quote_vals | {q["value"] for s in u["context_spans"] for q in cu.quantities(s["text"])}
        if unit_vals - cited_vals and "number_not_in_unit_quote" not in flags:
            flags.append("number_not_in_unit_quote")
        if quote_vals - unit_vals and "number_dropped_from_unit" not in flags:
            flags.append("number_dropped_from_unit")
    # a unit that repeats the parent's negated words without any negation dropped the negation (a split part whose
    # own quote does not contain the negation is otherwise not compared with it)
    parent = record["source_text"]
    for c in cu._cues(cu._NEGATION, parent):
        negated = cu._stems(parent[c["end"]:c["end"] + 40])
        for u in record.get("atomic_subclaims") or []:
            if negated & cu._stems(u["text"]) and not cu._cues(cu._NEGATION, u["text"]):
                if "negation_not_carried" not in flags:
                    flags.append("negation_not_carried")
    if (record["logical_structure"]["operator"] == "and" and len(record.get("atomic_subclaims") or []) > 1
            and cu.logical_cues(record["source_text"])["disjunction"]):
        flags.append("disjunction_split_as_conjunction")
    return flags


def _shared_negation_only(record: Mapping[str, Any]) -> bool:
    """True when the decomposition check's only finding is that a negation the source states once appears in
    several units (a negated predicate shared by split parts), and no unit changed negation against its own quotes.
    Such a split keeps the negation; it is not counted as incomplete. Narrow: anything else still counts."""
    if record["decomposition_status"] != "decomposed_incomplete":
        return False
    found = [w for w in record["fidelity_warnings"] if w["code"].startswith("decomposition_")]
    meaning = [w for w in record["fidelity_warnings"] if w["severity"] == cu._MEANING
               and not w["code"].startswith("decomposition_")]
    units = record.get("atomic_subclaims") or []
    if meaning or len(units) < 2 or not found:
        return False
    if any(w["code"] == "negation_changed" for u in units for w in u["fidelity_warnings"]):
        return False
    return all(w["code"] == "decomposition_negation_changed"
               and 0 < len(w.get("source") or []) <= len(w.get("normalized") or []) for w in found)


def coverage(result: Mapping[str, Any], candidates: list[Mapping[str, Any]], declared: Mapping[str, Mapping[str, Any]],
             baseline: Mapping[str, Mapping[str, Any]], over_limit: set[str] | frozenset[str] = frozenset()) -> dict:
    """Per stored candidate: the model's form, the code's checks and the derived state and classification.
    ``baseline`` is the deterministic-only understanding of the same candidates (no model input)."""
    by_cid: dict[str, Mapping[str, Any]] = {}
    for c in result.get("claims") or []:
        by_cid[str(c["source"]["candidate_id"])] = c
        for src in c.get("merged_provenance") or []:
            by_cid.setdefault(str((src or {}).get("candidate_id")), c)
    out: dict[str, dict[str, Any]] = {}
    for cand in candidates:
        cid = str(cand.get("id"))
        record, decl, base = by_cid.get(cid), declared.get(cid), baseline.get(cid)
        notes = _notes(cand, LIMITS)
        reported_open = [c["reference"] for c in (decl or {}).get("context") or [] if c["status"] == "unresolved"]
        row: dict[str, Any] = {
            "form": (decl or {}).get("form"), "units_returned": (decl or {}).get("units_returned", 0), "units_valid": 0,
            "extraction_missing_context": notes,
            "context_reported": list((decl or {}).get("context") or []),
            "unresolved_context": {"reported_by_model": reported_open, "found_by_checks": []},
            "uncovered_facts": [], "review_flags": []}
        if cid in over_limit:
            state, cls = STATE_OVER_LIMIT, "not_sent"
        elif decl is None:
            state, cls = STATE_MISSING, "no_answer"
        elif decl["form"] == "not_processed":
            state, cls, row["reason"] = STATE_NOT_PROCESSED, "not_processed", decl.get("reason")
        elif decl["form"] == "unresolved":
            state, cls, row["reason"] = STATE_UNRESOLVED_ONLY, "context_unresolved", decl.get("reason")
        elif decl["form"] == "no_fact_units":
            state, cls, row["reason"] = STATE_NO_UNITS, "no_answer", decl.get("reason")
        elif record is None or record["semantic"]["status"] != "validated":
            state, cls = STATE_REJECTED, "rejected"
            if record is not None:
                row["errors"] = list(record["semantic"]["errors"])
        else:
            units = record["atomic_subclaims"]
            row["units_valid"] = len(units)
            operator = record["logical_structure"]["operator"]
            cls = "single_fact" if len(units) == 1 else f"multi_fact:{operator}"
            row["unresolved_context"]["found_by_checks"] = _open_refs(record)
            row["uncovered_facts"] = sorted({w["code"].removeprefix("decomposition_") for w in record["fidelity_warnings"]
                                             if w["code"].startswith("decomposition_")})
            shared_negation = _shared_negation_only(record)
            flags = [f for f, on in (
                (record["decomposition_status"], record["decomposition_status"] not in _CLEAN_DECOMPOSITION),
                (record["grounding_status"], record["grounding_status"] not in _CLEAN_GROUNDING)) if on]
            if shared_negation:
                flags = [f for f in flags if f not in {"decomposed_incomplete", "meaning_changing_normalization"}]
                row["uncovered_facts"] = [f for f in row["uncovered_facts"] if f != "negation_changed"]
                row["notes"] = ["negation shared by split units; each unit keeps it"]
            if len(units) == 1 and base is not None and base["decomposition_status"] == "possible_compound_not_decomposed":
                flags.append("single_unit_on_possible_compound")
            flags += _structure_flags(record)
            if notes and not row["context_reported"]:
                flags.append("extraction_missing_context_not_addressed")
            row["review_flags"] = flags
            row["warnings"] = sorted({w["code"] for w in record["fidelity_warnings"]}
                                     | {w["code"] for u in units for w in u["fidelity_warnings"]})
            if reported_open or row["unresolved_context"]["found_by_checks"]:
                state = STATE_UNRESOLVED
            else:
                state = STATE_FLAGGED if flags else STATE_VALIDATED
        row["state"], row["classification"] = state, cls
        row["semantic_quality"] = "unverified"
        out[cid] = row
    return out


def summary(cov: Mapping[str, Mapping[str, Any]], block_status: str, problems: Mapping[str, Any],
            deterministic_status: str, calls: int, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    states = [r["state"] for r in cov.values()]
    counts = {s: states.count(s) for s in STATES}
    generated = sum(1 for s in states if s in GENERATED_STATES)
    validated = counts[STATE_VALIDATED]
    if block_status != "accepted":
        status = block_status
    elif states and validated == len(states):
        status = "complete"
    elif validated:
        status = "partial"
    else:
        status = "failed"
    classes: dict[str, int] = {}
    for r in cov.values():
        classes[r["classification"]] = classes.get(r["classification"], 0) + 1
    return {"contract": PROMPT_VERSION, "status": status, "block_status": block_status, "claims_total": len(states),
            "generated": generated, "structurally_validated": validated, "semantic_quality_unverified": generated,
            "explicitly_unresolved": counts[STATE_UNRESOLVED_ONLY] + counts[STATE_UNRESOLVED],
            "counts": counts, "classifications": classes,
            "fact_units_valid": sum(r["units_valid"] for r in cov.values()),
            "not_validated_ids": sorted((c for c, r in cov.items() if r["state"] != STATE_VALIDATED), key=cux._id_key),
            "coverage": dict(cov), "problems": dict(problems), "deterministic_analysis_status": deterministic_status,
            "model_calls_added": calls, "self_report_used": False, "note": NOTE, **dict(extra or {})}


def understand(text: str, candidates: list[Mapping[str, Any]], payload: Mapping[str, Any],
               outcome: Mapping[str, Any] | None, *, document: dict | None = None,
               locate: Callable | None = None) -> dict[str, Any]:
    """Assembly from the one batched reply. Candidates are only read; the deterministic understanding of every
    candidate is always produced; the extraction registry is never changed."""
    before = cux._candidates_digest(list(candidates))
    by_id = {str(c.get("id")): c for c in candidates}
    row = intake(outcome)
    conv = (convert(row["entries"], payload, text, by_id) if row["status"] == "accepted"
            else {"declared": {}, "response": None, "problems": {}})
    problems = dict(conv["problems"])
    sent_ids = [c["id"] for c in payload["claims"]]
    if row["status"] == "accepted":
        problems["sent_ids_without_entry"] = [cid for cid in sent_ids if cid not in conv["declared"]]
    baseline = {str(c["source"]["candidate_id"]): c
                for c in cu.understand_candidates(text, list(candidates), document=document, locate=locate)["claims"]}
    result = cu.understand_candidates(text, list(candidates), semantic_response=conv["response"], document=document,
                                      locate=locate, semantic_requested=True)
    calls = 0 if outcome is None else 1
    result["semantic_response"]["model_calls_added"] = calls
    over = {str(n["id"]) for n in payload.get("not_sent") or []}
    cov = coverage(result, list(candidates), conv["declared"], baseline, over)
    result["semantic_generation"] = summary(cov, row["status"], problems, result["status"], calls, {
        "intake": {k: v for k, v in row.items() if k != "entries"},
        "batch": {"sent": len(sent_ids), "not_sent": list(payload.get("not_sent") or []),
                  "context_passages": len(payload.get("context") or []),
                  "missing_context_notes_sent": sum(len(c["missing_context"]) for c in payload["claims"])}})
    result["prompt_version"] = PROMPT_VERSION
    if cux._candidates_digest(list(candidates)) != before:
        raise RuntimeError("validated extraction candidates changed during understanding")
    return result
