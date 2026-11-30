"""Document reading strategies (``document-reading-1``). EXPERIMENTAL, isolated, not used by production.

Three ways to turn an already-fetched page body into the evidence a judge would read:

1. ``passage``        the shipped selector, unchanged: ``acquire_url.evidence_for_claim`` (one best paragraph per page
                      plus its neighbours, ``PASSAGES_PER_PAGE`` and ``FACTTHREAD_PASSAGE_FALLBACK`` as configured).
                      Everything it does not select is recorded as unread.
2. ``full_document``  the whole stored body as one span, when it fits the judge's evidence budget
                      (``judge_evidence.EVIDENCE_CHAR_LIMIT``, the limit above which the shipped judge refuses to call
                      the model). A body over budget is never trimmed: it is escalated to complete chunking
                      (``escalated_from: full_document``), or refused with ``status: over_budget`` and the whole body
                      recorded as unread when ``on_overflow="refuse"``.
3. ``chunked``        the whole body cut into contiguous chunks of at most ``chunk_chars`` that tile ``[0, len(body))``
                      with no gap and no overlap. Cuts prefer a blank line, then a line break, then a sentence end,
                      then whitespace; a forced mid-word cut is recorded (``hard_cut``).

Every reading is a plain dict with the page provenance (source_id, url, content_sha256, doc_chars, fetch truncation,
completeness), its segments (exact slices with offsets, chunk index and an immutable ``segment_id``), and
a ``coverage`` block whose ``included`` and ``unread`` ranges partition the body. Fetch truncation (the bytes after the
fetch cap were never downloaded) and unconfirmed completeness are recorded, not hidden. ``verify_reading`` fails closed
(raises) if any segment is not the exact slice of the stored body, the body hash differs, or coverage does not add up.

Operational failures (fetch failed, empty body, page not in the cache, body hash mismatch) are ``status:
operational_failure`` with a ``failure`` code, for every strategy. A read page where the passage selector finds nothing
is ``status: no_passage``; that is a selection outcome, not evidence insufficiency.

``plan_packets`` packs segments into judge packets of at most the evidence budget each (one packet = one judge call)
and estimates tokens with the project's existing estimator convention (``iterative.estimate_tokens``: characters / 4
plus the completion allowance). No function here calls a model, a search or the network, there is no environment flag,
and no shipped module imports this file. Verdict taxonomy is untouched (this module produces no verdicts).

Evidence-ID: this module does not import the (also experimental) ``evidence_ids`` module, so that module stays
unimported by anything under ``pipeline/``. Segments carry ``source_id``, ``quote``, ``start`` and ``end``, which is the
span shape ``evidence_ids.build_spans`` accepts; the tests check it assigns IDs to every segment with no rejection.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

import acquire_evidence
import acquire_url
import iterative
import judge_evidence

VERSION = "document-reading-1"
STRATEGIES = ("passage", "full_document", "chunked")
BUDGET_CHARS = judge_evidence.EVIDENCE_CHAR_LIMIT
SPAN_OVERHEAD_CHARS = 200  # per-span JSON overhead used by iterative.estimate_tokens
READ_OK = {"ok"}
_CUTS = (re.compile(r"\n\s*\n"), re.compile(r"\n"), re.compile(r"[.!?。！？][\"'”’)\]]*\s"), re.compile(r"\s"))


SEGMENT_ID = re.compile(r"^dr_[0-9a-f]{16}$")


class DocumentReadingError(ValueError):
    """A reading whose provenance or coverage cannot be trusted. Never repaired."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def segment_id(source_id: str, content_sha256: str, start: int, end: int) -> str:
    """Immutable: a function of the document (source_id + body hash) and the offsets only."""
    if not source_id or not content_sha256 or not (isinstance(start, int) and isinstance(end, int)) or not 0 <= start <= end:
        raise DocumentReadingError("segment_id needs a source_id, a content hash and offsets 0 <= start <= end")
    raw = f"{VERSION}\x1f{source_id}\x1f{content_sha256}\x1f{start}\x1f{end}"
    return "dr_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------ pages

def load_cached_page(fetch: Mapping[str, Any], cache_dir: Path) -> dict[str, Any] | None:
    """Read-only: the cached page for a fetch-log entry, only if its body hash equals the logged ``content_sha256``."""
    want = fetch.get("content_sha256")
    for url in dict.fromkeys(u for u in (fetch.get("url"), fetch.get("final_url")) if u):
        path = Path(cache_dir) / "pages" / f"{hashlib.sha256(str(url).encode('utf-8')).hexdigest()}.json"
        try:
            page = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        body = page.get("body")
        if isinstance(body, str) and want and sha256_text(body) == want:
            return page
    return None


