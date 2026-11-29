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

3. Coverage-greedy passage selection (``FACTTHREAD_PASSAGE_COVERAGE``, version ``passage-coverage-1``; §3A.9f).
   Found by the failure-mode analysis: on a page that holds the claim's figures, the shipped selector either found no
   paragraph or supplied one that lacked figures sitting in other paragraphs. When the flag is on, and the shipped
   passage (if any) does not hold every *specific number* (two or more digits) the page holds from the claim, up to
   ``COVERAGE_MAX_PER_PAGE`` (3, the shipped passage included) paragraphs of the page are picked greedily by marginal
   coverage of those numbers (ties: more of the claim's other key terms, then the shorter unit, then document order).
   The shipped passage stays first; with none, the first greedy pick becomes the primary. Every passage is an exact slice
   of the body (``quote_matches``), nothing is edited, a unit is added only if it brings a still-missing number, and a
   page that holds none of the claim's specific numbers, or whose shipped passage already holds all of them, is left
   exactly as the shipped selector had it. Extras are subject to the existing packet budget
   (``CONTEXT_LIMIT - EXTRA_MARGIN``) in ``search_evidence``.
"""

from __future__ import annotations

import os
import re
import unicodedata
from typing import Any, Mapping

import acquire_evidence

SUBSPAN_ENV = "FACTTHREAD_CITATION_SUBSPAN"
SUBSPAN_VERSION = "subspan-1"
FALLBACK_ENV = "FACTTHREAD_PASSAGE_FALLBACK"
FALLBACK_VERSION = "passage-fallback-1"
COVERAGE_ENV = "FACTTHREAD_PASSAGE_COVERAGE"
COVERAGE_VERSION = "passage-coverage-1"
COVERAGE_MAX_PER_PAGE = 3
_COVERAGE_STOP = {"the", "a", "an", "on", "in", "at", "it", "its", "he", "she", "his", "her", "they", "their", "this",
                  "that", "these", "those", "after", "before", "during", "while", "but", "and", "or", "of", "for", "by",
                  "with", "as", "from", "to", "is", "was", "were", "has", "had", "have", "not", "no", "both", "also",
                  "only", "all", "one", "two", "when", "where", "which", "who", "whose", "than", "then", "there",
                  "however", "since", "although"}
MIN_SUBQUOTE = 20  # a re-anchored quote must hold at least this many non-space characters

_ON = {"on", "1", "true", "yes"}


def _flag(name: str, env: Mapping[str, str] | None) -> bool:
    return str((os.environ if env is None else env).get(name) or "off").strip().lower() in _ON


def subspan_enabled(env: Mapping[str, str] | None = None) -> bool:
    return _flag(SUBSPAN_ENV, env)


def fallback_enabled(env: Mapping[str, str] | None = None) -> bool:
    return _flag(FALLBACK_ENV, env)


def coverage_enabled(env: Mapping[str, str] | None = None) -> bool:
    return _flag(COVERAGE_ENV, env)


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


# ------------------------------------------------------------ 3. coverage-greedy passages

def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"(?<=\d),(?=\d)", "", text.replace("\u2019", "'")).lower()


def coverage_terms(claim: str) -> list[str]:
    """Numbers and capitalised words of the claim (not sentence-initial, not stopwords), folded, in claim order."""
    text = unicodedata.normalize("NFKD", claim or "").encode("ascii", "ignore").decode("ascii").replace("\u2019", "'")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    terms: list[str] = []
    for m in re.finditer(r"\d+(?:\.\d+)?|[A-Z][A-Za-z'\-]+", text):
        tok = m.group(0)
        if tok[0].isdigit():
            term = tok
        else:
            if m.start() == 0:
                continue
            term = re.sub(r"'s$", "", tok).lower()
            if term in _COVERAGE_STOP or len(term) < 3:
                continue
        term = term.lower()
        if term not in terms:
            terms.append(term)
    return terms


def specific(term: str) -> bool:
    return term[:1].isdigit() and len(re.sub(r"\D", "", term)) >= 2


def _holds(term: str, folded: str) -> bool:
    suffix = r"(?:st|nd|rd|th|s|%)?" if term[:1].isdigit() else ""   # 98 matches "98th", 5 matches "5%"
    return re.search(rf"(?<![a-z0-9]){re.escape(term)}{suffix}(?![a-z0-9])", folded) is not None


def coverage_passages(claim: str, source_id: str, body: str, primary: dict[str, Any] | None
                      ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """(primary, extras) after coverage-greedy selection; ``(primary, [])`` unchanged when nothing needs adding."""
    import passages

    terms = coverage_terms(claim)
    page_numbers = [t for t in terms if specific(t) and _holds(t, _fold(body))]
    if not page_numbers:
        return primary, []
    held = {t for t in page_numbers if primary is not None and _holds(t, _fold(str(primary["quote"])))}
    missing = [t for t in page_numbers if t not in held]
    if not missing:
        return primary, []
    others = [t for t in terms if not specific(t)]
    units = passages.units(body)
    taken: list[dict[str, Any]] = []
    slots = COVERAGE_MAX_PER_PAGE - (1 if primary is not None else 0)
    blocked = [primary] if primary is not None else []

    def overlaps(unit: dict[str, Any], other: dict[str, Any]) -> bool:
        return unit["start"] < other["end"] and other["start"] < unit["end"]

    seen_terms = {t for t in others if primary is not None and _holds(t, _fold(str(primary["quote"])))}
    while missing and len(taken) < slots:
        best = None
        best_key = None
        for unit in units:
            if any(overlaps(unit, other) for other in blocked):
                continue
            text = _fold(unit["text"])
            gain = sum(1 for t in missing if _holds(t, text))
            if gain == 0:
                continue
            extra = sum(1 for t in others if t not in seen_terms and _holds(t, text))
            key = (-gain, -extra, len(unit["text"]), unit["start"])
            if best_key is None or key < best_key:
                best, best_key = unit, key
        if best is None:
            break
        if not acquire_evidence.quote_matches(body, best["text"], best["start"], best["end"]):
            blocked.append(best)      # never offered; try the next best
            continue
        folded = _fold(best["text"])
        taken.append({"source_id": source_id, "quote": best["text"], "start": best["start"], "end": best["end"],
                      "selector": COVERAGE_VERSION})
        blocked.append(best)
        missing = [t for t in missing if not _holds(t, folded)]
        seen_terms |= {t for t in others if _holds(t, folded)}
    if not taken:
        return primary, []
    if primary is None:
        return taken[0], taken[1:]
    return primary, taken
