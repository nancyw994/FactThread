#!/usr/bin/env python3
"""FactThread evaluation harness (Slice 9).

Default mode is OFFLINE: it scores SAVED outputs from this repository and makes
no model, search or network call. Nothing is replayed through a new prompt; an
artifact that is itself a replay is labelled ``replay`` and kept separate.

    .venv/bin/python pipeline/eval_run.py                       # offline, writes data/dev/eval/<UTC timestamp>/
    .venv/bin/python pipeline/eval_run.py --live-judge heldout  # + live Groq free-tier judge (explicit flag)
    .venv/bin/python pipeline/eval_run.py --direct-baseline     # + no-retrieval baseline on <=10 claims (explicit flag)

Live modes force ``FACTTHREAD_OPENROUTER_FALLBACK=false`` and ``FACTTHREAD_ALLOW_PAID=false``
and refuse to record a result served by anything but Groq. Reported live cost is
"unknown" when the provider reports none; it is never estimated.

Results: results.json (deterministic for fixed artifacts, seed and n_boot),
records.jsonl, report.md, manifest.json. See docs/evaluation.md for the
definitions and pipeline/eval_metrics.py for the exact formulas.
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "scripts"))

import eval_loaders as loaders  # noqa: E402
import eval_metrics as m  # noqa: E402

LIVE_SETS = {
    "expected": ROOT / "data/dev/judge/eval_expected.json",
    "heldout": ROOT / "data/dev/judge/eval_heldout.json",
    "final": ROOT / "data/dev/judge/eval_final.json",
}
BASELINE_CAP = 10
BASELINE_CASES = ROOT / "data/dev/eval/direct_baseline_cases.json"
BASELINE_PROMPT = ROOT / "config/prompts/direct_baseline.md"
BASELINE_LABELS = ("supported", "refuted", "insufficient_evidence")


# ------------------------------------------------------------ scoring

def _boot(records: list[dict[str, Any]], stat: Callable[[list[dict[str, Any]]], float | None], args: dict[str, Any]) -> dict[str, Any]:
    return m.bootstrap_ci(records, stat, n_boot=args["n_boot"], seed=args["seed"])


def _rate(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "wilson": m.wilson_ci(k, n)}


def score_verdicts(records: list[dict[str, Any]], opts: dict[str, Any]) -> dict[str, Any]:
    gold = [r["gold"] for r in records]
    pred = [r["pred"] for r in records]
    labels = m.label_set(gold, pred)

    def acc(sample):
        return m.accuracy([r["gold"] for r in sample], [r["pred"] for r in sample])

    def f1(sample):
        return m.macro_f1([r["gold"] for r in sample], [r["pred"] for r in sample], labels)

    def fsr(sample):
        return m.false_supported_rate([r["gold"] for r in sample], [r["pred"] for r in sample])

    def cov(sample):
        return m.coverage([r["pred"] for r in sample])

    def risk(sample):
        return m.selective_risk([r["gold"] for r in sample], [r["pred"] for r in sample])

    bad, total = m.false_supported(gold, pred)
    decisive = [r for r in records if r["pred_raw"] in ("supported", "refuted")]
    saved = [r for r in decisive if r["citation_saved_passed"] is not None]
    rechecked = [r for r in decisive if r["citation_recheck"] is not None]
    scores = [r.get("score") for r in records]
    curve = (
        m.risk_coverage_curve(gold, pred, scores)
        if any(s is not None for s in scores)
        else {"n": len(records), "points": [], "aurc": None,
              "note": "this system publishes no per-item score (the verdict judge has no numeric confidence on purpose), "
                      "so only the single operating point below exists; a curve needs the skeptic arm or a calibrated score"}
    )
    latencies = [r["latency_s"] for r in records if isinstance(r.get("latency_s"), (int, float))]
    tokens = [r["tokens"] for r in records if isinstance(r.get("tokens"), int)]
    return {
        "n": len(records),
        "labels": labels,
        "gold_counts": dict(sorted(_count(gold).items())),
        "accuracy": _boot(records, acc, opts),
        "macro_f1": _boot(records, f1, opts),
        "per_class": m.per_class(gold, pred, labels),
        "confusion": m.confusion(gold, pred),
        "false_supported": {**_rate(bad, total), "bootstrap": _boot(records, fsr, opts)},
        "abstention": {
            "coverage": _boot(records, cov, opts),
            "selective_risk": _boot(records, risk, opts),
            **{k: v for k, v in m.abstention_profile(gold, pred).items() if k.startswith("abstained")},
        },
        "risk_coverage": curve,
        "citation": {
            "decisive_verdicts": len(decisive),
            "saved_audit_passed": _rate(sum(1 for r in saved if r["citation_saved_passed"]), len(saved)),
            "verbatim_recheck": _rate(sum(1 for r in rechecked if r["citation_recheck"]), len(rechecked)),
            "note": "Verbatim only: the quote is exactly the stored text at the cited offsets. It is not an entailment check.",
        },
        "latency_s": {"n": len(latencies), "p50": m.percentile(latencies, 50), "p95": m.percentile(latencies, 95)},
        "tokens": {"n": len(tokens), "mean": (sum(tokens) / len(tokens)) if tokens else None},
        "errors": [{"id": r["id"], "gold": r["gold"], "pred": r["pred"]} for r in records if r["gold"] != (r["pred"] or "no_verdict")],
    }


def _count(items: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        out[item] = out.get(item, 0) + 1
    return out


def score_extraction(dataset: dict[str, Any], system: dict[str, Any], opts: dict[str, Any]) -> dict[str, Any]:
    records = system["records"]
    out: dict[str, Any] = {"n": len(records)}
    if dataset["id"] == "chan_chan_claim_review":
        ok = lambda r: 1.0 if r["status"] == "ok" else 0.0  # noqa: E731
        fine = lambda r: 0.0 if r["status"] == "fault" else 1.0  # noqa: E731
        out["claim_fidelity_precision_strict"] = {**_rate(sum(1 for r in records if r["status"] == "ok"), len(records)),
                                                  "bootstrap": _boot(records, lambda s: sum(map(ok, s)) / len(s), opts)}
        out["claim_fidelity_precision_lenient"] = {**_rate(sum(1 for r in records if r["status"] != "fault"), len(records)),
                                                   "bootstrap": _boot(records, lambda s: sum(map(fine, s)) / len(s), opts)}
        out["note"] = "strict = no issue at all; lenient = no attribution/relationship/qualifier fault (overlap-only allowed)"
        out["counts"] = dict(sorted(_count([r["status"] for r in records]).items()))
        return out
    strict = lambda r: 1.0 if r["status"] == "faithful" else 0.0  # noqa: E731
    lenient = lambda r: 0.0 if r["status"] == "missing" else 1.0  # noqa: E731
    out["checkpoint_recall_strict"] = {**_rate(sum(1 for r in records if r["status"] == "faithful"), len(records)),
                                       "bootstrap": _boot(records, lambda s: sum(map(strict, s)) / len(s), opts)}
    out["checkpoint_recall_lenient"] = {**_rate(sum(1 for r in records if r["status"] != "missing"), len(records)),
                                        "bootstrap": _boot(records, lambda s: sum(map(lenient, s)) / len(s), opts)}
    out["counts"] = dict(sorted(_count([r["status"] for r in records]).items()))
    quotes = system.get("quote_counts") or []
    accepted = sum(q["accepted"] for q in quotes)
    rejected = sum(q["rejected"] for q in quotes)
    flags = [1.0] * accepted + [0.0] * rejected
    out["quote_validity"] = {**_rate(accepted, accepted + rejected),
                             "bootstrap": m.bootstrap_ci(flags, lambda s: sum(s) / len(s), n_boot=opts["n_boot"], seed=opts["seed"]),
                             "note": "accepted / (accepted + rejected) candidate claims whose quote is not an exact article span"}
    out["precision_recall"] = "not computable: no exhaustive claim annotation exists (checkpoints are a targeted sample)"
    return out


def pooled_verdict_systems(datasets: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Pool records only within the same system AND provider era (never OpenRouter-era with Groq-era)."""
    pools: dict[str, list[dict[str, Any]]] = {}
    seen: dict[str, set[str]] = {}
    for dataset in datasets:
        if dataset["kind"] != "verdict" or dataset["role"] == "historical":
            continue
        for name, system in dataset["systems"].items():
            if name.endswith("_run2") or system.get("replay") or system.get("live"):
                continue
            key = f"{name} | era={system['era']}"
            pools.setdefault(key, []).extend({**r, "id": f"{dataset['id']}:{r['id']}"} for r in system["records"])
            seen.setdefault(key, set()).add(dataset["id"])
    return {key: records for key, records in pools.items() if len(seen[key]) > 1}


