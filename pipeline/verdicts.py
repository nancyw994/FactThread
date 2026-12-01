"""Verdict taxonomy and the explicit decision rules (spec section 7).

Two separate axes, never mixed:

* ``label``          what the evidence says about the claim (8 values below)
* ``workflow_state`` where the run is (not_started / running / pending /
                     completed / failed / skipped)

``assess`` is a pure, deterministic function from a saved pipeline record (and
optionally the extraction candidate) to an *assessment*. It makes no model
call and invents nothing: it can only re-express what the judge already
returned, gate it with the citation audit, or refuse to publish a label.

Labels the current judge can lead to (``EMITTED``): supported, refuted,
insufficient_evidence, disputed (only from a judge that returns
``conflicting_evidence``, as ``assess_given`` does), not_verifiable (from the
extraction's fact type, never from the judge).

``RESERVED`` labels (partially_supported, misleading, outdated) are part of the
taxonomy and are accepted when a judge returns them *and* the citation audit
passed, but nothing in this repo produces them yet and no heuristic here
fabricates them. They need a judge prompt change that is evaluated first.

Rules, applied in order (ids are stored in the assessment):

R0  The judge has not completed (not run, running, rate-limited, failed) ->
    no label; the workflow state says why. A rate limit is not a verdict.
R1  Extraction fact type is opinion / prediction / intention and no completed
    judgment exists -> ``not_verifiable``, workflow ``skipped``.
R2  Citation audit failed -> ``insufficient_evidence`` / ``citation_audit_failed``
    (downgrade, never publish the model's label), audit ``failed``. Failed means
    either the stored ``citation_passed`` is False, or the independent layer-1
    re-audit (``citation_audit.layer1``, run for *every* verdict type of a completed
    record that has a fetch log) finds a cited source that is not part of the run,
    a cited URL that is not that source's URL or was never read in the run, bad
    offsets, or a quote that is not an exact slice of the page (or of the stored
    passage when the page text is not at hand). Quotes are never repaired.
R3  The judge reported ``sufficient_evidence_found`` False but returned supported
    or refuted -> ``insufficient_evidence`` (direct, sufficient evidence is the
    precondition for supported/refuted).
R4  Judge label ``supported`` / ``refuted`` / ``insufficient_evidence`` ->
    same label.
R5  Judge label ``conflicting_evidence`` -> ``disputed`` (mixed credible
    evidence).
R6  Judge label in RESERVED (partially_supported / misleading / outdated) ->
    that label, only if the citation audit passed.
R7  Anything else -> no label (``failed``), never a guess.
R8  The judge never ran because the search finished and found no source
    (``source_not_found``) -> ``insufficient_evidence`` / ``no_source_found``,
    workflow ``completed``. A search that worked and found nothing is a finding
    about retrieval, not about the claim; the card keeps that distinction.
R9  The judge never ran because retrieval *failed* (search unavailable, or every
    selected page failed to read) -> no label, workflow ``failed``, reason
    ``retrieval_failed``. A failed search is not evidence of anything and is
    never turned into a label; retry later.
R10 Citation audit layer 2 (``citation_audit``, lexical anchors, no model) flagged
    the cited text of a supported / refuted / disputed judgement *and* the mode
    is ``enforce`` -> ``insufficient_evidence`` / ``citation_entailment_flagged``.
    In mode ``flag`` the result is attached as ``audit_l2`` and the label is
    unchanged; in mode ``off`` (default) it is not computed (``audit_l2.status``
    ``not_run``). Applied after R2/R3, before R4-R6.
R11 (default off; ``FACTTHREAD_NO_RELEVANT_PASSAGE``, version ``no-relevant-passage-1``; E1 arm B, ADR M1)
    The judge never ran because pages *were read* but no passage on any of them qualified, and the
    bounded second round is final and added nothing -> ``insufficient_evidence`` /
    ``no_relevant_passage``, workflow ``completed``. All of these must hold: not ``active``; no passage
    on the record or on any fetch; judge status ``not_run``; search ``ok``; fetch status
    ``passage_not_found``; at least one page in ``fetches`` read (``ok``/``truncated``); and
    ``retrieval_rounds.status`` is one of ``no_relevant_new_passage`` / ``pages_unreadable`` /
    ``no_new_pages`` with no round-2 passage and no round-2 judge call. A record without a final
    second-round state (round 2 pending or not yet run, or iterative retrieval off) stays R0. Checked
    after R8 and R9, so a search that found nothing stays R8 and a retrieval failure stays R9; a
    citation failure (``validation_failed``) stays R0/failed. With the flag off (default) the rule is
    never applied and ``assess`` is unchanged.

``insufficient_evidence`` carries a ``reason_code`` so a failed search is not
confused with an empty one: retrieval_failed / no_source_found /
evidence_not_decisive / citation_audit_failed / citation_entailment_flagged / unresolved_conflict (two independent
retrieval arms found credible, conflicting evidence that targeted rounds did not resolve; the
conflict stays on the card) / no_relevant_passage (R11 only, flag on: pages were read, none had a
qualifying passage).

Known documentation mismatch (not changed here): ``validation_failed`` is in the failed set, so such
a record returns R0 / ``failed`` before R2 is reached; R2 applies only to a *completed* record whose
citations fail.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

import citation_audit

TAXONOMY_VERSION = "verdict-taxonomy-1"

LABELS = (
    "supported",
    "partially_supported",
    "refuted",
    "misleading",
    "disputed",
    "insufficient_evidence",
    "outdated",
    "not_verifiable",
)
EMITTED = frozenset({"supported", "refuted", "insufficient_evidence", "disputed", "not_verifiable"})
RESERVED = frozenset(LABELS) - EMITTED
WORKFLOW_STATES = ("not_started", "running", "pending", "completed", "failed", "skipped")
NOT_CHECKABLE_TYPES = frozenset({"opinion", "prediction", "intention"})

LABEL_ZH = {
    "supported": "支持",
    "partially_supported": "部分支持",
    "refuted": "反驳",
    "misleading": "具误导性",
    "disputed": "存在争议",
    "insufficient_evidence": "证据不足",
    "outdated": "已过时",
    "not_verifiable": "无法核查",
}
WORKFLOW_ZH = {
    "not_started": "未开始",
    "running": "进行中",
    "pending": "等待重试",
    "completed": "已完成",
    "failed": "未完成",
    "skipped": "已跳过",
}

_JUDGE_TO_LABEL = {
    "supported": "supported",
    "refuted": "refuted",
    "insufficient_evidence": "insufficient_evidence",
    "conflicting_evidence": "disputed",
}
_PENDING = {"rate_limited", "pending"}
_FAILED = {"failed", "validation_failed", "model_error"}
# Saved runs from the first (essay-level) pipeline used these badges.
LEGACY_LABELS = {
    "supported": "supported",
    "contradicted": "refuted",
    "misleading": "misleading",
    "unverifiable": "insufficient_evidence",
    "opinion": "not_verifiable",
}


NO_PASSAGE_ENV = "FACTTHREAD_NO_RELEVANT_PASSAGE"
NO_PASSAGE_VERSION = "no-relevant-passage-1"
_ON = {"on", "1", "true", "yes"}
# retrieval_rounds.status values (iterative.FINAL) after which round 2 ran and added no passage and no judgement.
NO_PASSAGE_FINAL_ROUNDS = frozenset({"no_relevant_new_passage", "pages_unreadable", "no_new_pages"})
_READ_OK = {"ok", "truncated"}


def no_passage_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Same convention as ``recovery._flag``: on/1/true/yes; anything else (and unset) is off."""
    return str((os.environ if env is None else env).get(NO_PASSAGE_ENV) or "off").strip().lower() in _ON


