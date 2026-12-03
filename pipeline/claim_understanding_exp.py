"""Semantic Generation Architecture Comparison (experimental, offline-built; both switches default OFF).

Two minimal interfaces that ask a model for the semantic part of Structured Claim Understanding, next to the closed
optional same-call experiment (Arm A, ``FACTTHREAD_CLAIM_UNDERSTANDING_SEMANTIC``, which this module never changes):

Arm B  ``FACTTHREAD_SCU_EXP_REQUIRED_SEMANTIC``  required semantic output inside the existing extraction request.
       The extraction prompt gets a versioned addendum that makes one entry per extracted claim a required part of
       the reply. No extra request. Code classifies the block (missing_required / truncated / malformed / oversized),
       links entries to published candidates by the reply claim's own quote position, and validates them with the
       existing ``claim_understanding`` checks.
Arm C  ``FACTTHREAD_SCU_EXP_BATCHED_UNDERSTANDING``  one independent, batched request over claims that were already
       extracted and validated. Input: stable claim ids, exact source quotes, normalized claims and the article
       passages around them. The model never sees or returns offsets; the claims are fixed (code fills every quote
       from the stored candidate and ignores any attempt to change, drop or add a claim). One request for the whole
       batch; claims over the batch limit are marked not processed, never sent in a second request.

Both arms share one ENTRY grammar and one converter to the existing ``claim-understanding-semantic-1`` shape, so the
existing ``validate_semantic`` / ``understand`` run unchanged. Two results are reported separately:
  deterministic analysis  (``understand_candidates`` status: ok / partial / failed)
  semantic generation     (did the model return a usable entry for every claim, and did it pass grounding checks)
Passing grounding checks means quotes and context spans are exact slices and qualifiers survive the code checks;
it is NOT semantic entailment and NOT a fact-check. Model-reported states (atomic, not processed, ...) are recorded
and compared with the deterministic analysis; they are never taken as proof.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, Callable, Mapping

import claim_understanding as cu
import extract_claims

ROOT = Path(__file__).resolve().parents[1]
_ON = {"on", "1", "true", "yes"}

REQUIRED_ENV = "FACTTHREAD_SCU_EXP_REQUIRED_SEMANTIC"      # Arm B
BATCHED_ENV = "FACTTHREAD_SCU_EXP_BATCHED_UNDERSTANDING"   # Arm C

REQUIRED_SCHEMA = "claim-understanding-required-1"
REQUIRED_PROMPT_ADDENDUM = ROOT / "config" / "prompts" / "claim_understanding_required_exp2.md"
REQUIRED_PROMPT_VERSION = "article-claims-v3+claim-understanding-required-exp2"

BATCHED_SCHEMA = "claim-understanding-batched-1"
BATCHED_PROMPT = ROOT / "config" / "prompts" / "claim_understanding_batched_exp1.md"
BATCHED_PROMPT_VERSION = "claim-understanding-batched-exp1"

# Size control. Per-entry limits are the existing SEMANTIC_LIMITS (validated by claim_understanding); these bound the
# whole block / batch. A block over max_chars is set aside whole, never cut to a part.
REQUIRED_LIMITS = {"max_chars": 16_000}
BATCHED_LIMITS = {"max_claims": 30, "max_context_chars": 12_000, "context_sentences_before": 2,
                  "context_sentences_after": 1, "max_chars": 24_000}

# Per-claim semantic generation states (coverage). Only the first two count as generated understanding.
STATE_VALIDATED = "structured_validated"        # subclaims passed grounding AND the code found no fidelity problem
STATE_FLAGGED = "structured_flagged_by_checks"  # passed grounding, but the code flags an omission, a changed meaning,
                                                # an unsupported addition or an open reference: needs review
STATE_ATOMIC = "declared_atomic"                # model says one proposition, nothing to resolve; code agrees
STATE_ATOMIC_DISPUTED = "declared_atomic_disputed"  # model says atomic; code sees a possible compound or open reference
STATE_REJECTED = "structured_rejected"          # subclaims returned but failed grounding / shape checks
STATE_NOT_PROCESSED = "declared_not_processed"  # model explicitly left it unprocessed
STATE_MISSING = "missing"                       # no usable entry (no block, no entry, or entry not linkable)
STATE_OVER_LIMIT = "not_sent_over_batch_limit"  # Arm C: over the batch limit; not sent (no second request)
GENERATED_STATES = frozenset({STATE_VALIDATED, STATE_ATOMIC})
_CLEAN_GROUNDING = frozenset({"directly_grounded", "context_resolved"})
_CLEAN_DECOMPOSITION = frozenset({"atomic", "decomposed_complete"})

# Entry fields that would change a validated extraction claim. Never applied; recorded as alteration attempts.
_ALTERATION_KEYS = frozenset({"source_quote", "normalized_claim", "source_ranges", "ranges", "offsets", "start", "end",
                              "category", "fact_type", "missing_context", "delete", "remove", "drop", "replace",
                              "merge_with", "new_claim", "page", "pages"})
_ENTRY_KEYS = frozenset({"id", "logical_operator", "assertion_kind", "subclaims", "not_processed", "attribution"})
_SUB_KEYS = frozenset({"text", "source_quotes", "role", "asserted", "context", "entities", "relations", "ambiguities"})

NOTE = ("semantic_validated / structured_validated mean the model's quotes and context spans are exact source slices "
        "and the code checks found no dropped qualifier; the meaning is NOT independently verified (not semantic "
        "entailment, not a verdict)")


def _flag(name: str, env: Mapping[str, str] | None) -> bool:
    return str((os.environ if env is None else env).get(name) or "off").strip().lower() in _ON


def required_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Arm B switch. Independent of the two SCU flags; refuses to combine with the closed optional experiment."""
    on = _flag(REQUIRED_ENV, env)
    if on and cu.semantic_generation_enabled(env):
        raise RuntimeError(f"{REQUIRED_ENV} and {cu.SEMANTIC_ENV} cannot both be on (one semantic prompt per request)")
    return on