# ------------------------------------------------------- passage selection

PASSAGE_BASELINE = "production_legacy"
PASSAGE_METHODS = (PASSAGE_BASELINE, "production_current", "legacy_on_units", "bm25", "rrf", "candidate_legacy_then_rrf", "packet_k3")
PASSAGE_K = (1, 3, 5)


def span_hits_gold(span: tuple[int, int], gold: list[dict[str, Any]]) -> bool:
    """A returned span hits when it overlaps a gold span by at least half of the shorter of the two."""
    for g in gold:
        inter = min(span[1], g["end"]) - max(span[0], g["start"])
        if inter > 0 and inter >= 0.5 * min(span[1] - span[0], g["end"] - g["start"]):
            return True
    return False


def passage_candidates(case: dict[str, Any], method: str) -> tuple[list[tuple[int, int]], bool]:
    """(ranked spans, top-1 passes the shipping gate). Production methods return at most one passage."""
    import acquire_url
    import passages

    body, claim = case["body"], case["claim"]
    if method in (PASSAGE_BASELINE, "production_current"):
        fn = acquire_url._best_paragraph_legacy if method == PASSAGE_BASELINE else acquire_url._best_paragraph
        found = fn(claim, "s1", body)
        return ([(found["start"], found["end"])] if found else []), bool(found)
    if method == "packet_k3":  # Slice 4b judge packet for one page: shipped passage first, then up to two ranked extras
        legacy = acquire_url._best_paragraph_legacy(claim, "s1", body)
        primary, extras = acquire_url._ranked_passages(claim, "s1", body, legacy, 3)
        packet = ([primary] if primary else []) + extras
        return [(p["start"], p["end"]) for p in packet], bool(packet)
    if method == "candidate_legacy_then_rrf":  # NOT shipped: legacy selector, fused ranking only when it finds nothing
        found = acquire_url._best_paragraph_legacy(claim, "s1", body)
        if found:
            return [(found["start"], found["end"])], True
        fallback = passages.select(claim, "s1", body, k=1, method="rrf")
        return ([(fallback[0]["start"], fallback[0]["end"])] if fallback else []), bool(fallback)
    ranked = passages.rank(claim, body, {"legacy_on_units": "legacy", "bm25": "bm25", "rrf": "rrf"}[method])
    spans = [(r["start"], r["end"]) for r in ranked[:10]]
    return spans, bool(ranked) and passages.passes_gate(claim, ranked[0]["text"])


