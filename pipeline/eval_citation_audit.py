#!/usr/bin/env python3
"""Offline evaluation of citation audit layer 2 on SAVED outputs (no model, search or network).

    .venv/bin/python pipeline/eval_citation_audit.py [--out DIR]

Items are (claim, verdict, cited quotes, known_good|known_bad). Construction rules
are fixed here and use only saved model outputs and existing frozen labels; no
label is edited and no claim text is hard-coded.

known_good
  hard_natural      hard set (data/dev/eval/20261119T192559Z/hard_set, all arms): a
                    supported/refuted verdict that equals the frozen label and passed
                    layer 1; deduplicated by (claim, verdict, quotes)
  packets_natural   saved judge packets (dev, regression, final; both saved dev runs):
                    decisive verdict == expected, validation passed; quote = packet evidence
  passage_gold      passage_gold.json gold paragraph(s) for the claim, verdict supported
                    (gold = paragraphs that state the claim's fact or a conflicting value;
                    a conflicting-value gold paragraph would be a correct flag, see report)
known_bad (natural)
  packets_wrong     saved packet verdict decisive, != expected, validation passed
  hard_wrong        hard set decisive verdict != frozen label (none exist in the saved runs)
known_bad (constructed from the items above, deterministic)
  hard_cross_claim  each hard_natural item with the quotes of the next item from a
                    different event (sorted order)
  hard_minimal_pair for each event: the refuted variant's claim text, verdict supported,
                    the quotes the supported claim was correctly supported with
  (packets_cross    REJECTED construction, not scored: the synthetic packets reuse the
                    same invented entities and even identical bodies across groups, so a
                    swapped packet is often still valid evidence, e.g. two packets whose
                    body is the same sentence. Its labels would be wrong, not hard.)
  passage_gold_neg  the best-ranked (passages.rank, rrf) paragraph on the same page that
                    overlaps no gold span, verdict supported

Page text and quotes are third-party; records.jsonl stores ids and audit results only.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import citation_audit  # noqa: E402
import eval_loaders  # noqa: E402
import eval_metrics as M  # noqa: E402
import passages  # noqa: E402
import verdicts  # noqa: E402

HARD_RUN = ROOT / "data/dev/eval/20261119T192559Z/hard_set"
ARMS = ("shipped", "skeptic", "multi_passage")
DECISIVE = {"supported", "refuted"}


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _event(claim_id: str) -> tuple[str, str]:
    parts = claim_id.split("_")
    return parts[1], "_".join(parts[2:])


def _item(set_id: str, item_id: str, claim: str, verdict: str, quotes: list[str], truth: str, **extra: Any) -> dict[str, Any]:
    return {"set": set_id, "id": item_id, "claim": claim, "verdict": verdict, "quotes": quotes, "truth": truth, **extra}


def hard_items() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    runs = {arm: _read(HARD_RUN / f"pipeline_{arm}.json") for arm in ARMS if (HARD_RUN / f"pipeline_{arm}.json").exists()}
    good, wrong, seen = [], [], set()
    claims: dict[str, str] = {}
    for arm, run in runs.items():
        for rec in run["claims"]:
            claims[rec["id"]] = rec["claim"]
            verdict, gold = rec.get("verdict"), rec.get("human_label")
            if verdict not in DECISIVE or rec.get("citation_passed") is not True:
                continue
            quotes = [str(r.get("quote") or "") for r in rec.get("evidence_refs") or []]
            key = (rec["id"], verdict, tuple(quotes))
            if key in seen:
                continue
            seen.add(key)
            target = good if verdict == gold else wrong
            target.append(_item("hard_natural" if verdict == gold else "hard_wrong", f"{rec['id']}@{arm}", rec["claim"], verdict, quotes,
                                "known_good" if verdict == gold else "known_bad", claim_id=rec["id"], arm=arm))
    cross = []
    for i, item in enumerate(good):
        event = _event(item["claim_id"])[0]
        for other in good[i + 1:] + good[:i]:
            if _event(other["claim_id"])[0] != event:
                cross.append(_item("hard_cross_claim", f"{item['id']}<-{other['id']}", item["claim"], item["verdict"], other["quotes"], "known_bad"))
                break
    pair = []
    done = set()
    for item in good:
        event, role = _event(item["claim_id"])
        variant = f"hard_{event}_ref"
        if role != "sup" or item["verdict"] != "supported" or event in done or variant not in claims:
            continue
        done.add(event)
        pair.append(_item("hard_minimal_pair", f"{variant}<-{item['id']}", claims[variant], "supported", item["quotes"], "known_bad"))
    meta = {"arms": sorted(runs), "claims": len(claims)}
    return good + wrong + cross + pair, meta


def packet_items() -> list[dict[str, Any]]:
    llm = _read(ROOT / "data/dev/extract/last_verdict_llm.json")
    compare = _read(ROOT / "data/dev/extract/last_verdict_compare.json")
    blocks = [("dev", llm["evaluation"]["cases"]), ("dev_run2", compare["llm"]["cases"]),
              ("regression", llm["heldout"]["llm"]["cases"]), ("final", llm["final"]["llm"]["cases"])]
    good, wrong = [], []
    for name, cases in blocks:
        for case in cases:
            actual = case.get("actual")
            if actual not in DECISIVE or case.get("validation_status") != "passed" or not case.get("evidence"):
                continue
            ok = actual == case.get("expected")
            (good if ok else wrong).append(_item("packets_natural" if ok else "packets_wrong", f"{case['id']}@{name}", case["claim"], actual,
                                                 [case["evidence"]], "known_good" if ok else "known_bad", group=case.get("group")))
    return good + wrong


def passage_items() -> tuple[list[dict[str, Any]], list[str]]:
    gold = eval_loaders.load_passage_gold(ROOT)
    if not gold:
        return [], ["passage_gold: no usable page in the local cache"]
    out = []
    for case in gold["cases"]:
        spans = [(g["start"], g["end"]) for g in case["gold"]]
        out.append(_item("passage_gold", case["id"], case["claim"], "supported", [g["quote"] for g in case["gold"]], "known_good"))
        for unit in passages.rank(case["claim"], case["body"]):
            if all(unit["end"] <= s or unit["start"] >= e for s, e in spans):
                out.append(_item("passage_gold_neg", case["id"], case["claim"], "supported", [unit["text"]], "known_bad"))
                break
    return out, gold.get("skipped") or []


def run_audit(items: list[dict[str, Any]]) -> None:
    for item in items:
        refs = [{"source_id": f"q{i}", "quote": q} for i, q in enumerate(item["quotes"])]
        out = citation_audit.audit(item["claim"], item["verdict"], refs)
        item["status"], item["reasons"] = out["status"], out["reasons"]
        item["flagged"] = out["status"] == "flagged"


def _rate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return M.wilson_ci(sum(1 for r in rows if r["flagged"]), len(rows))


def _precision(rows: list[dict[str, Any]]) -> dict[str, Any]:
    flagged = [r for r in rows if r["flagged"]]
    return M.wilson_ci(sum(1 for r in flagged if r["truth"] == "known_bad"), len(flagged))


def _labels_before(recs: list[dict[str, Any]]) -> list[Any]:
    """Labels as assessed before the layer-1 re-audit and layer 2 existed (stored audit flag only)."""
    real = citation_audit.layer1
    citation_audit.layer1 = lambda record, bodies=None: {"version": "disabled", "status": "not_run", "failures": []}
    try:
        return [verdicts.assess(r, citation_l2="off")["label"] for r in recs]
    finally:
        citation_audit.layer1 = real


def enforce_impact() -> dict[str, Any]:
    """Hard-set verdicts: before layer-1 re-audit / layer 2, current default (L1 + L2 flag), and L2 enforce."""
    out: dict[str, Any] = {}
    for arm in ARMS:
        path = HARD_RUN / f"pipeline_{arm}.json"
        if not path.exists():
            continue
        recs = _read(path)["claims"]
        gold = [r["human_label"] for r in recs]
        before = _labels_before(recs)
        default = [verdicts.assess(r, bodies=citation_audit.page_bodies(r))["label"] for r in recs]
        off = before
        on = [verdicts.assess(r, citation_l2="enforce", bodies=citation_audit.page_bodies(r))["label"] for r in recs]
        hit_off = [1.0 if p == g else 0.0 for p, g in zip(off, gold)]
        hit_on = [1.0 if p == g else 0.0 for p, g in zip(on, gold)]
        fs_off, fs_on = M.false_supported(gold, off), M.false_supported(gold, on)
        out[arm] = {
            "n": len(recs),
            "accuracy_off": M.bootstrap_ci(hit_off, lambda s: sum(s) / len(s)),
            "accuracy_enforce": M.bootstrap_ci(hit_on, lambda s: sum(s) / len(s)),
            "paired_diff": M.paired_diff_ci(hit_on, hit_off),
            "false_supported_off": list(fs_off),
            "false_supported_enforce": list(fs_on),
            "changed": [{"id": r["id"], "gold": g, "off": a, "enforce": b} for r, g, a, b in zip(recs, gold, off, on) if a != b],
            "accuracy_default": M.bootstrap_ci([1.0 if p == g else 0.0 for p, g in zip(default, gold)], lambda s: sum(s) / len(s)),
            "false_supported_default": list(M.false_supported(gold, default)),
            "changed_default": [{"id": r["id"], "before": a, "default": b} for r, a, b in zip(recs, before, default) if a != b],
        }
    return out


def saved_records() -> list[tuple[str, dict[str, Any]]]:
    """Every saved web-path record with a fetch log: hard-set arms, local web jobs, last search run."""
    out: list[tuple[str, dict[str, Any]]] = []
    for arm in ARMS:
        path = HARD_RUN / f"pipeline_{arm}.json"
        if path.exists():
            out += [(f"hard_set/{arm}", r) for r in _read(path)["claims"]]
    for path in sorted((ROOT / "data/web/jobs").glob("*.json")):
        try:
            rec = _read(path)
        except ValueError:
            continue
        out += [("web_jobs (local, untracked)", r) for r in rec.get("claims") or [] if isinstance(r, dict)]
    search = ROOT / "data/dev/search/last_search.json"
    if search.exists():
        out += [("dev/search/last_search", r) for r in _read(search).get("claims") or []]
    return out


def layer1_regression() -> dict[str, Any]:
    """Layer-1 re-audit on saved records: does it ever fail a record whose stored audit passed, and what changes?"""
    rows: dict[str, Counter] = {}
    unexpected = []
    for name, rec in saved_records():
        if not isinstance(rec, dict):
            continue
        res = citation_audit.layer1(rec, citation_audit.page_bodies(rec))
        full = res["status"] == "passed" and res["text_checked"] == res["refs_checked"]
        key = f"stored={rec.get('citation_passed')} l1={res['status']}{' (all text-checked)' if full else ''}"
        rows.setdefault(name, Counter())[key] += 1
        if res["status"] == "failed" and rec.get("citation_passed") is not False:
            unexpected.append({"set": name, "id": rec.get("id"), "failures": res["failures"]})
    return {"by_set": {k: dict(v) for k, v in rows.items()}, "failed_where_stored_passed": unexpected}


def summarise(items: list[dict[str, Any]], notes: list[str], meta: dict[str, Any]) -> dict[str, Any]:
    by_set: dict[str, Any] = {}
    for set_id in sorted({i["set"] for i in items}):
        rows = [i for i in items if i["set"] == set_id]
        by_set[set_id] = {"truth": rows[0]["truth"], "flag_rate": _rate(rows),
                          "reasons": dict(Counter(r for i in rows for r in i["reasons"]))}
    good = [i for i in items if i["truth"] == "known_good"]
    bad = [i for i in items if i["truth"] == "known_bad"]
    families = {"hard_set": ("hard_",), "packets": ("packets_",), "passage_gold": ("passage_gold",)}
    precision = {name: _precision([i for i in items if i["set"].startswith(prefix)]) for name, prefix in families.items()}
    precision["all"] = _precision(items)
    return {
        "audit_version": citation_audit.AUDIT_VERSION,
        "thresholds": {k: getattr(citation_audit, k) for k in ("BEARS_ON_CONTENT", "SUPPORTED_NAMES", "SUPPORTED_CONTENT", "REFUTED_NAMES")},
        "n_items": len(items), "n_known_good": len(good), "n_known_bad": len(bad),
        "false_flag_rate_known_good": _rate(good),
        "detection_rate_known_bad": _rate(bad),
        "flag_precision": precision,
        "by_set": by_set,
        "false_flags": [{"set": i["set"], "id": i["id"], "verdict": i["verdict"], "reasons": i["reasons"]} for i in good if i["flagged"]],
        "misses": [{"set": i["set"], "id": i["id"], "verdict": i["verdict"]} for i in bad if not i["flagged"]],
        "enforce_impact_hard_set": enforce_impact(),
        "layer1_regression": layer1_regression(),
        "hard_set_meta": meta,
        "notes": notes,
    }


def report(res: dict[str, Any]) -> str:
    c = M.fmt_ci
    lines = [f"# Citation audit layer 2 — offline evaluation ({res['audit_version']})", "",
             f"Items: {res['n_items']} ({res['n_known_good']} known-good, {res['n_known_bad']} known-bad). Wilson 95% intervals.", "",
             f"* False-flag rate on known-good: {c(res['false_flag_rate_known_good'])} (k={res['false_flag_rate_known_good'].get('k')})",
             f"* Detection rate on known-bad: {c(res['detection_rate_known_bad'])} (k={res['detection_rate_known_bad'].get('k')})", "",
             "| family | flag precision (bad among flagged) | k/flagged |", "|---|---|---|"]
    for name, ci in res["flag_precision"].items():
        lines.append(f"| {name} | {c(ci)} | {ci.get('k')}/{ci.get('n')} |")
    lines += ["", "| set | truth | flagged k/n | rate | reasons |", "|---|---|---|---|---|"]
    for set_id, row in res["by_set"].items():
        fr = row["flag_rate"]
        lines.append(f"| {set_id} | {row['truth']} | {fr.get('k')}/{fr.get('n')} | {c(fr)} | {row['reasons']} |")
    lines += ["", "## Enforce (R10) on the saved hard-set records (\"off\" = before layer-1 re-audit and L2)", "", "| arm | N | accuracy off | accuracy enforce | paired diff | false-supported off → enforce | changed |", "|---|---|---|---|---|---|---|"]
    for arm, row in res["enforce_impact_hard_set"].items():
        lines.append(f"| {arm} | {row['n']} | {c(row['accuracy_off'])} | {c(row['accuracy_enforce'])} | {c(row['paired_diff'])} | "
                     f"{row['false_supported_off'][0]}/{row['false_supported_off'][1]} → {row['false_supported_enforce'][0]}/{row['false_supported_enforce'][1]} | {row['changed']} |")
    lines += ["", "## Current default (layer-1 re-audit + L2 flag) vs before, saved hard-set records", "",
              "| arm | accuracy default | false-supported default | labels changed vs before |", "|---|---|---|---|"]
    for arm, row in res["enforce_impact_hard_set"].items():
        lines.append(f"| {arm} | {c(row['accuracy_default'])} | {row['false_supported_default'][0]}/{row['false_supported_default'][1]} | {row['changed_default']} |")
    lines += ["", "## Layer-1 re-audit on saved records", ""]
    for name, counts in res["layer1_regression"]["by_set"].items():
        lines.append(f"* {name}: {counts}")
    lines.append(f"* failed where the stored audit passed: {res['layer1_regression']['failed_where_stored_passed']}")
    lines += ["", "## False flags (known-good)", ""] + [f"* {f}" for f in res["false_flags"]]
    lines += ["", "## Misses (known-bad, not flagged)", ""] + [f"* {m}" for m in res["misses"]]
    lines += ["", "Notes: " + "; ".join(res["notes"] or ["none"])]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", help="output directory (default data/dev/eval/<UTC>/citation_audit)")
    args = parser.parse_args()
    hard, meta = hard_items()
    pas, skipped = passage_items()
    items = hard + packet_items() + pas
    notes = [f"passage_gold skipped (page missing/changed): {skipped}"] if skipped else []
    run_audit(items)
    res = summarise(items, notes, meta)
    out = Path(args.out) if args.out else ROOT / "data/dev/eval" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") / "citation_audit"
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with (out / "records.jsonl").open("w", encoding="utf-8") as fh:
        for i in items:
            fh.write(json.dumps({k: i[k] for k in ("set", "id", "verdict", "truth", "status", "reasons")}, ensure_ascii=False) + "\n")
    (out / "report.md").write_text(report(res), encoding="utf-8")
    print(report(res))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