def no_relevant_passage_final(record: dict[str, Any]) -> bool:
    """R11 precondition (pure): pages were read, no passage qualified in either round, the judge never ran,
    and the second-round state is final. Does not look at the flag or at ``active``."""
    if (record.get("judge_status") or "not_run") != "not_run":
        return False
    if record.get("search_status") != "ok" or record.get("fetch_status") != "passage_not_found":
        return False
    fetches = list(record.get("fetches") or [])
    if record.get("passages") or any(item.get("passage") or item.get("extra_passages") for item in fetches):
        return False
    if not any(item.get("fetch_status") in _READ_OK for item in fetches):
        return False
    rounds = record.get("retrieval_rounds")
    if not isinstance(rounds, dict) or rounds.get("status") not in NO_PASSAGE_FINAL_ROUNDS:
        return False
    second = rounds.get("round2") or {}
    return not second.get("new_passages") and not second.get("judge_calls")


def from_legacy(badge: str | None) -> str | None:
    """Map a first-generation verdict badge (pipeline/steps.py) onto the taxonomy."""
    return LEGACY_LABELS.get(str(badge or "").strip().lower())


def workflow_state(record: dict[str, Any], *, active: str | None = None) -> str:
    status = record.get("judge_status") or "not_run"
    if status == "completed":
        return "completed"
    if status in _PENDING:
        return "pending"
    if status in _FAILED:
        return "failed"
    if active:
        return "running"
    return "not_started"


def insufficient_reason(record: dict[str, Any]) -> str:
    search = record.get("search_status")
    if (record.get("adjudication") or {}).get("reason_code") == "unresolved_conflict":
        return "unresolved_conflict"
    if (record.get("compound") or {}).get("rule") == "part_uncovered":
        return "compound_part_uncovered"
    if record.get("citation_passed") is False:
        return "citation_audit_failed"
    if search in {"search_unavailable", "search_rate_limited"}:
        return "retrieval_failed"
    fetches = list(record.get("fetches") or [])
    if fetches and not any(item.get("fetch_status") in {"ok", "truncated"} for item in fetches):
        return "retrieval_failed"
    if search == "source_not_found" or not (record.get("evidence_found") or record.get("passages")):
        return "no_source_found"
    return "evidence_not_decisive"


def as_of(record: dict[str, Any]) -> str | None:
    """When the evidence was read: latest fetch time, else the record's creation time."""
    times = [str(item.get("fetched_at")) for item in record.get("fetches") or [] if item.get("fetched_at")]
    if times:
        return max(times)
    created = record.get("created_at")
    return str(created) if created else None


