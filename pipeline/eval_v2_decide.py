"""Offline analysis for the pre-registered fresh_set_v2 protocol (docs/evaluation.md §3A.9d).

    .venv/bin/python pipeline/eval_v2_decide.py data/dev/eval/<ts>/fresh_set_v2 [--md out.md]

Reads the saved ``pipeline_<system>.json`` files in a run directory (no model, search or network call), scores them
against Nancy's human labels, and applies the §3A.9 rule per flag:

* subspan:  ``iterative_subspan`` vs ``iterative``
* fallback: ``iterative_both`` vs ``iterative_subspan`` (and false-supported not above ``iterative``)

Rule (all must hold, otherwise the flag stays off): false-supported k not above the comparison arm; paired accuracy
difference >= 0; accuracy strictly up, or equal with strictly higher decisive recall; no claim loses a verdict.
A system that is missing or unfinished makes its decision "not decidable". Nothing here changes a default.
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
import eval_metrics as m  # noqa: E402
import eval_run  # noqa: E402
import eval_loaders as loaders  # noqa: E402

SYSTEMS = ("iterative", "iterative_subspan", "iterative_both")
DECISIVE = ("supported", "refuted")


def load_records(run_dir: Path, cases: list[dict[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, bool]]:
    out: dict[str, list[dict[str, Any]]] = {}
    done: dict[str, bool] = {}
    for name in SYSTEMS:
        path = run_dir / f"pipeline_{name}.json"
        if path.exists():
            data = loaders.read_json(path)
            out[name] = eval_hard.pipeline_records(data, cases)
            done[name] = finished(data["claims"], len(cases))
    return out, done


def finished(claims: list[dict[str, Any]], n: int) -> bool:
    """Every claim settled: judged (any terminal status) or honestly unjudgeable (no page / no passage), and its
    second-round state final. A claim still waiting for retrieval, a retry (model_error, pending round) is unfinished."""
    def settled(c: dict[str, Any]) -> bool:
        judge, fetch = c.get("judge_status"), c.get("fetch_status")
        ok = judge in {"completed", "validation_failed", "failed"} or (judge == "not_run" and fetch in {"passage_not_found", "fetch_failed"})
        rounds = (c.get("retrieval_rounds") or {}).get("status")
        return bool(ok and rounds and rounds != "pending")
    return len(claims) == n and all(settled(c) for c in claims)


def metrics(records: list[dict[str, Any]], opts: dict[str, Any]) -> dict[str, Any]:
    n = len(records)
    acc_list = [1.0 if r["pred"] == r["gold"] else 0.0 for r in records]
    non_sup = [r for r in records if r["gold"] != "supported"]
    sup = [r for r in records if r["gold"] == "supported"]
    dec = [r for r in records if r["gold"] in DECISIVE]
    return {
        "n": n,
        "accuracy_k": int(sum(acc_list)),
        "accuracy_ci": m.bootstrap_ci(acc_list, lambda s: sum(s) / len(s), n_boot=opts["n_boot"], seed=opts["seed"]),
        "false_supported_k": sum(1 for r in non_sup if r["pred"] == "supported"),
        "false_supported_n": len(non_sup),
        "supported_recall_k": sum(1 for r in sup if r["pred"] == "supported"),
        "supported_recall_n": len(sup),
        "decisive_recall_k": sum(1 for r in dec if r["pred"] == r["gold"]),
        "decisive_recall_n": len(dec),
        "no_verdict": sum(1 for r in records if r["pred"] is None),
        "preds": eval_run._count([r["pred"] or "no_verdict" for r in records]),
    }


def compare(a: list[dict[str, Any]], b: list[dict[str, Any]], opts: dict[str, Any]) -> dict[str, Any]:
    """``a`` is the candidate arm, ``b`` the comparison arm."""
    ia = {r["id"]: r for r in a}
    ib = {r["id"]: r for r in b}
    ids = [i for i in ib if i in ia]
    ca = [1.0 if ia[i]["pred"] == ia[i]["gold"] else 0.0 for i in ids]
    cb = [1.0 if ib[i]["pred"] == ib[i]["gold"] else 0.0 for i in ids]
    diff = m.paired_diff_ci(ca, cb, n_boot=opts["n_boot"], seed=opts["seed"])
    ma, mb = metrics([ia[i] for i in ids], opts), metrics([ib[i] for i in ids], opts)
    lost = [i for i in ids if ib[i]["pred"] is not None and ia[i]["pred"] is None]
    gained = [i for i in ids if ib[i]["pred"] is None and ia[i]["pred"] is not None]
    lost_decisive = [i for i in ids if ib[i]["pred"] in DECISIVE and ia[i]["pred"] not in DECISIVE]
    diffs = [{"id": i, "gold": ia[i]["gold"], "base": ib[i]["pred"], "arm": ia[i]["pred"],
              "base_correct": bool(cb[k]), "arm_correct": bool(ca[k])} for k, i in enumerate(ids) if ia[i]["pred"] != ib[i]["pred"]]
    return {"n": len(ids), "arm": ma, "base": mb, "accuracy_diff": diff, "verdicts_lost": lost, "verdicts_gained": gained,
            "decisive_lost": lost_decisive, "diffs": diffs,
            "arm_only_correct": sum(1 for x, y in zip(ca, cb) if x and not y), "base_only_correct": sum(1 for x, y in zip(ca, cb) if y and not x)}


def rule(c: dict[str, Any]) -> dict[str, Any]:
    arm, base = c["arm"], c["base"]
    point = c["accuracy_diff"].get("point")
    checks = {
        "false_supported_not_up": arm["false_supported_k"] <= base["false_supported_k"],
        "paired_accuracy_diff_ge_0": point is not None and point >= 0,
        "accuracy_up_or_equal_with_higher_decisive_recall": arm["accuracy_k"] > base["accuracy_k"]
        or (arm["accuracy_k"] == base["accuracy_k"] and arm["decisive_recall_k"] > base["decisive_recall_k"]),
        "no_verdict_lost": not c["verdicts_lost"],
    }
    return {"checks": checks, "passes": all(checks.values())}


def decide(recs: dict[str, list[dict[str, Any]]], done: dict[str, bool], opts: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"systems": {}, "decisions": {}}
    for name, rows in recs.items():
        out["systems"][name] = {**metrics(rows, opts), "finished": done.get(name, False)}
    def need(*names: str) -> bool:
        return all(x in recs and out["systems"][x]["finished"] for x in names)
    if need("iterative", "iterative_subspan"):
        c = compare(recs["iterative_subspan"], recs["iterative"], opts)
        out["subspan_vs_iterative"] = c
        out["decisions"]["FACTTHREAD_CITATION_SUBSPAN"] = {**rule(c), "action": "turn on" if rule(c)["passes"] else "stay off"}
    else:
        out["decisions"]["FACTTHREAD_CITATION_SUBSPAN"] = {"passes": None, "action": "not decidable yet"}
    if need("iterative", "iterative_subspan", "iterative_both"):
        c = compare(recs["iterative_both"], recs["iterative_subspan"], opts)
        c0 = compare(recs["iterative_both"], recs["iterative"], opts)
        out["both_vs_subspan"], out["both_vs_iterative"] = c, c0
        r = rule(c)
        r["checks"]["false_supported_not_above_iterative"] = c0["arm"]["false_supported_k"] <= c0["base"]["false_supported_k"]
        r["passes"] = all(r["checks"].values())
        sub = out["decisions"]["FACTTHREAD_CITATION_SUBSPAN"].get("passes")
        action = "stay off"
        if r["passes"] and sub:
            action = "turn on (with subspan on)"
        elif r["passes"] and not sub:
            action = "stay off: passes vs subspan, but subspan itself did not pass; record only, needs a further pre-registered comparison"
        out["decisions"]["FACTTHREAD_PASSAGE_FALLBACK"] = {**r, "action": action}
    else:
        out["decisions"]["FACTTHREAD_PASSAGE_FALLBACK"] = {"passes": None, "action": "not decidable yet"}
    return out


def _f(k: int, n: int) -> str:
    return f"{k}/{n}" + (f" ({k / n:.2f})" if n else "")


def render(out: dict[str, Any], names: dict[str, str]) -> str:
    L = ["## fresh_set_v2: per-system results", "",
         "| system | accuracy | false-supported | supported recall | decisive recall | no verdict | finished | predictions |", "|---|---|---|---|---|---|---|---|"]
    for name, s in out["systems"].items():
        L.append(f"| {name} | {_f(s['accuracy_k'], s['n'])} {m.fmt_ci(s['accuracy_ci'])} | {_f(s['false_supported_k'], s['false_supported_n'])} | "
                 f"{_f(s['supported_recall_k'], s['supported_recall_n'])} | {_f(s['decisive_recall_k'], s['decisive_recall_n'])} | {s['no_verdict']} | {s['finished']} | {s['preds']} |")
    for key, title in (("subspan_vs_iterative", "iterative_subspan vs iterative"), ("both_vs_subspan", "iterative_both vs iterative_subspan"),
                       ("both_vs_iterative", "iterative_both vs iterative")):
        c = out.get(key)
        if not c:
            continue
        L += ["", f"### {title}", "",
              f"Paired accuracy difference (arm - base): {m.fmt_ci(c['accuracy_diff'])}; arm-only correct {c['arm_only_correct']}, base-only correct {c['base_only_correct']}. "
              f"False-supported arm {c['arm']['false_supported_k']} vs base {c['base']['false_supported_k']}. "
              f"Supported recall arm {c['arm']['supported_recall_k']} vs base {c['base']['supported_recall_k']}. "
              f"Verdicts lost: {c['verdicts_lost'] or 'none'}; gained: {c['verdicts_gained'] or 'none'}; decisive verdicts lost: {c['decisive_lost'] or 'none'}.", "",
              "| claim | gold | base | arm | base ok | arm ok |", "|---|---|---|---|---|---|"]
        for d in c["diffs"]:
            L.append(f"| {d['id']} | {d['gold']} | {d['base']} | {d['arm']} | {d['base_correct']} | {d['arm_correct']} |")
        if not c["diffs"]:
            L.append("| (no per-claim differences) | | | | | |")
    L += ["", "## §3A.9d decisions", ""]
    for flag, d in out["decisions"].items():
        L.append(f"- `{flag}`: **{d['action']}**" + (f"; checks {d['checks']}" if d.get("checks") else ""))
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run_dir", type=Path)
    p.add_argument("--md", type=Path, help="also write the markdown report here")
    p.add_argument("--json", type=Path, help="also write the raw numbers here")
    p.add_argument("--seed", type=int, default=m.DEFAULT_SEED)
    p.add_argument("--n-boot", type=int, default=m.DEFAULT_BOOT)
    a = p.parse_args(argv)
    opts = {"seed": a.seed, "n_boot": a.n_boot}
    doc = eval_hard.load_cases("fresh_set_v2")
    recs, done = load_records(a.run_dir, doc["cases"])
    out = decide(recs, done, opts)
    text = render(out, {})
    if a.md:
        a.md.write_text(text + "\n", encoding="utf-8")
    if a.json:
        a.json.write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
