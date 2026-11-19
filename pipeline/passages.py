"""Evidence-passage selection: full-paragraph candidates, stdlib BM25, reciprocal-rank fusion.

Pure stdlib and offline. A *unit* is an exact slice of the page body
(``body[start:end] == text``): a whole paragraph when it is short enough, else
overlapping sentence windows. Units are ranked three ways:

* ``legacy``  - the original scorer, ``acquire_evidence._passage_score`` (anchor-gated
  token overlap), applied to the same units;
* ``bm25``    - Okapi BM25 (k1=1.5, b=0.75) over the page's own units, with a tokenizer
  that keeps numbers whole ("4.6", "2,400" -> "2400", "7 percent" -> "7%");
* ``rrf``     - reciprocal-rank fusion of the two (k=60), best first.

``select`` returns ranked passages that still pass a minimum-overlap gate, so a page
that merely shares a topic word never yields a "passage". Nothing here decides a
verdict. Spans are re-verified with ``acquire_evidence.quote_matches`` before being
returned, so a quote is never rewritten.
"""

from __future__ import annotations

import math
import re
from typing import Any

import acquire_evidence

METHODS = ("legacy", "bm25", "rrf")
MAX_UNIT = 1500          # a paragraph up to this long is one unit
WINDOW = 900             # longer paragraphs become windows of about this size
MIN_UNIT = 25            # shorter lines (headings, labels) are not evidence
MIN_ALPHA = 0.4          # share of letters; below this the text is markup or a number table
RRF_K = 60
BM25_K1, BM25_B = 1.5, 0.75
GATE_MIN_TOKENS = 3      # distinct claim tokens a unit must contain ...
GATE_MIN_SHARE = 0.4     # ... and this share of the claim's distinct tokens

_PARAGRAPH = re.compile(r"(?:[^\n]|\n(?!\n))+")
_SENTENCE_END = re.compile(r"[.!?。！？][\"'”’)\]]*(?:\s|$)")
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])[\"'”’)\]]*\s+(?=[A-Z0-9\"“(\[])")
_PERCENT = re.compile(r"(\d)\s*(?:%|percent|per cent)")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?%?")


# ------------------------------------------------------------------ tokens

def tokenize(text: str) -> list[str]:
    folded = _THOUSANDS.sub("", _PERCENT.sub(r"\1%", text.lower()))
    tokens = []
    for token in _TOKEN.findall(folded):
        if token in acquire_evidence._STOP:
            continue
        if len(token) > 3 and token.endswith("s") and not token.endswith("ss") and not token[-2].isdigit():
            token = token[:-1]  # crude plural fold: "metres" -> "metre"
        tokens.append(token)
    return tokens


def claim_text(claim: Any) -> str:
    if isinstance(claim, str):
        return claim
    return f"{claim.get('source_quote') or ''} {claim.get('normalized_claim') or ''}".strip()


def claim_row(claim: Any) -> dict[str, Any]:
    if isinstance(claim, str):
        return {"source_quote": claim, "normalized_claim": claim}
    return claim


# ------------------------------------------------------------------- units

def _is_boilerplate(paragraph: str) -> bool:
    """Navigation menus and link rows: many words, no sentence punctuation."""
    return len(paragraph.split()) >= 20 and not _SENTENCE_END.search(paragraph)


def _alpha_share(text: str) -> float:
    return sum(1 for ch in text if ch.isalpha()) / len(text) if text else 0.0


def units(body: str) -> list[dict[str, Any]]:
    """Candidate passages as exact slices of ``body``, in document order."""
    out: list[dict[str, Any]] = []
    for match in _PARAGRAPH.finditer(body):
        raw = match.group(0)
        lead, trail = len(raw) - len(raw.lstrip()), len(raw) - len(raw.rstrip())
        start, end = match.start() + lead, match.end() - trail
        text = body[start:end]
        if len(text) < MIN_UNIT or _is_boilerplate(text) or _alpha_share(text) < MIN_ALPHA:
            continue
        if len(text) <= MAX_UNIT:
            out.append({"start": start, "end": end, "text": text})
            continue
        out.extend(_windows(body, start, end))
    for index, unit in enumerate(out):
        unit["index"] = index
    return out