def score_passages(dataset: dict[str, Any], opts: dict[str, Any]) -> dict[str, Any]:
    systems: dict[str, Any] = {}
    per_case: dict[str, list[dict[str, Any]]] = {}
    for method in PASSAGE_METHODS:
        rows = []
        for case in dataset["cases"]:
            spans, gated = passage_candidates(case, method)
            hits = [span_hits_gold(span, case["gold"]) for span in spans]
            first = next((i + 1 for i, hit in enumerate(hits) if hit), None)
            rows.append({
                "id": case["id"], "answered": gated, "returned": len(spans),
                **{f"hit@{k}": any(hits[:k]) for k in PASSAGE_K},
                "shipped_hit@1": bool(gated and hits and hits[0]),
                "rr": (1 / first) if first else 0.0,
                "top1_chars": (spans[0][1] - spans[0][0]) if spans else None,
            })
        per_case[method] = rows

        def rate(key: str, rows=rows) -> dict[str, Any]:
            flags = [1.0 if r[key] else 0.0 for r in rows]
            return {"k": int(sum(flags)), "n": len(flags), "wilson": m.wilson_ci(int(sum(flags)), len(flags)),
                    "bootstrap": m.bootstrap_ci(flags, lambda x: sum(x) / len(x), n_boot=opts["n_boot"], seed=opts["seed"])}

        top1 = [r["top1_chars"] for r in rows if r["top1_chars"]]
        systems[method] = {
            "n": len(rows),
            "answered": rate("answered"),
            "shipped_hit@1": rate("shipped_hit@1"),
            **{f"recall@{k}": rate(f"hit@{k}") for k in PASSAGE_K},
            "mrr": m.bootstrap_ci([r["rr"] for r in rows], lambda x: sum(x) / len(x), n_boot=opts["n_boot"], seed=opts["seed"]),
            "median_top1_chars": m.percentile(top1, 50),
            "ranking_note": "production_* return one passage, so recall@3/@5 equal recall@1 for them",
        }
    base = {r["id"]: r for r in per_case[PASSAGE_BASELINE]}
    for method in PASSAGE_METHODS:
        if method == PASSAGE_BASELINE:
            continue
        diffs = {}
        for key in ("shipped_hit@1", "hit@1", "hit@3", "hit@5", "rr"):
            a = [float(r[key]) for r in per_case[method]]
            b = [float(base[r["id"]][key]) for r in per_case[method]]
            diffs[key] = m.paired_diff_ci(a, b, n_boot=opts["n_boot"], seed=opts["seed"])
        systems[method]["vs_" + PASSAGE_BASELINE] = diffs
    return {"systems": systems, "skipped": dataset.get("skipped", []), "cases": per_case}


# ------------------------------------------------------------- live modes

