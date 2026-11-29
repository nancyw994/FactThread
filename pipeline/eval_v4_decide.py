"""Offline analysis for the pre-registered fresh_set_v4 protocol (docs/evaluation.md §3A.9g).

    .venv/bin/python pipeline/eval_v4_decide.py data/dev/eval/<ts> [--md out.md] [--json out.json]

Compares ``iterative_coverage`` (only FACTTHREAD_PASSAGE_COVERAGE on; round 1 search and round 2 replayed from the
``iterative`` run) with ``iterative`` (all recovery flags off) on Nancy's human labels. No model, search or network call.

The flag turns on only if ALL six hold (the §3A.9e five, plus the judge-token rule):
1. false-supported k is not above ``iterative``;
2. paired accuracy difference (point estimate) >= 0;
3. accuracy strictly higher, or equal with strictly higher decisive recall;
4. no claim loses a verdict;
5. decisive-wrong rises by at most one claim;
6. mean judge tokens per judged claim (``call_usage`` prompt + completion over claims whose judge ran) rise by at most 50%.
A missing or unfinished system makes the decision "not decidable". Nothing here changes a default.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "scripts"))

import eval_hard  # noqa: E402
import eval_loaders as loaders  # noqa: E402
import eval_metrics as m  # noqa: E402
import eval_v2_decide as v2  # noqa: E402
import eval_v3_decide as v3  # noqa: E402

SYSTEMS = ("iterative", "iterative_coverage")
FLAG = "FACTTHREAD_PASSAGE_COVERAGE"
MAX_TOKEN_RISE = 0.5
RAW: dict[str, list[dict[str, Any]]] = {}


def judge_tokens(claims: list[dict[str, Any]]) -> dict[str, Any]:
    """Mean (prompt + completion) tokens over the claims whose judge ran, from the saved ``call_usage``."""
    totals = []
    for c in claims:
        if c.get("judge_status") not in {"completed", "validation_failed", "failed"}:
            continue
        u = c.get("call_usage") or {}
        t = (u.get("prompt_tokens") or 0) + (u.get("completion_tokens") or 0)
        if t:
            totals.append(t)
    return {"judged": len(totals), "mean": (sum(totals) / len(totals)) if totals else 0.0}


def load_records(run_dir: Path, cases: list[dict[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, bool]]:
    out: dict[str, list[dict[str, Any]]] = {}
    done: dict[str, bool] = {}
    for name in SYSTEMS:
        path = run_dir / f"pipeline_{name}.json"
        if path.exists():
            data = loaders.read_json(path)
            RAW[name] = data["claims"]
            out[name] = eval_hard.pipeline_records(data, cases)
            done[name] = v2.finished(data["claims"], len(cases))
    return out, done


def decide(recs: dict[str, list[dict[str, Any]]], done: dict[str, bool], opts: dict[str, Any],
           raw: dict[str, list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    raw = RAW if raw is None else raw
    out: dict[str, Any] = {"systems": {}, "decisions": {}}
    for name, rows in recs.items():
        out["systems"][name] = {**v2.metrics(rows, opts), "finished": done.get(name, False),
                                "decisive_wrong": v3.decisive_wrong(rows)}
    if not all(s in recs and done.get(s) for s in SYSTEMS):
        out["decisions"][FLAG] = {"passes": None, "action": "not decidable yet"}
        return out
    c = v2.compare(recs["iterative_coverage"], recs["iterative"], opts)
    r = v2.rule(c)
    up = len(out["systems"]["iterative_coverage"]["decisive_wrong"]) - len(out["systems"]["iterative"]["decisive_wrong"])
    r["checks"]["decisive_wrong_not_up_by_more_than_one"] = up <= 1
    tok = {n: judge_tokens(raw.get(n) or []) for n in SYSTEMS}
    base, arm = tok["iterative"]["mean"], tok["iterative_coverage"]["mean"]
    rise = (arm / base - 1.0) if base else None
    r["checks"]["judge_tokens_rise_at_most_50_percent"] = bool(rise is not None and rise <= MAX_TOKEN_RISE)
    r["passes"] = all(r["checks"].values())
    out["coverage_vs_iterative"] = c
    out["judge_tokens"] = {**tok, "rise": rise}
    out["decisions"][FLAG] = {**r, "decisive_wrong_change": up, "action": "turn on" if r["passes"] else "stay off"}
    return out


def render(out: dict[str, Any]) -> str:
    L = ["## fresh_set_v4: per-system results", "",
         "| system | accuracy | false-supported | supported recall | decisive recall | no verdict | decisive wrong | finished |",
         "|---|---|---|---|---|---|---|---|"]
    for name, s in out["systems"].items():
        L.append(f"| {name} | {v2._f(s['accuracy_k'], s['n'])} {m.fmt_ci(s['accuracy_ci'])} | {v2._f(s['false_supported_k'], s['false_supported_n'])} | "
                 f"{v2._f(s['supported_recall_k'], s['supported_recall_n'])} | {v2._f(s['decisive_recall_k'], s['decisive_recall_n'])} | "
                 f"{s['no_verdict']} | {len(s['decisive_wrong'])} {s['decisive_wrong']} | {s['finished']} |")
    c = out.get("coverage_vs_iterative")
    if c:
        L += ["", "### iterative_coverage vs iterative", "",
              f"Paired accuracy difference (arm - base): {m.fmt_ci(c['accuracy_diff'])}; arm-only correct {c['arm_only_correct']}, base-only correct {c['base_only_correct']}. "
              f"False-supported arm {c['arm']['false_supported_k']} vs base {c['base']['false_supported_k']}. "
              f"Verdicts lost: {c['verdicts_lost'] or 'none'}; gained: {c['verdicts_gained'] or 'none'}; decisive verdicts lost: {c['decisive_lost'] or 'none'}.", "",
              "| claim | gold | base | arm | base ok | arm ok |", "|---|---|---|---|---|---|"]
        for d in c["diffs"]:
            L.append(f"| {d['id']} | {d['gold']} | {d['base']} | {d['arm']} | {d['base_correct']} | {d['arm_correct']} |")
        if not c["diffs"]:
            L.append("| (no per-claim differences) | | | | | |")
        t = out["judge_tokens"]
        rise = "n/a" if t["rise"] is None else f"{t['rise']:+.0%}"
        L += ["", f"Judge tokens per judged claim: iterative {t['iterative']['mean']:.0f} (n={t['iterative']['judged']}), "
                  f"iterative_coverage {t['iterative_coverage']['mean']:.0f} (n={t['iterative_coverage']['judged']}); change {rise}."]
    L += ["", "## §3A.9g decision", ""]
    for flag, d in out["decisions"].items():
        L.append(f"- `{flag}`: **{d['action']}**" + (f"; checks {d['checks']}" if d.get("checks") else ""))
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run_dir", type=Path)
    p.add_argument("--md", type=Path)
    p.add_argument("--json", type=Path)
    p.add_argument("--seed", type=int, default=m.DEFAULT_SEED)
    p.add_argument("--n-boot", type=int, default=m.DEFAULT_BOOT)
    a = p.parse_args(argv)
    opts = {"seed": a.seed, "n_boot": a.n_boot}
    doc = eval_hard.load_cases("fresh_set_v4")
    recs, done = load_records(a.run_dir, doc["cases"])
    out = decide(recs, done, opts)
    text = render(out)
    if a.md:
        a.md.write_text(text + "\n", encoding="utf-8")
    if a.json:
        a.json.write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
