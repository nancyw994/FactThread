#!/usr/bin/env python3
"""Slice 8: score provenance clustering on the labelled fixture set and saved hard-set runs.

Offline, no model call, no network. Page bodies are read from the local cache and are not
written into the output's item list (only ids, urls, hashes, cluster assignments).

    .venv/bin/python pipeline/eval_provenance.py
    .venv/bin/python pipeline/eval_provenance.py --labels data/dev/eval/provenance_labels.json \\
        --hard-set-dir data/dev/eval/20261119T192559Z/hard_set

Labels were fixed before this scorer was run (see the labels file and docs/evaluation.md §3A.10).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import eval_metrics as m  # noqa: E402
import provenance  # noqa: E402

LABELS = ROOT / "data/dev/eval/provenance_labels.json"
CACHE = ROOT / "data/dev/url/cache/pages"
HARD = ROOT / "data/dev/eval/20261119T192559Z/hard_set"
OPTS = {"seed": m.DEFAULT_SEED, "n_boot": m.DEFAULT_BOOT}


def load_labels(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _cache_by_sha() -> dict[str, str]:
    """content_sha256 -> body. Cache files are named by sha256(url), not content hash."""
    import hashlib

    out: dict[str, str] = {}
    if not CACHE.is_dir():
        return out
    for path in CACHE.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        body = data.get("body") or ""
        if not isinstance(body, str) or not body or body.startswith("%PDF"):
            continue
        sha = data.get("content_sha256") or hashlib.sha256(body.encode("utf-8")).hexdigest()
        if hashlib.sha256(body.encode("utf-8")).hexdigest() != sha:
            continue
        out[sha] = body
    return out


_BODIES: dict[str, str] | None = None


def load_body(sha: str) -> str | None:
    global _BODIES
    if _BODIES is None:
        _BODIES = _cache_by_sha()
    return _BODIES.get(sha)


def gold_pair_map(doc: dict[str, Any]) -> dict[tuple[str, str], bool]:
    cluster_of = {}
    for cluster in doc["clusters"]:
        for mid in cluster["members"]:
            cluster_of[mid] = cluster["id"]
    out = {}
    ids = [i["id"] for i in doc["items"]]
    for a, b in combinations(ids, 2):
        out[tuple(sorted((a, b)))] = cluster_of[a] == cluster_of[b]
    return out


def score_pairs(pred: dict[tuple[str, str], bool], gold: dict[tuple[str, str], bool], opts: dict[str, Any]) -> dict[str, Any]:
    keys = sorted(gold)
    keys = [k for k in keys if k in pred]
    tp = sum(1 for k in keys if pred[k] and gold[k])
    fp = sum(1 for k in keys if pred[k] and not gold[k])
    fn = sum(1 for k in keys if gold[k] and not pred[k])
    tn = sum(1 for k in keys if not pred[k] and not gold[k])
    prec = tp / (tp + fp) if tp + fp else None
    rec = tp / (tp + fn) if tp + fn else None
    # bootstrap over pairs (the labelled unit for this metric)
    items = [{"g": gold[k], "p": pred[k]} for k in keys]

    def _prec(sample: list[dict[str, Any]]) -> float | None:
        t = sum(1 for r in sample if r["p"] and r["g"])
        f = sum(1 for r in sample if r["p"] and not r["g"])
        return t / (t + f) if t + f else None

    def _rec(sample: list[dict[str, Any]]) -> float | None:
        t = sum(1 for r in sample if r["p"] and r["g"])
        f = sum(1 for r in sample if r["g"] and not r["p"])
        return t / (t + f) if t + f else None

    return {
        "n_pairs": len(keys),
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": m.wilson_ci(tp, tp + fp) if tp + fp else {"point": None, "n": 0},
        "recall": m.wilson_ci(tp, tp + fn) if tp + fn else {"point": None, "n": 0},
        "precision_bootstrap": m.bootstrap_ci(items, _prec, n_boot=opts["n_boot"], seed=opts["seed"]) if items else None,
        "recall_bootstrap": m.bootstrap_ci(items, _rec, n_boot=opts["n_boot"], seed=opts["seed"]) if items else None,
        "point_precision": prec, "point_recall": rec,
    }


def bcubed(pred_of: dict[str, str], gold_of: dict[str, str]) -> dict[str, Any]:
    """BCubed precision / completeness (recall) over items."""
    ids = [i for i in gold_of if i in pred_of]
    if not ids:
        return {"precision": None, "recall": None, "n": 0}

    def cluster(map_: dict[str, str], key: str) -> set[str]:
        return {j for j in ids if map_[j] == map_[key]}

    precs, recs = [], []
    for i in ids:
        g, p = cluster(gold_of, i), cluster(pred_of, i)
        inter = len(g & p)
        precs.append(inter / len(p) if p else 0.0)
        recs.append(inter / len(g) if g else 0.0)
    return {"precision": sum(precs) / len(precs), "recall": sum(recs) / len(recs), "n": len(ids)}


def cluster_items(items: list[dict[str, Any]], bodies: dict[str, str]) -> tuple[dict[str, str], list[dict[str, Any]], dict[str, Any]]:
    docs, ids = [], []
    for item in items:
        body = bodies.get(item["id"])
        if body is None:
            continue
        docs.append(provenance.document(item["url"], final_url=item["url"], title=item.get("title") or "", text=body))
        ids.append(item["id"])
    result = provenance.cluster(docs)
    pred_of = {}
    for item_id, doc in zip(ids, docs):
        cid = result["assignment"].get(doc["url"]) or result["assignment"].get(doc["final_url"]) or result["assignment"].get(doc["canonical"])
        pred_of[item_id] = cid or item_id
    return pred_of, ids, result


def origin_eval(items: list[dict[str, Any]], gold_clusters: list[dict[str, Any]], result: dict[str, Any], pred_of: dict[str, str]) -> dict[str, Any]:
    gold_origin = {}
    for cluster in gold_clusters:
        if cluster.get("origin_kind") == "wire" and cluster.get("origin"):
            for mid in cluster["members"]:
                gold_origin[mid] = cluster["origin"]
    by_url = {}
    for cluster in result.get("clusters") or []:
        for url in cluster.get("urls") or []:
            by_url[url] = cluster
    correct, total, invented = 0, 0, []
    for item in items:
        if item["id"] not in pred_of or item["id"] not in gold_origin:
            continue
        total += 1
        cluster = by_url.get(item["url"]) or {}
        pred = cluster.get("origin") if cluster.get("origin_status") == "attributed" else None
        if pred == gold_origin[item["id"]]:
            correct += 1
        elif pred and pred != gold_origin[item["id"]]:
            invented.append({"id": item["id"], "gold": gold_origin[item["id"]], "pred": pred})
    # A fabricated origin is a wire name the detector asserted that the gold did not give
    # this item (or any item with no gold wire). Publisher / unknown is never "fabricated".
    fabricated = []
    gold_wire_items = set(gold_origin)
    for item in items:
        if item["id"] not in pred_of:
            continue
        cluster = by_url.get(item["url"]) or {}
        if cluster.get("origin_status") == "attributed" and cluster.get("origin"):
            if item["id"] not in gold_wire_items and cluster["origin"] != gold_origin.get(item["id"]):
                fabricated.append({"id": item["id"], "pred": cluster["origin"]})
    return {
        "wire_origin_accuracy": m.wilson_ci(correct, total) if total else {"point": None, "n": 0},
        "n_gold_wire_items": total, "n_correct": correct, "mismatched": invented, "fabricated_origins": fabricated,
    }


def hard_set_impact(run_dir: Path) -> dict[str, Any]:
    import eval_hard

    cases = eval_hard.load_hard()["cases"]
    out: dict[str, Any] = {}
    for path in sorted(run_dir.glob("pipeline_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        name = path.stem.removeprefix("pipeline_")
        host_vs_cluster = []
        verdict_changes = []
        for claim in data.get("claims") or []:
            block = provenance.for_record(claim)
            cited = block.get("cited") or {}
            rec = dict(claim)
            before = ((rec.get("adjudication") or {}).get("rule"), rec.get("verdict"))
            provenance.apply(rec, affect_verdicts=True)
            after = ((rec.get("adjudication") or {}).get("rule"), rec.get("verdict"))
            n_hosts = len({provenance.publisher(r.get("url") or "") for r in rec.get("evidence_refs") or [] if r.get("url")})
            host_vs_cluster.append({
                "id": claim.get("id"), "n_cited_hosts": n_hosts,
                "n_clusters": cited.get("n_clusters"), "independent_origins": cited.get("independent_origins"),
                "level": cited.get("level"),
                "would_overstate_hosts": bool(n_hosts >= 2 and (cited.get("independent_origins") == 1 or cited.get("level") == "low")),
            })
            if before != after:
                verdict_changes.append({"id": claim.get("id"), "before": before, "after": after, "gold": next((c["gold"] for c in cases if c["id"] == claim.get("id")), None)})
        overstate = sum(1 for r in host_vs_cluster if r["would_overstate_hosts"])
        label_changes = [v for v in verdict_changes if v["before"][1] != v["after"][1]]
        out[name] = {
            "n_claims": len(host_vs_cluster),
            "cards_where_host_count_overstates_independence": overstate,
            "adjudication_rule_changes": len(verdict_changes),
            "published_verdict_changes": len(label_changes),
            "verdict_changes": verdict_changes,
            "examples_overstated": [r["id"] for r in host_vs_cluster if r["would_overstate_hosts"]],
        }
    return out


def render(results: dict[str, Any]) -> str:
    p, r = results["pairs"]["precision"], results["pairs"]["recall"]
    b = results["bcubed"]
    o = results["origins"]
    lines = [
        "# Provenance clustering (Slice 8)",
        "",
        f"Labels: `{results['labels']}` (fixed {results.get('labelled_at')}, {results['n_labelled']} items, {results['n_scored']} scored, {results['n_missing']} missing from the local cache).",
        "Page bodies were read from the local cache and are not vendored.",
        "",
        f"Pairwise same-origin precision {m.fmt(p.get('point'), 2)} {m.fmt_ci(p) if p.get('point') is not None else ''} "
        f"(k={results['pairs']['tp']}/{results['pairs']['tp']+results['pairs']['fp']}), "
        f"recall {m.fmt(r.get('point'), 2)} {m.fmt_ci(r) if r.get('point') is not None else ''} "
        f"(k={results['pairs']['tp']}/{results['pairs']['tp']+results['pairs']['fn']}); "
        f"{results['pairs']['n_pairs']} pairs, tp={results['pairs']['tp']} fp={results['pairs']['fp']} fn={results['pairs']['fn']} tn={results['pairs']['tn']}.",
        f"BCubed precision {m.fmt(b['precision'], 2)}, completeness (recall) {m.fmt(b['recall'], 2)} over {b['n']} items.",
        f"Named-wire origin accuracy {o['n_correct']}/{o['n_gold_wire_items']}; fabricated wire names {len(o['fabricated_origins'])}.",
        "",
    ]
    if results.get("errors"):
        lines += ["Errors (predicted same-origin but gold different, or missed a gold pair):", ""]
        for row in results["errors"][:30]:
            lines.append(f"- {row['kind']}: {row['a']} — {row['b']}")
        lines.append("")
    if results.get("hard_set"):
        lines.append("Hard-set impact (offline, saved records; verdict flag applied only for the measurement):")
        for name, row in results["hard_set"].items():
            lines.append(
                f"- {name}: host-count would overstate independence on {row['cards_where_host_count_overstates_independence']}/{row['n_claims']} claims"
                f"{' (' + ', '.join(row['examples_overstated']) + ')' if row['examples_overstated'] else ''}; "
                f"adjudication rule changes {row['adjudication_rule_changes']}; published verdict changes {row['published_verdict_changes']}."
            )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", type=Path, default=LABELS)
    parser.add_argument("--hard-set-dir", type=Path, default=HARD)
    parser.add_argument("--out", type=Path, help="default: data/dev/eval/<UTC>/provenance/")
    args = parser.parse_args(argv)
    doc = load_labels(args.labels)
    bodies, missing = {}, []
    for item in doc["items"]:
        body = load_body(item["content_sha256"])
        if body is None:
            missing.append(item["id"])
        else:
            bodies[item["id"]] = body
    scored_items = [i for i in doc["items"] if i["id"] in bodies]
    pred_of, scored_ids, result = cluster_items(scored_items, bodies)
    gold_of = {}
    for cluster in doc["clusters"]:
        for mid in cluster["members"]:
            if mid in pred_of:
                gold_of[mid] = cluster["id"]
    gold_pairs = gold_pair_map({"items": scored_items, "clusters": doc["clusters"]})
    pred_pairs = {tuple(sorted((a, b))): pred_of[a] == pred_of[b] for a, b in gold_pairs}
    pairs = score_pairs(pred_pairs, gold_pairs, OPTS)
    errors = []
    for (a, b), g in gold_pairs.items():
        p = pred_pairs[(a, b)]
        if p and not g:
            errors.append({"kind": "false_same_origin", "a": a, "b": b})
        elif g and not p:
            errors.append({"kind": "missed_same_origin", "a": a, "b": b})
    origins = origin_eval(scored_items, doc["clusters"], result, pred_of)
    hard = hard_set_impact(args.hard_set_dir) if args.hard_set_dir.is_dir() else {}
    results = {
        "labels": str(args.labels), "labelled_at": doc.get("labelled_at"), "version": provenance.VERSION,
        "n_labelled": len(doc["items"]), "n_scored": len(scored_ids), "n_missing": len(missing), "missing": missing,
        "pairs": pairs, "bcubed": bcubed(pred_of, gold_of), "origins": origins, "errors": errors,
        "hard_set": hard, "pred_clusters": [{"id": c["id"], "origin": c.get("origin"), "origin_status": c.get("origin_status"),
                                             "reasons": c.get("reasons"), "urls": c.get("urls")} for c in result["clusters"] if c["members"] > 1],
    }
    report = render(results)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = args.out or (ROOT / "data/dev/eval" / stamp / "provenance")
    out.mkdir(parents=True, exist_ok=True)
    # Do not write page bodies.
    (out / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    (out / "report.md").write_text(report, encoding="utf-8")
    print(report)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