class Pacer:
    """Keep live calls under the free tier's tokens-per-minute limit and back off on 429.

    Groq's free tier allows roughly 8000 tokens/minute for this model, so calls are spaced
    ``min_interval`` seconds apart and a 429 is retried after the server's Retry-After (or a
    growing delay), up to ``max_retries`` times; then the error is raised (recorded, not hidden).
    """

    def __init__(self, min_interval: float = 15.0, max_retries: int = 6, *, sleep=time.sleep, clock=time.monotonic,
                 is_rate_limit: Callable[[BaseException], bool] | None = None,
                 retry_after: Callable[[BaseException], float | None] | None = None) -> None:
        self.min_interval, self.max_retries = min_interval, max_retries
        self._sleep, self._clock = sleep, clock
        self._is_rate_limit, self._retry_after = is_rate_limit, retry_after
        self._last: float | None = None
        self.retries = 0

    def _helpers(self) -> tuple[Callable[[BaseException], bool], Callable[[BaseException], float | None]]:
        if self._is_rate_limit and self._retry_after:
            return self._is_rate_limit, self._retry_after
        import llm_client

        return llm_client.is_rate_limit, llm_client.retry_after_seconds

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        is_rate_limit, retry_after = self._helpers()
        for attempt in range(self.max_retries + 1):
            if self._last is not None:
                wait = self.min_interval - (self._clock() - self._last)
                if wait > 0:
                    self._sleep(wait)
            try:
                result = fn(*args, **kwargs)
                self._last = self._clock()
                return result
            except RuntimeError as exc:
                self._last = self._clock()
                if not is_rate_limit(exc) or attempt >= self.max_retries:
                    raise
                self.retries += 1
                wait = max(retry_after(exc) or 0.0, 5.0 * (attempt + 1))
                print(f"[429 attempt {attempt + 1}/{self.max_retries}; wait {wait:.0f}s] {str(exc)[:400]}", file=sys.stderr, flush=True)
                self._sleep(wait)
        raise AssertionError("unreachable")


def _require_free_groq() -> Any:
    """Force the project's free-tier-only provider policy before any live call."""
    import llm_client

    llm_client.configure_providers(allow_openrouter_fallback=False, allow_paid=False)
    if getattr(llm_client, "ALLOW_OPENROUTER_FALLBACK", True) or getattr(llm_client, "ALLOW_PAID", True):
        raise SystemExit("refusing live mode: OpenRouter fallback / paid models could not be disabled")
    llm_client.require_provider_key(llm_client.DEFAULT_MODEL)  # raises with a message; never prints a key
    return llm_client


def _check_served(served: list[str]) -> None:
    import llm_client

    want = llm_client.selected_provider()  # groq unless FACTTHREAD_PROVIDER=cerebras
    bad = [item for item in served if not str(item).lower().startswith(want)]
    if bad:
        raise SystemExit(f"refusing to record: served by a provider other than {want}: {bad}")


def run_live_judge(set_names: list[str], limit: int | None, workdir: Path) -> list[dict[str, Any]]:
    """Re-run the CURRENT judge prompt on a labelled packet set, Groq free tier only."""
    _require_free_groq()
    import judge_evidence

    out = []
    for name in set_names:
        path = LIVE_SETS[name]
        meta = loaders.read_json(path)
        cases = meta["cases"][:limit] if limit else meta["cases"]
        subset = workdir / f"live_{name}_subset.json"
        subset.write_text(json.dumps({**meta, "cases": cases}, ensure_ascii=False, indent=2), encoding="utf-8")
        complete, model, meter = judge_evidence._bind_judge("llm", None, None, judge_evidence.CallMeter())
        pacer = Pacer()
        raw_complete = complete
        complete = lambda system, user: pacer.call(raw_complete, system, user)  # noqa: E731
        started = time.perf_counter()
        result = judge_evidence.evaluate_expected(subset, judge="llm", complete=complete, model=model, meter=meter)
        wall = time.perf_counter() - started
        summary = meter.summary()
        _check_served(summary["served_models"])
        calls = [c for c in meter.calls if c.get("ok", True)]
        records = loaders._packet_records(result["cases"])
        for rec, case in zip(records, result["cases"]):
            rec["latency_s"] = None
        out.append(
            {
                "id": f"live_judge_{name}",
                "kind": "verdict",
                "role": f"live-{meta.get('role', 'unknown')}",
                "note": f"LIVE re-run of the current judge prompt on {len(cases)} of {len(meta['cases'])} cases of {path.name}; "
                        "Groq free tier only. Not comparable to OpenRouter-era saved runs as a prompt effect.",
                "artifacts": [loaders.artifact(ROOT, str(path.relative_to(ROOT))), {"path": "(live)", "sha256": ""}],
                "systems": {
                    "llm_judge_live": {
                        "era": loaders.era_of(summary["served_models"]),
                        "replay": False,
                        "live": True,
                        "records": records,
                        "usage": {
                            "calls": summary["calls"], "elapsed_s": summary["elapsed_s"], "wall_s": round(wall, 3),
                            "prompt_tokens": summary["prompt_tokens"], "completion_tokens": summary["completion_tokens"],
                            "cost_usd": summary["cost_usd"], "served_models": summary["served_models"],
                            "per_call_latency_s": [round(float(c.get("elapsed_s") or 0), 3) for c in calls],
                            "per_call_tokens": [int((c.get("usage") or {}).get("prompt_tokens") or 0)
                                                + int((c.get("usage") or {}).get("completion_tokens") or 0) for c in calls],
                        },
                    }
                },
            }
        )
    return out


