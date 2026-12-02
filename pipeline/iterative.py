"""Slice 7a: bounded iterative retrieval. At most TWO retrieval rounds per claim.

Round 1 is the shipped pipeline (search -> fetch -> one passage per page -> judge). A second round
runs only when round 1 ended without a decisive, audited answer for an evidence reason:

  judged_insufficient   the judge completed with ``insufficient_evidence`` (citations passed)
  part_uncovered        the compound policy (compound.py) withheld ``supported`` because a part of
                        the claim was not covered by the cited text
  no_relevant_passage   search worked and pages were read, but no passage was relevant to the claim
  pages_unreadable      search worked, every selected page failed to read
  no_source_found       search worked and returned no public URL

It never runs after a decisive verdict, a citation failure, a rate limit, an unavailable search or an
unfinished judgement (those are infrastructure states or final outcomes, not missing evidence).

Round-2 queries are deterministic and targeted (no extra model call): the claim's anchors (numbers,
capitalised names, content words; see citation_audit.py) that do NOT appear in any round-1 passage
are added to the claim's names, and an uncovered compound part gets its own query. Hard caps per
claim: ``MAX_QUERIES`` queries, ``MAX_CANDIDATES`` new candidate URLs, ``MAX_NEW_PAGES`` new page
fetches (URLs already seen in round 1 are excluded), ``MAX_JUDGE_CALLS`` judge call whose estimated
input+output stays under ``TOKEN_CAP`` tokens (else the round stops with ``token_cap``). The judge
sees round-1 passages first, then the new ones, within the judge context limit.

Adoption: the round-2 judgement replaces the round-1 result only if it completed AND its citations
passed; otherwise round 1 stands. Everything is recorded in ``record["retrieval_rounds"]`` (trigger,
queries, new URLs, fetch and judge status, verdict, tokens, stop reason) for the claim card. The flag
is ``FACTTHREAD_ITERATIVE_RETRIEVAL`` (default on in the web app since the hard-set evaluation, evaluation §3A.9;
``search_evidence.investigate`` keeps ``iterative=False`` as its library default so saved baselines stay comparable).
"""

from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping

import acquire_url
import citation_audit
import compound

VERSION = "iterative-1"
ENV = "FACTTHREAD_ITERATIVE_RETRIEVAL"
MAX_ROUNDS = 2
MAX_QUERIES = 2
MAX_CANDIDATES = 5
MAX_NEW_PAGES = 2
MAX_JUDGE_CALLS = 1
TOKEN_CAP = 9000
COMPLETION_ALLOWANCE = 1500
CHARS_PER_TOKEN = 4
MAX_QUERY_WORDS = 12
FINAL = frozenset({"adopted", "kept_round1", "no_new_pages", "no_relevant_new_passage", "token_cap", "judge_failed",
                   "pages_unreadable", "not_triggered"})
PROMPT = Path(__file__).resolve().parents[1] / "config" / "prompts" / "judge_evidence.md"


DEFAULT = "on"  # default-on since 2026-11-27 under the pre-registered criterion (docs/evaluation.md §3A.9)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """The serving default is on; ``off``/``0``/``false``/``no`` disables it."""
    return str((os.environ if env is None else env).get(ENV) or DEFAULT).strip().lower() not in {"off", "0", "false", "no"}


# ------------------------------------------------------------------ trigger

def trigger(record: dict[str, Any]) -> str | None:
    """Why a second round should run, or None. Pure."""
    judge = record.get("judge_status")
    search = record.get("search_status")
    if judge == "completed":
        if record.get("citation_passed") is not True:
            return None
        if (record.get("compound") or {}).get("rule") == "part_uncovered":
            return "part_uncovered"
        if record.get("verdict") == "insufficient_evidence":
            return "judged_insufficient"
        return None
    if judge not in (None, "not_run"):
        return None  # rate limited, failed validation, model error: not an evidence gap
    if search == "source_not_found":
        return "no_source_found"
    if search != "ok":
        return None
    if record.get("fetch_status") == "passage_not_found":
        return "no_relevant_passage"
    if record.get("fetch_status") == "fetch_failed":
        return "pages_unreadable"
    return None


