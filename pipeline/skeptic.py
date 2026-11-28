"""Slice 6: an independent counter-search arm and a deterministic adjudication.

The single-agent pipeline searches with queries built from the claim and judges what it fetched. This
module adds a SECOND arm that tries to find the opposite:

1. ``generate_queries`` asks the model for an adversarial and a neutral query from the claim text ONLY.
   The primary verdict, its passages and its pages are never sent (tests assert this), so the arm
   cannot anchor on the support verdict.
2. The counter arm runs its own search and fetch (pages the primary arm already read are excluded) and
   its own passages are judged by the same judge in a separate call.
3. ``decide`` is a pure function over the two outcomes. Conflicting credible evidence (one arm
   decisively supports, the other decisively refutes, both with passing citation audits) is a conflict.
   At most ``MAX_ROUNDS`` targeted rounds try to resolve it with one extra, combined judgement each;
   if none resolves it the published result is an abstention (``insufficient_evidence``, reason
   ``unresolved_conflict``). The conflict and both sides stay on the record.

Counter-search status recorded for the claim card: ``ran`` (counter passages were judged),
``none_found`` (the search worked but produced no readable, relevant page), ``failed`` (query
generation, search, fetch or judge did not complete: this is not "nothing found"), ``not_run``.

Adjudication rules (stored as ``adjudication.rule``):
S1 both arms decisive and equal -> keep (corroborated)
S2 primary decisive, counter silent or unusable -> keep
S3 both decisive and different -> conflict, resolve in <= MAX_ROUNDS targeted rounds else abstain
S4 primary not decisive -> keep the primary result (counter evidence is recorded, not adopted)
S5 primary not decisive, counter decisive and cited -> adopt the counter verdict ONLY under the
   optional ``rescue`` policy (off by default; measured separately, never silently on)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

import acquire_url

ROOT = Path(__file__).resolve().parents[1]
PROMPT = ROOT / "config" / "prompts" / "skeptic_queries.md"
VERSION = "skeptic-1"
MAX_ROUNDS = 2
DECISIVE = ("supported", "refuted")
_WORDS = re.compile(r"\s+")


# ------------------------------------------------------------- queries

def generate_queries(claim: str, complete: Callable[[str, str], str]) -> tuple[list[dict[str, str]], str | None]:
    """(queries, error). Only the claim text is sent. A bad reply is an error, never a substitute query."""
    system = PROMPT.read_text(encoding="utf-8")
    import cancellation

    cancellation.check()
    try:
        text = complete(system, json.dumps({"claim": claim}, ensure_ascii=False))
        data = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except RuntimeError:
        raise
    except Exception as exc:  # noqa: BLE001 - malformed reply is recorded as a failure
        return [], f"counter-query reply was not usable JSON ({type(exc).__name__})"
    out: list[dict[str, str]] = []
    for kind in ("adversarial", "neutral"):
        query = data.get(kind) if isinstance(data, dict) else None
        if not isinstance(query, str):
            continue
        query = _WORDS.sub(" ", query.replace('"', " ")).strip()
        if 2 <= len(query.split()) <= 20 and query.lower() != claim.strip().lower() and query not in [q["query"] for q in out]:
            out.append({"kind": kind, "query": query})
    if not out:
        return [], "counter-query reply contained no usable query"
    return out, None


# ------------------------------------------------------------ adjudicate

def decisive(verdict: Any, citation_passed: Any) -> bool:
    return verdict in DECISIVE and citation_passed is True


def decide(primary: dict[str, Any], counter: dict[str, Any] | None, *, rescue: bool = False) -> dict[str, Any]:
    """Pure adjudication of the first pass. ``primary`` / ``counter`` carry ``verdict`` and ``citation_passed``."""
    p_verdict = primary.get("verdict")
    c = counter or {}
    c_status = c.get("status") or "not_run"
    c_verdict = c.get("verdict") if c_status == "ran" else None
    p_ok = decisive(p_verdict, primary.get("citation_passed"))
    c_ok = c_status == "ran" and decisive(c_verdict, c.get("citation_passed"))
    out = {"primary_verdict": p_verdict, "counter_status": c_status, "counter_verdict": c_verdict,
           "conflict": False, "rule": None, "state": None, "final_verdict": p_verdict, "reason_code": None}
    if p_ok and c_ok and p_verdict == c_verdict:
        return {**out, "rule": "S1", "state": "corroborated"}
    if p_ok and c_ok:
        return {**out, "rule": "S3", "state": "conflict", "conflict": True}
    if p_ok:
        state = "counter_silent" if c_status != "ran" or c_verdict not in DECISIVE else "counter_unusable"
        return {**out, "rule": "S2", "state": state}
    if rescue and c_ok:
        return {**out, "rule": "S5", "state": "rescued", "final_verdict": c_verdict}
    return {**out, "rule": "S4", "state": "primary_not_decisive"}


# ------------------------------------------------------------ counter arm

def _url_keys(record: dict[str, Any]) -> set[str]:
    import search_evidence

    keys = set()
    for fetched in record.get("fetches") or []:
        for url in (fetched.get("url"), fetched.get("final_url")):
            if url:
                keys.add(search_evidence._url_key(url))
    for item in record.get("candidates") or []:
        keys.add(search_evidence._url_key(item["url"]))
    return keys


def _compact(sub: dict[str, Any]) -> dict[str, Any]:
    keep = ("verdict", "explanation", "evidence_refs", "validation_status", "citation_passed", "judge_status", "limitations")
    out = {k: sub.get(k) for k in keep if k in sub}
    out["candidates"] = [{"url": c["url"], "title": c.get("title"), "query": c.get("query")} for c in sub.get("candidates") or []]
    out["fetches"] = [
        {"url": f.get("url"), "final_url": f.get("final_url"), "fetch_status": f.get("fetch_status"), "content_sha256": f.get("content_sha256"),
         "passage": f.get("passage")} for f in sub.get("fetches") or []]
    out["passages"] = list(sub.get("passages") or [])
    out["sources"] = list(sub.get("sources") or [])
    return out


def run_counter_arm(
    record: dict[str, Any],
    *,
    search: Callable[..., Any],
    getter: Callable[[str], dict[str, Any]] | None,
    complete: Callable[[str, str], str] | None,
    query_complete: Callable[[str, str], str],
    model: str | None,
    cache_dir: Path,
    sleeper: Callable[[float], None],
    rng: Callable[[], float],
    allow_openrouter_fallback: bool,
    allow_paid: bool,
) -> dict[str, Any]:
    """Independent retrieval and judgement for ``record["claim"]``. Never reads the primary verdict or passages."""
    import search_evidence as se

    base: dict[str, Any] = {"version": VERSION, "status": "failed", "reason": None, "queries": [], "query_source": "model"}
    try:
        queries, error = generate_queries(record["claim"], query_complete)
    except RuntimeError as exc:
        return {**base, "reason": f"query generation did not complete ({str(exc)[:120]})"}
    if error:
        return {**base, "reason": error}
    base["queries"] = queries
    sub = se._blank({"id": f"{record['id']}::counter", "claim": record["claim"], "human_label": record.get("human_label")}, 0)
    paused, _ = se._continue_search(sub, search, sleeper=sleeper, rng=rng, tries=0,
                                    queries=[q["query"] for q in queries], exclude=_url_keys(record))
    if paused or sub["search_status"] == "search_unavailable":
        return {**base, "reason": "counter search was unavailable or rate limited", "search_status": sub["search_status"]}
    if not sub["candidates"]:
        return {**base, "status": "none_found", "reason": "the counter search returned no new public pages", "search_status": sub["search_status"]}
    se._continue_fetch(sub, getter=getter, cache_dir=cache_dir)
    if sub["fetch_status"] == "fetch_failed":
        return {**base, "reason": "every counter page failed to read", "search_status": "ok", "arm": _compact(sub)}
    if not sub["passages"]:
        return {**base, "status": "none_found", "reason": "the counter pages had no passage relevant to the claim",
                "search_status": "ok", "arm": _compact(sub)}
    se._judge_record(sub, getter=getter, judge="llm", model=model, allow_openrouter_fallback=allow_openrouter_fallback,
                     allow_paid=allow_paid, cache_dir=cache_dir, complete=complete, sleeper=sleeper, rng=rng)
    if sub.get("judge_status") != "completed" or sub.get("verdict") not in acquire_url.VERDICTS:
        return {**base, "reason": f"counter judgement did not complete ({sub.get('judge_status')})", "search_status": "ok", "arm": _compact(sub)}
    arm = _compact(sub)
    return {**base, "status": "ran", "reason": None, "search_status": "ok", "verdict": sub["verdict"],
            "citation_passed": sub.get("citation_passed"), "explanation": sub.get("explanation"), "arm": arm}


# ---------------------------------------------------------- targeted rounds

def _first_words(text: str, n: int = 25) -> str:
    return " ".join(_WORDS.sub(" ", text).split()[:n])


def round_queries(record: dict[str, Any], counter: dict[str, Any], round_no: int) -> list[str]:
    """Deterministic, claim- and evidence-derived queries for a targeted resolution round."""
    import search_evidence as se

    compact = se.build_queries(record["claim"], limit=1)[0]
    if round_no == 1:
        neutral = next((q["query"] for q in counter.get("queries") or [] if q["kind"] == "neutral"), compact)
        return [f"{neutral} official statement", f"{compact} primary source"]
    refs = (counter.get("arm") or {}).get("evidence_refs") or []
    quote = next((r.get("quote") for r in refs if r.get("quote")), "") or compact
    return [_first_words(quote), f"{compact} official record"]


def resolve_round(
    record: dict[str, Any],
    counter: dict[str, Any],
    round_no: int,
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
    seen_keys: set[str],
) -> dict[str, Any]:
    """One targeted round: fetch up to two NEW pages, then judge ALL evidence together (primary first)."""
    import search_evidence as se

    queries = round_queries(record, counter, round_no)
    sub = se._blank({"id": f"{record['id']}::round{round_no}", "claim": record["claim"], "human_label": record.get("human_label")}, 0)
    paused, _ = se._continue_search(sub, search, sleeper=sleeper, rng=rng, tries=0, queries=queries, exclude=seen_keys)
    sub["selected"] = [{"url": i["url"], "title": i["title"], "query": i["query"]} for i in se.select_pages(sub["candidates"], limit=2)]
    new_urls = [i["url"] for i in sub["selected"]]
    out: dict[str, Any] = {"round": round_no, "queries": queries, "new_urls": new_urls, "verdict": None, "citation_passed": None, "status": "no_new_pages"}
    if paused:
        return {**out, "status": "search_unavailable"}
    se._continue_fetch(sub, getter=getter, cache_dir=cache_dir)
    arm_fetches = list((counter.get("arm") or {}).get("fetches") or [])
    combined = _combine(record, arm_fetches, sub.get("fetches") or [])
    if not any(f.get("passage") for f in sub.get("fetches") or []):
        return {**out, "status": "no_relevant_new_passage"}
    merged = se._blank({"id": f"{record['id']}::resolve{round_no}", "claim": record["claim"], "human_label": record.get("human_label")}, 0)
    merged["fetches"] = combined
    merged["selected"] = [{"url": f["url"], "title": f.get("title") or "", "query": "resolution"} for f in combined]
    se._judge_record(merged, getter=getter, judge="llm", model=model, allow_openrouter_fallback=allow_openrouter_fallback,
                     allow_paid=allow_paid, cache_dir=cache_dir, complete=complete, sleeper=sleeper, rng=rng)
    done = merged.get("judge_status") == "completed" and merged.get("verdict") in acquire_url.VERDICTS
    return {**out, "status": "judged" if done else f"judge_{merged.get('judge_status')}", "verdict": merged.get("verdict") if done else None,
            "citation_passed": merged.get("citation_passed") if done else None, "explanation": merged.get("explanation") if done else None,
            "evidence_refs": merged.get("evidence_refs") if done else None, "fetches": sub.get("fetches"),
            "passages": merged.get("passages") if done else None, "sources": merged.get("sources") if done else None,
            "combined_fetches": [f.get("url") for f in combined]}


def _combine(record: dict[str, Any], counter_fetches: list[dict[str, Any]], new_fetches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Primary pages first, then counter pages, then new pages; later pages are dropped to fit the judge's context."""
    budget = acquire_url.CONTEXT_LIMIT - 1500
    chosen: list[dict[str, Any]] = []
    seen: set[str] = set()
    used = 0
    for fetched in list(record.get("fetches") or []) + counter_fetches + new_fetches:
        passage = fetched.get("passage")
        if not passage or fetched.get("url") in seen:
            continue
        size = len(str(passage.get("quote") or ""))
        if used + size > budget:
            continue
        chosen.append(fetched)
        seen.add(fetched["url"])
        used += size
    return chosen


