#!/usr/bin/env python3
"""Held-out fresh claim sets (fresh_set_v1, fresh_set_v2): loader, validator, freeze and run ledger.

Each set is drafted from public sources (candidates.json) and labelled by a human in labelling_sheet.csv.
This module turns the two into a hard-set-shaped document for pipeline/eval_hard.py, and refuses to do so
until every claim has a valid ``human_label``. Nothing here calls a model.

Rules (docs/evaluation.md, "Held-out fresh set"):
  * only ``human_label`` from the sheet is gold; ``drafter_suggestion`` is never read;
  * the sheet's claim text must match candidates.json (a claim cannot be edited to fit an answer);
  * labels are frozen (sha256 of the sheet) when the first run starts; a later change is refused;
  * only the pre-registered systems for that set may run, and each one once (a run ledger; a partial run may resume
    in the same directory).

    .venv/bin/python pipeline/fresh_set.py status                 # v1 by default
    .venv/bin/python pipeline/fresh_set.py status --set fresh_set_v2
    .venv/bin/python pipeline/fresh_set.py validate --set fresh_set_v2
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
SETS: dict[str, dict[str, Any]] = {
    "fresh_set_v1": {
        "dir": ROOT / "data/dev/eval/fresh_set_v1",
        "systems": ("direct", "shipped", "iterative"),
    },
    "fresh_set_v2": {
        "dir": ROOT / "data/dev/eval/fresh_set_v2",
        "systems": ("iterative", "iterative_subspan", "iterative_both"),
    },
    "fresh_set_v3": {
        "dir": ROOT / "data/dev/eval/fresh_set_v3",
        "systems": ("iterative", "iterative_fallback"),
    },
    "fresh_set_v4": {
        "dir": ROOT / "data/dev/eval/fresh_set_v4",
        "systems": ("iterative", "iterative_coverage"),
    },
    # Independent blind test of FACTTHREAD_ADAPTIVE_READING (2026-11-30): production with the flag off vs on, same
    # entry point. DRAFT: candidates.json is id + claim only; labels stay outside the repo until Nancy confirms them
    # and the manifest + protocol are frozen. While "draft" is set, validate/load/freeze/status never read a sheet.
    "fresh_set_v5": {
        "dir": ROOT / "data/dev/eval/fresh_set_v5",
        "systems": ("production_flag_off", "production_flag_on"),
        "draft": True,
    },
}
SET_NAMES = tuple(SETS)
# Module defaults stay on v1 so existing tests that patch SET_DIR keep working.
SET_NAME = "fresh_set_v1"
SET_DIR = SETS[SET_NAME]["dir"]
PREREGISTERED_SYSTEMS = SETS[SET_NAME]["systems"]
LABELS = ("supported", "refuted", "insufficient_evidence")
KIND_OF = {"supported": "supported", "refuted": "edited_refuted", "insufficient_evidence": "unverifiable"}  # eval_hard's score buckets
STRENGTH_OF = {"supported": "primary-source", "refuted": "primary-source", "insufficient_evidence": "search-negative"}


class FreshSetError(Exception):
    """The set is not ready to run (missing/invalid labels, edited claims, drifted labels, repeated system)."""


def spec(set_name: str | None = None, set_dir: Path | None = None) -> tuple[str, Path, tuple[str, ...]]:
    """Resolve (name, directory, pre-registered systems). A bare call uses the (patchable) v1 defaults."""
    if set_dir is None and not set_name:
        return SET_NAME, SET_DIR, PREREGISTERED_SYSTEMS
    if set_name and set_name not in SETS:
        raise FreshSetError(f"unknown set {set_name!r}; known: {', '.join(SET_NAMES)}")
    if set_dir is None:
        name = set_name or SET_NAME
        # Tests patch SET_DIR to a temp folder; honour that when the requested set is the module default.
        directory = SET_DIR if name == SET_NAME else Path(SETS[name]["dir"])
        return name, directory, SETS[name]["systems"]
    if set_name:
        return set_name, set_dir, SETS[set_name]["systems"]
    if set_dir.name in SETS:
        return set_dir.name, set_dir, SETS[set_dir.name]["systems"]
    return SET_NAME, set_dir, PREREGISTERED_SYSTEMS  # temp dirs in tests use v1's system list


def _paths(set_dir: Path | None = None, set_name: str | None = None) -> dict[str, Path]:
    _, d, _ = spec(set_name, set_dir)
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


def is_draft(name: str) -> bool:
    return bool(SETS.get(name, {}).get("draft"))


def validate(set_dir: Path | None = None, set_name: str | None = None) -> dict[str, Any]:
    """Read and check; raise FreshSetError unless every claim has a valid human_label."""
    name, _, _ = spec(set_name, set_dir)
    if is_draft(name):
        raise FreshSetError(f"{name} is DRAFT (labels not confirmed, manifest not frozen); refusing to run")
    p = _paths(set_dir, set_name)
    candidates = read_candidates(p["candidates"])
    result = check(candidates, read_sheet(p["sheet"]))
    msgs = list(result["problems"])
    if result["unlabelled"]:
        shown = ", ".join(result["unlabelled"][:12]) + (" ..." if len(result["unlabelled"]) > 12 else "")
        msgs.append(f"{len(result['unlabelled'])} of {result['n']} claims have no human_label ({shown})")
    if msgs:
        raise FreshSetError("fresh set is not ready, refusing to run:\n  - " + "\n  - ".join(msgs))
    result["candidates"] = candidates
    result["set_name"] = name
    return result


def sheet_sha256(set_dir: Path | None = None, set_name: str | None = None) -> str:
    return hashlib.sha256(_paths(set_dir, set_name)["sheet"].read_bytes()).hexdigest()


def _load_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def freeze(set_dir: Path | None = None, set_name: str | None = None) -> dict[str, Any]:
    """Record the labels' hash. Idempotent; refuses if the labels changed after a run started or after freezing with runs."""
    name, _, _ = spec(set_name, set_dir)
    p = _paths(set_dir, set_name)
    result = validate(set_dir, set_name)
    digest = sheet_sha256(set_dir, set_name)
    frozen = _load_json(p["frozen"], None)
    ledger = _load_json(p["ledger"], {"runs": []})
    if frozen and frozen.get("sheet_sha256") != digest:
        if ledger.get("runs"):
            raise FreshSetError("labels changed after a run was recorded (labels_frozen.json no longer matches the sheet); refusing to run")
    if not frozen or frozen.get("sheet_sha256") != digest:
        frozen = {"version": name, "frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sheet_sha256": digest,
                  "n": result["n"], "counts": result["counts"],
                  "labels": {k: v["human_label"] for k, v in sorted(result["labels"].items())}}
        p["frozen"].write_text(json.dumps(frozen, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return frozen


def to_eval_doc(result: dict[str, Any]) -> dict[str, Any]:
    """Hard-set-shaped document (what eval_hard expects). ``sources`` stays empty on purpose: the drafter's suggested
    URLs must not become a 'gold source' retrieval target."""
    name = result.get("set_name") or SET_NAME
    cases = []
    for case in result["candidates"]["cases"]:
        lab = result["labels"][case["id"]]
        gold = lab["human_label"]
        cases.append({"id": case["id"], "claim": case["claim"], "gold": gold, "kind": KIND_OF[gold], "pair": case.get("pair"),
                      "topic": case.get("topic"), "label_strength": STRENGTH_OF[gold], "rationale": lab["human_basis"], "sources": [],
                      "types": case.get("types") or []})
    return {"version": name, "written_before_any_system_run": True, "held_out": True, "gold_labels": list(LABELS),
            "note": "fresh held-out set; gold = the human's label only", "cases": cases}


def load_for_run(set_dir: Path | None = None, *, set_name: str | None = None, limit: int | None = None) -> dict[str, Any]:
    """Validate, freeze the labels, and return the eval document. Raises FreshSetError if not ready."""
    freeze(set_dir, set_name)
    doc = to_eval_doc(validate(set_dir, set_name))
    if limit:
        doc["cases"] = doc["cases"][:limit]
    return doc


def reserve_run(system: str, run_dir: Path, set_dir: Path | None = None, set_name: str | None = None) -> None:
    """Record that ``system`` runs on this set in ``run_dir``. Only pre-registered systems, each once (resuming the same dir is fine)."""
    name, _, allowed = spec(set_name, set_dir)
    p = _paths(set_dir, set_name)
    if system not in allowed:
        raise FreshSetError(f"system {system!r} is not pre-registered for {name} (allowed: {', '.join(allowed)})")
    if is_draft(name):
        raise FreshSetError(f"{name} is DRAFT (labels not confirmed, manifest not frozen); refusing to run")
    ledger = _load_json(p["ledger"], {"runs": []})
    here = str(Path(run_dir).resolve())
    for entry in ledger["runs"]:
        if entry["system"] == system:
            if entry["run_dir"] == here:
                return
            raise FreshSetError(f"system {system!r} already ran on {name} in {entry['run_dir']}; each system runs once")
    ledger["runs"].append({"system": system, "run_dir": here, "started": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    p["ledger"].write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")


def status(set_dir: Path | None = None, set_name: str | None = None) -> str:
    name, _, _ = spec(set_name, set_dir)
    p = _paths(set_dir, set_name)
    candidates = read_candidates(p["candidates"])
    if is_draft(name):
        return (f"{name}: DRAFT, {len(candidates['cases'])} blind claims (id + claim only); labels are held outside the repo "
                "until confirmed and frozen\nNOT ready (the evaluation will refuse to run)")
    result = check(candidates, read_sheet(p["sheet"]))
    lines = [f"{name}: {len(result['labels'])}/{result['n']} claims labelled "
             f"(supported {result['counts']['supported']}, refuted {result['counts']['refuted']}, "
             f"insufficient_evidence {result['counts']['insufficient_evidence']})"]
    if result["unlabelled"]:
        lines.append(f"unlabelled: {', '.join(result['unlabelled'])}")
    lines += [f"problem: {m}" for m in result["problems"]]
    lines.append("READY to run" if not result["unlabelled"] and not result["problems"] else "NOT ready (the evaluation will refuse to run)")
    return "\n".join(lines)


def _parse_argv(argv: list[str]) -> tuple[str, str | None]:
    args = list(argv)
    set_name: str | None = None
    if "--set" in args:
        i = args.index("--set")
        if i + 1 >= len(args):
            raise FreshSetError("usage: fresh_set.py [status|validate] [--set fresh_set_v1|fresh_set_v2]")
        set_name = args[i + 1]
        del args[i:i + 2]
        if set_name not in SETS:
            raise FreshSetError(f"unknown set {set_name!r}; known: {', '.join(SET_NAMES)}")
    cmd = (args[0] if args else "status")
    return cmd, set_name


def main(argv: list[str] | None = None) -> int:
    raw = list(argv if argv is not None else sys.argv[1:])
    try:
        cmd, set_name = _parse_argv(raw)
        if cmd == "status":
            print(status(set_name=set_name))
            return 0
        if cmd == "validate":
            result = validate(set_name=set_name)
            print(f"OK: {result['n']} claims, labels {result['counts']}")
            return 0
    except FreshSetError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("usage: fresh_set.py [status|validate] [--set fresh_set_v1|fresh_set_v2]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