def batched_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Arm C switch. Independent of the SCU flags. Off: no batched request can be built or sent."""
    return _flag(BATCHED_ENV, env)


def reservation(system_chars: int, user_chars: int, max_completion: int) -> int:
    """Scheduler pre-call estimate (pipeline/scheduler.estimate_tokens): ceil(prompt chars / 4) + completion cap."""
    return int(math.ceil(max(0, system_chars + user_chars) / 4.0)) + max(0, int(max_completion))


def _sha(data: bytes | str) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def _candidates_digest(candidates: list[Mapping[str, Any]]) -> str:
    return _sha(json.dumps(candidates, sort_keys=True, ensure_ascii=False, default=str))


# --------------------------------------------------------------------------- shared ENTRY grammar -> semantic-1
def _convert_entries(entries: list[Any], id_map: Mapping[str, str | None], text: str,
                     candidates_by_id: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """ENTRY list -> per-candidate declarations + a claim-understanding-semantic-1 response for the existing checks.

    ``id_map`` maps an entry id (model side) to a stored candidate id, or None when the id is known but not linkable.
    Every source_quote in the converted response is filled by code from the stored candidate, never by the model."""
    declared: dict[str, dict[str, Any]] = {}
    converted: list[dict[str, Any]] = []
    problems: dict[str, list[Any]] = {"unknown_ids": [], "unlinked_ids": [], "duplicate_ids": [],
                                      "alteration_attempts": [], "bad_entries": [], "ignored_fields": []}
    for index, raw in enumerate(entries):
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), (str, int)):
            problems["bad_entries"].append({"index": index, "reason": "entry is not an object with an id"})
            continue
        rid = str(raw["id"])
        if rid not in id_map:
            problems["unknown_ids"].append(rid)       # a new claim or a renumbered one: never added
            continue
        cid = id_map[rid]
        if cid is None:
            problems["unlinked_ids"].append(rid)
            continue
        if cid in declared:
            problems["duplicate_ids"].append(rid)     # first entry wins
            continue
        altered = sorted(set(raw) & _ALTERATION_KEYS)
        if altered:
            problems["alteration_attempts"].append({"id": rid, "fields": altered})
        extra = sorted(set(raw) - _ENTRY_KEYS - _ALTERATION_KEYS)
        if extra:
            problems["ignored_fields"].append({"id": rid, "fields": extra})
        if "not_processed" in raw:
            declared[cid] = {"form": "not_processed", "reason": str(raw.get("not_processed") or "")[:200]}
            continue
        subs = raw.get("subclaims")
        operator = raw.get("logical_operator")
        if subs == [] and operator == "atomic":
            declared[cid] = {"form": "atomic", "assertion_kind": raw.get("assertion_kind")}
            continue
        clean_subs = []
        for sub in subs if isinstance(subs, list) else []:
            if isinstance(sub, dict):
                bad = sorted(set(sub) & _ALTERATION_KEYS)
                if bad:
                    problems["alteration_attempts"].append({"id": rid, "fields": [f"subclaims.{k}" for k in bad]})
                clean_subs.append({k: v for k, v in sub.items() if k not in _ALTERATION_KEYS})
            else:
                clean_subs.append(sub)
        declared[cid] = {"form": "structured", "subclaims": len(clean_subs)}
        quote = " ".join(text[a:b] for a, b in candidates_by_id[cid].get("source_ranges") or []) or \
            str(candidates_by_id[cid].get("source_quote") or "")
        entry = {"candidate_id": cid, "source_quote": quote,
                 "logical_operator": operator if operator is not None else cu.UNKNOWN,
                 "assertion_kind": raw.get("assertion_kind", cu.UNKNOWN),
                 "subclaims": clean_subs if isinstance(subs, list) else subs}
        if isinstance(raw.get("attribution"), dict):
            entry["attribution"] = raw["attribution"]
        converted.append(entry)
    return {"declared": declared, "response": {"schema": cu.SEMANTIC_SCHEMA, "claims": converted}, "problems": problems}


def _coverage(result: Mapping[str, Any], candidates: list[Mapping[str, Any]], declared: Mapping[str, Mapping[str, Any]],
              over_limit: set[str] | frozenset[str] = frozenset()) -> dict[str, dict[str, Any]]:
    """Per stored candidate: what the model declared, what the deterministic analysis found, and the state."""
    by_cid: dict[str, Mapping[str, Any]] = {}
    merged_into: dict[str, str] = {}
    for c in result.get("claims") or []:
        kept = str(c["source"]["candidate_id"])
        by_cid[kept] = c
        for src in c.get("merged_provenance") or []:      # exact identity duplicate: understood as the kept claim
            dup = str((src or {}).get("candidate_id"))
            by_cid.setdefault(dup, c)
            merged_into[dup] = kept
    out: dict[str, dict[str, Any]] = {}
    for cand in candidates:
        cid = str(cand.get("id"))
        record = by_cid.get(cid)
        decl = declared.get(cid)
        row: dict[str, Any] = {"declared": (decl or {}).get("form"),
                               "deterministic_decomposition": record["decomposition_status"] if record else None,
                               "deterministic_grounding": record["grounding_status"] if record else None,
                               "semantic_status": record["semantic"]["status"] if record else None,
                               "subclaims": len(record["atomic_subclaims"]) if record else 0}
        if cid in over_limit:
            state = STATE_OVER_LIMIT
        elif decl is None:
            state = STATE_MISSING
        elif decl["form"] == "not_processed":
            state, row["reason"] = STATE_NOT_PROCESSED, decl.get("reason")
        elif decl["form"] == "atomic":
            open_ref = record is not None and record["grounding_status"] == "requires_context"
            compound = record is not None and record["decomposition_status"] == "possible_compound_not_decomposed"
            state = STATE_ATOMIC_DISPUTED if (record is None or open_ref or compound) else STATE_ATOMIC
            if state == STATE_ATOMIC_DISPUTED:
                row["dispute"] = [d for d, on in (("possible_compound_not_decomposed", compound),
                                                  ("requires_context", open_ref), ("no_deterministic_record", record is None)) if on]
        elif record is None or record["semantic"]["status"] != "validated":
            state = STATE_REJECTED
        else:
            flags = [f for f, on in (
                (record["decomposition_status"], record["decomposition_status"] not in _CLEAN_DECOMPOSITION),
                (record["grounding_status"], record["grounding_status"] not in _CLEAN_GROUNDING)) if on]
            state = STATE_FLAGGED if flags else STATE_VALIDATED
            if flags:
                row["flags"] = flags
                row["warnings"] = sorted({w["code"] for w in record["fidelity_warnings"]}
                                         | {w["code"] for sc in record["atomic_subclaims"] for w in sc["fidelity_warnings"]})
        if record is not None and record["semantic"]["errors"]:
            row["errors"] = list(record["semantic"]["errors"])
        if cid in merged_into:
            row["merged_into"] = merged_into[cid]
        row["state"] = state
        out[cid] = row
    return out


def _generation_summary(arm: str, contract: str, coverage: Mapping[str, Mapping[str, Any]], block_status: str,
                        problems: Mapping[str, Any] | None, deterministic_status: str, model_calls_added: int,
                        extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    states = [row["state"] for row in coverage.values()]
    counts = {s: states.count(s) for s in (STATE_VALIDATED, STATE_FLAGGED, STATE_ATOMIC, STATE_ATOMIC_DISPUTED, STATE_REJECTED,
                                           STATE_NOT_PROCESSED, STATE_MISSING, STATE_OVER_LIMIT)}
    generated = sum(1 for s in states if s in GENERATED_STATES)
    if block_status != "accepted":
        status = block_status                     # missing_required / truncated / malformed / oversized / request_failed
    elif states and generated == len(states):
        status = "complete"
    elif generated:
        status = "partial"
    else:
        status = "failed"
    return {"arm": arm, "contract": contract, "status": status, "block_status": block_status,
            "claims_total": len(states), "claims_generated": generated, "counts": counts,
            "unprocessed_ids": sorted((cid for cid, row in coverage.items() if row["state"] not in GENERATED_STATES),
                                      key=_id_key),
            "coverage": dict(coverage), "problems": dict(problems or {}),
            "deterministic_analysis_status": deterministic_status, "model_calls_added": model_calls_added,
            "self_report_used": False, "note": NOTE, **dict(extra or {})}


def _id_key(cid: str) -> tuple:
    digits = "".join(ch for ch in cid if ch.isdigit())
    return (int(digits) if digits else 0, cid)


# --------------------------------------------------------------------------- Arm A: the closed optional experiment
def summarize_optional(result: Mapping[str, Any] | None, candidates: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Arm A summary in the same terms, from an already stored understanding result. Makes no request."""
    result = result or {}
    sem = result.get("semantic_response") or {}
    declared = {str(c["source"]["candidate_id"]): {"form": "structured"} for c in result.get("claims") or []
                if c.get("semantic", {}).get("status") in {"validated", "rejected"}}
    status = sem.get("status")
    block_status = "accepted" if status in {"validated", "partial", "rejected"} else (
        "missing" if status in {None, "absent"} else str(status))
    coverage = _coverage(result, candidates, declared)
    return _generation_summary("A_optional_same_call", "claim-understanding-semantic-exp1 (optional appendix)", coverage,
                               block_status, None, str(result.get("status")), 0,
                               {"intake": sem.get("intake")})