# ------------------------------------------------------------------ apply

def counter_search_unavailable(record: dict[str, Any]) -> bool:
    """True when the counter arm stopped because search was unavailable or rate limited (infrastructure, not evidence)."""
    return (record.get("counter_search") or {}).get("search_status") in {"search_unavailable", "search_rate_limited"}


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
    progress: Callable[[str, dict[str, Any]], None] | None,
    checkpoint: Callable[[], None] | None = None,
) -> None:
    """Run the counter arm and adjudication on every claim whose primary judgement completed."""
    import judge_evidence
    import search_evidence as se

    search = search or se.configured_search
    query_complete = complete
    if query_complete is None:
        query_complete, _chosen, _meter = judge_evidence._bind_judge("llm", None, model, judge_evidence.CallMeter())
    for record in claims:
        if only and record["id"] not in only:
            continue
        if record.get("judge_status") != "completed" or record.get("verdict") not in acquire_url.VERDICTS:
            continue
        if record.get("counter_search") and record.get("adjudication") and not counter_search_unavailable(record):
            continue  # finished on an earlier run; a counter search that was unavailable is retried, never kept as an outcome
        se._report(progress, "judge", record)  # lets a caller attribute model calls to this claim
        if not (record.get("primary_outcome") and record.get("adjudication")):
            record["primary_outcome"] = {k: record.get(k) for k in ("verdict", "citation_passed", "explanation", "evidence_refs", "validation_status")}
        counter = run_counter_arm(record, search=search, getter=getter, complete=complete, query_complete=query_complete, model=model,
                                  cache_dir=cache_dir, sleeper=sleeper, rng=rng, allow_openrouter_fallback=allow_openrouter_fallback, allow_paid=allow_paid)
        record["counter_search"] = counter
        adj = decide(record["primary_outcome"], counter, rescue=False)
        adj["rounds"] = []
        adj["rescue_verdict"] = None  # filled for S4 outcomes the optional rescue policy would change
        would = decide(record["primary_outcome"], counter, rescue=True)
        if would["rule"] == "S5":
            adj["rescue_verdict"] = would["final_verdict"]
        if adj["conflict"]:
            seen = _url_keys(record) | {se._url_key(c["url"]) for c in (counter.get("arm") or {}).get("candidates") or []}
            for round_no in range(1, MAX_ROUNDS + 1):
                outcome = resolve_round(record, counter, round_no, search=search, getter=getter, complete=complete, model=model,
                                        cache_dir=cache_dir, sleeper=sleeper, rng=rng, allow_openrouter_fallback=allow_openrouter_fallback,
                                        allow_paid=allow_paid, seen_keys=seen)
                adj["rounds"].append({k: v for k, v in outcome.items() if k not in {"fetches", "passages", "sources", "evidence_refs"}})
                seen |= {se._url_key(u) for u in outcome.get("new_urls") or []}
                if outcome["status"] == "judged" and decisive(outcome["verdict"], outcome["citation_passed"]):
                    adj.update(state="resolved", final_verdict=outcome["verdict"], resolution_round=round_no)
                    _adopt_resolution(record, outcome, counter)
                    break
            else:
                adj.update(state="unresolved", final_verdict="insufficient_evidence", reason_code="unresolved_conflict")
                record["verdict"] = "insufficient_evidence"
                record["explanation"] = ("Two independent arms found credible but conflicting evidence and "
                                         f"{MAX_ROUNDS} targeted rounds did not resolve it, so no verdict is published.")
                record.setdefault("limitations", []).append("Conflicting credible evidence was not resolved; the claim is not treated as false.")
        record["adjudication"] = adj
        se._report(progress, "judge", record)
        if checkpoint:
            checkpoint()


def _adopt_resolution(record: dict[str, Any], outcome: dict[str, Any], counter: dict[str, Any]) -> None:
    """Make the resolving judgement the record's published result, keeping its pages/passages for the card."""
    record["verdict"] = outcome["verdict"]
    record["explanation"] = outcome.get("explanation")
    record["evidence_refs"] = outcome.get("evidence_refs") or []
    record["citation_passed"] = outcome.get("citation_passed")
    record["validation_status"] = "passed"
    have = {f.get("url") for f in record.get("fetches") or []}
    for fetched in (counter.get("arm") or {}).get("fetches") or []:
        if fetched.get("url") not in have:
            record.setdefault("fetches", []).append({**fetched, "arm": "counter"})
            have.add(fetched.get("url"))
    for fetched in outcome.get("fetches") or []:
        if fetched.get("url") not in have:
            record.setdefault("fetches", []).append({**fetched, "arm": "resolution"})
            have.add(fetched.get("url"))
    record["passages"] = outcome.get("passages") or record.get("passages") or []
    record["sources"] = outcome.get("sources") or record.get("sources") or []
