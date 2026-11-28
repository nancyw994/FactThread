"""Offline analysis for the pre-registered fresh_set_v3 protocol (docs/evaluation.md §3A.9e).

    .venv/bin/python pipeline/eval_v3_decide.py data/dev/eval/<ts>/fresh_set_v3 [--md out.md]

Compares ``iterative_fallback`` (only FACTTHREAD_PASSAGE_FALLBACK on; round 1 search and round 2 replayed from the
``iterative`` run) with ``iterative`` (both recovery flags off) on Nancy's human labels. No model, search or network call.

The flag turns on only if ALL of these hold (§3A.9 rule, plus one pre-registered guard):
1. false-supported k is not above ``iterative``;
2. paired accuracy difference (point estimate) >= 0;
3. accuracy is strictly higher, or equal with strictly higher decisive recall;
4. no claim loses a verdict (a claim with a published label under ``iterative`` has none under the arm);
5. decisive-wrong (a supported/refuted verdict contradicting the label) does not rise by more than one claim.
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

SYSTEMS = ("iterative", "iterative_fallback")
RAW: dict[str, list[dict[str, Any]]] = {}  # raw saved claims, filled by load_records (used for the replay-gap report)
FLAG = "FACTTHREAD_PASSAGE_FALLBACK"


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


def replay_gap(base_claims: list[dict[str, Any]], arm_claims: list[dict[str, Any]]) -> list[str]:
    """Claims whose second round was triggered in the arm but had no saved round 2 in ``iterative`` (nothing to replay,
    so the arm got no second round there). Reported so the effect of the replay design is visible, not hidden."""
    ran = {c["id"]: bool(((c.get("retrieval_rounds") or {}).get("round2") or {}).get("new_urls")) for c in base_claims}
    return [c["id"] for c in arm_claims if (c.get("retrieval_rounds") or {}).get("trigger") and not ran.get(c["id"], False)
            and ((c.get("retrieval_rounds") or {}).get("round2") or {}).get("status") in {None, "no_new_pages"}]


def decisive_wrong(records: list[dict[str, Any]]) -> list[str]:
    return [r["id"] for r in records if r["pred"] in v2.DECISIVE and r["pred"] != r["gold"]]


def decide(recs: dict[str, list[dict[str, Any]]], done: dict[str, bool], opts: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"systems": {}, "decisions": {}}
    for name, rows in recs.items():
        out["systems"][name] = {**v2.metrics(rows, opts), "finished": done.get(name, False), "decisive_wrong": decisive_wrong(rows)}
    if not (all(s in recs and done.get(s) for s in SYSTEMS)):
        out["decisions"][FLAG] = {"passes": None, "action": "not decidable yet"}
        return out
    c = v2.compare(recs["iterative_fallback"], recs["iterative"], opts)
    r = v2.rule(c)
    up = len(out["systems"]["iterative_fallback"]["decisive_wrong"]) - len(out["systems"]["iterative"]["decisive_wrong"])
    r["checks"]["decisive_wrong_not_up_by_more_than_one"] = up <= 1
    r["passes"] = all(r["checks"].values())
    out["fallback_vs_iterative"] = c
    if "iterative" in RAW and "iterative_fallback" in RAW:
        out["replay_gap"] = replay_gap(RAW["iterative"], RAW["iterative_fallback"])
    out["decisions"][FLAG] = {**r, "decisive_wrong_change": up, "action": "turn on" if r["passes"] else "stay off"}
    return out


def render(out: dict[str, Any]) -> str:
    L = ["## fresh_set_v3: per-system results", "",
         "| system | accuracy | false-supported | supported recall | decisive recall | no verdict | decisive wrong | finished |", "|---|---|---|---|---|---|---|---|"]
    for name, s in out["systems"].items():
        L.append(f"| {name} | {v2._f(s['accuracy_k'], s['n'])} {m.fmt_ci(s['accuracy_ci'])} | {v2._f(s['false_supported_k'], s['false_supported_n'])} | "
                 f"{v2._f(s['supported_recall_k'], s['supported_recall_n'])} | {v2._f(s['decisive_recall_k'], s['decisive_recall_n'])} | "
                 f"{s['no_verdict']} | {len(s['decisive_wrong'])} {s['decisive_wrong']} | {s['finished']} |")
    c = out.get("fallback_vs_iterative")
    if c:
        L += ["", "### iterative_fallback vs iterative", "",
              f"Paired accuracy difference (arm - base): {m.fmt_ci(c['accuracy_diff'])}; arm-only correct {c['arm_only_correct']}, base-only correct {c['base_only_correct']}. "
              f"False-supported arm {c['arm']['false_supported_k']} vs base {c['base']['false_supported_k']}. "
              f"Supported recall arm {c['arm']['supported_recall_k']} vs base {c['base']['supported_recall_k']}. "
              f"Verdicts lost: {c['verdicts_lost'] or 'none'}; gained: {c['verdicts_gained'] or 'none'}; decisive verdicts lost: {c['decisive_lost'] or 'none'}.", "",
              "| claim | gold | base | arm | base ok | arm ok |", "|---|---|---|---|---|---|"]
        for d in c["diffs"]:
            L.append(f"| {d['id']} | {d['gold']} | {d['base']} | {d['arm']} | {d['base_correct']} | {d['arm_correct']} |")
        if not c["diffs"]:
            L.append("| (no per-claim differences) | | | | | |")
    if "replay_gap" in out:
        L += ["", f"Round-2 replay gap (triggered in the arm only, so no second round was available there): {out['replay_gap'] or 'none'}."]
    L += ["", "## §3A.9e decision", ""]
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
    doc = eval_hard.load_cases("fresh_set_v3")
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