def assess(
    record: dict[str, Any],
    candidate: dict[str, Any] | None = None,
    *,
    active: str | None = None,
    citation_l2: str = citation_audit.DEFAULT_MODE,
    bodies: dict[str, str] | None = None,
    no_relevant_passage: bool | None = None,
) -> dict[str, Any]:
    """``no_relevant_passage`` turns R11 on/off explicitly; None (default) reads ``FACTTHREAD_NO_RELEVANT_PASSAGE``."""
    state = workflow_state(record, active=active)
    audit_l1 = citation_audit.layer1(record, bodies)
    l1_failed = audit_l1["status"] == "failed"
    l2_mode = citation_l2 if citation_l2 in citation_audit.MODES else "off"
    if l2_mode != "off" and state == "completed" and record.get("citation_passed") is not False and not l1_failed:
        audit_l2 = {"mode": l2_mode, **citation_audit.for_record(record, candidate)}
    else:
        audit_l2 = {"mode": l2_mode, "version": citation_audit.AUDIT_VERSION, "status": "not_run"}
    audit = "failed" if l1_failed else {True: "passed", False: "failed"}.get(record.get("citation_passed"), "not_run")
    evidence_ids = _evidence_ids(record)
    base = {
        "taxonomy_version": TAXONOMY_VERSION,
        "label": None,
        "label_zh": None,
        "workflow_state": state,
        "workflow_zh": WORKFLOW_ZH[state],
        "audit_status": audit,
        "rule": None,
        "reason_code": None,
        "evidence_ids": evidence_ids,
        "audit_l1": audit_l1,
        "audit_l2": audit_l2,
        "as_of": as_of(record),
        "reserved_labels_not_produced": sorted(RESERVED),
    }
    if (record.get("reading") or {}).get("citation_protocol") == "evidence_id" and state == "completed":
        # Evidence-ID path only (FACTTHREAD_ADAPTIVE_READING on): P2/P3 citation-quality warnings and the
        # four-dimension record. Display only: never read below, so no label or rule depends on them.
        import citation_quality

        claim_text = str((candidate or {}).get("normalized_claim") or record.get("normalized_claim") or record.get("claim") or "")
        base["audit_warnings"] = citation_quality.warnings_for(record, claim_text)
        base["citation_quality"] = citation_quality.quality_record(record, base, base["audit_warnings"])

    def done(label: str | None, rule: str, workflow: str | None = None, reason: str | None = None) -> dict[str, Any]:
        out = dict(base)
        out.update(
            label=label,
            label_zh=LABEL_ZH.get(label or ""),
            rule=rule,
            reason_code=reason,
        )
        if workflow:
            out["workflow_state"] = workflow
            out["workflow_zh"] = WORKFLOW_ZH[workflow]
        return out

    fact_type = str((candidate or {}).get("fact_type") or "")
    if state != "completed":
        if fact_type in NOT_CHECKABLE_TYPES:
            return done("not_verifiable", "R1", "skipped", fact_type)
        if state == "not_started" and not active and not record.get("passages"):
            search = record.get("search_status")
            fetches = list(record.get("fetches") or [])
            if search == "source_not_found":
                return done("insufficient_evidence", "R8", "completed", "no_source_found")
            if search == "search_unavailable" or (
                fetches and not any(item.get("fetch_status") in {"ok", "truncated"} for item in fetches)
            ):
                return done(None, "R9", "failed", "retrieval_failed")
            enabled = no_passage_enabled() if no_relevant_passage is None else bool(no_relevant_passage)
            if enabled and no_relevant_passage_final(record):
                return done("insufficient_evidence", "R11", "completed", "no_relevant_passage")
        return done(None, "R0")

    judged = str(record.get("verdict") or "")
    if record.get("citation_passed") is False or l1_failed:
        return done("insufficient_evidence", "R2", "completed", "citation_audit_failed")
    if judged in {"supported", "refuted"} and record.get("sufficient_evidence_found") is False:
        return done("insufficient_evidence", "R3", "completed", insufficient_reason(record))
    if l2_mode == "enforce" and audit_l2.get("status") == "flagged" and judged in citation_audit.ASSERTING:
        return done("insufficient_evidence", "R10", "completed", "citation_entailment_flagged")
    if judged in {"supported", "refuted", "insufficient_evidence"}:
        reason = insufficient_reason(record) if judged == "insufficient_evidence" else None
        return done(_JUDGE_TO_LABEL[judged], "R4", "completed", reason)
    if judged == "conflicting_evidence":
        return done("disputed", "R5", "completed")
    if judged in RESERVED and audit == "passed":
        return done(judged, "R6", "completed")
    return done(None, "R7", "failed", "unrecognised_judge_label")


def _evidence_ids(record: dict[str, Any]) -> list[str]:
    seen: list[str] = []
    for item in record.get("evidence_refs") or []:
        source_id = item.get("source_id")
        if source_id and source_id not in seen:
            seen.append(str(source_id))
    return seen
