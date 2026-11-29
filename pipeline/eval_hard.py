#!/usr/bin/env python3
"""Slice 9b: run systems on the frozen hard labelled set (data/dev/eval/hard_set.json) and score them.

This is a LIVE runner (Groq free tier only, paced). Scoring of saved run files is offline and
deterministic:

    .venv/bin/python pipeline/eval_hard.py --systems direct,shipped            # live, writes data/dev/eval/<ts>/hard_set/
    .venv/bin/python pipeline/eval_hard.py --systems multi_passage --seed-retrieval data/dev/eval/<ts>/hard_set/pipeline_shipped.json
    .venv/bin/python pipeline/eval_hard.py --score data/dev/eval/<ts>/hard_set   # offline: re-score saved run files

Systems
  direct         claim -> judge with NO retrieval (config/prompts/direct_baseline.md); may abstain.
  shipped        the current retrieval pipeline (search -> fetch -> one passage per page -> judge).
  <variant>      other pipeline variants registered in VARIANTS; they can reuse the retrieval (search
                 results and fetched pages) of a saved run so the comparison isolates one change.

Rules kept from the harness: free tier only, OpenRouter off, never an estimated cost, a 429 is retried
after the server's wait and then recorded, a missing verdict is "no verdict" and never a guess, labels
are read from the frozen file and never edited.
"""

from __future__ import annotations

import argparse
import os
import contextlib
import copy
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "scripts"))

import eval_loaders as loaders  # noqa: E402
import fresh_set  # noqa: E402
import eval_metrics as m  # noqa: E402
import eval_run  # noqa: E402

HARD_SET = ROOT / "data/dev/eval/hard_set.json"
JUDGE_INTERVAL_S = 30.0
KINDS = ("supported", "edited_refuted", "unverifiable")


# ------------------------------------------------------------------ cases

def load_hard(path: Path = HARD_SET, limit: int | None = None) -> dict[str, Any]:
    doc = loaders.read_json(path)
    if not doc.get("written_before_any_system_run"):
        raise SystemExit("hard set is not marked as frozen before any system run")
    cases = doc["cases"][:limit] if limit else doc["cases"]
    return {**doc, "cases": cases}


def load_cases(set_name: str = "hard_set", limit: int | None = None) -> dict[str, Any]:
    """The frozen hard set, or a held-out fresh set (refuses to load until every claim has a human label)."""
    if set_name == "hard_set":
        return load_hard(limit=limit)
    if set_name in fresh_set.SET_NAMES:
        try:
            return fresh_set.load_for_run(set_name=set_name, limit=limit)
        except fresh_set.FreshSetError as exc:
            raise SystemExit(str(exc)) from None
    raise SystemExit(f"unknown --set {set_name!r}; known: hard_set, {', '.join(fresh_set.SET_NAMES)}")


def gold_hosts(case: dict[str, Any]) -> set[str]:
    return {(urlparse(src["url"]).hostname or "").lower().removeprefix("www.") for src in case.get("sources") or []}


