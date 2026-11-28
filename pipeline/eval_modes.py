"""Slice 13: model cost and model latency per claim for each run mode, read from saved hard-set artifacts.

Offline only: no search, fetch or model call. Per-claim usage comes from each record's ``call_usage``:

* quick    = the shipped single-round run (one judge call per claim);
* deep     = quick + the iterative arm's extra calls (that run was seeded from the shipped run,
             so its ``call_usage`` holds only the second-round calls);
* research = deep + the skeptic arm's extra calls. The skeptic arm was measured on top of the
             shipped run, not on top of iterative, so research is a *sum of measured parts*, an
             estimate, not a measured end-to-end run.

Latency here is model time only (provider ``elapsed_s``); search, page fetch and free-tier 429
waits are not included, because the evaluation runs were paced and those times were not saved.

    .venv/bin/python pipeline/eval_modes.py --out data/dev/eval/<UTC>/modes
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import eval_metrics as m

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "data/dev/eval/20261127T225305Z/hard_set/pipeline_shipped.json"
ITERATIVE = ROOT / "data/dev/eval/20261127T225305Z/hard_set/pipeline_iterative.json"
SKEPTIC = ROOT / "data/dev/eval/20261119T192559Z/hard_set/pipeline_skeptic.json"
ACCURACY = {  # measured on the same 23-claim hard set, docs/evaluation.md §3A.7 / §3A.9
    "quick": "0.65 [0.48, 0.83] (shipped)",
    "deep": "0.74 [0.57, 0.91] (iterative)",
    "research": "not measured end to end (skeptic on shipped: 0.65, 0 label changes)",
}


def _usage(path: Path) -> dict[str, dict[str, float]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for claim in data.get("claims") or []:
        u = claim.get("call_usage") or {}
        out[str(claim.get("id"))] = {
            "calls": float(u.get("calls") or 0),
            "seconds": float(u.get("elapsed_s") or 0),
            "tokens": float((u.get("prompt_tokens") or 0) + (u.get("completion_tokens") or 0)),
        }
    return out


def _add(*parts: dict[str, float]) -> dict[str, float]:
    return {k: sum(p.get(k, 0.0) for p in parts) for k in ("calls", "seconds", "tokens")}


def summarize(shipped: dict, iterative: dict, skeptic: dict) -> dict[str, Any]:
    ids = sorted(set(shipped) & set(iterative) & set(skeptic))
    zero = {"calls": 0.0, "seconds": 0.0, "tokens": 0.0}
    per = {
        "quick": [shipped[i] for i in ids],
        "deep": [_add(shipped[i], iterative.get(i, zero)) for i in ids],
        "research": [_add(shipped[i], iterative.get(i, zero), skeptic.get(i, zero)) for i in ids],
    }
    modes = {}
    for name, rows in per.items():
        secs = [r["seconds"] for r in rows]
        toks = [r["tokens"] for r in rows]
        modes[name] = {
            "n": len(rows),
            "model_calls_per_claim_mean": round(sum(r["calls"] for r in rows) / len(rows), 2) if rows else None,
            "tokens_per_claim_mean": round(sum(toks) / len(rows)) if rows else None,
            "tokens_per_claim_p50": m.percentile(toks, 50),
            "tokens_per_claim_p95": m.percentile(toks, 95),
            "model_seconds_per_claim_p50": round(m.percentile(secs, 50) or 0, 2) if rows else None,
            "model_seconds_per_claim_p95": round(m.percentile(secs, 95) or 0, 2) if rows else None,
            "accuracy": ACCURACY[name],
            "measured": name != "research",
        }
    return {"n_claims": len(ids), "modes": modes, "cost_usd": "0 (Groq free tier; provider reports no price)"}


def report(result: dict[str, Any]) -> str:
    lines = ["# Run modes: model cost and latency per claim (hard set, saved artifacts)", "",
             f"N = {result['n_claims']} claims. Model time only (search, fetch and 429 waits excluded). Cost: {result['cost_usd']}.", "",
             "| Mode | Calls/claim | Tokens/claim mean | Tokens p50 / p95 | Model s p50 / p95 | Accuracy |",
             "|---|---|---|---|---|---|"]
    for name, row in result["modes"].items():
        star = "" if row["measured"] else " (sum of parts, estimate)"
        lines.append(f"| {name}{star} | {row['model_calls_per_claim_mean']} | {row['tokens_per_claim_mean']} | "
                     f"{row['tokens_per_claim_p50']:.0f} / {row['tokens_per_claim_p95']:.0f} | "
                     f"{row['model_seconds_per_claim_p50']} / {row['model_seconds_per_claim_p95']} | {row['accuracy']} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    result = summarize(_usage(SHIPPED), _usage(ITERATIVE), _usage(SKEPTIC))
    result["inputs"] = [str(p.relative_to(ROOT)) for p in (SHIPPED, ITERATIVE, SKEPTIC)]
    out = args.out or ROOT / "data/dev/eval" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") / "modes"
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    (out / "report.md").write_text(report(result), encoding="utf-8")
    print(report(result))
    print(out)


if __name__ == "__main__":
    main()