# ------------------------------------------------------------------ queries

_TOKEN_STRIP = ".,;:!?\"'()[]\u201c\u201d\u2018\u2019"


def _tokens_of(claim: str) -> list[str]:
    """Whitespace tokens of the claim, in order, without surrounding punctuation (keeps 10-2, 3-3/4, $1,099)."""
    return [t.strip(_TOKEN_STRIP) for t in claim.split() if t.strip(_TOKEN_STRIP)]


def _kind(token: str) -> tuple[bool, bool, set[str]]:
    """(has a digit, is a name, content stems) for one claim token."""
    has_digit = any(ch.isdigit() for ch in token)
    is_name = bool(citation_audit.names(token))
    return has_digit, is_name, set(citation_audit.content_words(token))


def missing_anchors(claim: str, texts: list[str]) -> list[str]:
    """Claim tokens (in claim order) carrying a number, name or content word that no round-1 passage contains."""
    joined = "\n".join(texts)
    have = citation_audit._stems(joined)
    values = citation_audit._value_set(joined)
    out: list[str] = []
    for token in _tokens_of(claim):
        has_digit, is_name, stems = _kind(token)
        if has_digit:
            mentions = citation_audit._numeric_mentions(token)
            gone = any(not citation_audit._matches(m, values) for m in mentions)
        else:
            stem_set = set(citation_audit.names(token)) | stems
            gone = bool(stem_set) and not (stem_set & have)
        if gone and token not in out:
            out.append(token)
    return out


def _clip(words: list[str]) -> str:
    seen: list[str] = []
    for word in words:
        if word and word.lower() not in [w.lower() for w in seen]:
            seen.append(word)
    return " ".join(seen[:MAX_QUERY_WORDS])


def round_queries(record: dict[str, Any], round1_texts: list[str]) -> list[str]:
    """At most MAX_QUERIES deterministic queries, each different from every round-1 query.

    1. anchors missing from round-1 passages, with the claim's names kept for context (claim order);
    2. an uncovered compound part (compact form), else the claim's names and numbers only.
    """
    import search_evidence as se

    claim = str(record.get("claim") or "")
    tokens = _tokens_of(claim)
    missing = set(missing_anchors(claim, round1_texts))
    anchors = [t for t in tokens if _kind(t)[0] or _kind(t)[1]]
    queries: list[str] = []
    if missing:
        queries.append(_clip([t for t in tokens if t in missing or _kind(t)[1]]))
    uncovered = [p["text"] for p in (record.get("compound") or {}).get("parts") or [] if not p.get("covered")]
    for part in uncovered:
        built = se.build_queries(part, limit=1)
        queries.append(built[0] if built else part)
    queries.append(_clip(anchors))
    done = {str(q.get("query") if isinstance(q, dict) else q).strip().lower() for q in record.get("queries") or []}
    out: list[str] = []
    for query in queries:
        query = re.sub(r"\s+", " ", query).strip()
        if len(query.split()) >= 2 and query.lower() not in done and query not in out:
            out.append(query)
    return out[:MAX_QUERIES]


# ------------------------------------------------------------------ round 2

def _passage_texts(record: dict[str, Any]) -> list[str]:
    texts = [str(p.get("quote") or "") for p in record.get("passages") or []]
    texts += [str((f.get("passage") or {}).get("quote") or "") for f in record.get("fetches") or []]
    return [t for t in texts if t]


def _seen_keys(record: dict[str, Any]) -> set[str]:
    import search_evidence as se

    keys = set()
    for item in list(record.get("fetches") or []) + list(record.get("candidates") or []) + list(record.get("selected") or []):
        for url in (item.get("url"), item.get("final_url")):
            if url:
                keys.add(se._url_key(url))
    return keys


