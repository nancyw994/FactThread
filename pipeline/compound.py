"""Slice 7b: compound-claim policy. The claim is kept WHOLE; its parts are only checked.

Research shortlist #5 (docs/research.md): do not split by default; attach sub-questions to the whole
claim instead. Here a claim is a *compound* when it joins clearly separate propositions with a
clause-level connective. Each part must then be visibly covered by the cited evidence before a
``supported`` verdict is published.

Parts (``parts``), deterministic, version ``compound-1``. Split points, general English clause
connectives only: ``;`` / ``, and`` / ``, but`` / ``, while`` / ``, whereas`` / ``, followed by`` /
``, with`` (absolute construction: "X won, with Y scoring ...") / ``, after`` / ``, before``. A piece
becomes its own part only if it carries an anchor (a number or a capitalised name) and at least two
content words; otherwise it is merged back into the previous part, so noun-phrase lists
("Cook and Hammack", "example.com, example.net and example.org") are never split. At most
``MAX_PARTS`` parts; a claim with one part is not compound.

Policy (``apply``; behind ``FACTTHREAD_COMPOUND_POLICY``, default off):

* the judge always sees and judges the whole claim (no extra model call, no prompt change);
* judge ``refuted``  -> stays refuted: one false part makes the conjunction false;
* judge ``supported`` -> every part must pass the layer-2 lexical anchor check
  (``citation_audit.audit(part, "supported", cited refs)``) against the *cited* text; if any part is
  not covered the published verdict becomes ``insufficient_evidence`` (reason
  ``compound_part_uncovered``) and the uncovered parts are listed; the judge's own verdict is kept
  in ``compound.judge_verdict``. ``partially_supported`` stays RESERVED (verdicts.py): it is never
  produced here;
* anything else -> unchanged.

Quotes are never edited and no evidence is added. The coverage check is lexical (see
citation_audit.py for what it cannot see: unit conversions, acronyms, pronouns, reversed relations).
"""

from __future__ import annotations

import os
import re
from typing import Any, Mapping

import citation_audit

VERSION = "compound-1"
ENV = "FACTTHREAD_COMPOUND_POLICY"
MAX_PARTS = 4
_SPLIT = re.compile(r"\s*;\s*|,\s+(?:and|but|while|whereas|followed by|with|after|before)\s+", re.IGNORECASE)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return str((os.environ if env is None else env).get(ENV) or "off").strip().lower() in {"on", "1", "true", "yes"}


def _substantive(piece: str) -> bool:
    has_anchor = bool(citation_audit._numeric_mentions(piece)) or bool(citation_audit.names(" " + piece))
    return has_anchor and len(citation_audit.content_words(piece)) >= 2


def parts(claim: str) -> list[str]:
    text = re.sub(r"\s+", " ", str(claim or "")).strip().rstrip(".")
    pieces = [p.strip(" ,") for p in _SPLIT.split(text) if p and p.strip(" ,")]
    out: list[str] = []
    for piece in pieces:
        if out and not _substantive(piece):
            out[-1] = f"{out[-1]}, {piece}"
        else:
            out.append(piece)
    if len(out) > 1 and not _substantive(out[0]):
        out[1] = f"{out[0]}, {out[1]}"
        out.pop(0)
    return out[:MAX_PARTS] if len(out) > 1 else [text] if text else []


def coverage(claim: str, refs: list[dict[str, Any]]) -> dict[str, Any]:
    items = parts(claim)
    rows = []
    for part in items:
        audit = citation_audit.audit(part, "supported", refs)
        rows.append({"text": part, "covered": audit["status"] == "passed", "reasons": audit["reasons"],
                     "missing_numbers": audit["missing_numbers"], "missing_names": audit["missing_names"]})
    return {"version": VERSION, "compound": len(items) > 1, "parts": rows,
            "all_covered": all(r["covered"] for r in rows) if rows else False}


def apply(record: dict[str, Any]) -> dict[str, Any] | None:
    """Apply the policy to a finished record in place; returns the ``compound`` block (None if not compound)."""
    claim = str(record.get("claim") or "")
    if len(parts(claim)) < 2:
        record.pop("compound", None)
        return None
    if record.get("judge_status") != "completed":
        return None
    prior = record.get("compound") or {}
    judge_verdict = prior.get("judge_verdict", record.get("verdict"))
    block = {**coverage(claim, list(record.get("evidence_refs") or [])), "judge_verdict": judge_verdict, "rule": None}
    if judge_verdict == "supported" and record.get("citation_passed") is True:
        if block["all_covered"]:
            block["rule"] = "all_parts_covered"
        else:
            block["rule"] = "part_uncovered"
            uncovered = [p["text"] for p in block["parts"] if not p["covered"]]
            record["verdict"] = "insufficient_evidence"
            note = ("The claim has several parts and the cited evidence does not visibly cover every part ("
                    + "; ".join(uncovered) + "), so it is not published as supported.")
            if note not in (record.get("limitations") or []):
                record.setdefault("limitations", []).append(note)
            record["sufficient_evidence_found"] = False
    elif judge_verdict == "refuted":
        block["rule"] = "a_part_refuted"
    else:
        block["rule"] = "not_decisive"
    record["compound"] = block
    return block