def baseline_cases(limit: int | None = None) -> list[dict[str, Any]]:
    search = loaders.read_json(ROOT / "data/dev/search/cases.json")["cases"]
    own = loaders.read_json(BASELINE_CASES)["cases"]
    cases = [{"id": c["id"], "claim": c["claim"], "gold": c["human_label"], "origin": "data/dev/search/cases.json"} for c in search]
    cases += [{"id": c["id"], "claim": c["claim"], "gold": c["human_label"], "origin": "data/dev/eval/direct_baseline_cases.json"} for c in own]
    cap = min(limit or BASELINE_CAP, BASELINE_CAP)
    return cases[:cap]


def parse_baseline_reply(text: str) -> tuple[str | None, str | None]:
    """(verdict or None, problem). A reply that is not the requested JSON is 'no verdict', never guessed."""
    try:
        start, end = text.index("{"), text.rindex("}") + 1
        data = json.loads(text[start:end])
    except (ValueError, TypeError):
        return None, "reply was not JSON"
    verdict = data.get("verdict") if isinstance(data, dict) else None
    if verdict not in BASELINE_LABELS:
        return None, f"invalid verdict {verdict!r}"
    return verdict, None


def run_direct_baseline(
    limit: int | None,
    ask: Callable[..., dict[str, Any]] | None = None,
    pacer: Pacer | None = None,
    *,
    cases: list[dict[str, Any]] | None = None,
    dataset_id: str = "direct_baseline_smoke",
    role: str = "smoke",
    note: str | None = None,
    artifacts: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """claim -> judge with NO retrieval (Groq free tier). ``ask`` is injectable for offline tests.

    With no ``cases`` this is the original <=10-claim smoke. A caller that passes its own labelled
    ``cases`` ({id, claim, gold, origin}) is responsible for keeping the batch small.
    """
    if ask is None:
        client = _require_free_groq()
        ask = client.ask_llm_usage
        model = client.DEFAULT_MODEL
        pacer = pacer or Pacer()
    else:
        model = "injected"
    system = BASELINE_PROMPT.read_text(encoding="utf-8")
    cases = cases if cases is not None else baseline_cases(limit)
    if pacer is not None:
        raw_ask = ask
        ask = lambda *a, **k: pacer.call(raw_ask, *a, **k)  # noqa: E731
    records, served, meta = [], [], []
    for case in cases:
        started = time.perf_counter()
        problem = None
        usage: dict[str, Any] = {}
        pred = None
        try:
            result = ask({"instructions": system}, case["claim"], model=model,
                         response_format={"type": "json_object"}, max_completion_tokens=1500)
            pred, problem = parse_baseline_reply(result["content"])
            usage = result.get("usage") or {}
            served.append(f"{result.get('provider')}/{result.get('model')}")
            elapsed = float(result.get("elapsed_s") or (time.perf_counter() - started))
        except RuntimeError as exc:  # provider exhausted (e.g. 429); recorded as no verdict, not retried in a loop
            problem = f"provider error: {str(exc)[:120]}"
            elapsed = time.perf_counter() - started
        records.append(
            {
                "id": case["id"], "gold": case["gold"], "pred": pred, "pred_raw": pred,
                "citation_saved_passed": None, "citation_recheck": None, "score": None,
                "latency_s": round(elapsed, 3),
                "tokens": int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0) if usage else None,
                "problem": problem,
            }
        )
        meta.append({"id": case["id"], "origin": case["origin"], "problem": problem})
    if ask is not None and model != "injected":
        _check_served(served)
    return {
        "id": dataset_id,
        "kind": "verdict",
        "role": role,
        "note": note or f"Direct-LLM baseline: claim -> judge, NO retrieval, Groq free tier, {len(records)} claims. "
                "Smoke check only; N is far too small to rank systems.",
        "artifacts": artifacts if artifacts is not None else [
            loaders.artifact(ROOT, "data/dev/eval/direct_baseline_cases.json"),
            loaders.artifact(ROOT, "config/prompts/direct_baseline.md"),
            loaders.artifact(ROOT, "data/dev/search/cases.json")],
        "systems": {"direct_llm_no_retrieval": {"era": loaders.era_of(served), "replay": False, "live": True,
                                                "records": records, "usage": {"served_models": sorted(set(served))},
                                                "case_meta": meta}},
    }