def _windows(body: str, start: int, end: int) -> list[dict[str, Any]]:
    """Overlapping sentence windows of a long paragraph; each window is an exact slice."""
    text = body[start:end]
    cuts = [0] + [m.end() for m in _SENTENCE_BREAK.finditer(text)] + [len(text)]
    spans: list[tuple[int, int]] = []
    for left, right in zip(cuts, cuts[1:]):
        while right - left > MAX_UNIT:  # one run-on "sentence": cut at whitespace
            cut = text.rfind(" ", left, left + WINDOW)
            cut = cut if cut > left else left + WINDOW
            spans.append((left, cut))
            left = cut
        spans.append((left, right))
    windows: list[dict[str, Any]] = []
    first = 0
    while first < len(spans):
        last, size = first, 0
        while last < len(spans) and (size == 0 or size + spans[last][1] - spans[last][0] <= WINDOW):
            size += spans[last][1] - spans[last][0]
            last += 1
        left, right = spans[first][0], spans[last - 1][1]
        piece = text[left:right]
        stripped = piece.strip()
        if len(stripped) >= MIN_UNIT and _alpha_share(stripped) >= MIN_ALPHA:
            shift = piece.find(stripped)
            windows.append({"start": start + left + shift, "end": start + left + shift + len(stripped), "text": stripped})
        first = last - 1 if last - first > 1 and last < len(spans) else last  # overlap by one sentence
    return windows


# --------------------------------------------------------------------- BM25

def bm25_scores(query: list[str], docs: list[list[str]], *, k1: float = BM25_K1, b: float = BM25_B) -> list[float]:
    """Okapi BM25 with the non-negative idf ``ln(1 + (N - df + 0.5) / (df + 0.5))``."""
    n = len(docs)
    if not n:
        return []
    avg = sum(len(d) for d in docs) / n or 1.0
    df: dict[str, int] = {}
    for doc in docs:
        for term in set(doc):
            df[term] = df.get(term, 0) + 1
    scores = []
    for doc in docs:
        counts: dict[str, int] = {}
        for term in doc:
            counts[term] = counts.get(term, 0) + 1
        score = 0.0
        for term in dict.fromkeys(query):  # each distinct query term once
            tf = counts.get(term, 0)
            if not tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(doc) / avg))
        scores.append(score)
    return scores


def rrf(rankings: list[list[int]], *, k: int = RRF_K) -> dict[int, float]:
    """Reciprocal-rank fusion: sum of 1 / (k + rank) over each list an item appears in (rank starts at 1)."""
    fused: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            fused[item] = fused.get(item, 0.0) + 1.0 / (k + rank)
    return fused


# ------------------------------------------------------------------ ranking

def rank(claim: Any, body: str, method: str = "rrf", *, candidates: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Ranked candidate units for ``claim`` (best first). No gate: callers apply :func:`passes_gate`."""
    if method not in METHODS:
        raise ValueError(f"unknown method {method!r}; use one of {METHODS}")
    cands = candidates if candidates is not None else units(body)
    if not cands:
        return []
    row = claim_row(claim)
    legacy: list[tuple[int, int]] = []
    for unit in cands:
        score = acquire_evidence._passage_score(row, unit["text"])
        if score is not None:
            legacy.append((score, unit["index"]))
    legacy_order = [i for _, i in sorted(legacy, key=lambda item: (-item[0], item[1]))]
    legacy_score = {i: s for s, i in legacy}
    query = tokenize(claim_text(claim))
    bm = bm25_scores(query, [tokenize(u["text"]) for u in cands])
    bm_order = [i for i in sorted(range(len(cands)), key=lambda i: (-bm[i], i)) if bm[i] > 0]
    if method == "legacy":
        order, score = legacy_order, {i: float(s) for i, s in legacy_score.items()}
    elif method == "bm25":
        order, score = bm_order, {i: bm[i] for i in bm_order}
    else:
        fused = rrf([legacy_order, bm_order])
        order = sorted(fused, key=lambda i: (-fused[i], -legacy_score.get(i, -1), i))
        score = fused
    legacy_rank = {i: r for r, i in enumerate(legacy_order, 1)}
    bm_rank = {i: r for r, i in enumerate(bm_order, 1)}
    return [
        {**cands[i], "quote": cands[i]["text"], "score": score[i], "ranks": {"legacy": legacy_rank.get(i), "bm25": bm_rank.get(i)}}
        for i in order
    ]


def passes_gate(claim: Any, text: str) -> bool:
    """Minimum evidence a passage needs to be shown at all (no anchor requirement; ranking handles anchors)."""
    wanted = set(tokenize(claim_text(claim)))
    if not wanted:
        return False
    hit = len(wanted & set(tokenize(text)))
    return hit >= GATE_MIN_TOKENS and hit / len(wanted) >= GATE_MIN_SHARE


def select(claim: Any, source_id: str, body: str, *, k: int = 1, method: str = "rrf") -> list[dict[str, Any]]:
    """Top-k gated passages as ``{source_id, quote, start, end}`` exact slices, best first."""
    out: list[dict[str, Any]] = []
    for item in rank(claim, body, method):
        if not passes_gate(claim, item["text"]):
            continue
        if not acquire_evidence.quote_matches(body, item["text"], item["start"], item["end"]):
            continue
        out.append({"source_id": source_id, "quote": item["text"], "start": item["start"], "end": item["end"], "ranks": item["ranks"]})
        if len(out) >= k:
            break
    return out
