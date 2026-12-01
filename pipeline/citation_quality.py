"""Citation-quality warnings (P2, P3) and the four-dimension citation-quality record (``citation-quality-1``).

Minimal citation-quality fix, approved by Nancy 2026-11-30. Pure, stdlib only, deterministic, no model. Display
only: a warning NEVER changes a verdict or a label in any audit mode (it is not a layer-2 ``reason``, so
``verdicts.assess`` R10 cannot see it). ``verdicts.assess`` attaches the output only to records judged on the
Evidence-ID path (``record["reading"]["citation_protocol"] == "evidence_id"``, i.e. ``FACTTHREAD_ADAPTIVE_READING``
on), so flag-off output is byte-identical to before.

P2 ``scope_warnings(claim, verdict, refs)``  (``scope_qualifier_mismatch``; supported verdicts only)
    The claim carries an absolute scope ("highest … in history", "ever", "all-time", "record", "first", "only")
    and does not restrict it itself, while a cited sentence restricts a superlative / record / first / only with a
    qualifier ("since reunification", "since 1990", "in decades", "in recent history", "one of the", "among the",
    "second-highest"). "since records began" counts as all-time and is not flagged. The v5 fs39 pattern.
    Lexical: a paraphrased qualifier is missed, and a cited sentence's own wording is not parsed for what the
    superlative applies to.

P3 ``ie_reason_warnings(verdict, explanation, refs, sources)``  (``ie_reason_unfaithful``; insufficient_evidence)
    For each clause of the explanation that POSITIVELY says the evidence confirms / states / shows / provides …
    (a clause with any negation is skipped), digit numbers and capitalised names in that clause that appear nowhere
    in the cited text (nor in the cited sources' titles / URLs) are flagged. The v5 fs09 pattern (7.7 "confirmed"
    from an excerpt cut before the magnitude). A wrong relation or date attribution with the right tokens (v5
    fs32, Baseline fs30) is not caught.

``quality_record(record, assessment)``: the internal four-dimension structure (Authenticity, Relevance, Verdict
Sufficiency, Claim Coverage); see docs/CITATION_QUALITY_DESIGN.md. Only Authenticity is decided by code; Relevance
has a lexical signal; Verdict Sufficiency and Claim Coverage stay ``unrated`` until a human (or a future,
separately approved model step) rates them, and the P2/P3 warnings are attached to Verdict Sufficiency as hints.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

import citation_audit as ca

VERSION = "citation-quality-warnings-2"  # -2: P3 ignores structured labels ("Subclaim 1:", "Verified:")
RECORD_VERSION = "citation-quality-1"

# ------------------------------------------------------------------ P2 scope / qualifier
_SUPERLATIVE = (r"highest|largest|biggest|greatest|most|lowest|smallest|fewest|best|worst|deadliest|costliest|"
                r"longest|shortest|oldest|youngest|strongest|heaviest|hottest|coldest|wettest|driest")
_ABS_PATTERNS = (
    ("superlative_in_history", re.compile(
        rf"\b(?:{_SUPERLATIVE})\b[^.;]{{0,80}}?\b(?:ever|in (?:the |its |their |his |her )?(?:[\w'\u2019-]+['\u2019]s? )?(?:entire |whole |recorded )?"
        rf"history|of all time|on record|in the history of)\b", re.I)),
    ("all_time", re.compile(r"\ball[- ]time\b", re.I)),
    ("ever", re.compile(r"\bever\b", re.I)),
    ("record", re.compile(r"\brecord(?:[- ]breaking| high| low| number| turnout)?\b", re.I)),
    ("unprecedented", re.compile(r"\bunprecedented\b|\bnever before\b", re.I)),
    ("first", re.compile(r"\bfirst\b", re.I)),
    ("only", re.compile(r"\bonly\b", re.I)),
)
_ALL_TIME_SINCE = (r"(?:\w+\s+){0,3}(?:records?|analyses|measurements|observations|record-keeping|data|statistics)\s+"
                   r"(?:began|started|were first (?:kept|taken|collected)|keeping began)")
_RESTRICT = re.compile(
    r"\bsince (?!" + _ALL_TIME_SINCE + r")(?:the )?(?:[A-Z][\w'-]*|\d{3,4}s?|(?:re)?unification|independence|"
    r"the (?:war|end|start|fall)\b)[^.;,]{0,40}"
    r"|\bsince (?!" + _ALL_TIME_SINCE + r")[^.;,]{0,60}?\b(?:1[89]|20)\d{2}\b"
    r"|\bin (?:the )?(?:past |last |over )?(?:\d+|two|three|four|five|six|several|many|a few) (?:years|decades|centuries)\b"
    r"|\bin (?:a|over a) (?:decade|generation|century)\b"
    r"|\bin (?:recent|modern|living) (?:history|memory|times|years)\b"
    r"|\bone of the\b|\bamong the\b"
    r"|\b(?:second|third|fourth|fifth)[- ](?:" + _SUPERLATIVE + r")\b"
    r"|\bso far this (?:year|season|century|decade)\b", re.I)
_CUE = {
    "first": re.compile(r"\bfirst\b", re.I),
    "only": re.compile(r"\bonly\b", re.I),
    "superlative": re.compile(rf"\b(?:{_SUPERLATIVE}|record(?:[- ]breaking)?|unprecedented|ever|first|only)\b", re.I),
}


def _cue_kind(kind: str) -> str:
    return kind if kind in ("first", "only") else "superlative"


def _head_words(claim: str, kind: str) -> set[str]:
    """For a first/only claim: the content words right after "first"/"only" ("first Canadian", "only survivor")."""
    m = re.search(rf"\b{kind}\b((?:\s+[\w'-]+){{1,3}})", claim, re.I)
    return set(ca.content_words(m.group(1))) if m else set()
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")   # a decimal point ("7.7") is not a sentence end


def _sentences(text: str) -> list[str]:
    return [s for s in _SENT_SPLIT.split(text) if s.strip()]


def _claim_scope(claim: str) -> list[dict[str, str]]:
    found = []
    for kind, pattern in _ABS_PATTERNS:
        m = pattern.search(claim)
        if m:
            found.append({"kind": kind, "text": m.group(0)})
    # "first"/"only" alone are weak; keep them only when nothing stronger matched
    strong = [f for f in found if f["kind"] not in ("first", "only")]
    return strong or found


def scope_warnings(claim: str, verdict: str | None, refs: Iterable[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    if str(verdict or "") != "supported":
        return []
    claim = str(claim or "")
    scope = _claim_scope(claim)
    if not scope or _RESTRICT.search(claim):
        return []
    kind = scope[0]["kind"]
    cue = _CUE[_cue_kind(kind)]
    heads = _head_words(claim, kind) if kind in ("first", "only") else set()
    out: list[dict[str, Any]] = []
    for ref in refs or []:
        quote = str(ref.get("quote") or "")
        if not ca._ref_check(claim, quote)["bears_on"]:   # the reference must be about the claim at all
            continue
        for text in _sentences(quote):
            q = _RESTRICT.search(text)
            if not q or not cue.search(text):
                continue
            if heads and not (heads & set(ca.content_words(text))):   # "first NBA Finals Game 7" vs "first Canadian"
                continue
            out.append({"code": "scope_qualifier_mismatch", "source_id": ref.get("source_id"),
                        "evidence_id": ref.get("evidence_id"), "claim_scope": scope[0]["text"],
                        "claim_scope_kind": scope[0]["kind"], "cited_qualifier": q.group(0).strip(),
                        "sentence": " ".join(text.split())[:300],
                        "message": "The cited text restricts the superlative/record with a qualifier the claim does "
                                   "not have; check that the evidence establishes the claim's full scope."})
            break
    return out


# ------------------------------------------------------------------ P3 IE-reason faithfulness
_ASSERT = re.compile(r"\b(?:confirm(?:s|ed)?|establish(?:es|ed)?|state(?:s|d)?|show(?:s|ed|n)?|provide(?:s|d)?|"
                     r"verif(?:y|ies|ied)|indicate(?:s|d)?|report(?:s|ed)?|mention(?:s|ed)?|give(?:s|n)?|gave|"
                     r"list(?:s|ed)?|support(?:s|ed)?|corroborate(?:s|d)?|document(?:s|ed)?|note(?:s|d)?)\b", re.I)
_NEG = re.compile(r"\b(?:not|no|never|neither|nor|without|lacks?|lacking|fail(?:s|ed)?|absent|missing|cannot|"
                  r"unable|nothing|none|only|unclear|unconfirmed|unverified)\b|n['\u2019]t\b", re.I)
_CLAUSE_SPLIT = re.compile(r";|\s+but\s+|,?\s+however,?\s+|\s+while\s+|\s+whereas\s+|\s+although\s+|\s+though\s+|,\s+which\s+", re.I)
_EV_ID = re.compile(r"\(?\bev_[0-9a-f]{6,}\b\)?|\bsrc_[0-9a-f]{6,}\b")
_META_NAMES = {"evidence", "excerpt", "passage", "source", "article", "text", "span", "document", "id", "ev",
               "however", "because", "therefore", "thus", "while", "both", "another", "claim", "it", "this", "these",
               "subclaim", "subclaims", "sub-claim", "sub-claims"}
# Structured labels a reply may use to organise its explanation ("Subclaim 1:", "Part 2)", "Verified:", "- Unverified:").
# They are not statements about the evidence: removed before the number/name checks (the negation test still sees the
# original clause, so a clause labelled "Unverified:"/"Not addressed:" stays skipped).
_LABEL = re.compile(r"\b(?:sub-?claims?|parts?|items?|points?|elements?)\s*(?:#\s*)?(?:\d+|[ivx]+)\b\s*[:.)\-\u2013]?"
                    r"|(?:^|(?<=[\s(\[\u2022*-]))(?:verified|unverified|contradicted|supported|refuted|partially\s+supported|"
                    r"not\s+addressed|unaddressed|insufficient(?:\s+evidence)?)\s*:", re.I)


_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_ABOUT_CLAIM = re.compile(r"\bclaim(?:['\u2019]s)?\b", re.I)   # "the claim states …" is about the claim, not the evidence
_NAME_RUN = re.compile(r"[A-Z][\w'\u2019.-]*(?:\s+(?:of\s+|de\s+|the\s+)?[A-Z][\w'\u2019.-]*)*")
_MONTHS = {"jan": "January", "feb": "February", "mar": "March", "apr": "April", "jun": "June", "jul": "July",
           "aug": "August", "sep": "September", "sept": "September", "oct": "October", "nov": "November", "dec": "December"}
_MONTH_ABBR = re.compile(r"\b(" + "|".join(_MONTHS) + r")\b\.?", re.I)


def _expand_months(text: str) -> str:
    return text + " " + " ".join(_MONTHS[m.group(1).lower()] for m in _MONTH_ABBR.finditer(text))


def ie_reason_warnings(verdict: str | None, explanation: str | None, refs: Iterable[Mapping[str, Any]] | None,
                       sources: Iterable[Mapping[str, Any]] | None = None, claim: str | None = None) -> list[dict[str, Any]]:
    """A year that the claim itself names is not flagged when an excerpt leaves it implicit ("On 29 March …")."""
    if str(verdict or "") != "insufficient_evidence" or not explanation:
        return []
    refs = list(refs or [])
    hay = "\n".join(str(r.get("quote") or "") for r in refs)
    meta = " ".join(f"{s.get('title') or ''} {s.get('url') or ''}" for s in sources or [])
    have_values = ca._value_set(hay)
    full = _expand_months(hay) + "\n" + meta
    have_stems = ca._stems(full) | ca._stems(re.sub(r"['\u2019]", " ", full))   # "d'Apollon" also yields "apollon"
    out: list[dict[str, Any]] = []
    text = _EV_ID.sub(" ", str(explanation))
    claim_years = {m.group(0) for m in _YEAR.finditer(str(claim or ""))}
    for sent in _sentences(text):
        for clause in _CLAUSE_SPLIT.split(sent):
            if not _ASSERT.search(clause) or _NEG.search(clause) or _ABOUT_CLAIM.search(clause):
                continue
            body = _LABEL.sub(" ", clause)
            nums = [m["text"] for m in ca._numeric_mentions(body)
                    if not ca._matches(m, have_values) and m["text"] not in claim_years]
            names: list[str] = []
            for run in _NAME_RUN.finditer(body):   # a multi-word name counts as present if any of its words is
                tokens = [n for n in ca.names(" " + run.group(0)) if n not in _META_NAMES]
                if tokens and not any(t in have_stems for t in tokens):
                    names.extend(t for t in tokens if t not in names)
            if nums or names:
                out.append({"code": "ie_reason_unfaithful", "absent_numbers": nums, "absent_names": names,
                            "clause": " ".join(clause.split())[:300],
                            "message": "The insufficient-evidence reason says the evidence establishes something "
                                       "that is not in the cited text."})
    return out


# ------------------------------------------------------------------ combined, display only
def warnings_for(record: Mapping[str, Any], claim: str | None = None) -> dict[str, Any]:
    """P2 + P3 for a finished record. Display only; never used to choose a label."""
    text = claim if claim is not None else str(record.get("normalized_claim") or record.get("claim") or "")
    refs = list(record.get("evidence_refs") or [])
    items = scope_warnings(text, record.get("verdict"), refs) + ie_reason_warnings(
        record.get("verdict"), record.get("explanation"), refs, record.get("sources"), text)
    return {"version": VERSION, "effect": "display_only", "status": "warned" if items else "clear", "warnings": items}


def applies(record: Mapping[str, Any]) -> bool:
    """Only records judged on the Evidence-ID path (FACTTHREAD_ADAPTIVE_READING on) carry the new fields."""
    return (record.get("reading") or {}).get("citation_protocol") == "evidence_id"


def quality_record(record: Mapping[str, Any], assessment: Mapping[str, Any], warnings: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The four separate dimensions. Code decides Authenticity only; nothing here is a sufficiency/coverage rating."""
    l1 = assessment.get("audit_l1") or {}
    l2 = assessment.get("audit_l2") or {}
    warnings = warnings if warnings is not None else warnings_for(record)
    refs = list(record.get("evidence_refs") or [])
    return {
        "version": RECORD_VERSION,
        "citations": [{"evidence_id": r.get("evidence_id"), "source_id": r.get("source_id"), "url": r.get("url"),
                       "start": r.get("start"), "end": r.get("end")} for r in refs],
        "authenticity": {"status": l1.get("status", "not_run"), "decided_by": "code",
                         "basis": "audit_l1: the cited span is an exact slice of a page read in this run"},
        "relevance": {"status": {"passed": "lexical_pass", "flagged": "lexical_flag"}.get(str(l2.get("status")), "not_checked"),
                      "decided_by": "code_signal_needs_review",
                      "basis": "audit_l2 lexical anchors (names, numbers, content words); not entailment",
                      "per_ref": [{"source_id": p.get("source_id"), "bears_on": p.get("bears_on")} for p in l2.get("per_ref") or []],
                      "rating": None},
        "verdict_sufficiency": {"status": "unrated", "decided_by": "human_or_approved_model", "rating": None,
                                "hints": [w["code"] for w in warnings.get("warnings") or []],
                                "rule": "supported: every material subclaim supported; refuted: at least one material "
                                        "subclaim explicitly contradicted; insufficient_evidence: reason faithful to the "
                                        "cited text"},
        "claim_coverage": {"status": "unrated", "decided_by": "human_or_approved_model", "subclaims": [],
                           "relations": ["supported", "contradicted", "unverified"], "share": None},
    }