def paired_with_pipeline(baseline: dict[str, Any], datasets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per-claim table for claims that exist in both the baseline and the saved retrieval pipeline run."""
    pipeline = {r["id"]: r for d in datasets if d["id"] == "web_search_cases" for r in d["systems"]["pipeline_judge"]["records"]}
    rows = []
    for rec in baseline["systems"]["direct_llm_no_retrieval"]["records"]:
        if rec["id"] in pipeline:
            rows.append({"id": rec["id"], "gold": rec["gold"], "direct": rec["pred"], "pipeline": pipeline[rec["id"]]["pred"]})
    return rows


# ---------------------------------------------------------------- driver

def evaluate(datasets: list[dict[str, Any]], opts: dict[str, Any]) -> dict[str, Any]:
    results: dict[str, Any] = {"datasets": {}, "pooled": {}}
    for dataset in datasets:
        entry: dict[str, Any] = {
            "kind": dataset["kind"], "role": dataset["role"], "note": dataset["note"], "artifacts": dataset["artifacts"], "systems": {},
        }
        if dataset["kind"] == "passages":
            entry["passages"] = score_passages(dataset, opts)
            results["datasets"][dataset["id"]] = entry
            continue
        for name, system in dataset["systems"].items():
            if dataset["kind"] == "verdict":
                scored = score_verdicts(system["records"], opts)
                usage = system.get("usage") or {}
                if usage.get("per_call_latency_s"):
                    lat, tok = usage["per_call_latency_s"], usage.get("per_call_tokens") or []
                    scored["latency_s"] = {"n": len(lat), "p50": m.percentile(lat, 50), "p95": m.percentile(lat, 95)}
                    scored["tokens"] = {"n": len(tok), "mean": (sum(tok) / len(tok)) if tok else None,
                                        "prompt": usage.get("prompt_tokens"), "completion": usage.get("completion_tokens")}
                    scored["cost_usd"] = usage.get("cost_usd")
            elif dataset["kind"] == "extraction":
                scored = score_extraction(dataset, system, opts)
            else:
                continue
            entry["systems"][name] = {
                "era": system["era"], "replay": bool(system.get("replay")), "live": bool(system.get("live")),
                "served_models": (system.get("usage") or {}).get("served_models"), "metrics": scored,
            }
        results["datasets"][dataset["id"]] = entry
    for key, records in pooled_verdict_systems(datasets).items():
        results["pooled"][key] = score_verdicts(records, opts)
    return results


def render_report(results: dict[str, Any], manifest: dict[str, Any], paired: list[dict[str, Any]] | None = None) -> str:
    lines = [
        "# FactThread evaluation run",
        "",
        f"- Mode: **{manifest['mode']}**  |  seed {manifest['seed']}, {manifest['n_boot']} bootstrap resamples (95% percentile CI)",
        f"- Git: `{manifest['git_commit']}`{' (dirty)' if manifest['git_dirty'] else ''}  |  Python {manifest['python']}",
        "- Offline rows score SAVED outputs; none is a new-prompt effect. `era` is the provider recorded inside the artifact: "
        "**openrouter** rows predate the no-OpenRouter policy and cannot be reproduced under today's routing.",
        *([f"- **LIVE ERRORS:** {'; '.join(manifest['live_errors'])}"] if manifest.get("live_errors") else []),
        "- Verbatim citation checks verify the quote is the stored text, not that it entails the verdict.",
        "",
        "## Verdict systems",
        "",
        "| dataset | role | system | era | N | accuracy [95% CI] | macro-F1 [95% CI] | false-supported k/n (Wilson 95%) | coverage | selective risk | cites passed (saved) | cites verbatim (recheck) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    def row(label: str, role: str, system: str, era: str, s: dict[str, Any], flag: str = "") -> str:
        fs = s["false_supported"]
        cs, cr = s["citation"]["saved_audit_passed"], s["citation"]["verbatim_recheck"]
        w = fs["wilson"]
        fs_txt = f"{fs['k']}/{fs['n']}" + (f" ({m.fmt(w['lo'], 2)}–{m.fmt(w['hi'], 2)})" if w["point"] is not None else "")
        return (
            f"| {label} | {role} | {system}{flag} | {era} | {s['n']} | {m.fmt_ci(s['accuracy'])} | {m.fmt_ci(s['macro_f1'])} | {fs_txt} | "
            f"{m.fmt_ci(s['abstention']['coverage'])} | {m.fmt_ci(s['abstention']['selective_risk'])} | "
            f"{cs['k']}/{cs['n']} | {cr['k']}/{cr['n']} |"
        )

    for dataset_id, dataset in results["datasets"].items():
        if dataset["kind"] != "verdict":
            continue
        for name, system in dataset["systems"].items():
            flag = " (LIVE)" if system["live"] else ""
            lines.append(row(dataset_id, dataset["role"], name, system["era"], system["metrics"], flag))
    for key, s in results["pooled"].items():
        name, era = key.split(" | era=")
        lines.append(row("**pooled** (same system+era)", "mixed", name, era, s))
    lines += ["", "N<10 intervals are not meaningful; N<30 are smoke-level. Pooling never mixes eras.", ""]

    ex = [(i, d) for i, d in results["datasets"].items() if d["kind"] == "extraction"]
    if ex:
        lines += ["## Extraction (human-scored checkpoints; no exhaustive claim gold exists)", "",
                  "| dataset | role | era | N | strict recall (faithful) [95% CI] | lenient recall (faithful+partial) [95% CI] | quote validity k/n | note |",
                  "|---|---|---|---|---|---|---|---|"]
        for dataset_id, d in ex:
            for name, s in d["systems"].items():
                x = s["metrics"]
                if "claim_fidelity_precision_strict" in x:
                    p1, p2 = x["claim_fidelity_precision_strict"], x["claim_fidelity_precision_lenient"]
                    lines.append(f"| {dataset_id} | {d['role']} | {s['era']} | {x['n']} | precision strict {m.fmt_ci(p1['bootstrap'])} | "
                                 f"precision lenient {m.fmt_ci(p2['bootstrap'])} | – | {x['counts']} |")
                    continue
                q = x["quote_validity"]
                flag = "REPLAY – not a new model result" if s["replay"] else ""
                lines.append(
                    f"| {dataset_id} | {d['role']} | {s['era']} | {x['n']} | {m.fmt_ci(x['checkpoint_recall_strict']['bootstrap'])} | "
                    f"{m.fmt_ci(x['checkpoint_recall_lenient']['bootstrap'])} | {q['k']}/{q['n']} | {flag} {x['counts']} |"
                )
        lines.append("")
    for dataset_id, d in results["datasets"].items():
        if "passages" not in d:
            continue
        ps = d["passages"]
        lines += [f"## Passage selection ({dataset_id}, N={next(iter(ps['systems'].values()))['n']} claim/page pairs)", "",
                  "Hit = returned span overlaps a labelled gold paragraph by >=50% of the shorter span. "
                  "`shipped hit@1` counts a case only if the method also passes the shipping gate. recall@k is ranking only.", "",
                  "| method | answered | shipped hit@1 [95% CI] | recall@1 | recall@3 | recall@5 | MRR [95% CI] | median top-1 chars |",
                  "|---|---|---|---|---|---|---|---|"]
        for method, s in ps["systems"].items():
            lines.append(
                f"| {method} | {s['answered']['k']}/{s['answered']['n']} | {m.fmt_ci(s['shipped_hit@1']['bootstrap'])} | "
                f"{m.fmt_ci(s['recall@1']['bootstrap'])} | {m.fmt_ci(s['recall@3']['bootstrap'])} | {m.fmt_ci(s['recall@5']['bootstrap'])} | "
                f"{m.fmt_ci(s['mrr'])} | {m.fmt(s['median_top1_chars'], 0)} |")
        lines += ["", f"Paired difference vs `{PASSAGE_BASELINE}` (same cases; mean difference [95% bootstrap CI]):", "",
                  "| method | shipped hit@1 | recall@1 | recall@3 | recall@5 | MRR |", "|---|---|---|---|---|---|"]
        for method, s in ps["systems"].items():
            diff = s.get("vs_" + PASSAGE_BASELINE)
            if diff:
                lines.append(f"| {method} | {m.fmt_ci(diff['shipped_hit@1'])} | {m.fmt_ci(diff['hit@1'])} | {m.fmt_ci(diff['hit@3'])} | "
                             f"{m.fmt_ci(diff['hit@5'])} | {m.fmt_ci(diff['rr'])} |")
        if ps["skipped"]:
            lines += ["", f"Skipped (page absent or changed): {ps['skipped']}"]
        lines.append("")
    live = [(i, s) for i, d in results["datasets"].items() for s in d["systems"].values() if s["live"]]
    if live:
        lines += ["## Live runs: latency and tokens", "", "| run | N | latency p50 / p95 (s) | mean tokens/call | cost USD |", "|---|---|---|---|---|"]
        for dataset_id, d in results["datasets"].items():
            for name, s in d["systems"].items():
                if s["live"]:
                    mt = s["metrics"]
                    lines.append(f"| {dataset_id}/{name} | {mt['n']} | {m.fmt(mt['latency_s']['p50'], 2)} / {m.fmt(mt['latency_s']['p95'], 2)} | "
                                 f"{m.fmt(mt['tokens']['mean'], 0)} | {mt.get('cost_usd', 'unknown')} |")
        lines.append("")
    if paired:
        lines += ["## Direct-LLM baseline vs saved retrieval pipeline (same claims)", "", "| claim | gold | direct (no retrieval) | pipeline (saved) |", "|---|---|---|---|"]
        lines += [f"| {r['id']} | {r['gold']} | {r['direct']} | {r['pipeline']} |" for r in paired]
        lines.append("")
    return "\n".join(lines)


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def build_manifest(args: argparse.Namespace, mode: str, datasets: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "mode": mode,
        "argv": sys.argv[1:],
        "seed": args.seed,
        "n_boot": args.n_boot,
        "git_commit": _git("rev-parse", "--short", "HEAD") or "unknown",
        "git_dirty": bool(_git("status", "--porcelain", "--", "pipeline", "config", "data/dev/eval/direct_baseline_cases.json")),
        "python": platform.python_version(),
        "artifacts": sorted({a["path"]: a["sha256"] for d in datasets for a in d["artifacts"] if a["sha256"]}.items()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "data/dev/eval")
    parser.add_argument("--timestamp", help="override the UTC timestamp used for the result directory name")
    parser.add_argument("--seed", type=int, default=m.DEFAULT_SEED)
    parser.add_argument("--n-boot", type=int, default=m.DEFAULT_BOOT)
    parser.add_argument("--no-write", action="store_true", help="print the report; write nothing")
    parser.add_argument("--live-judge", metavar="SETS", help=f"LIVE: comma list of {sorted(LIVE_SETS)}; Groq free tier only")
    parser.add_argument("--live-limit", type=int, help="LIVE: only the first N cases of each set")
    parser.add_argument("--direct-baseline", action="store_true", help=f"LIVE: no-retrieval baseline, at most {BASELINE_CAP} claims")
    parser.add_argument("--baseline-limit", type=int, help=f"LIVE: fewer than {BASELINE_CAP} baseline claims")
    args = parser.parse_args(argv)
    if args.baseline_limit is not None and not 1 <= args.baseline_limit <= BASELINE_CAP:
        parser.error(f"--baseline-limit must be 1..{BASELINE_CAP}")
    opts = {"seed": args.seed, "n_boot": args.n_boot}

    stamp = args.timestamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = args.out_dir / stamp
    live = bool(args.live_judge or args.direct_baseline)
    if not args.no_write:
        run_dir.mkdir(parents=True, exist_ok=False)

    datasets = loaders.load_all(ROOT)
    paired = None
    live_errors: list[str] = []
    if args.live_judge:
        names = [item.strip() for item in args.live_judge.split(",") if item.strip()]
        unknown = [item for item in names if item not in LIVE_SETS]
        if unknown:
            parser.error(f"unknown --live-judge set(s): {unknown}")
        workdir = run_dir if not args.no_write else Path("/tmp")
        try:
            datasets += run_live_judge(names, args.live_limit, workdir)
        except RuntimeError as exc:  # rate limit not cleared after back-off: keep everything else, say so
            live_errors.append(f"live judge stopped: {str(exc)[:200]}")
    if args.direct_baseline:
        baseline = run_direct_baseline(args.baseline_limit)
        datasets.append(baseline)
        paired = paired_with_pipeline(baseline, datasets)

    mode = "offline (saved artifacts only)" if not live else "offline + LIVE (explicit flags)"
    results = evaluate(datasets, opts)
    manifest = build_manifest(args, mode, datasets)
    manifest["live_errors"] = live_errors
    report = render_report(results, manifest, paired)
    if args.no_write:
        print(report)
        return 0
    (run_dir / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (run_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (run_dir / "report.md").write_text(report + "\n", encoding="utf-8")
    with (run_dir / "records.jsonl").open("w", encoding="utf-8") as handle:
        for dataset in datasets:
            for name, system in dataset["systems"].items():
                for rec in system["records"]:
                    handle.write(json.dumps({"dataset": dataset["id"], "system": name, "era": system["era"], **rec}, ensure_ascii=False) + "\n")
    if paired:
        (run_dir / "baseline_vs_pipeline.json").write_text(json.dumps(paired, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {run_dir.relative_to(ROOT) if run_dir.is_relative_to(ROOT) else run_dir}")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