def _combine(round1: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    budget = acquire_url.CONTEXT_LIMIT - 1500
    chosen, seen, used = [], set(), 0
    for fetched in round1 + new:
        passage = fetched.get("passage")
        if not passage or fetched.get("url") in seen:
            continue
        size = len(str(passage.get("quote") or ""))
        if used + size > budget:
            continue
        chosen.append(fetched)
        seen.add(fetched.get("url"))
        used += size
    return chosen


def estimate_tokens(fetches: list[dict[str, Any]], claim: str) -> int:
    try:
        system = len(PROMPT.read_text(encoding="utf-8"))
    except OSError:
        system = 8000
    chars = system + len(claim) + sum(len(str((f.get("passage") or {}).get("quote") or "")) + 200 for f in fetches)
    return chars // CHARS_PER_TOKEN + COMPLETION_ALLOWANCE


def _tokens(sub: dict[str, Any]) -> int | None:
    """Tokens the provider reported for the round-2 judge call; None when not reported (never estimated as 0)."""
    usage = sub.get("call_usage") or {}
    total = usage.get("total_tokens")
    if not isinstance(total, int):
        p, c = usage.get("prompt_tokens"), usage.get("completion_tokens")
        total = p + c if isinstance(p, int) and isinstance(c, int) else None
    return total or None


def run_round2(
    record: dict[str, Any],
    reason: str,
    *,
    search: Callable[..., Any],
    getter: Callable[[str], dict[str, Any]] | None,
    complete: Callable[[str, str], str] | None,
    model: str | None,
    cache_dir: Path,
    sleeper: Callable[[float], None],
    rng: Callable[[], float],
    allow_openrouter_fallback: bool,
    allow_paid: bool,
) -> dict[str, Any]:
    """One bounded extra round. Returns the round summary plus private ``_merged``/``_new`` for adoption."""
    import search_evidence as se

    queries = round_queries(record, _passage_texts(record))
    out: dict[str, Any] = {"round": 2, "trigger": reason, "queries": queries, "new_urls": [], "fetched": 0,
                           "new_passages": 0, "judge_calls": 0, "verdict": None, "citation_passed": None,
                           "tokens": None, "estimated_tokens": None, "status": None}
    if not queries:
        return {**out, "status": "no_new_pages", "note": "no query different from round 1 could be built"}
    sub = se._blank({"id": f"{record['id']}::round2", "claim": record["claim"], "human_label": record.get("human_label")}, 0)
    paused, _ = se._continue_search(sub, search, sleeper=sleeper, rng=rng, tries=0, queries=queries, exclude=_seen_keys(record))
    if paused or sub.get("search_status") == "search_unavailable":
        return {**out, "status": "search_unavailable"}
    sub["candidates"] = sub["candidates"][:MAX_CANDIDATES]
    sub["selected"] = [{"url": i["url"], "title": i["title"], "query": i["query"]}
                       for i in se.select_pages(sub["candidates"], limit=MAX_NEW_PAGES)]
    out["new_urls"] = [i["url"] for i in sub["selected"]]
    if not sub["selected"]:
        return {**out, "status": "no_new_pages"}
    se._continue_fetch(sub, getter=getter, cache_dir=cache_dir)
    new = list(sub.get("fetches") or [])
    out["fetched"] = len(new)
    out["new_passages"] = sum(1 for f in new if f.get("passage"))
    if not any(f.get("fetch_status") in citation_audit.READ_OK for f in new):
        return {**out, "status": "pages_unreadable", "_new": new}
    if not out["new_passages"]:
        return {**out, "status": "no_relevant_new_passage", "_new": new}
    combined = _combine([f for f in record.get("fetches") or [] if f.get("passage")], new)
    out["estimated_tokens"] = estimate_tokens(combined, record["claim"])
    if out["estimated_tokens"] > TOKEN_CAP:
        return {**out, "status": "token_cap", "_new": new}
    merged = se._blank({"id": f"{record['id']}::round2judge", "claim": record["claim"], "human_label": record.get("human_label")}, 0)
    merged["fetches"] = copy.deepcopy(combined)
    merged["selected"] = [{"url": f["url"], "title": f.get("title") or "", "query": "round2"} for f in combined]
    merged["search_status"] = "ok"
    merged["fetch_status"] = "ok"
    import cancellation

    with cancellation.labels(round=2):   # ledger: this request is the iterative-retrieval judge
        se._judge_record(merged, getter=getter, judge="llm", model=model, allow_openrouter_fallback=allow_openrouter_fallback,
                         allow_paid=allow_paid, cache_dir=cache_dir, complete=complete, sleeper=sleeper, rng=rng,
                         input_source_url=record.get("article_source_url"))
    out["judge_calls"] = 1
    out["tokens"] = _tokens(merged)
    if merged.get("judge_status") == "rate_limited":
        return {**out, "status": "judge_rate_limited", "_new": new, "_judged": merged}
    done = merged.get("judge_status") == "completed" and merged.get("verdict") in acquire_url.VERDICTS
    out["verdict"] = merged.get("verdict") if done else None
    out["citation_passed"] = merged.get("citation_passed") if done else None
    if not done or merged.get("citation_passed") is not True:
        return {**out, "status": "judge_failed", "judge_status": merged.get("judge_status"), "_new": new, "_judged": merged}
    return {**out, "status": "judged", "_merged": merged, "_new": new, "_judged": merged}


def _snapshot(record: dict[str, Any]) -> dict[str, Any]:
    keep = ("verdict", "explanation", "evidence_refs", "validation_status", "citation_passed", "judge_status",
            "search_status", "fetch_status", "sufficient_evidence_found", "compound",
            "limitations", "attribution_check", "content_check", "document_scope")
    return copy.deepcopy({k: record.get(k) for k in keep})


def _adopt(record: dict[str, Any], merged: dict[str, Any], new: list[dict[str, Any]]) -> None:
    for key in ("verdict", "explanation", "evidence_refs", "validation_status", "citation_passed", "judge_status",
                "passages", "sources", "document_scope", "provider", "model",
                "limitations", "attribution_check", "content_check"):
        if key in merged:   # Phase 1 remediation: the current conclusion is the adopted assessment only;
            record[key] = copy.deepcopy(merged[key])   # round 1 stays in retrieval_rounds.round1 (history)
    have = {f.get("url") for f in record.get("fetches") or []}
    for fetched in merged.get("fetches") or []:
        if fetched.get("url") not in have:
            record.setdefault("fetches", []).append({**fetched, "round": 2})
            have.add(fetched.get("url"))
    for fetched in new:
        if fetched.get("url") not in have:
            record.setdefault("fetches", []).append({**fetched, "round": 2})
            have.add(fetched.get("url"))
    record["evidence_found"] = True
    record["relevant_passage_found"] = True
    record["fetch_status"] = "ok"
    record["sufficient_evidence_found"] = record.get("verdict") in {"supported", "refuted"}
    record["limitations"] = [x for x in record.get("limitations") or [] if "does not visibly cover every part" not in str(x)]
    record.pop("compound", None)


def _merge_usage(first: dict[str, Any] | None, second: dict[str, Any] | None) -> dict[str, Any] | None:
    """Sum two CallMeter summaries (round 1 + round 2). An unknown cost stays unknown."""
    if not second:
        return first
    if not first:
        return copy.deepcopy(second)
    out = copy.deepcopy(first)
    for key in ("calls", "prompt_tokens", "completion_tokens", "cost_reported_calls", "request_attempts",
                "successful_calls", "cache_hits", "failed_attempts"):
        if key in first or key in second:
            out[key] = int(first.get(key) or 0) + int(second.get(key) or 0)
    out["elapsed_s"] = round(float(first.get("elapsed_s") or 0) + float(second.get("elapsed_s") or 0), 3)
    a, b = first.get("cost_usd"), second.get("cost_usd")
    out["cost_usd"] = round(a + b, 8) if isinstance(a, int | float) and isinstance(b, int | float) else "unknown"
    out["served_models"] = list(dict.fromkeys(list(first.get("served_models") or []) + list(second.get("served_models") or [])))
    out["requests"] = list(first.get("requests") or []) + [{**r, "round": 2} for r in second.get("requests") or []]
    return out


def _account_round2(record: dict[str, Any], judged: dict[str, Any] | None) -> None:
    """Every round-2 judge request is part of this run's record (adopted or not): judge_requests and call_usage."""
    if not judged:
        return
    extra = [{**row, "round": 2} for row in judged.get("judge_requests") or []]
    if extra:
        record["judge_requests"] = list(record.get("judge_requests") or []) + extra
    if judged.get("call_usage"):
        record["call_usage"] = _merge_usage(record.get("call_usage"), judged.get("call_usage"))


def _keep_new_fetches(record: dict[str, Any], new: list[dict[str, Any]]) -> None:
    have = {f.get("url") for f in record.get("fetches") or []}
    for fetched in new or []:
        if fetched.get("url") not in have:
            record.setdefault("fetches", []).append({**fetched, "round": 2, "passage": fetched.get("passage")})
            have.add(fetched.get("url"))


def apply(
    claims: list[dict[str, Any]],
    *,
    only: set[str] | None,
    search: Callable[..., Any] | None,
    getter: Callable[[str], dict[str, Any]] | None,
    complete: Callable[[str, str], str] | None,
    model: str | None,
    cache_dir: Path,
    sleeper: Callable[[float], None],
    rng: Callable[[], float],
    allow_openrouter_fallback: bool,
    allow_paid: bool,
    compound_policy: bool = False,
    progress: Callable[[str, dict[str, Any]], None] | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> None:
    """Run at most one extra round per claim; resumable (a finished round is never re-run)."""
    import search_evidence as se

    search = search or se.configured_search
    for record in claims:
        if only and record["id"] not in only:
            continue
        state = record.get("retrieval_rounds") or {}
        if state.get("status") in FINAL:
            continue
        reason = state.get("trigger") or trigger(record)
        if reason is None:
            if record.get("judge_status") == "completed" or record.get("search_status") in {"ok", "source_not_found"}:
                record["retrieval_rounds"] = {"version": VERSION, "rounds_run": 1, "status": "not_triggered", "trigger": None,
                                              "caps": caps(), "round1": None, "round2": None}
            continue
        se._report(progress, "judge", record)
        round1 = state.get("round1") or _snapshot(record)
        result = run_round2(record, reason, search=search, getter=getter, complete=complete, model=model, cache_dir=cache_dir,
                            sleeper=sleeper, rng=rng, allow_openrouter_fallback=allow_openrouter_fallback, allow_paid=allow_paid)
        merged, new = result.pop("_merged", None), result.pop("_new", None)
        judged = result.pop("_judged", None)
        status = result["status"]
        round1_requests = copy.deepcopy(record.get("judge_requests") or [])
        round1_usage = copy.deepcopy(record.get("call_usage"))
        if status in {"search_unavailable", "judge_rate_limited"}:
            final = "pending"  # infrastructure: retried on resume, never recorded as an outcome
        elif status == "judged":
            _adopt(record, merged, new or [])
            record["judge_requests"], record["call_usage"] = round1_requests, round1_usage
            if compound_policy:
                compound.apply(record)
            final = "adopted"
        else:
            _keep_new_fetches(record, new or [])
            final = status if status in FINAL else "kept_round1"
        _account_round2(record, judged)
        record["retrieval_rounds"] = {"version": VERSION, "rounds_run": 2 if final != "pending" else 1, "status": final,
                                      "trigger": reason, "caps": caps(), "round1": round1, "round2": result}
        se._report(progress, "judge", record)
        if checkpoint:
            checkpoint()


def caps() -> dict[str, int]:
    return {"max_rounds": MAX_ROUNDS, "max_queries": MAX_QUERIES, "max_candidates": MAX_CANDIDATES,
            "max_new_pages": MAX_NEW_PAGES, "max_judge_calls": MAX_JUDGE_CALLS, "token_cap": TOKEN_CAP}


def pending(record: dict[str, Any]) -> bool:
    return (record.get("retrieval_rounds") or {}).get("status") == "pending"