# --------------------------------------------------------------------------- Arm B: required, same request
def required_addendum() -> str:
    return REQUIRED_PROMPT_ADDENDUM.read_text(encoding="utf-8")


def intake_required(block: Any, reply_claims: Any, *, attempt: str | None = None, outcome_status: str | None = None,
                    finish_reason: str | None = None, limits: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Classify the required block of ONE extraction reply. The reply's own claims are kept (id -> quote) so entries
    can later be linked to published candidates by quote position; the model never supplies a quote for linking."""
    limits = dict(REQUIRED_LIMITS, **(limits or {}))
    ids = {}
    for c in reply_claims if isinstance(reply_claims, list) else []:
        if isinstance(c, dict) and c.get("id") is not None and str(c["id"]) not in ids:
            ids[str(c["id"])] = str(c.get("source_quote") or "")
    row: dict[str, Any] = {"attempt": attempt, "status": "accepted", "reason": None, "chars": None,
                           "reply_claim_ids": list(ids)}
    if outcome_status == "output_truncated" or finish_reason == "length":
        row.update(status="truncated", reason="reply truncated (finish_reason=length); the extraction refuses it and "
                                              "nothing from it is used")
        return row
    if block is None:
        row.update(status="missing_required", reason="the reply has no claim_understanding block although it is required")
        return row
    try:
        size = len(json.dumps(block, ensure_ascii=False))
    except (TypeError, ValueError):
        row.update(status="malformed", reason="block is not JSON-serialisable")
        return row
    row["chars"] = size
    if not isinstance(block, dict) or block.get("schema") != REQUIRED_SCHEMA or not isinstance(block.get("claims"), list):
        row.update(status="malformed", reason=f"block must be an object with schema={REQUIRED_SCHEMA!r} and a claims list")
        return row
    if size > limits["max_chars"]:
        row.update(status="oversized", reason=f"{size} characters over {limits['max_chars']}; set aside whole")
        return row
    row["entries"] = block["claims"]
    row["reply_quotes"] = ids
    return row


def _link_reply_ids(text: str, reply_quotes: Mapping[str, str], candidates: list[Mapping[str, Any]]) -> dict[str, str | None]:
    """reply claim id -> stored candidate id whose source range equals the unique position of that reply's quote."""
    by_range = {}
    for c in candidates:
        ranges = [list(r) for r in c.get("source_ranges") or []]
        if len(ranges) == 1:
            by_range[tuple(ranges[0])] = str(c.get("id"))
    out: dict[str, str | None] = {}
    for rid, quote in reply_quotes.items():
        hits = extract_claims.find_quote_ranges(text, quote) if quote.strip() else []
        out[rid] = by_range.get(tuple(hits[0])) if len(hits) == 1 else None
    return out


def understand_required(text: str, candidates: list[Mapping[str, Any]], intake: list[Mapping[str, Any]], *,
                        document: dict | None = None, locate: Callable | None = None) -> dict[str, Any]:
    """Arm B assembly. Candidates are only read. The first linked entry for a candidate wins (initial before repair)."""
    before = _candidates_digest(list(candidates))
    by_id = {str(c.get("id")): c for c in candidates}
    declared: dict[str, dict[str, Any]] = {}
    responses: list[dict[str, Any]] = []
    problems: dict[str, list[Any]] = {}
    for row in intake:
        if row.get("status") != "accepted":
            continue
        id_map = _link_reply_ids(text, row.get("reply_quotes") or {}, list(candidates))
        conv = _convert_entries(row.get("entries") or [], id_map, text, by_id)
        for cid, decl in conv["declared"].items():
            if cid not in declared:
                declared[cid] = decl
        known = {e["candidate_id"] for r in responses for e in r["claims"]}
        responses.append({"claims": [e for e in conv["response"]["claims"] if e["candidate_id"] not in known]})
        for key, values in conv["problems"].items():
            problems.setdefault(key, []).extend({"attempt": row.get("attempt"), "item": v} for v in values)
        missing_entries = [rid for rid in row.get("reply_claim_ids") or []
                           if rid not in {str(e.get("id")) for e in row.get("entries") or [] if isinstance(e, dict)}]
        if missing_entries:
            problems.setdefault("reply_claims_without_entry", []).append({"attempt": row.get("attempt"),
                                                                          "ids": missing_entries})
    semantic_response = ({"schema": cu.SEMANTIC_SCHEMA, "claims": [e for r in responses for e in r["claims"]]}
                         if any(r.get("status") == "accepted" for r in intake) else None)
    result = cu.understand_candidates(text, list(candidates), semantic_response=semantic_response, document=document,
                                      locate=locate, semantic_requested=True)
    rows = [{k: v for k, v in r.items() if k not in {"entries", "reply_quotes"}} for r in intake]
    result["semantic_response"]["intake"] = rows
    accepted = any(r.get("status") == "accepted" for r in intake)
    block_status = "accepted" if accepted else (next((r["status"] for r in reversed(intake)), "missing_required"))
    coverage = _coverage(result, list(candidates), declared)
    result["semantic_generation"] = _generation_summary(
        "B_required_same_call", REQUIRED_PROMPT_VERSION, coverage, block_status, problems, result["status"], 0,
        {"intake": rows})
    if _candidates_digest(list(candidates)) != before:     # defensive: nothing here may write to a candidate
        raise RuntimeError("validated extraction candidates changed during understanding")
    return result


# --------------------------------------------------------------------------- Arm C: independent, batched
def batched_prompt() -> str:
    return BATCHED_PROMPT.read_text(encoding="utf-8")


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def batched_input(text: str, candidates: list[Mapping[str, Any]], *,
                  limits: Mapping[str, int] | None = None) -> dict[str, Any]:
    """The one batched request's payload: fixed claims (id, exact quote, normalized claim) plus the article passages
    around them (sentence windows, merged, exact slices). No offsets are sent. Claims over the batch limit, or whose
    context would not fit, are listed in ``not_sent`` and are never sent in a second request."""
    limits = dict(BATCHED_LIMITS, **(limits or {}))
    spans = extract_claims.sentence_spans(text)
    sent, not_sent, windows = [], [], {}
    for c in candidates:
        cid = str(c.get("id"))
        ranges = [list(r) for r in c.get("source_ranges") or []]
        if not ranges or len(sent) >= limits["max_claims"]:
            not_sent.append({"id": cid, "reason": "no source range" if not ranges else "over batch limit"})
            continue
        a, b = ranges[0][0], ranges[-1][1]
        idx = [i for i, (x, y) in enumerate(spans) if x < b and a < y]
        if idx:
            lo = spans[max(0, idx[0] - limits["context_sentences_before"])][0]
            hi = spans[min(len(spans) - 1, idx[-1] + limits["context_sentences_after"])][1]
        else:
            lo, hi = a, b
        windows[cid] = (lo, hi)
        sent.append(c)
    while True:
        passages = _merge(list(windows.values()))
        if sum(b - a for a, b in passages) <= limits["max_context_chars"] or not sent:
            break
        dropped = sent.pop()                         # keep the batch inside the context budget; never a 2nd request
        windows.pop(str(dropped.get("id")))
        not_sent.append({"id": str(dropped.get("id")), "reason": "context over batch limit"})
    pid = {span: f"P{i + 1}" for i, span in enumerate(passages)}
    claims = []
    for c in sent:
        cid = str(c.get("id"))
        lo, hi = windows[cid]
        ctx = [pid[p] for p in passages if p[0] <= lo and hi <= p[1]]
        claims.append({"id": cid, "source_quote": " ".join(text[a:b] for a, b in c["source_ranges"]),
                       "normalized_claim": str(c.get("normalized_claim") or ""), "context_ids": ctx})
    return {"claims": claims, "context": [{"id": pid[p], "text": text[p[0]:p[1]]} for p in passages],
            "not_sent": not_sent}


def batched_user(payload: Mapping[str, Any]) -> str:
    import injection
    return injection.wrap_user({"claims": payload["claims"], "context": payload["context"]}, kind="claims")


def parse_batched(raw: Any) -> tuple[Any, str | None]:
    """The batched reply's object (or None) and an error. Takes the last complete object with the batched schema."""
    if not isinstance(raw, str):
        return None, "reply has no text content"
    decoder = json.JSONDecoder()
    found = None
    i = 0
    while i < len(raw):
        if raw[i] != "{":
            i += 1
            continue
        try:
            value, end = decoder.raw_decode(raw[i:])
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(value, dict) and value.get("schema") == BATCHED_SCHEMA:
            found = value
        i += max(end, 1)
    return (found, None) if found is not None else (None, f"no complete JSON object with schema={BATCHED_SCHEMA!r}")


def intake_batched(outcome: Mapping[str, Any] | None, limits: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Classify the one batched reply: request_failed / truncated / missing / malformed / oversized / accepted."""
    limits = dict(BATCHED_LIMITS, **(limits or {}))
    outcome = outcome or {}
    row: dict[str, Any] = {"status": "accepted", "reason": None, "chars": None,
                           "finish_reason": outcome.get("finish_reason")}
    if outcome.get("status") == "request_failed":
        row.update(status="request_failed", reason=str(outcome.get("error") or "request failed"))
        return row
    if outcome.get("finish_reason") == "length":
        row.update(status="truncated", reason="reply truncated (finish_reason=length); nothing from it is used")
        return row
    if outcome.get("content_source", "content") != "content":
        row.update(status="missing", reason="reply has no answer content; reasoning text is never used")
        return row
    block, error = parse_batched(outcome.get("content"))
    if block is None:
        row.update(status="malformed" if str(outcome.get("content") or "").strip() else "missing", reason=error)
        return row
    row["chars"] = len(json.dumps(block, ensure_ascii=False))
    if not isinstance(block.get("claims"), list):
        row.update(status="malformed", reason="block has no claims list")
        return row
    if row["chars"] > limits["max_chars"]:
        row.update(status="oversized", reason=f"{row['chars']} characters over {limits['max_chars']}; set aside whole")
        return row
    row["entries"] = block["claims"]
    return row


def understand_batched(text: str, candidates: list[Mapping[str, Any]], payload: Mapping[str, Any],
                       outcome: Mapping[str, Any] | None, *, document: dict | None = None,
                       locate: Callable | None = None) -> dict[str, Any]:
    """Arm C assembly from the one batched reply. Candidates are only read; the deterministic understanding of every
    candidate is always produced. Entry ids must be the sent ids; anything else is reported and ignored."""
    before = _candidates_digest(list(candidates))
    by_id = {str(c.get("id")): c for c in candidates}
    sent_ids = [c["id"] for c in payload["claims"]]
    row = intake_batched(outcome)
    id_map: dict[str, str | None] = {cid: cid for cid in sent_ids}
    id_map.update({str(n["id"]): None for n in payload.get("not_sent") or [] if str(n["id"]) not in id_map})
    conv = (_convert_entries(row["entries"], id_map, text, by_id) if row["status"] == "accepted"
            else {"declared": {}, "response": None, "problems": {}})
    problems = dict(conv["problems"])
    if row["status"] == "accepted":
        problems["sent_ids_without_entry"] = [cid for cid in sent_ids if cid not in conv["declared"]]
        returned = [str(e.get("id")) for e in row["entries"] if isinstance(e, dict)]
        if [i for i in returned if i in sent_ids] != [i for i in sent_ids if i in returned]:
            problems["order_differs"] = True
    result = cu.understand_candidates(text, list(candidates), semantic_response=conv["response"], document=document,
                                      locate=locate, semantic_requested=True)
    calls = 0 if outcome is None else 1
    result["semantic_response"]["model_calls_added"] = calls
    over = {str(n["id"]) for n in payload.get("not_sent") or []}
    coverage = _coverage(result, list(candidates), conv["declared"], over)
    result["semantic_generation"] = _generation_summary(
        "C_batched_independent", BATCHED_PROMPT_VERSION, coverage, row["status"], problems, result["status"],
        calls, {"intake": {k: v for k, v in row.items() if k != "entries"}, "batch": {
            "sent": len(sent_ids), "not_sent": list(payload.get("not_sent") or []),
            "context_passages": len(payload.get("context") or []),
            "context_chars": sum(len(p["text"]) for p in payload.get("context") or [])}})
    result["prompt_version"] = BATCHED_PROMPT_VERSION
    if _candidates_digest(list(candidates)) != before:
        raise RuntimeError("validated extraction candidates changed during understanding")
    return result
