"""No-verdict recovery (2026-11-28): two generic fixes, each behind its own flag, default off.

Found on the held-out fresh set diagnosis (docs/evaluation.md §3A.9c). Both are pure and stdlib.

1. Citation sub-span re-anchoring (``FACTTHREAD_CITATION_SUBSPAN``, version ``subspan-1``).
   The judge often quotes the relevant sentence out of a supplied passage but keeps the
   passage's own ``start``/``end``. Exact validation then rejects a quote that *is* verbatim in
   the packet. When the flag is on, and only after the repair call has also failed, a ref whose
   offsets are exactly a supplied span's and whose quote is a substring of that span gets new offsets pointing at the exact place the
   quote occurs inside that supplied passage. The quote text is never changed: the ref passes
   only if ``body[start:end] == quote`` exactly after the move, and the move is recorded on the
   ref (``anchor_repair``). A quote that is not a verbatim slice of a supplied passage (an
   altered word, text from outside the packet, a quote spanning two passages, another page) is
   left as is and still fails closed. No whitespace or Unicode normalisation is applied.

2. Passage-selection fallback (``FACTTHREAD_PASSAGE_FALLBACK``, version ``passage-fallback-1``).
   The shipped selector only accepts a paragraph that contains *every* claim anchor (each
   percent, dollar amount, full date and quoted phrase). That gate cannot pass for a compound
   claim whose facts sit in different paragraphs, for a source that writes a date another way
   ("Oct. 30, 2025", "June 5"), or for a refuted claim whose wrong number is, by definition, not
   on the page. When the flag is on and the shipped selector finds nothing, the page's units are
   ranked with BM25 (``passages.py``) over a claim query whose month names are folded
   ("Oct." -> "october") and the best unit that passes ``passages.passes_gate`` (>= 3 and >= 40%
   of the claim's distinct tokens) is used. The passage is an exact slice of the body. Nothing
   here decides a verdict; the judge still sees only what is selected.
"""

from __future__ import annotations

import os
import re
from typing import Any, Mapping

import acquire_evidence

SUBSPAN_ENV = "FACTTHREAD_CITATION_SUBSPAN"
SUBSPAN_VERSION = "subspan-1"
FALLBACK_ENV = "FACTTHREAD_PASSAGE_FALLBACK"
FALLBACK_VERSION = "passage-fallback-1"
MIN_SUBQUOTE = 20  # a re-anchored quote must hold at least this many non-space characters

_ON = {"on", "1", "true", "yes"}


def _flag(name: str, env: Mapping[str, str] | None) -> bool:
    return str((os.environ if env is None else env).get(name) or "off").strip().lower() in _ON


def subspan_enabled(env: Mapping[str, str] | None = None) -> bool:
    return _flag(SUBSPAN_ENV, env)


def fallback_enabled(env: Mapping[str, str] | None = None) -> bool:
    return _flag(FALLBACK_ENV, env)


# ------------------------------------------------------------ 1. sub-span re-anchoring

def reanchor_ref(ref: dict[str, Any], spans: list[dict[str, Any]], bodies: Mapping[str, str]) -> dict[str, Any]:
    """Return ``ref`` unchanged, or a copy with offsets moved onto the exact place its quote occurs
    inside a supplied span of the same source. Never edits the quote."""
    source_id, quote = ref.get("source_id"), ref.get("quote")
    body = bodies.get(source_id) if isinstance(source_id, str) else None
    if body is None or not isinstance(quote, str):
        return ref
    if acquire_evidence.quote_matches(body, quote, ref.get("start"), ref.get("end")):
        return ref
    if len("".join(quote.split())) < MIN_SUBQUOTE:
        return ref
    # Only the observed failure: the model copied a supplied span's own offsets and quoted part of it.
    # Refs with other offsets (invented, shifted, empty) are not moved, even if the text occurs somewhere.
    holding = [
        s for s in spans
        if s.get("source_id") == source_id and isinstance(s.get("quote"), str)
        and s.get("start") == ref.get("start") and s.get("end") == ref.get("end") and quote in s["quote"]
    ]
    if not holding:
        return ref
    span = holding[0]
    if not isinstance(span.get("start"), int):
        return ref
    start = span["start"] + span["quote"].find(quote)
    end = start + len(quote)
    if not acquire_evidence.quote_matches(body, quote, start, end):
        return ref
    moved = dict(ref)
    moved["start"], moved["end"] = start, end
    moved["anchor_repair"] = {"version": SUBSPAN_VERSION, "cited": [ref.get("start"), ref.get("end")], "span": [span["start"], span.get("end")]}
    return moved


def reanchor_refs(refs: list[dict[str, Any]], spans: list[dict[str, Any]], bodies: Mapping[str, str]) -> list[dict[str, Any]]:
    return [reanchor_ref(ref, spans, bodies) if isinstance(ref, dict) else ref for ref in refs]


# ------------------------------------------------------------ 2. passage fallback

_MONTHS = {
    "jan": "january", "feb": "february", "mar": "march", "apr": "april", "jun": "june", "jul": "july",
    "aug": "august", "sep": "september", "sept": "september", "oct": "october", "nov": "november", "dec": "december",
}
_MONTH_ABBR = re.compile(r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?(?=\s+\d)", re.IGNORECASE)


def fold_months(text: str) -> str:
    """'Oct. 30' -> 'october 30'. Used only to build ranking tokens; the quote is never touched."""
    return _MONTH_ABBR.sub(lambda m: _MONTHS[m.group(1).lower()], text)


def fallback_passage(claim: str, source_id: str, body: str) -> dict[str, Any] | None:
    """Best gated BM25 unit of ``body`` for ``claim`` as an exact slice, or None."""
    import passages

    cands = passages.units(body)
    if not cands:
        return None
    query = passages.tokenize(fold_months(claim))
    docs = [passages.tokenize(fold_months(u["text"])) for u in cands]
    scores = passages.bm25_scores(query, docs)
    wanted = set(query)
    if not wanted:
        return None
    for i in sorted(range(len(cands)), key=lambda i: (-scores[i], i)):
        if scores[i] <= 0:
            break
        hit = len(wanted & set(docs[i]))
        if hit < passages.GATE_MIN_TOKENS or hit / len(wanted) < passages.GATE_MIN_SHARE:
            continue
        unit = cands[i]
        if not acquire_evidence.quote_matches(body, unit["text"], unit["start"], unit["end"]):
            continue
        return {"source_id": source_id, "quote": unit["text"], "start": unit["start"], "end": unit["end"], "selector": FALLBACK_VERSION}
    return None
