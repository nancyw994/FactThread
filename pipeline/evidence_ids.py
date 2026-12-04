"""Evidence-ID citation protocol (``evidence-id-1``). EXPERIMENTAL, isolated, not used by production.

Why: the shipped judge must copy ``source_id``, ``quote``, ``start`` and ``end`` back from ``supplied_spans``, and
code then checks ``body[start:end] == quote``. Factual reasoning and citation transcription are one model output, so
a correct verdict can be lost to a transcription slip (Phase 0.5: 7/158 verbatim quotes rejected only for offsets,
7/7 pre-gate verdict equal to gold). Here the two are separated:

1. ``build_spans``      every evidence span the pipeline already selected (the same ``row["passages"]`` the shipped
                        judge sees, or the full document for an omission row) gets an immutable ID
                        ``ev_<16 hex>`` = sha256(version, source_id, content_sha256, start, end). The span keeps its
                        source URL, original text, offsets and document hash. A span whose text is not the exact slice
                        of its page body, or whose page hash disagrees with the body, gets no ID (fail closed).
2. ``model_packet``     the model sees ``evidence_id``, ``source_id`` and the text. Offsets are not sent.
3. ``parse_reply``      the model answers with ``evidence_ids`` (or ``evidence_refs: [{"evidence_id": ...}]``).
4. ``reconstruct``      quote, start, end, url and hash are copied from the stored span, never from the model.
                        Unknown IDs, malformed references, a reply that also carries its own quote/offsets that
                        differ from the stored span (fabricated evidence), no citation, or a verdict outside the
                        three-class taxonomy are rejected. Nothing is repaired or guessed.
5. ``judge_with_ids``   offline adapter around the shipped judge post-processing: same packet scope rules
                        (``judge_evidence._llm_packet``), same exact-slice gate (``judge_evidence._finish`` ->
                        ``validate_refs``), same attribution/omission checks (``_attach_llm_checks``), one repair call
                        at most (``judge_evidence.MAX_REPAIRS``). ``complete`` must be injected; this module never
                        binds the live LLM client, so it cannot make a model call on its own.
6. ``audit``            the reconstructed refs still go through citation audit layer 1 (``citation_audit.layer1``)
                        and layer 2 (``citation_audit.audit``) unchanged.

Isolation: no shipped module imports this file, there is no environment flag, and ``verdicts.assess``, the claim
card, ``search_evidence`` and ``config/prompts/judge_evidence.md`` are unchanged. Turning it on for real judge calls
needs Nancy's approval (it is a judge prompt change; see ``PROMPT_DELTA``).
(Since the 2026-11-30 integration ``acquire_url`` calls ``judge_with_ids`` when the adaptive-reading flag is on.)

P4 experiment: ``FACTTHREAD_CITATION_PROMPT_EXPERIMENT`` (default off, read only in ``system_prompt``) appends the
``P4_DELTA`` citation/verdict rules to this experimental prompt. Off: the prompt is byte-identical to before.

Granularity trade-off: an ID cites a whole supplied span (a selected paragraph), never a sub-sentence. That removes
offset errors by construction but cannot point at one sentence inside a long passage.

The ``evidence_ids`` field of ``verdicts.assess`` output is a different thing (the cited ``source_id`` list).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Callable, Iterable, Mapping

import acquire_evidence
import citation_audit
import judge_evidence

VERSION = "evidence-id-1"
ID_PATTERN = re.compile(r"^ev_[0-9a-f]{16}$")
VERDICTS = judge_evidence.VERDICTS
_MODEL_TEXT_FIELDS = ("quote", "start", "end", "url", "source_id")

# Proposed judge prompt delta, applied in memory to the shipped prompt by ``system_prompt()``. The shipped file is not
# edited. Every ``old`` string must occur exactly once in the shipped prompt or ``system_prompt`` raises, so a later
# edit to the shipped prompt cannot silently drift from this experiment.
PROMPT_DELTA: tuple[tuple[str, str], ...] = (
    ("Prompt version: judge-evidence-v2.", "Prompt version: judge-evidence-ids-1 (experimental)."),
    ("Cite a supplied span.", "Cite a supplied evidence_id."),
    (
        '"evidence_refs":[{"source_id":"...","quote":"...","start":0,"end":0}]',
        '"evidence_ids":["ev_..."]',
    ),
    (
        "Every evidence_refs item must be copied from supplied_spans. Keep source_id, quote, start, and end unchanged.",
        "Cite evidence only by the evidence_id values listed in evidence. Do not write quotes or character offsets; "
        "code attaches the exact text of each cited evidence_id. An evidence_id that is not listed is rejected.",
    ),
    ("If a supplied span or source has", "If an evidence item or source has"),
)


# P4 citation-prompt experiment (``citation-prompt-p4-1``; Nancy 2026-11-30: implementation prepared, default OFF,
# no model call made). Its own flag, read only here, i.e. only on the Evidence-ID path (adaptive-reading flag
# on); with the flag off ``system_prompt()`` is byte-identical to before. Applied after ``PROMPT_DELTA`` with the same
# exactly-once rule; the shipped prompt file and the reply format (JSON keys, parsing) are unchanged. Its behavioural
# effect may only be measured in a separately approved, pre-registered run (never on v5).
P4_ENV = "FACTTHREAD_CITATION_PROMPT_EXPERIMENT"
P4_VERSION = "citation-prompt-p4-1"
P4_RULES = (
    "Verdict and citation rules (" + P4_VERSION + "):\n"
    "- Supported requires sufficient evidence for all material subclaims.\n"
    "- Refuted requires explicit contradictory evidence against at least one material subclaim.\n"
    "- Missing supporting evidence does not constitute contradictory evidence. A subclaim that the evidence does not "
    "address is unverified, not contradicted; evidence that an event happened at one time does not show that it did not "
    "also happen at another time.\n"
    "- Respect entity, temporal, numerical, attribution and comparison scope. A record or superlative qualified by "
    "\"since\" a date or event, \"in decades\", or \"one of the\" does not establish an all-time or unqualified claim.\n"
    "- Do not claim that evidence establishes information absent from the cited material. In the explanation, state "
    "only what the cited evidence items actually say.\n"
    "- Select relevant, concise evidence without unnecessary boilerplate. For refuted, cite the evidence item that "
    "contains the contradicting statement. For supported, cite evidence items that together cover every material "
    "subclaim. Do not cite items that are only navigation, reference lists or page metadata.\n"
    "- Distinguish verified, contradicted and unverified subclaims: in the explanation, list each material subclaim "
    "as verified, contradicted or unverified, with the evidence_id that decides it."
)
P4_DELTA: tuple[tuple[str, str], ...] = (
    ("Prompt version: judge-evidence-ids-1 (experimental).",
     "Prompt version: judge-evidence-ids-1 + " + P4_VERSION + " (experimental)."),
    ("\nReturn only JSON:\n", "\n" + P4_RULES + "\n\nReturn only JSON:\n"),
)


# Verification-units extension (``verification-units-1``, Nancy t201u: implementation prepared, default OFF, no model
# call made). Its own flag, read only in ``system_prompt``; off: the prompt is byte-identical to before. It asks the SAME
# Evidence-ID judge call to return material verification units with per-unit relations and evidence IDs; the units are
# parsed and validated by ``evidence_reasoning`` (experimental), never by the shipped path.
UNITS_ENV = "FACTTHREAD_EVIDENCE_UNITS"
UNITS_VERSION = "verification-units-1"
UNITS_RULES = (
    "Verification units (" + UNITS_VERSION + "):\n"
    "- Split the ORIGINAL claim into its material verification units: every assertion, qualifier, number, date, scope "
    "limit, attribution and comparison that must hold for the whole claim to be true. Together the units must cover the "
    "complete claim. Do not drop, narrow or generalise any part, and do not add assertions the claim does not make.\n"
    "- For each unit give relation supported, contradicted or unverified, and the evidence_id values that decide it. A "
    "unit without deciding evidence is unverified with an empty evidence_ids list. Missing evidence is unverified, not "
    "contradicted.\n"
    "- For an attributed statement, keep the attribution unit (who said it) separate from the underlying factual unit "
    "(whether it is true). An original document can establish the attribution unit without establishing the underlying "
    "fact.\n"
    "- The verdict must agree with the units: supported only if every material unit is supported; refuted only if at "
    "least one material unit is contradicted."
)
UNITS_DELTA: tuple[tuple[str, str], ...] = (
    ("\nReturn only JSON:\n", "\n" + UNITS_RULES + "\n\nReturn only JSON:\n"),
    ('"evidence_ids":["ev_..."],"limitations":["..."]}',
     '"evidence_ids":["ev_..."],"limitations":["..."],"verification_units":[{"id":"U1","text":"...","material":true,'
     '"relation":"supported|contradicted|unverified","evidence_ids":["ev_..."]}]}'),
)


def units_enabled(env: Mapping[str, str] | None = None) -> bool:
    import recovery

    return recovery._flag(UNITS_ENV, env)


def p4_enabled(env: Mapping[str, str] | None = None) -> bool:
    import recovery

    return recovery._flag(P4_ENV, env)


class EvidenceIdError(ValueError):
    """A span or reference that cannot be trusted. Raised only for programming errors; replies are reported."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def span_id(source_id: str, content_sha256: str, start: int, end: int) -> str:
    """Immutable: a function of the document (source_id + body hash) and the offsets only."""
    if not isinstance(source_id, str) or not source_id or not isinstance(content_sha256, str) or not content_sha256:
        raise EvidenceIdError("span_id needs a source_id and a content_sha256")
    if not _offset(start) or not _offset(end) or end < start:
        raise EvidenceIdError("span_id needs integer offsets with 0 <= start <= end")
    raw = f"{VERSION}\x1f{source_id}\x1f{content_sha256}\x1f{start}\x1f{end}"
    return "ev_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _offset(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def build_spans(
    spans: Iterable[Mapping[str, Any]],
    bodies: Mapping[str, str],
    *,
    pages: Iterable[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(accepted spans with IDs, rejected spans with a code). ``bodies`` is source_id -> page body (the shipped
    judge's mapping). ``pages`` (optional) supplies url / content_sha256 / title per source_id; a page whose stored
    hash differs from sha256(body) rejects all of its spans. Duplicates collapse to one ID, first order kept."""
    meta = {str(p.get("source_id")): p for p in pages or [] if isinstance(p, Mapping) and p.get("source_id")}
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, span in enumerate(spans):
        if not isinstance(span, Mapping):
            rejected.append({"index": index, "code": "not_a_span"})
            continue
        sid = span.get("source_id")
        body = bodies.get(sid) if isinstance(sid, str) else None
        quote, start, end = span.get("quote"), span.get("start"), span.get("end")
        if body is None:
            rejected.append({"index": index, "code": "unknown_source", "source_id": sid})
            continue
        if not (_offset(start) and _offset(end)) or not acquire_evidence.quote_matches(body, quote, start, end) or not str(quote).strip():
            rejected.append({"index": index, "code": "not_an_exact_slice", "source_id": sid})
            continue
        digest = sha256_text(body)
        page = meta.get(sid) or {}
        stored = page.get("content_sha256")
        if stored and stored != digest:
            rejected.append({"index": index, "code": "document_hash_mismatch", "source_id": sid})
            continue
        eid = span_id(sid, digest, start, end)
        if eid in seen:
            continue
        seen.add(eid)
        item: dict[str, Any] = {
            "evidence_id": eid,
            "source_id": sid,
            "url": span.get("url") or page.get("final_url") or page.get("original_url"),
            "content_sha256": digest,
            "start": start,
            "end": end,
            "quote": quote,
            "id_version": VERSION,
        }
        for key in ("source_role", "independent", "full_document"):
            if key in span:
                item[key] = span[key]
        accepted.append(item)
    return accepted, rejected


def model_packet(packet: Mapping[str, Any], spans: list[dict[str, Any]]) -> dict[str, Any]:
    """The shipped packet with ``supplied_spans`` replaced by ``evidence`` (id, source, text; no offsets)."""
    out = {key: value for key, value in packet.items() if key != "supplied_spans"}
    evidence = []
    for span in spans:
        item = {"evidence_id": span["evidence_id"], "source_id": span["source_id"], "text": span["quote"]}
        for key in ("source_role", "full_document"):
            if key in span:
                item[key] = span[key]
        evidence.append(item)
    out["evidence"] = evidence
    out["citation_protocol"] = VERSION
    return out


def system_prompt(shipped: str | None = None, *, env: Mapping[str, str] | None = None) -> str:
    """Shipped prompt + ``PROMPT_DELTA``; + ``P4_DELTA`` only when ``FACTTHREAD_CITATION_PROMPT_EXPERIMENT`` is on;
    + ``UNITS_DELTA`` only when ``FACTTHREAD_EVIDENCE_UNITS`` is on."""
    text = judge_evidence.JUDGE_PROMPT.read_text(encoding="utf-8") if shipped is None else shipped
    for old, new in PROMPT_DELTA + (P4_DELTA if p4_enabled(env) else ()) + (UNITS_DELTA if units_enabled(env) else ()):
        if text.count(old) != 1:
            raise EvidenceIdError(f"shipped judge prompt changed; delta target not found exactly once: {old[:60]!r}")
        text = text.replace(old, new)
    return text


def parse_reply(raw: str) -> dict[str, Any]:
    """Model JSON -> decision. Citations stay as raw items for ``reconstruct``; nothing is trusted yet."""
    parsed = judge_evidence._parse_object(raw)
    cited: list[Any] = []
    if "evidence_ids" in parsed:
        value = parsed.get("evidence_ids")
        cited.extend(value if isinstance(value, list) else [value])
    if "evidence_refs" in parsed:
        value = parsed.get("evidence_refs")
        cited.extend(value if isinstance(value, list) else [value])
    limits = parsed.get("limitations") or []
    if isinstance(limits, str):
        limits = [limits]
    verdict = parsed.get("verdict")
    explanation = parsed.get("explanation")
    return {
        "verdict": verdict if isinstance(verdict, str) else "",
        "explanation": str(explanation) if explanation else "",
        "limitations": [str(item) for item in limits if item],
        "cited": cited,
        "model_attribution_check": parsed.get("attribution_check"),
        "model_content_check": parsed.get("content_check"),
        "parsed": bool(parsed),
    }


def reconstruct(cited: list[Any], spans: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Deterministic citations from IDs. Returns (refs, failures); any failure means the reply is not accepted."""
    by_id = {span["evidence_id"]: span for span in spans}
    refs: list[dict[str, Any]] = []
    failures: list[str] = []
    used: set[str] = set()
    if not cited:
        return [], ["no evidence_id was cited"]
    for index, item in enumerate(cited):
        model_fields: dict[str, Any] = {}
        if isinstance(item, str):
            eid = item
        elif isinstance(item, dict):
            eid = item.get("evidence_id")
            model_fields = {key: item[key] for key in _MODEL_TEXT_FIELDS if key in item}
        else:
            failures.append(f"reference {index} is not an evidence_id")
            continue
        if not isinstance(eid, str) or not eid:
            failures.append(f"reference {index} has no evidence_id")
            continue
        if not ID_PATTERN.match(eid):
            failures.append(f"reference {index} evidence_id {eid[:40]!r} is malformed")
            continue
        span = by_id.get(eid)
        if span is None:
            failures.append(f"evidence_id {eid} is not in the supplied evidence")
            continue
        for key, value in model_fields.items():
            stored = span.get(key)
            if key == "url":
                if citation_audit.url_key(value) != citation_audit.url_key(stored):
                    failures.append(f"evidence_id {eid} was cited with another url")
            elif value != stored:
                failures.append(f"evidence_id {eid} was cited with a {key} that is not the stored span")
        if eid in used:
            continue
        used.add(eid)
        ref = {
            "source_id": span["source_id"],
            "quote": span["quote"],
            "start": span["start"],
            "end": span["end"],
            "evidence_id": eid,
            "content_sha256": span["content_sha256"],
        }
        if span.get("url"):
            ref["url"] = span["url"]
        for key in ("source_role", "independent", "full_document"):
            if key in span:
                ref[key] = span[key]
        refs.append(ref)
    return (refs if not failures else []), failures


def verify_refs(refs: list[dict[str, Any]], bodies: Mapping[str, str]) -> list[str]:
    """Re-check reconstructed refs against the page text and hash (independent of the packet)."""
    failures = judge_evidence.validate_refs(refs, dict(bodies))
    for ref in refs:
        body = bodies.get(ref.get("source_id"))
        if body is not None and ref.get("content_sha256") and sha256_text(body) != ref["content_sha256"]:
            failures.append(f"source {ref.get('source_id')!r} body hash changed since the span was built")
        expected = span_id(str(ref.get("source_id")), str(ref.get("content_sha256")), ref["start"], ref["end"]) if (
            ref.get("source_id") and ref.get("content_sha256") and _offset(ref.get("start")) and _offset(ref.get("end"))
            and ref["end"] >= ref["start"]
        ) else None
        if expected != ref.get("evidence_id"):
            failures.append(f"evidence_id {ref.get('evidence_id')!r} does not match its span")
    return failures


def check_reply(raw: str, spans: list[dict[str, Any]], bodies: Mapping[str, str]) -> tuple[dict[str, Any], list[str]]:
    """parse -> reconstruct -> verify. The decision has shipped-judge shape (``evidence_refs``)."""
    parsed = parse_reply(raw)
    refs, failures = reconstruct(parsed["cited"], spans)
    if not failures:
        failures = verify_refs(refs, bodies)
    if parsed["verdict"] not in VERDICTS:
        failures.append("verdict must be supported, refuted, or insufficient_evidence")
    decision = judge_evidence._decision(parsed["verdict"], parsed["explanation"], refs if not failures else [], parsed["limitations"])
    decision["model_attribution_check"] = parsed["model_attribution_check"]
    decision["model_content_check"] = parsed["model_content_check"]
    return decision, failures


def judge_with_ids(
    row: dict[str, Any],
    bodies: dict[str, str],
    *,
    complete: Callable[[str, str], str],
    pages: Iterable[Mapping[str, Any]] | None = None,
    context_limit: int = judge_evidence.EVIDENCE_CHAR_LIMIT,
    max_repairs: int = judge_evidence.MAX_REPAIRS,
) -> dict[str, Any]:
    """Judge one ready row with the Evidence-ID protocol. ``complete(system, user) -> str`` is REQUIRED (a fixture
    in tests). Rows the shipped judge would not send (not ready, no span, too long, excerpt omission) are handed to
    the shipped code path unchanged with no model call. A reply that never validates is an operational failure
    (``validation_failed``, unpublished), not insufficient evidence."""
    if not callable(complete):
        raise EvidenceIdError("judge_with_ids needs an injected complete(system, user); it never binds a live model")
    if row.get("status") != "ready":
        return judge_evidence.judge_one(row, bodies, judge="fixed_rules")  # not ready -> shipped unpublished path
    packet, scope, blocked = judge_evidence._llm_packet(row, bodies, context_limit)
    if blocked:
        # Same outcome as the shipped LLM judge for these cases; it returns before any model call.
        def _refuse(_system: str, _user: str) -> str:
            raise EvidenceIdError("blocked rows never reach the model")

        return judge_evidence._judge_llm(row, bodies, _refuse, context_limit, None)
    spans, rejected = build_spans(packet.get("supplied_spans") or [], bodies, pages=pages)
    protocol = {"version": VERSION, "spans": len(spans), "rejected_spans": rejected}
    if rejected or not spans:
        judged = judge_evidence._unpublished(
            row,
            validation_status="validation_failed",
            limitations=["A supplied evidence span is not an exact slice of its stored source, so the model was not called."],
            failures=[f"span {item.get('index')}: {item['code']}" for item in rejected] or ["no evidence span"],
        )
        judged["citation_protocol"] = protocol
        return judged
    import injection

    system = system_prompt()
    user = injection.wrap_user(model_packet(packet, spans), kind="evidence")
    requests: list[dict[str, Any]] = []
    prompt = user
    decision: dict[str, Any] = {}
    failures: list[str] = ["not asked"]
    for attempt in range(max_repairs + 1):
        purpose = "initial" if attempt == 0 else "repair"
        started = time.perf_counter()
        import cancellation

        with cancellation.labels(purpose=purpose):   # accounting label only: the scheduler ledger records initial/repair
            raw = complete(system, prompt)
        elapsed = round(time.perf_counter() - started, 3)
        decision, failures = check_reply(raw, spans, bodies)
        requests.append({"purpose": purpose, "raw_reply": raw, "validation_errors": list(failures), "elapsed_s": elapsed})
        if not failures:
            break
        prompt = (
            user
            + "\n\nThe previous reply was not accepted: "
            + "; ".join(failures)
            + ". Return JSON again. Cite only evidence_id values listed in evidence."
        )
    if failures:
        judged = judge_evidence._unpublished(
            row,
            validation_status="validation_failed",
            limitations=["The cited evidence IDs could not be resolved to supplied evidence, so no verdict is published."],
            failures=failures,
        )
    else:
        judged = judge_evidence._finish(row, bodies, decision)  # shipped exact-slice gate on reconstructed refs
        judged["check_scope"] = scope
        judged["document_scope"] = judge_evidence._scope_statement(scope)
        judge_evidence._attach_llm_checks(judged, row, decision, packet.get("supplied_spans") or [])
        judged["limitations"] = judge_evidence._consistent_limits(judged.get("limitations") or [], scope)
    judged["judge_requests"] = requests
    judged["citation_protocol"] = protocol
    return judged


def audit(record: dict[str, Any], bodies_by_sha: Mapping[str, str] | None = None, *, claim: str | None = None) -> dict[str, Any]:
    """Layer 1 and layer 2 of the shipped citation audit, unchanged, on a record carrying reconstructed refs."""
    text = claim if claim is not None else str(record.get("normalized_claim") or record.get("claim") or "")
    return {
        "layer1": citation_audit.layer1(record, bodies_by_sha),
        "layer2": citation_audit.audit(text, record.get("verdict"), list(record.get("evidence_refs") or [])),
    }


def packet_digest(spans: list[dict[str, Any]]) -> str:
    """Stable fingerprint of a packet (ordered IDs), for replay logs."""
    return sha256_text(json.dumps([span["evidence_id"] for span in spans]))
