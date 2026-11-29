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

3. Claim-level passage coverage (``FACTTHREAD_PASSAGE_COVERAGE``, version ``passage-coverage-2``; §3A.9f amendment).
   Found by the failure-mode analysis: on pages that hold the claim's figures, the shipped selector either found no
   paragraph or supplied paragraphs lacking figures that sit elsewhere. When the flag is on, and only when the union of
   the shipped passages across ALL of the claim's pages lacks a *specific number* (two or more digits) that some
   *relevant* page holds (a page holding at least half of the claim's key terms and at least 3, or one that yielded a
   shipped passage), up to ``COVERAGE_MAX_ADDED`` (3, per claim) paragraphs of relevant pages are added greedily by how
   many still-missing numbers they hold (ties: more not-yet-supplied names, shorter unit, page order, document order).
   Each is an exact slice (``quote_matches``), brings at least one missing number, and overlaps nothing shipped. Shipped
   passages stay first and unchanged; with none, the first added paragraph becomes the primary. A claim whose shipped
   passages already hold every such number is left exactly as shipped. Extras obey the packet budget
   (``CONTEXT_LIMIT - EXTRA_MARGIN``).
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
COVERAGE_VERSION = "passage-coverage-2"
COVERAGE_MAX_ADDED = 3
RELEVANT_SHARE, RELEVANT_MIN_HITS = 0.5, 3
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


def _relevant(terms: list[str], folded: str) -> bool:
    n = sum(1 for t in terms if _holds(t, folded))
    return bool(terms) and n >= RELEVANT_MIN_HITS and n / len(terms) >= RELEVANT_SHARE


def claim_coverage(claim: str, pages: list[dict[str, Any]], shipped: list[dict[str, Any]],
                   room: int | None = None) -> list[dict[str, Any]]:
    """Paragraphs to add for ``claim`` (claim-level trigger, see the module docstring); [] when nothing is missing.

    ``pages``: every readable fetched page, ``{url, source_id, body}``; ``shipped``: the shipped passages, ``{url, quote,
    start, end}``. ``room``: characters left in the packet for added paragraphs (None = unlimited); with no shipped
    passage the first added paragraph is always kept. Returned items: ``{url, source_id, quote, start, end, selector}``.
    """
    import passages

    terms = coverage_terms(claim)
    numbers = [t for t in terms if specific(t)]
    if not numbers or not pages:
        return []
    shipped_urls = {str(p.get("url")) for p in shipped}
    folded_pages = [_fold(str(p["body"])) for p in pages]
    relevant = [i for i, p in enumerate(pages) if _relevant(terms, folded_pages[i]) or str(p["url"]) in shipped_urls]
    held = {t for t in numbers if any(_holds(t, folded_pages[i]) for i in relevant)}
    shipped_text = _fold(" ".join(str(p.get("quote") or "") for p in shipped))
    missing = [t for t in numbers if t in held and not _holds(t, shipped_text)]
    if not missing:
        return []
    names = [t for t in terms if not specific(t)]
    supplied_names = {t for t in names if _holds(t, shipped_text)}
    units = {i: passages.units(str(pages[i]["body"])) for i in relevant}
    blocked: list[tuple[int, int, int]] = [(i, p["start"], p["end"]) for p in shipped
                                           for i in relevant if str(pages[i]["url"]) == str(p.get("url"))]
    added: list[dict[str, Any]] = []
    budget = room
    while missing and len(added) < COVERAGE_MAX_ADDED:
        best, best_key = None, None
        for i in relevant:
            for unit in units[i]:
                if any(i == j and unit["start"] < e and s < unit["end"] for j, s, e in blocked):
                    continue
                text = _fold(unit["text"])
                gain = sum(1 for t in missing if _holds(t, text))
                if gain == 0:
                    continue
                extra = sum(1 for t in names if t not in supplied_names and _holds(t, text))
                key = (-gain, -extra, len(unit["text"]), i, unit["start"])
                if best_key is None or key < best_key:
                    best, best_key = (i, unit), key
        if best is None:
            break
        i, unit = best
        blocked.append((i, unit["start"], unit["end"]))
        if not acquire_evidence.quote_matches(str(pages[i]["body"]), unit["text"], unit["start"], unit["end"]):
            continue
        if budget is not None and (shipped or added) and len(unit["text"]) > budget:
            break          # extras are dropped, never primaries; a shipped passage is never displaced
        folded = _fold(unit["text"])
        added.append({"url": pages[i]["url"], "source_id": pages[i].get("source_id"), "quote": unit["text"],
                      "start": unit["start"], "end": unit["end"], "selector": COVERAGE_VERSION})
        if budget is not None:
            budget -= len(unit["text"])
        missing = [t for t in missing if not _holds(t, folded)]
        supplied_names |= {t for t in names if _holds(t, folded)}
    return added
