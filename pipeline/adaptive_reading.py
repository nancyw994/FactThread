"""Adaptive evidence reading (``adaptive-reading-1``). EXPERIMENTAL, isolated, default off, not used by production.

Problem: pages already fetched are not fully sent to the judge (``acquire_url.PASSAGES_PER_PAGE = 1``). This module
builds ONE evidence packet per claim (the current judge budget: one packet / one judge call per retrieval round,
``iterative.MAX_JUDGE_CALLS = 1``, plus the shipped repair) from the same fetched pages:

* short page (``len(body) <= short_page_chars``, initial value 12,000, an argument): the whole stored body;
* long page: several non-overlapping passages from the shipped ranking code, reused, not reimplemented:
  ``acquire_url._best_paragraph`` (shipped selector, primary passage), ``acquire_url._ranked_passages`` (shipped
  multi-passage path: ``passages.select`` with BM25 fused by RRF, primary kept first) for top-k, and
  ``passages.rank`` / ``passages.passes_gate`` / ``passages.tokenize`` for complementary selection.

Complementary selection (``mode="complementary"``) starts from the shipped primary passage, then repeatedly adds the
ranked candidate (top ``POOL`` of ``passages.rank(..., "rrf")``) that adds the most facets (numbers, dates, capitalised
names: ``failure_modes.key_terms`` of the candidate's own text) not yet in the packet, claim terms weighted 2. A
candidate is eligible when it passes the shipped gate, or holds an uncovered claim term and at least 2 claim terms.
Overlapping and near-duplicate candidates (token Jaccard >= ``NEAR_DUP``) are skipped. A candidate is NEVER excluded
because its numbers differ from the claim's (that may be refuting evidence): differing numbers count as new facets.

Global budget for the whole packet (all pages of a claim): evidence characters <= ``global_chars`` (default
``judge_evidence.EVIDENCE_CHAR_LIMIT`` = 12,000, above which the shipped judge refuses to call the model) AND estimated
tokens <= ``token_budget`` (default ``iterative.TOKEN_CAP``), using ``document_reading.estimate_tokens``, which is the
``iterative.estimate_tokens`` rule (chars // 4 + 1,500 completion allowance). Packing is deterministic:
tier 0 = each page's rank-0 piece in page (fetch) order; tier 1 = full text of short pages in page order, replacing
that page's passages; tier 2.. = remaining passages round-robin by rank across pages. A piece that does not fit is
omitted whole (never trimmed) and recorded in ``omitted`` with ``reason: global_budget``; its text shows as unread.

Provenance and coverage use ``document_reading`` (exact slices, ``segment_id``, page hash, included/unread ranges,
fetch truncation, unconfirmed completeness; ``verify_reading`` fails closed). Pieces have the span shape
``{source_id, quote, start, end}`` accepted unchanged by ``judge_evidence.validate_refs``, ``citation_audit.layer1``
and ``evidence_ids.build_spans`` (checked in tests; this module does not import ``evidence_ids``). Operational
failures keep ``document_reading`` codes; a read page with nothing selected is ``no_passage``. No verdicts here.

Flag ``FACTTHREAD_ADAPTIVE_READING`` (``recovery._flag`` convention, default off). When on, it switches the
production check path to the D6k packet (``PRODUCT``) AND the Evidence-ID citation protocol together:
``search_evidence._judge_record`` imports this module lazily inside the flag branch (LLM judge only) and
``acquire_url.judge_acquired`` refuses an adaptive packet without Evidence-ID (and Evidence-ID without an adaptive
packet), so adaptive reading with legacy citations (pilot arm B, STOP) cannot be configured. Flag off: not imported.

Citation hygiene (P1, ``citation_hygiene.VERSION``, Nancy 2026-11-30; ``hygiene=True`` in ``PRODUCT`` only): every
candidate piece (shipped primary, complementary pool candidates and the full short page; complementary mode only) is
passed through ``citation_hygiene.trim`` BEFORE selection and packing, so navigation, consent/ads, reference lists
and leading raw infobox markup at a piece's edges are not sent, and an all-boilerplate piece does not take a slot.
The trimmed piece is still the exact slice ``body[start:end]`` (new offsets), so Evidence-IDs are computed from the
new offsets by ``evidence_ids.build_spans`` as before. Every trim/drop is listed in ``packet["hygiene_log"]``.
``hygiene=False`` (the default of ``build_packet``) reproduces the pilot / v5 packets exactly.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

import acquire_url
import citation_hygiene
import document_reading as dr
import failure_modes as fm
import iterative
import judge_evidence
import passages as ranked
import recovery

VERSION = "adaptive-reading-1"
ENV = "FACTTHREAD_ADAPTIVE_READING"
SHORT_PAGE_CHARS = 12000          # initial value only; pass short_page_chars to change it
GLOBAL_CHARS = judge_evidence.EVIDENCE_CHAR_LIMIT
TOKEN_BUDGET = iterative.TOKEN_CAP
PASSAGES_PER_PAGE = 3
POOL = 12
NEAR_DUP = 0.6
MODES = ("single", "top_k", "complementary")


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return recovery._flag(ENV, env)


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _overlaps(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return a["start"] < b["end"] and b["start"] < a["end"]


def facets(text: str) -> set[str]:
    """Numbers, dates (years, month names) and capitalised names in ``text`` (``failure_modes.key_terms``)."""
    return set(fm.key_terms(text))


def _piece(body: str, start: int, end: int, role: str, rank: int, selector: str) -> dict[str, Any]:
    return {"start": start, "end": end, "quote": body[start:end], "role": role, "rank": rank, "selector": selector}


def _clean(body: str, start: int, end: int, log: list[dict[str, Any]] | None, what: str) -> tuple[int, int] | None:
    """Hygiene-trimmed bounds (``log`` given) or the original bounds (``log`` None, hygiene off)."""
    if log is None:
        return start, end
    out = citation_hygiene.trim(body, start, end)
    if out["action"] != "kept":
        log.append({"piece": what, "start": start, "end": end, "new_start": out["start"], "new_end": out["end"],
                    "action": out["action"], "reasons": out["reasons"], "chars_removed": out["chars_removed"]})
    return None if out["action"] == "dropped" else (out["start"], out["end"])


def _complementary(claim: str, body: str, primary: dict[str, Any] | None, k: int,
                   covered: set[str], chosen_tokens: list[set[str]],
                   log: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    cterms = set(fm.key_terms(claim))
    chosen: list[dict[str, Any]] = []
    if primary is not None:
        bounds = _clean(body, primary["start"], primary["end"], log, "primary")
        if bounds is not None:
            first = _piece(body, *bounds, "passage", 0, "shipped")
            chosen.append(first)
            covered |= facets(first["quote"])
            chosen_tokens.append(set(ranked.tokenize(first["quote"])))
    pool = []
    for pos, unit in enumerate(ranked.rank(claim, body, "rrf")[:POOL]):
        if log is not None:  # hygiene on: candidates are judged on their trimmed text; all-boilerplate ones never compete
            if not _exact_slice(body, unit):
                continue
            bounds = _clean(body, unit["start"], unit["end"], log, f"complementary_rrf_{pos}")
            if bounds is None:
                continue
            unit = {**unit, "start": bounds[0], "end": bounds[1], "text": body[bounds[0]:bounds[1]]}
        f = facets(unit["text"])
        gated = ranked.passes_gate(claim, unit["text"])
        pool.append((pos, unit, f, gated, set(ranked.tokenize(unit["text"]))))
    while len(chosen) < k:
        best = None
        for pos, unit, f, gated, toks in pool:
            if any(_overlaps(unit, c) for c in chosen) or any(_jaccard(toks, t) >= NEAR_DUP for t in chosen_tokens):
                continue
            new = f - covered
            if not gated and not ((cterms & new) and len(cterms & f) >= 2):
                continue
            gain = 2 * len(cterms & new) + len(new)
            if gain and (best is None or gain > best[0]):
                best = (gain, pos, unit, f, toks)
        if best is None:
            break
        _, pos, unit, f, toks = best
        if not _exact_slice(body, unit):
            break
        chosen.append(_piece(body, unit["start"], unit["end"], "passage", len(chosen), f"complementary_rrf_{pos}"))
        covered |= f
        chosen_tokens.append(toks)
    return chosen


def _exact_slice(body: str, unit: Mapping[str, Any]) -> bool:
    import acquire_evidence

    return acquire_evidence.quote_matches(body, unit["text"], unit["start"], unit["end"])


def page_passages(claim: str, page: Mapping[str, Any], mode: str, k: int = PASSAGES_PER_PAGE, *,
                  covered: set[str] | None = None, chosen_tokens: list[set[str]] | None = None,
                  hygiene_log: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Ranked, non-overlapping passages of one readable page, rank 0 first. ``hygiene_log`` (a list) turns P1
    citation hygiene on and receives one entry per trimmed or dropped piece; None (default) leaves pieces as they are."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; use one of {MODES}")
    body, sid = page["body"], page["source_id"]
    primary = acquire_url._best_paragraph(claim, sid, body)
    if mode == "single":
        return [_piece(body, primary["start"], primary["end"], "passage", 0, "shipped")] if primary else []
    if mode == "top_k":
        first, extras = acquire_url._ranked_passages(claim, sid, body, primary, k)
        if first is None:
            return []
        items = [first, *extras]
        return [_piece(body, p["start"], p["end"], "passage", i, p.get("selector") or ("shipped" if i == 0 else "rrf"))
                for i, p in enumerate(items)]
    return _complementary(claim, body, primary, k, covered if covered is not None else set(),
                          chosen_tokens if chosen_tokens is not None else [], hygiene_log)


def build_packet(claim: str, pages: Iterable[Mapping[str, Any]], *, mode: str = "complementary",
                 full_short: bool = True, short_page_chars: int = SHORT_PAGE_CHARS, k: int = PASSAGES_PER_PAGE,
                 global_chars: int = GLOBAL_CHARS, token_budget: int = TOKEN_BUDGET,
                 hygiene: bool = False) -> dict[str, Any]:
    """One judge packet for a claim within the global budget, with per-page readings and an omitted list.
    ``hygiene=True`` (complementary mode) applies P1 citation hygiene to every candidate piece (module docstring)."""
    if short_page_chars < 1 or global_chars < 1 or token_budget < 1:
        raise ValueError("thresholds and budgets must be positive")
    if hygiene and mode != "complementary":
        raise ValueError("citation hygiene is wired for the complementary (D6k) mode only")
    pages = list(pages)
    prompt_chars = dr._prompt_chars()
    covered: set[str] = set()
    chosen_tokens: list[set[str]] = []
    cands: dict[int, list[dict[str, Any]]] = {}
    full: dict[int, dict[str, Any]] = {}
    status: dict[int, str] = {}
    hygiene_log: list[dict[str, Any]] = []
    for i, page in enumerate(pages):
        code = dr._failure(page)
        if code:
            status[i] = "operational_failure"
            continue
        if page.get("truncated"):
            status[i] = "not_read_fetch_truncated"  # same as the shipped selector
            continue
        page_log: list[dict[str, Any]] | None = [] if hygiene else None
        cands[i] = page_passages(claim, page, mode, k, covered=covered, chosen_tokens=chosen_tokens,
                                 hygiene_log=page_log)
        if full_short and len(page["body"]) <= short_page_chars:
            bounds = _clean(page["body"], 0, len(page["body"]), page_log, "full_short_page")
            if bounds is not None:
                full[i] = _piece(page["body"], *bounds, "full_document", 0, "full_short_page")
        for entry in page_log or []:
            hygiene_log.append({"page": i, "source_id": page["source_id"], **entry})
    picked: dict[int, list[dict[str, Any]]] = {i: [] for i in cands}
    omitted: list[dict[str, Any]] = []
    used = {"chars": 0, "spans": 0}

    def fits(extra_chars: int, extra_spans: int) -> bool:
        chars = used["chars"] + extra_chars
        tokens = (prompt_chars + len(claim) + chars + dr.SPAN_OVERHEAD_CHARS * (used["spans"] + extra_spans)) \
            // iterative.CHARS_PER_TOKEN + iterative.COMPLETION_ALLOWANCE
        return chars <= global_chars and tokens <= token_budget

    def take(i: int, piece: dict[str, Any]) -> None:
        if fits(len(piece["quote"]), 1):
            picked[i].append(piece)
            used["chars"] += len(piece["quote"])
            used["spans"] += 1
        else:
            omitted.append({"page": i, "source_id": pages[i]["source_id"], "start": piece["start"], "end": piece["end"],
                            "chars": len(piece["quote"]), "role": piece["role"], "rank": piece["rank"], "reason": "global_budget"})

    for i in sorted(cands):                       # tier 0: rank-0 piece of each page
        if cands[i]:
            take(i, cands[i][0])
    upgraded: set[int] = set()
    for i in sorted(full):                        # tier 1: full short pages replace that page's passages
        piece, current = full[i], picked[i]
        delta = len(piece["quote"]) - sum(len(p["quote"]) for p in current)
        if fits(delta, 1 - len(current)):
            used["chars"] += delta
            used["spans"] += 1 - len(current)
            picked[i] = [piece]
            upgraded.add(i)
        else:
            omitted.append({"page": i, "source_id": pages[i]["source_id"], "start": piece["start"], "end": piece["end"],
                            "chars": len(piece["quote"]), "role": "full_document", "rank": 0, "reason": "global_budget"})
    for r in range(1, max((len(c) for c in cands.values()), default=0)):   # tier 2..: round-robin by rank
        for i in sorted(cands):
            if i in upgraded or r >= len(cands[i]):
                continue
            take(i, cands[i][r])
    readings = []
    for i, page in enumerate(pages):
        if status.get(i) == "operational_failure":
            readings.append(dr._failed("adaptive", page, dr._failure(page)))
            continue
        if status.get(i) == "not_read_fetch_truncated":
            readings.append(dr._reading("adaptive", page, "not_read_fetch_truncated", [], ["fetch-truncated page not read, as in the shipped selector"]))
            continue
        segs = sorted(picked[i], key=lambda p: p["start"])
        dropped = [o for o in omitted if o["page"] == i]
        st = "ready" if segs else ("omitted_global_budget" if dropped else "no_passage")
        notes = [f"{len(dropped)} piece(s) omitted for the global budget, recorded as unread"] if dropped else []
        reading = dr._reading("adaptive", page, st, [dict(s) for s in segs], notes, page_kind="short" if len(page["body"]) <= short_page_chars else "long")
        dr.verify_reading(reading, page["body"])
        readings.append(reading)
    plan = dr.plan_packets(claim, [r for r in readings if r["status"] == "ready"], budget_chars=global_chars)
    if plan["judge_calls"] > 1:
        raise dr.DocumentReadingError("adaptive packet would need more than one judge call")
    return {
        "version": VERSION, "mode": mode, "full_short": full_short, "short_page_chars": short_page_chars, "k": k,
        "global_chars": global_chars, "token_budget": token_budget,
        "estimator": plan["estimator"], "readings": readings, "omitted": omitted, "plan": plan,
        "evidence_chars": used["chars"], "judge_calls": plan["judge_calls"],
        "estimated_tokens": plan["estimated_tokens_total"],
        **({"hygiene": citation_hygiene.VERSION, "hygiene_log": hygiene_log} if hygiene else {}),
    }


ARMS = {
    "A_single": {"mode": "single", "full_short": False},
    "B_top3": {"mode": "top_k", "full_short": False},
    "C_full_short_top3": {"mode": "top_k", "full_short": True},
    "D_full_short_complementary": {"mode": "complementary", "full_short": True},
}


# Production configuration "D6k" (pilot arm C, Nancy 2026-11-30): every value explicit, none taken from the
# diagnostic defaults above (SHORT_PAGE_CHARS stays 12,000 for the offline diagnostics only). Used only together
# with the Evidence-ID citation protocol (search_evidence._judge_record -> acquire_url.judge_acquired), never alone.
# ``hygiene`` (P1 citation hygiene, Nancy 2026-11-30) is the only addition to the pilot-C values; with it False the
# packet is byte-for-byte the v5 Candidate packet (checked by the offline replay).
PRODUCT = {"mode": "complementary", "full_short": True, "short_page_chars": 6000, "k": 3,
           "global_chars": 12000, "token_budget": 9000, "hygiene": True}


def packet_if_enabled(claim: str, pages: Iterable[Mapping[str, Any]], *, env: Mapping[str, str] | None = None,
                      **kwargs: Any) -> dict[str, Any] | None:
    """None unless ``FACTTHREAD_ADAPTIVE_READING`` is on; otherwise the D6k packet (``PRODUCT``)."""
    if not enabled(env):
        return None
    return build_packet(claim, pages, **{**PRODUCT, **kwargs})


def judge_passages(packet: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The packet as shipped-judge passages ``{source_id, url, quote, start, end}``."""
    return [{k: s[k] for k in ("source_id", "url", "quote", "start", "end")} for p in packet["plan"]["packets"] for s in p]
