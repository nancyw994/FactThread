#!/usr/bin/env python3
"""Held-out fresh claim set (fresh_set_v1): loader, validator, freeze and run ledger.

The set is drafted from public sources (candidates.json) and labelled by a human in labelling_sheet.csv.
This module turns the two into a hard-set-shaped document for pipeline/eval_hard.py, and refuses to do so
until every claim has a valid ``human_label``. Nothing here calls a model.

Rules (docs/evaluation.md, "Held-out fresh set"):
  * only ``human_label`` from the sheet is gold; ``drafter_suggestion`` is never read;
  * the sheet's claim text must match candidates.json (a claim cannot be edited to fit an answer);
  * labels are frozen (sha256 of the sheet) when the first run starts; a later change is refused;
  * only the pre-registered systems may run, and each one once (a run ledger; a partial run may resume
    in the same directory).

    .venv/bin/python pipeline/fresh_set.py status      # how many rows are labelled, what is missing
    .venv/bin/python pipeline/fresh_set.py validate    # same checks the evaluation applies; exit 1 if not ready
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SET_DIR = ROOT / "data/dev/eval/fresh_set_v1"
SET_NAME = "fresh_set_v1"
LABELS = ("supported", "refuted", "insufficient_evidence")
PREREGISTERED_SYSTEMS = ("direct", "shipped", "iterative")  # nothing else may touch this set
KIND_OF = {"supported": "supported", "refuted": "edited_refuted", "insufficient_evidence": "unverifiable"}  # eval_hard's score buckets
STRENGTH_OF = {"supported": "primary-source", "refuted": "primary-source", "insufficient_evidence": "search-negative"}


class FreshSetError(Exception):
    """The set is not ready to run (missing/invalid labels, edited claims, drifted labels, repeated system)."""


def _paths(set_dir: Path | None = None) -> dict[str, Path]:
    d = set_dir or SET_DIR
    return {"candidates": d / "candidates.json", "sheet": d / "labelling_sheet.csv",
            "frozen": d / "labels_frozen.json", "ledger": d / "runs_ledger.json"}


def normalise_label(raw: str | None) -> str | None:
    text = (raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    return text or None


def read_candidates(path: Path) -> dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    problems: list[str] = []
    seen: set[str] = set()
    for case in doc.get("cases") or []:
        cid = case.get("id")
        if not cid or cid in seen:
            problems.append(f"duplicate or missing id {cid!r}")
        seen.add(cid)
        if not (case.get("claim") or "").strip():
            problems.append(f"{cid}: empty claim")
        if case.get("human_label"):
            problems.append(f"{cid}: candidates.json must keep human_label empty (labels live in the sheet)")
    if not doc.get("cases"):
        problems.append("no cases")
    if problems:
        raise FreshSetError("candidates.json invalid: " + "; ".join(problems))
    return doc


def read_sheet(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise FreshSetError(f"labelling sheet not found: {path}")
    with path.open(newline="", encoding="utf-8-sig") as handle:  # utf-8-sig: Excel / Numbers add a BOM
        rows = list(csv.DictReader(handle))
    need = {"id", "claim", "human_label", "human_basis"}
    if not rows or not need <= set(rows[0]):
        raise FreshSetError(f"labelling sheet must have columns {sorted(need)} (found {sorted(rows[0]) if rows else 'no rows'})")
    return rows


def check(candidates: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, Any]:
    """All problems at once. Returns {'labels': {id: {...}}, 'problems': [...], 'unlabelled': [...], 'counts': {...}}."""
    problems: list[str] = []
    by_id: dict[str, dict[str, str]] = {}
    for row in rows:
        rid = (row.get("id") or "").strip()
        if rid in by_id:
            problems.append(f"{rid}: appears more than once in the sheet")
        by_id[rid] = row
    cases = {c["id"]: c for c in candidates["cases"]}
    for rid in sorted(set(cases) - set(by_id)):
        problems.append(f"{rid}: missing from the sheet")
    for rid in sorted(set(by_id) - set(cases)):
        problems.append(f"{rid}: in the sheet but not in candidates.json")
    unlabelled: list[str] = []
    labels: dict[str, dict[str, str]] = {}
    for rid, case in cases.items():
        row = by_id.get(rid)
        if row is None:
            continue
        if " ".join((row.get("claim") or "").split()) != " ".join(case["claim"].split()):
            problems.append(f"{rid}: claim text in the sheet differs from candidates.json (claims must not be edited)")
        label = normalise_label(row.get("human_label"))
        if label is None:
            unlabelled.append(rid)
        elif label not in LABELS:
            problems.append(f"{rid}: human_label {row.get('human_label')!r} is not one of {', '.join(LABELS)}")
        else:
            labels[rid] = {"human_label": label, "human_basis": (row.get("human_basis") or "").strip()}
    counts = {k: sum(1 for v in labels.values() if v["human_label"] == k) for k in LABELS}
    return {"labels": labels, "problems": problems, "unlabelled": unlabelled, "counts": counts, "n": len(cases)}


def validate(set_dir: Path | None = None) -> dict[str, Any]:
    """Read and check; raise FreshSetError unless every claim has a valid human_label."""
    p = _paths(set_dir)
    candidates = read_candidates(p["candidates"])
    result = check(candidates, read_sheet(p["sheet"]))
    msgs = list(result["problems"])
    if result["unlabelled"]:
        shown = ", ".join(result["unlabelled"][:12]) + (" ..." if len(result["unlabelled"]) > 12 else "")
        msgs.append(f"{len(result['unlabelled'])} of {result['n']} claims have no human_label ({shown})")
    if msgs:
        raise FreshSetError("fresh set is not ready, refusing to run:\n  - " + "\n  - ".join(msgs))
    result["candidates"] = candidates
    return result


def sheet_sha256(set_dir: Path | None = None) -> str:
    return hashlib.sha256(_paths(set_dir)["sheet"].read_bytes()).hexdigest()


def _load_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def freeze(set_dir: Path | None = None) -> dict[str, Any]:
    """Record the labels' hash. Idempotent; refuses if the labels changed after a run started or after freezing with runs."""
    p = _paths(set_dir)
    result = validate(set_dir)
    digest = sheet_sha256(set_dir)
    frozen = _load_json(p["frozen"], None)
    ledger = _load_json(p["ledger"], {"runs": []})
    if frozen and frozen.get("sheet_sha256") != digest:
        if ledger.get("runs"):
            raise FreshSetError("labels changed after a run was recorded (labels_frozen.json no longer matches the sheet); refusing to run")
    if not frozen or frozen.get("sheet_sha256") != digest:
        frozen = {"version": SET_NAME, "frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sheet_sha256": digest,
                  "n": result["n"], "counts": result["counts"],
                  "labels": {k: v["human_label"] for k, v in sorted(result["labels"].items())}}
        p["frozen"].write_text(json.dumps(frozen, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return frozen


def to_eval_doc(result: dict[str, Any]) -> dict[str, Any]:
    """Hard-set-shaped document (what eval_hard expects). ``sources`` stays empty on purpose: the drafter's suggested
    URLs must not become a 'gold source' retrieval target."""
    cases = []
    for case in result["candidates"]["cases"]:
        lab = result["labels"][case["id"]]
        gold = lab["human_label"]
        cases.append({"id": case["id"], "claim": case["claim"], "gold": gold, "kind": KIND_OF[gold], "pair": case.get("pair"),
                      "topic": case.get("topic"), "label_strength": STRENGTH_OF[gold], "rationale": lab["human_basis"], "sources": [],
                      "types": case.get("types") or []})
    return {"version": SET_NAME, "written_before_any_system_run": True, "held_out": True, "gold_labels": list(LABELS),
            "note": "fresh held-out set; gold = the human's label only", "cases": cases}


def load_for_run(set_dir: Path | None = None, *, limit: int | None = None) -> dict[str, Any]:
    """Validate, freeze the labels, and return the eval document. Raises FreshSetError if not ready."""
    freeze(set_dir)
    doc = to_eval_doc(validate(set_dir))
    if limit:
        doc["cases"] = doc["cases"][:limit]
    return doc


def reserve_run(system: str, run_dir: Path, set_dir: Path | None = None) -> None:
    """Record that ``system`` runs on this set in ``run_dir``. Only pre-registered systems, each once (resuming the same dir is fine)."""
    p = _paths(set_dir)
    if system not in PREREGISTERED_SYSTEMS:
        raise FreshSetError(f"system {system!r} is not pre-registered for the held-out set (allowed: {', '.join(PREREGISTERED_SYSTEMS)})")
    ledger = _load_json(p["ledger"], {"runs": []})
    here = str(Path(run_dir).resolve())
    for entry in ledger["runs"]:
        if entry["system"] == system:
            if entry["run_dir"] == here:
                return
            raise FreshSetError(f"system {system!r} already ran on the held-out set in {entry['run_dir']}; each system runs once")
    ledger["runs"].append({"system": system, "run_dir": here, "started": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    p["ledger"].write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")


def status(set_dir: Path | None = None) -> str:
    p = _paths(set_dir)
    candidates = read_candidates(p["candidates"])
    result = check(candidates, read_sheet(p["sheet"]))
    lines = [f"{SET_NAME}: {len(result['labels'])}/{result['n']} claims labelled "
             f"(supported {result['counts']['supported']}, refuted {result['counts']['refuted']}, "
             f"insufficient_evidence {result['counts']['insufficient_evidence']})"]
    if result["unlabelled"]:
        lines.append(f"unlabelled: {', '.join(result['unlabelled'])}")
    lines += [f"problem: {m}" for m in result["problems"]]
    lines.append("READY to run" if not result["unlabelled"] and not result["problems"] else "NOT ready (the evaluation will refuse to run)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = (argv if argv is not None else sys.argv[1:]) or ["status"]
    try:
        if args[0] == "status":
            print(status())
            return 0
        if args[0] == "validate":
            result = validate()
            print(f"OK: {result['n']} claims, labels {result['counts']}")
            return 0
    except FreshSetError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("usage: fresh_set.py [status|validate]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