def _document(page: Mapping[str, Any]) -> dict[str, Any]:
    body = page.get("body") if isinstance(page.get("body"), str) else ""
    return {
        "source_id": page.get("source_id"),
        "url": page.get("final_url") or page.get("original_url") or page.get("url"),
        "content_sha256": page.get("content_sha256"),
        "doc_chars": len(body),
        "fetch_truncated": bool(page.get("truncated")),
        "completeness": page.get("completeness") or ("confirmed" if page.get("is_complete") else "unconfirmed"),
    }


def _failure(page: Mapping[str, Any]) -> str | None:
    """Operational failure code, or None when the page body can be read."""
    if page.get("fetch_status") not in READ_OK:
        return str(page.get("fetch_status") or "fetch_failed")
    body = page.get("body")
    if not isinstance(body, str) or not body.strip():
        return "empty_body"
    if not page.get("source_id"):
        return "no_source_id"
    stored = page.get("content_sha256")
    if stored and stored != sha256_text(body):
        return "hash_mismatch"
    return None


# --------------------------------------------------------------- coverage

def _merge(ranges: Iterable[tuple[int, int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for start, end in sorted((int(s), int(e)) for s, e in ranges if e > s):
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out


def _complement(included: list[list[int]], total: int) -> list[list[int]]:
    out, cursor = [], 0
    for start, end in included:
        if start > cursor:
            out.append([cursor, start])
        cursor = max(cursor, end)
    if cursor < total:
        out.append([cursor, total])
    return out


def _coverage(doc: Mapping[str, Any], body: str, ranges: Iterable[tuple[int, int]], notes: list[str]) -> dict[str, Any]:
    total = int(doc["doc_chars"])
    included = _merge(ranges)
    unread = _complement(included, total)
    inc = sum(e - s for s, e in included)
    unread_text = sum(len(body[s:e].strip()) for s, e in unread)
    complete_read = (inc == total or (inc > 0 and unread_text == 0)) and total > 0
    out_notes = list(notes)
    if doc["fetch_truncated"]:
        out_notes.append("fetch_truncated: the page was cut at the fetch cap; text after the cut was never fetched")
    if doc["completeness"] != "confirmed":
        out_notes.append("completeness_unconfirmed: a web fetch is not attested to be the complete document")
    return {
        "doc_chars": total,
        "included_chars": inc,
        "unread_chars": total - inc,
        "unread_text_chars": unread_text,
        "included_fraction": round(inc / total, 6) if total else 0.0,
        "included": included,
        "unread": unread,
        "read_whole_stored_body": complete_read or (inc > 0 and unread_text == 0),
        "fetch_truncated": doc["fetch_truncated"],
        "document_coverage_complete": complete_read and not doc["fetch_truncated"] and doc["completeness"] == "confirmed",
        "notes": out_notes,
    }


def _reading(strategy: str, page: Mapping[str, Any], status: str, segments: list[dict[str, Any]],
             notes: list[str], **extra: Any) -> dict[str, Any]:
    doc = _document(page)
    body = page.get("body") if isinstance(page.get("body"), str) else ""
    digest = sha256_text(body) if body else doc["content_sha256"]
    if doc["content_sha256"] and body and doc["content_sha256"] != digest:
        raise DocumentReadingError(f"{doc['source_id']}: stored page hash does not match the body")
    for seg in segments:
        if not acquire_evidence.quote_matches(body, seg["quote"], seg["start"], seg["end"]) or not seg["quote"].strip():
            raise DocumentReadingError(f"{doc['source_id']}: segment is not an exact, non-blank slice of the stored body")
        seg["segment_id"] = segment_id(doc["source_id"], digest, seg["start"], seg["end"])
    reading = {
        "version": VERSION,
        "strategy": strategy,
        "status": status,
        "document": {**doc, "content_sha256": digest},
        "segments": segments,
        "coverage": _coverage(doc, body, [(s["start"], s["end"]) for s in segments], notes) if body else None,
        **extra,
    }
    return reading


def _failed(strategy: str, page: Mapping[str, Any], code: str) -> dict[str, Any]:
    doc = _document(page)
    cov = None
    if isinstance(page.get("body"), str) and page.get("body"):
        cov = _coverage(doc, page["body"], [], [f"operational_failure: {code}; nothing was read"])
    return {"version": VERSION, "strategy": strategy, "status": "operational_failure", "failure": code,
            "document": doc, "segments": [], "coverage": cov}


def _seg(body: str, start: int, end: int, role: str, **extra: Any) -> dict[str, Any]:
    return {"start": start, "end": end, "quote": body[start:end], "role": role, **extra}


# -------------------------------------------------------------- strategies

def read_passages(claim: str, page: Mapping[str, Any]) -> dict[str, Any]:
    """Strategy 1: the shipped selector's output for this page, wrapped; the selector is not changed."""
    code = _failure(page)
    if code:
        return _failed("passage", page, code)
    import recovery

    body = page["body"]
    row = acquire_url.evidence_for_claim(claim, dict(page), claim_id="document-reading")
    meta = {"selector": "acquire_url.evidence_for_claim", "passages_per_page": acquire_url.PASSAGES_PER_PAGE,
            "passage_fallback": recovery.fallback_enabled()}
    if row.get("status") == "truncated":
        return {**_reading("passage", page, "not_read_fetch_truncated", [], ["shipped selector skips fetch-truncated pages"]), **meta}
    if row.get("status") != "ready":
        return {**_reading("passage", page, "no_passage", [], [f"shipped selector: {row.get('status')}"]), **meta}
    segs = [_seg(body, p["start"], p["end"], "passage", rank=i, **({"selector": p["selector"]} if p.get("selector") else {}))
            for i, p in enumerate(row["passages"])]
    return {**_reading("passage", page, "ready", segs, []), **meta}


def read_stored_passages(page: Mapping[str, Any], passages: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Strategy 1 as recorded: the passages a saved run actually sent for this page (by source_id)."""
    code = _failure(page)
    if code:
        return _failed("passage", page, code)
    body = page["body"]
    segs = []
    for i, p in enumerate(passages):
        if p.get("source_id") != page.get("source_id"):
            continue
        start, end = p.get("start"), p.get("end")
        if not acquire_evidence.quote_matches(body, p.get("quote"), start, end):
            raise DocumentReadingError(f"{page.get('source_id')}: stored passage is not an exact slice of the cached body")
        segs.append(_seg(body, start, end, "passage", rank=i))
    return _reading("passage", page, "ready" if segs else "no_passage", segs, ["stored passages of a saved run"])


def chunk_bounds(body: str, chunk_chars: int) -> list[tuple[int, int, bool]]:
    """(start, end, hard_cut) chunks tiling [0, len(body)): contiguous, no gap, no overlap, each <= chunk_chars."""
    if chunk_chars < 1:
        raise DocumentReadingError("chunk_chars must be positive")
    out: list[tuple[int, int, bool]] = []
    start, n = 0, len(body)
    while start < n:
        limit = start + chunk_chars
        if limit >= n:
            out.append((start, n, False))
            break
        cut, hard = None, False
        floor = start + chunk_chars // 2
        for pattern in _CUTS:
            ends = [m.end() for m in pattern.finditer(body, floor, limit)]
            if ends:
                cut = ends[-1]
                break
        if cut is None or cut <= start:
            cut, hard = limit, True
        out.append((start, cut, hard))
        start = cut
    return out


def read_chunked(page: Mapping[str, Any], *, chunk_chars: int = BUDGET_CHARS, escalated_from: str | None = None) -> dict[str, Any]:
    """Strategy 3: the complete stored body as contiguous chunks; nothing is dropped."""
    code = _failure(page)
    if code:
        return _failed("chunked", page, code)
    body = page["body"]
    bounds = [b for b in chunk_bounds(body, chunk_chars) if body[b[0]:b[1]].strip()]  # whitespace-only: recorded as unread blank
    segs = [_seg(body, s, e, "chunk", chunk_index=i, chunk_count=len(bounds), hard_cut=hard)
            for i, (s, e, hard) in enumerate(bounds)]
    extra: dict[str, Any] = {"chunk_chars": chunk_chars, "chunks": len(segs), "hard_cuts": sum(1 for s in segs if s["hard_cut"])}
    if escalated_from:
        extra["escalated_from"] = escalated_from
    notes = [f"escalated from {escalated_from}: body {len(body)} chars over budget {chunk_chars}"] if escalated_from else []
    return _reading("chunked", page, "ready", segs, notes, **extra)


def read_full_document(page: Mapping[str, Any], *, budget_chars: int = BUDGET_CHARS, on_overflow: str = "chunk") -> dict[str, Any]:
    """Strategy 2: the whole stored body as one span. Over budget: complete chunking, or an explicit refusal. Never trims."""
    if on_overflow not in ("chunk", "refuse"):
        raise ValueError("on_overflow must be 'chunk' or 'refuse'")
    code = _failure(page)
    if code:
        return _failed("full_document", page, code)
    body = page["body"]
    if len(body) > budget_chars:
        if on_overflow == "chunk":
            return read_chunked(page, chunk_chars=budget_chars, escalated_from="full_document")
        return _reading("full_document", page, "over_budget", [],
                        [f"over_budget: body {len(body)} chars > budget {budget_chars}; not trimmed, not read"])
    return _reading("full_document", page, "ready", [_seg(body, 0, len(body), "full_document")], [])


def read(strategy: str, claim: str, page: Mapping[str, Any], **kwargs: Any) -> dict[str, Any]:
    if strategy == "passage":
        return read_passages(claim, page)
    if strategy == "full_document":
        return read_full_document(page, **kwargs)
    if strategy == "chunked":
        return read_chunked(page, **kwargs)
    raise ValueError(f"unknown strategy {strategy!r}; use one of {STRATEGIES}")


# ------------------------------------------------------------ verification

def verify_reading(reading: Mapping[str, Any], body: str) -> None:
    """Fail closed: exact slices, matching hash and id, and included + unread == the whole body."""
    doc = reading["document"]
    if reading["status"] == "operational_failure":
        if reading["segments"]:
            raise DocumentReadingError("an operational failure carries segments")
        return
    if sha256_text(body) != doc["content_sha256"]:
        raise DocumentReadingError("document hash does not match the body")
    for seg in reading["segments"]:
        if not acquire_evidence.quote_matches(body, seg["quote"], seg["start"], seg["end"]):
            raise DocumentReadingError(f"segment [{seg['start']}:{seg['end']}] is not an exact slice")
        if seg.get("segment_id") != segment_id(doc["source_id"], doc["content_sha256"], seg["start"], seg["end"]):
            raise DocumentReadingError("segment_id does not match its provenance")
    cov = reading["coverage"]
    ranges = sorted([tuple(r) + ("in",) for r in cov["included"]] + [tuple(r) + ("un",) for r in cov["unread"]])
    cursor = 0
    for start, end, _ in ranges:
        if start != cursor or end <= start:
            raise DocumentReadingError("included and unread ranges do not partition the body")
        cursor = end
    if cursor != len(body) or cov["included_chars"] + cov["unread_chars"] != len(body):
        raise DocumentReadingError("coverage does not add up to the body length")
    if reading["strategy"] == "chunked" and reading["status"] == "ready" and cov["unread_text_chars"]:
        raise DocumentReadingError("a chunked reading left non-blank text unread")
    if cov["unread_text_chars"] != sum(len(body[s:e].strip()) for s, e in cov["unread"]):
        raise DocumentReadingError("unread text count does not match the body")


# ----------------------------------------------------------------- packets

def _prompt_chars() -> int:
    try:
        return len(iterative.PROMPT.read_text(encoding="utf-8"))
    except OSError:
        return 8000


def estimate_tokens(claim: str, spans: Iterable[Mapping[str, Any]], *, prompt_chars: int | None = None) -> int:
    """Same convention as ``iterative.estimate_tokens``: (prompt + claim + sum(span + 200)) // 4 + completion allowance."""
    system = _prompt_chars() if prompt_chars is None else prompt_chars
    chars = system + len(claim) + sum(len(str(s.get("quote") or "")) + SPAN_OVERHEAD_CHARS for s in spans)
    return chars // iterative.CHARS_PER_TOKEN + iterative.COMPLETION_ALLOWANCE


def plan_packets(claim: str, readings: Iterable[Mapping[str, Any]], *, budget_chars: int = BUDGET_CHARS) -> dict[str, Any]:
    """Greedy, order-preserving packing of all segments into judge packets of <= budget_chars evidence each.

    One packet is one judge call. A segment larger than the budget raises (it would be refused by the shipped judge, and
    trimming it would drop text silently)."""
    prompt_chars = _prompt_chars()
    packets: list[list[dict[str, Any]]] = []
    used = 0
    for reading in readings:
        for seg in reading.get("segments") or []:
            size = len(seg["quote"])
            if size > budget_chars:
                raise DocumentReadingError(f"segment of {size} chars exceeds the packet budget {budget_chars}")
            if not packets or used + size > budget_chars:
                packets.append([])
                used = 0
            packets[-1].append({"segment_id": seg["segment_id"], "source_id": reading["document"]["source_id"],
                                "url": reading["document"]["url"], "content_sha256": reading["document"]["content_sha256"],
                                "start": seg["start"], "end": seg["end"], "quote": seg["quote"],
                                **({"chunk_index": seg["chunk_index"]} if "chunk_index" in seg else {})})
            used += size
    tokens = [estimate_tokens(claim, p, prompt_chars=prompt_chars) for p in packets]
    return {
        "version": VERSION,
        "budget_chars": budget_chars,
        "packets": packets,
        "judge_calls": len(packets),
        "evidence_chars": [sum(len(s["quote"]) for s in p) for p in packets],
        "estimated_tokens": tokens,
        "estimated_tokens_total": sum(tokens),
        "estimator": "iterative.estimate_tokens convention: chars // %d + %d completion allowance" % (
            iterative.CHARS_PER_TOKEN, iterative.COMPLETION_ALLOWANCE),
        "over_token_cap": sum(1 for t in tokens if t > iterative.TOKEN_CAP),
    }


def packet_text(plan: Mapping[str, Any]) -> str:
    return "\n".join(s["quote"] for p in plan["packets"] for s in p)