def search_cases(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pipeline input. The gold label rides along only because the pipeline's evaluation block needs it; no judge sees it."""
    return [{"id": c["id"], "claim": c["claim"], "human_label": c["gold"]} for c in cases]


# ----------------------------------------------------------- pipeline runs

def _strip_judgement(record: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(record)
    for key in ("verdict", "explanation", "evidence_refs", "validation_status", "citation_passed", "call_usage",
                "judge_requests", "retry_after_s", "retry_at", "provider", "model", "document_scope"):
        out.pop(key, None)
    out["judge_status"] = "not_run"
    out["limitations"] = [item for item in out.get("limitations") or [] if "claim is not treated as false" not in str(item)]
    return out


RESELECT_STATE = ("fetches", "passages", "sources", "retrieval_rounds", "fetch_status", "page_fetch_succeeded",
                  "relevant_passage_found", "sufficient_evidence_found", "compound", "provenance", "injection")


def seed_from(path: Path, current_version: str, *, keep_judgement: bool = False, reselect_pages: bool = False) -> dict[str, Any]:
    """Reuse search results and fetched pages of a saved run; drop every judgement unless ``keep_judgement``.

    ``keep_judgement`` is for the skeptic arm, which is layered ON the saved primary judgement so the
    comparison isolates the arm. Both are recorded in the run file (``seeded_from``).
    """
    saved = loaders.read_json(path)
    claims = [copy.deepcopy(row) if keep_judgement else _strip_judgement(row) for row in saved["claims"]]
    for row in claims:
        row["pipeline_version"] = current_version  # retrieval is deliberately carried over from the seed run
        if reselect_pages:
            # Keep only the round-1 SEARCH (queries, candidates, selected URLs). Fetched pages, passages and the
            # second round are dropped so the pages are read again from the page cache (no new search) and
            # passages are re-selected under the current flags; round 2 then runs live as in any iterative run.
            for key in RESELECT_STATE:
                row.pop(key, None)
    return {"claims": claims}


def round2_replay(path: Path) -> dict[str, list[dict[str, str]]]:
    """Map each round-2 query of a saved iterative run to the pages that run's round 2 selected (offline, no search).

    Used by ``iterative_fallback`` (section 3A.9e) so the second round sees exactly the pages the ``iterative`` run saw,
    and search variance cannot decide the comparison. A query the arm builds that the baseline never ran gets no hits.
    """
    saved = loaders.read_json(path)
    out: dict[str, list[dict[str, str]]] = {}
    for row in saved["claims"]:
        round2 = (row.get("retrieval_rounds") or {}).get("round2") or {}
        urls = list(round2.get("new_urls") or [])
        if not urls:
            continue
        titles = {f.get("url"): f.get("title") or "" for f in row.get("fetches") or []}
        hits = [{"url": u, "title": titles.get(u) or u, "quote": ""} for u in urls]
        for query in round2.get("queries") or []:
            out.setdefault(query, hits)
    return out


def replay_search(replay: dict[str, list[dict[str, str]]]) -> Callable[..., Any]:
    def search(query: str, limit: int) -> tuple[list[dict[str, str]], str | None]:
        return [dict(h) for h in replay.get(query, [])][:limit], None

    return search


def _tag_calls(meter: Any, pacer: eval_run.Pacer, live: Callable[[str, str], str], calls_by_id: dict[str, list], current: dict[str, str]):
    def complete(system: str, user: str) -> str:
        before = len(meter.calls)
        try:
            return pacer.call(live, system, user)
        finally:
            calls_by_id.setdefault(current.get("id") or "?", []).extend(meter.calls[before:])

    return complete


@contextlib.contextmanager
def _passages_per_page(k: int):
    import acquire_url

    old = acquire_url.PASSAGES_PER_PAGE
    acquire_url.PASSAGES_PER_PAGE = k
    try:
        yield
    finally:
        acquire_url.PASSAGES_PER_PAGE = old


@contextlib.contextmanager
def _recovery_flags(*, subspan: bool, fallback: bool, coverage: bool = False):
    """Turn the recovery flags on or off for one variant run (recovery.py, all default off)."""
    import recovery

    names = {recovery.SUBSPAN_ENV: subspan, recovery.FALLBACK_ENV: fallback, recovery.COVERAGE_ENV: coverage}
    before = {k: os.environ.get(k) for k in names}
    for k, on in names.items():
        os.environ[k] = "on" if on else "off"
    try:
        yield
    finally:
        for k, v in before.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


VARIANTS: dict[str, Callable[[], contextlib.AbstractContextManager]] = {
    "shipped": contextlib.nullcontext,
    "multi_passage": lambda: _passages_per_page(3),  # Slice 4b: primary + next-ranked passages, same retrieval
    "skeptic": contextlib.nullcontext,                 # Slice 6: shipped primary result + counter-search arm
    "iterative": contextlib.nullcontext,               # Slice 7a: shipped round 1 + at most one bounded extra round
    "iterative_subspan": lambda: _recovery_flags(subspan=True, fallback=False),  # section 3A.9d: citation flag only
    "iterative_both": lambda: _recovery_flags(subspan=True, fallback=True),      # section 3A.9d: both recovery flags
    "iterative_fallback": lambda: _recovery_flags(subspan=False, fallback=True),  # section 3A.9e: passage fallback only
    "iterative_coverage": lambda: _recovery_flags(subspan=False, fallback=False, coverage=True),  # section 3A.9g: coverage only
}
SKEPTIC_VARIANTS = frozenset({"skeptic"})
ITERATIVE_VARIANTS = frozenset({"iterative", "iterative_subspan", "iterative_both", "iterative_fallback", "iterative_coverage"})
KEEP_JUDGEMENT = frozenset({"skeptic", "iterative"})
RESELECT_PAGES = frozenset({"iterative_subspan", "iterative_both", "iterative_fallback", "iterative_coverage"})  # flag arms: same round-1 search, passages re-selected, re-judged
DEFAULT_SEED_FILE = {"multi_passage": "pipeline_shipped.json", "skeptic": "pipeline_shipped.json",
                     "iterative": "pipeline_shipped.json", "iterative_subspan": "pipeline_iterative.json",
                     "iterative_both": "pipeline_iterative.json", "iterative_fallback": "pipeline_iterative.json",
                     "iterative_coverage": "pipeline_iterative.json"}
REPLAY_ROUND2 = frozenset({"iterative_fallback", "iterative_coverage"})  # section 3A.9e: round 2 replays the iterative run's saved round-2 search
COMPOUND_OFFLINE = ("shipped", "iterative")  # Slice 7b: the compound policy is deterministic, applied to saved records


def run_pipeline(
    cases: list[dict[str, Any]],
    *,
    name: str,
    out_path: Path,
    seed: Path | None = None,
    pacer: eval_run.Pacer | None = None,
    search: Callable[..., Any] | None = None,
    getter: Callable[[str], dict[str, Any]] | None = None,
    complete: Callable[[str, str], str] | None = None,
    cache_dir: Path | None = None,
    max_rounds: int = 6,
    sleep: Callable[[float], None] = time.sleep,
    resume_wait_s: float = 90.0,
    pipeline_version: str | None = None,
) -> dict[str, Any]:
    """Run search -> fetch -> judge for ``cases`` under a variant; resumes a partial ``out_path``.

    Live (``complete`` is None): Groq free tier forced, judge calls paced, a rate-limited judge is
    resumed after a wait for up to ``max_rounds`` rounds, then recorded as unfinished.
    """
    import judge_evidence
    import search_evidence
    import iterative as iterative_arm
    import skeptic as skeptic_arm

    live = complete is None
    meter = judge_evidence.CallMeter()
    calls_by_id: dict[str, list] = {}
    current: dict[str, str] = {}
    model = search_evidence.DEFAULT_MODEL
    if live:
        client = eval_run._require_free_groq()
        model = client.DEFAULT_MODEL
        pacer = pacer or eval_run.Pacer(min_interval=JUDGE_INTERVAL_S)
        base = judge_evidence._live_complete(model, meter)
        complete = _tag_calls(meter, pacer, base, calls_by_id, current)
    previous: dict[str, Any] | None = None
    if out_path.exists():
        previous = loaders.read_json(out_path)
        calls_by_id.update(previous.get("live_calls") or {})
    elif seed is not None:
        previous = seed_from(seed, search_evidence.PIPELINE_VERSION, keep_judgement=name in KEEP_JUDGEMENT,
                             reselect_pages=name in RESELECT_PAGES)
    variant = VARIANTS[name]
    if name in REPLAY_ROUND2 and seed is not None and search is None:
        search = replay_search(round2_replay(seed))  # rebuilt from the seed file, so a resumed run replays the same pages

    def progress(stage: str, record: dict[str, Any]) -> None:
        if stage == "judge":
            current["id"] = record["id"]

    result: dict[str, Any] = {"claims": []}
    with variant():
        for round_no in range(max_rounds):
            if previous:  # a failed search is retried, never kept as "no source"
                previous = {**previous, "claims": [c for c in previous["claims"] if c.get("search_status") != "search_unavailable"]}
            result = search_evidence.investigate(
                search_cases(cases),
                search=search, getter=getter, judge="llm", model=model if live else "stub-model",
                allow_openrouter_fallback=False, allow_paid=False,
                complete=complete, previous=previous, checkpoint=out_path, cache_dir=cache_dir, progress=progress,
                sleeper=sleep, skeptic=name in SKEPTIC_VARIANTS, iterative=name in ITERATIVE_VARIANTS,
                retry_validation_failed=False,  # a model reply that failed validation is that run's outcome, not re-rolled
            )
            previous = result
            waiting = [c for c in result["claims"] if c.get("judge_status") == "rate_limited" or c.get("search_status") == "search_unavailable"
                       or (name in SKEPTIC_VARIANTS and c.get("judge_status") == "completed"
                           and (not c.get("adjudication") or skeptic_arm.counter_search_unavailable(c)))
                       or (name in ITERATIVE_VARIANTS and (iterative_arm.pending(c)
                                                            or (not c.get("retrieval_rounds") and iterative_arm.trigger(c))))]
            if not waiting or not live:
                break
            sleep(resume_wait_s)
    for claim in result["claims"]:
        claim["call_usage"] = _usage(calls_by_id.get(claim["id"], []))
    result["live_calls"] = calls_by_id
    result["variant"] = name
    result["seeded_from"] = str(seed) if seed else None
    result["pipeline_version"] = search_evidence.PIPELINE_VERSION
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def _usage(calls: list[dict[str, Any]]) -> dict[str, Any]:
    import judge_evidence

    meter = judge_evidence.CallMeter()
    for call in calls:
        meter.add(call)
    summary = meter.summary()
    summary.pop("requests", None)
    return summary


# ----------------------------------------------------------------- scoring

def pipeline_records(result: dict[str, Any], cases: list[dict[str, Any]], root: Path = ROOT) -> list[dict[str, Any]]:
    by_id = {c["id"]: c for c in cases}
    claims = [c for c in result["claims"] if c["id"] in by_id]
    labels = {c["id"]: by_id[c["id"]]["gold"] for c in claims}
    pages = loaders._cache_pages(root)
    bodies: dict[str, str | None] = {}
    for row in claims:
        for fetched in row.get("fetches") or []:
            for passage in [fetched.get("passage")] + list(fetched.get("extra_passages") or []):
                if passage and passage.get("source_id"):
                    bodies[passage["source_id"]] = pages.get(fetched.get("content_sha256"))
    records = loaders._web_records(claims, labels, bodies, search_shape=True)
    for rec, row in zip(records, claims):
        rec.pop("served_models", None)
        if row.get("search_status") == "source_not_found" and rec["pred"] is None:
            rec["pred"], rec["pred_raw"] = "insufficient_evidence", None  # taxonomy rule R8: searched, found nothing
        hosts = {(urlparse(f.get("final_url") or f.get("url") or "").hostname or "").lower().removeprefix("www.") for f in row.get("fetches") or []}
        rec["gold_source_fetched"] = bool(hosts & gold_hosts(by_id[rec["id"]])) if gold_hosts(by_id[rec["id"]]) else None
        rec["search_status"], rec["judge_status"] = row.get("search_status"), row.get("judge_status")
        rec["n_pages"] = len([f for f in row.get("fetches") or [] if f.get("passage")])
    return records


def _correct(rec: dict[str, Any]) -> float:
    return 1.0 if rec["pred"] == rec["gold"] else 0.0


def _wrong_supported(rec: dict[str, Any]) -> float | None:
    return None if rec["gold"] == "supported" else (1.0 if rec["pred"] == "supported" else 0.0)


def score_system(records: list[dict[str, Any]], cases: list[dict[str, Any]], opts: dict[str, Any]) -> dict[str, Any]:
    scored = eval_run.score_verdicts(records, opts)
    kind = {c["id"]: c["kind"] for c in cases}
    strength = {c["id"]: c["label_strength"] for c in cases}
    by_kind = {}
    for name in KINDS:
        sub = [r for r in records if kind[r["id"]] == name]
        by_kind[name] = {"n": len(sub), "correct": sum(1 for r in sub if r["pred"] == r["gold"]),
                         "preds": eval_run._count([r["pred"] or "no_verdict" for r in sub])}
    firm = [r for r in records if strength[r["id"]] == "primary-source"]
    scored["by_kind"] = by_kind
    scored["primary_source_only"] = {"n": len(firm), "accuracy": eval_run._boot(firm, lambda s: m.accuracy([r["gold"] for r in s], [r["pred"] for r in s]), opts)}
    fetched = [r for r in records if r.get("gold_source_fetched") is not None]
    if fetched:
        scored["retrieval"] = {
            "gold_source_fetched": eval_run._rate(sum(1 for r in fetched if r["gold_source_fetched"]), len(fetched)),
            "accuracy_when_gold_source_fetched": eval_run._rate(sum(1 for r in fetched if r["gold_source_fetched"] and r["pred"] == r["gold"]),
                                                                  sum(1 for r in fetched if r["gold_source_fetched"])),
        }
    return scored


def skeptic_summary(data: dict[str, Any]) -> dict[str, Any]:
    """Counts of counter-search outcomes and adjudication states, plus the extra model cost of the arm."""
    claims = data["claims"]
    counter = [c.get("counter_search") or {} for c in claims]
    adj = [c.get("adjudication") or {} for c in claims]
    usage = [c.get("call_usage") or {} for c in claims if c.get("counter_search")]
    tokens = [int(u.get("prompt_tokens") or 0) + int(u.get("completion_tokens") or 0) for u in usage]
    calls = [int(u.get("calls") or 0) for u in usage]
    elapsed = [float(u.get("elapsed_s") or 0) for u in usage]
    count = lambda items: {k: items.count(k) for k in sorted(set(items))}  # noqa: E731
    return {
        "claims_with_arm": sum(1 for c in counter if c),
        "counter_status": count([c.get("status") for c in counter if c]),
        "adjudication_rule": count([a.get("rule") for a in adj if a]),
        "adjudication_state": count([a.get("state") for a in adj if a]),
        "conflicts": sum(1 for a in adj if a.get("conflict")),
        "rounds_run": sum(len(a.get("rounds") or []) for a in adj),
        "verdict_changed": sum(1 for c in claims if c.get("adjudication") and c.get("primary_outcome") and c.get("verdict") != c["primary_outcome"].get("verdict")),
        "rescue_would_change": sum(1 for a in adj if a.get("rescue_verdict")),
        "extra_model_calls": sum(calls), "extra_tokens_total": sum(tokens),
        "extra_tokens_per_claim_mean": (sum(tokens) / len(tokens)) if tokens else None,
        "extra_model_seconds_per_claim_p50": m.percentile(elapsed, 50) if elapsed else None,
        "extra_model_seconds_per_claim_p95": m.percentile(elapsed, 95) if elapsed else None,
    }


def iterative_summary(data: dict[str, Any]) -> dict[str, Any]:
    """Slice 7a: triggers, outcomes and the extra model cost of the second round (round 1 was seeded, not re-run)."""
    claims = data["claims"]
    rounds = [c.get("retrieval_rounds") or {} for c in claims]
    ran = [(c, r) for c, r in zip(claims, rounds) if r.get("trigger")]
    usage = [c.get("call_usage") or {} for c, _ in ran]
    tokens = [int(u.get("prompt_tokens") or 0) + int(u.get("completion_tokens") or 0) for u in usage]
    count = lambda items: {k: items.count(k) for k in sorted(set(items), key=str)}  # noqa: E731
    changed = [c["id"] for c, r in ran if (r.get("round1") or {}).get("verdict") != c.get("verdict")]
    return {
        "claims": len(claims),
        "triggered": len(ran),
        "trigger": count([r.get("trigger") for _, r in ran]),
        "status": count([r.get("status") for r in rounds if r]),
        "verdict_changed": changed,
        "round2_new_pages_fetched": sum(int((r.get("round2") or {}).get("fetched") or 0) for _, r in ran),
        "round2_queries": sum(len((r.get("round2") or {}).get("queries") or []) for _, r in ran),
        "extra_model_calls": sum(int(u.get("calls") or 0) for u in usage),
        "extra_tokens_total": sum(tokens),
        "extra_tokens_per_triggered_claim_mean": (sum(tokens) / len(tokens)) if tokens else None,
        "extra_tokens_per_claim_mean": (sum(tokens) / len(claims)) if claims else None,
        "max_tokens_one_claim": max(tokens) if tokens else None,
    }


def compound_data(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Slice 7b offline: the compound policy applied to saved records (deterministic, no model call)."""
    import compound

    out = copy.deepcopy(data)
    blocks = [compound.apply(c) for c in out["claims"]]
    rules = [b.get("rule") for b in blocks if b]
    changed = [c["id"] for c, old in zip(out["claims"], data["claims"]) if c.get("verdict") != old.get("verdict")]
    return out, {"compound_claims": len(rules), "rule": {k: rules.count(k) for k in sorted(set(rules), key=str)},
                 "verdict_changed": changed}


def rescue_records(records: list[dict[str, Any]], data: dict[str, Any]) -> list[dict[str, Any]]:
    """Optional S5 policy: adopt a decisive, cited counter verdict when the primary was not decisive."""
    rescue = {c["id"]: (c.get("adjudication") or {}).get("rescue_verdict") for c in data["claims"]}
    out = []
    for rec in records:
        verdict = rescue.get(rec["id"])
        out.append({**rec, "pred": verdict, "pred_raw": verdict, "citation_saved_passed": True, "citation_recheck": None} if verdict else dict(rec))
    return out


def paired(a: list[dict[str, Any]], b: list[dict[str, Any]], opts: dict[str, Any]) -> dict[str, Any]:
    """System a minus system b on the same items: accuracy and false-supported (per-item indicators)."""
    idx = {r["id"]: r for r in b}
    both = [(x, idx[x["id"]]) for x in a if x["id"] in idx]
    acc = m.paired_diff_ci([_correct(x) for x, _ in both], [_correct(y) for _, y in both], n_boot=opts["n_boot"], seed=opts["seed"])
    pairs = [(x, y) for x, y in both if x["gold"] != "supported"]
    fs = m.paired_diff_ci([_wrong_supported(x) for x, _ in pairs], [_wrong_supported(y) for _, y in pairs], n_boot=opts["n_boot"], seed=opts["seed"])
    return {"n": len(both), "accuracy_diff": acc, "false_supported_diff": {**fs, "n_items": len(pairs)},
            "a_only_correct": sum(1 for x, y in both if _correct(x) and not _correct(y)),
            "b_only_correct": sum(1 for x, y in both if _correct(y) and not _correct(x))}


def evaluate_run_dir(run_dir: Path, opts: dict[str, Any], cases: list[dict[str, Any]] | None = None, set_name: str = "hard_set") -> dict[str, Any]:
    """Offline: score every saved system file in ``run_dir``."""
    cases = cases or load_hard()["cases"]
    systems: dict[str, dict[str, Any]] = {}
    for path in sorted(run_dir.glob("*.json")):
        if path.name.startswith("direct"):
            data = loaders.read_json(path)
            systems["direct"] = {"era": data["era"], "records": data["records"], "usage": data.get("usage") or {}, "file": path.name}
        elif path.name.startswith("pipeline_"):
            data = loaders.read_json(path)
            records = pipeline_records(data, cases)
            served = sorted({n for c in data["claims"] for n in (c.get("call_usage") or {}).get("served_models") or []})
            name = path.stem.removeprefix("pipeline_")
            systems[name] = {
                "era": loaders.era_of(served, fallback="no-model"), "records": records,
                "usage": {"served_models": served}, "file": path.name,
                "pipeline_version": data.get("pipeline_version"), "seeded_from": data.get("seeded_from"),
                "arm": skeptic_summary(data) if name in SKEPTIC_VARIANTS else iterative_summary(data) if name in ITERATIVE_VARIANTS else None}
            policy, summary = compound_data(data) if name in COMPOUND_OFFLINE else (None, {})
            if summary.get("compound_claims"):  # only reported when the set has compound claims
                systems[name + "_compound"] = {
                    "era": systems[name]["era"], "records": pipeline_records(policy, cases), "usage": {"served_models": served},
                    "file": path.name + " (compound policy applied offline)", "pipeline_version": data.get("pipeline_version"),
                    "seeded_from": data.get("seeded_from"), "arm": summary}
            if name in SKEPTIC_VARIANTS:  # same saved arm outputs, optional rescue policy applied offline
                systems[name + "_rescue"] = {
                    "era": systems[name]["era"], "records": rescue_records(records, data), "usage": {"served_models": served},
                    "file": path.name + " (rescue policy applied offline)", "pipeline_version": data.get("pipeline_version"),
                    "seeded_from": data.get("seeded_from"), "arm": None}
    out: dict[str, Any] = {"n_claims": len(cases), "set": set_name, "systems": {}, "paired_vs_direct": {}, "paired_vs_shipped": {},
                           "paired_vs_iterative": {}, "paired_vs_iterative_subspan": {}}
    for name, system in systems.items():
        wanted = {c["id"] for c in cases}
        records = [r for r in system["records"] if r["id"] in wanted]
        out["systems"][name] = {"era": system["era"], "file": system["file"], "pipeline_version": system.get("pipeline_version"),
                                "seeded_from": system.get("seeded_from"), "arm": system.get("arm"),
                                "metrics": score_system(records, cases, opts)}
        system["records"] = records
    for name in systems:
        if name != "direct" and "direct" in systems:
            out["paired_vs_direct"][name] = paired(systems[name]["records"], systems["direct"]["records"], opts)
        if name not in ("direct", "shipped") and "shipped" in systems:
            out["paired_vs_shipped"][name] = paired(systems[name]["records"], systems["shipped"]["records"], opts)
        if name not in ("direct", "shipped", "iterative") and "iterative" in systems:
            out["paired_vs_iterative"][name] = paired(systems[name]["records"], systems["iterative"]["records"], opts)
        if name == "iterative_both" and "iterative_subspan" in systems:
            out["paired_vs_iterative_subspan"][name] = paired(systems[name]["records"], systems["iterative_subspan"]["records"], opts)
    out["records"] = {n: s["records"] for n, s in systems.items()}
    return out


def render(results: dict[str, Any]) -> str:
    held_out = results.get("set") in fresh_set.SET_NAMES
    where = (f"data/dev/eval/{results.get('set')}, labels from the human-filled sheet" if held_out else "`data/dev/eval/hard_set.json`")
    L = ["# Held-out fresh-set results" if held_out else "# Hard-set results (Slice 9b)", "",
         f"N = {results['n_claims']} frozen labelled claims ({where}). Intervals are 95% percentile bootstrap over claims "
         "(seeded); false-supported also shows a Wilson interval. N is small: read these as effect sizes with wide uncertainty.", "",
         "| system | era | N | accuracy [95% CI] | macro-F1 [95% CI] | false-supported k/n (Wilson) | coverage [95% CI] | selective risk [95% CI] | refuted caught | supported found | unverifiable abstained | cites verbatim (recheck) |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, system in results["systems"].items():
        s = system["metrics"]
        fs = s["false_supported"]
        w = fs["wilson"]
        k = s["by_kind"]
        cs = s["citation"]["verbatim_recheck"]
        L.append(
            f"| {name} | {system['era']} | {s['n']} | {m.fmt_ci(s['accuracy'])} | {m.fmt_ci(s['macro_f1'])} | {fs['k']}/{fs['n']} ({m.fmt(w['lo'], 2)}–{m.fmt(w['hi'], 2)}) | "
            f"{m.fmt_ci(s['abstention']['coverage'])} | {m.fmt_ci(s['abstention']['selective_risk'])} | "
            f"{k['edited_refuted']['correct']}/{k['edited_refuted']['n']} | {k['supported']['correct']}/{k['supported']['n']} | "
            f"{k['unverifiable']['correct']}/{k['unverifiable']['n']} | {cs['k']}/{cs['n']} |")
    L += ["", "Prediction mix (published label counts; `no_verdict` = the system produced none):", ""]
    for name, system in results["systems"].items():
        L.append(f"- **{name}**: confusion (gold → pred) {json.dumps(system['metrics']['confusion'], sort_keys=True)}")
    for name, system in results["systems"].items():
        r = system["metrics"].get("retrieval")
        if r:
            g = r["gold_source_fetched"]
            L.append(f"- **{name}** retrieval: the labelled source host was among the fetched pages for {g['k']}/{g['n']} claims; "
                     f"correct on {r['accuracy_when_gold_source_fetched']['k']}/{r['accuracy_when_gold_source_fetched']['n']} of those.")
    if results.get("paired_vs_direct"):
        L += ["", "Paired difference vs the direct baseline (same claims; mean difference [95% CI]; positive = system better for accuracy, "
              "positive false-supported difference = system is WORSE):", "",
              "| system | accuracy diff | false-supported diff (n items) | only system correct | only direct correct |", "|---|---|---|---|---|"]
        for name, d in results["paired_vs_direct"].items():
            L.append(f"| {name} | {m.fmt_ci(d['accuracy_diff'])} | {m.fmt_ci(d['false_supported_diff'])} ({d['false_supported_diff']['n_items']}) | {d['a_only_correct']} | {d['b_only_correct']} |")
    if results.get("paired_vs_shipped"):
        L += ["", "Paired difference vs the shipped pipeline:", "",
              "| variant | accuracy diff | false-supported diff (n items) | only variant correct | only shipped correct |", "|---|---|---|---|---|"]
        for name, d in results["paired_vs_shipped"].items():
            L.append(f"| {name} | {m.fmt_ci(d['accuracy_diff'])} | {m.fmt_ci(d['false_supported_diff'])} ({d['false_supported_diff']['n_items']}) | {d['a_only_correct']} | {d['b_only_correct']} |")
    if results.get("paired_vs_iterative"):
        L += ["", "Paired difference vs iterative (current default; both recovery flags off):", "",
              "| variant | accuracy diff | false-supported diff (n items) | only variant correct | only iterative correct |", "|---|---|---|---|---|"]
        for name, d in results["paired_vs_iterative"].items():
            L.append(f"| {name} | {m.fmt_ci(d['accuracy_diff'])} | {m.fmt_ci(d['false_supported_diff'])} ({d['false_supported_diff']['n_items']}) | {d['a_only_correct']} | {d['b_only_correct']} |")
    if results.get("paired_vs_iterative_subspan"):
        L += ["", "Paired difference vs iterative_subspan (citation flag on, fallback off; isolates FACTTHREAD_PASSAGE_FALLBACK):", "",
              "| variant | accuracy diff | false-supported diff (n items) | only variant correct | only iterative_subspan correct |", "|---|---|---|---|---|"]
        for name, d in results["paired_vs_iterative_subspan"].items():
            L.append(f"| {name} | {m.fmt_ci(d['accuracy_diff'])} | {m.fmt_ci(d['false_supported_diff'])} ({d['false_supported_diff']['n_items']}) | {d['a_only_correct']} | {d['b_only_correct']} |")
    for name, system in results["systems"].items():
        arm = system.get("arm")
        if arm and "triggered" in arm:
            L += ["", f"Iterative retrieval ({name}): {arm['triggered']} of {arm['claims']} claims triggered a second round {arm['trigger']}; "
                  f"outcomes {arm['status']}; published verdict changed on {len(arm['verdict_changed'])} claims {arm['verdict_changed']}; "
                  f"{arm['round2_queries']} round-2 queries, {arm['round2_new_pages_fetched']} new pages fetched. "
                  f"EXTRA model cost over the shipped pipeline: {arm['extra_model_calls']} calls, {arm['extra_tokens_total']} tokens "
                  f"({m.fmt(arm['extra_tokens_per_claim_mean'], 0)} per claim over all claims, "
                  f"{m.fmt(arm['extra_tokens_per_triggered_claim_mean'], 0)} per triggered claim, max {arm['max_tokens_one_claim']})."]
        elif arm and "compound_claims" in arm:
            L += ["", f"Compound policy applied offline ({name}): {arm['compound_claims']} compound claims, rules {arm['rule']}, "
                  f"published verdict changed on {arm['verdict_changed']}. No model call."]
        elif arm:
            L += ["", f"Skeptic arm ({name}) on {arm['claims_with_arm']} claims with a completed primary judgement: counter-search status {arm['counter_status']}; "
                  f"adjudication rule {arm['adjudication_rule']}, state {arm['adjudication_state']}; conflicts {arm['conflicts']}, targeted rounds run {arm['rounds_run']}, "
                  f"published verdict changed on {arm['verdict_changed']} claims; the optional rescue policy would change {arm['rescue_would_change']}. "
                  f"EXTRA model cost over the shipped pipeline: {arm['extra_model_calls']} calls, {arm['extra_tokens_total']} tokens "
                  f"({m.fmt(arm['extra_tokens_per_claim_mean'], 0)} per claim), "
                  f"{m.fmt(arm['extra_model_seconds_per_claim_p50'], 1)} s p50 / {m.fmt(arm['extra_model_seconds_per_claim_p95'], 1)} s p95 of model time per claim (search and fetch time not included)."]
    if held_out:
        L += ["", "Held-out set: each pre-registered system was run once; nothing was tuned on it. `insufficient_evidence` rows are scored with label_strength "
              "`search-negative` and the others `primary-source`, so `primary_source_only` in results.json is the supported+refuted subset.", ""]
    else:
        L += ["", "Weak labels: 3 of 5 unverifiable items are `search-negative` (no source found as of 2026-11-19); `primary-source` accuracy is reported in results.json (`primary_source_only`).", ""]
    return "\n".join(L)


# -------------------------------------------------------------------- main

def run_direct(doc: dict[str, Any], out_path: Path, pacer: eval_run.Pacer | None = None, ask: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    origin = f"data/dev/eval/{doc.get('version')}" if doc.get("held_out") else "data/dev/eval/hard_set.json"
    cases = [{"id": c["id"], "claim": c["claim"], "gold": c["gold"], "origin": origin} for c in doc["cases"]]
    pacer = pacer or (eval_run.Pacer(min_interval=15.0) if ask is None else None)
    system = eval_run.run_direct_baseline(None, ask=ask, pacer=pacer, cases=cases, dataset_id="hard_set_direct", role="hard-set")
    data = system["systems"]["direct_llm_no_retrieval"]
    served = data["usage"].get("served_models") or []
    payload = {"era": data["era"], "records": data["records"], "usage": {"served_models": served}, "prompt": "config/prompts/direct_baseline.md"}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--systems", help="LIVE: comma list of direct, shipped, or a registered variant")
    parser.add_argument("--run-dir", type=Path, help="existing hard_set run directory to add systems to / re-score")
    parser.add_argument("--score", type=Path, help="OFFLINE: re-score the saved system files in this directory")
    parser.add_argument("--seed-retrieval", type=Path, help="reuse search results and pages from this saved pipeline run")
    parser.add_argument("--limit", type=int, help="LIVE debug: only the first N claims")
    parser.add_argument("--set", dest="set_name", default="hard_set", choices=["hard_set", *fresh_set.SET_NAMES],
                        help="claim set: the frozen hard set (default) or a held-out fresh set (refuses to run until every claim has a human label)")
    parser.add_argument("--seed", type=int, default=m.DEFAULT_SEED)
    parser.add_argument("--n-boot", type=int, default=m.DEFAULT_BOOT)
    args = parser.parse_args(argv)
    opts = {"seed": args.seed, "n_boot": args.n_boot}
    doc = load_cases(args.set_name, limit=args.limit)
    held_out = args.set_name in fresh_set.SET_NAMES
    if held_out and args.limit and not args.score:
        parser.error("--limit is not allowed on the held-out set (each system runs once, on all claims)")
    if args.score:
        run_dir = args.score
    else:
        if not args.systems:
            parser.error("give --systems (live) or --score DIR (offline)")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run_dir = args.run_dir or (ROOT / "data/dev/eval" / stamp / (args.set_name if held_out else "hard_set"))
        run_dir.mkdir(parents=True, exist_ok=True)
        for name in [s.strip() for s in args.systems.split(",") if s.strip()]:
            if held_out:
                try:
                    fresh_set.reserve_run(name, run_dir, set_name=args.set_name)
                except fresh_set.FreshSetError as exc:
                    parser.error(str(exc))
            if name == "direct":
                run_direct(doc, run_dir / "direct.json")
            elif name in VARIANTS:
                default_seed = (run_dir / DEFAULT_SEED_FILE[name]) if name in DEFAULT_SEED_FILE else None
                seed_path = args.seed_retrieval or (default_seed if default_seed is not None and default_seed.exists() else None)
                run_pipeline(doc["cases"], name=name, out_path=run_dir / f"pipeline_{name}.json", seed=seed_path)
            else:
                parser.error(f"unknown system {name!r}; known: direct, {', '.join(VARIANTS)}")
    results = evaluate_run_dir(run_dir, opts, doc["cases"], set_name=args.set_name)
    records = results.pop("records")
    (run_dir / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    with (run_dir / "records.jsonl").open("w", encoding="utf-8") as handle:
        for name, rows in records.items():
            for row in rows:
                handle.write(json.dumps({"system": name, **row}, ensure_ascii=False) + "\n")
    report = render(results)
    (run_dir / "report.md").write_text(report + "\n", encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
