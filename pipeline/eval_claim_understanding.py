"""Offline development check for Structured Claim Understanding V1 (no model, no network).

Runs the synthetic development set (tests/fixtures/claim_understanding_dev_v1.json) through
claim_understanding and checks each case's expectations, grouped by the dimension it exercises.
The semantic responses in the set are hand-written: a pass here says the deterministic layer and the
validator behave as designed on those inputs. It says NOTHING about how well a model decomposes claims.

    python pipeline/eval_claim_understanding.py [--json]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import claim_understanding as cu  # noqa: E402

DEV_SET = ROOT / "tests" / "fixtures" / "claim_understanding_dev_v1.json"

# dimension -> expectation keys that measure it
DIMENSIONS = {
    "atomicity": {"subclaims", "decomposition_status", "operator"},
    "material_fact_preservation": {"warnings_include:number_omitted", "warnings_include:decomposition_number_omitted",
                                   "warnings_include:temporal_qualifier_omitted", "quantities", "temporal_kinds", "temporal_status"},
    "semantic_fidelity": {"grounding_status", "warnings_include", "warnings_exclude"},
    "context_grounding": {"resolution", "sub_resolution", "context_spans", "dependency_kinds", "sub_grounding"},
    "unsupported_information": {"warnings_include:unsupported_addition", "warnings_include:number_added", "entities",
                                "semantic_notes_contain"},
    "claim_classification": {"assertion_kind", "attribution"},
    "logical_structure": {"operator", "independent", "aggregate", "warnings_include:split_changes_assertion",
                          "warnings_include:logical_cue_unaccounted"},
    "source_provenance": {"provenance"},
    "deduplication": {"distinct_ids", "merged_notes"},
}


def run_case(case: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, bool, str]]]:
    text = case["text"]
    cand = dict(case["candidate"])
    located = cu.extract_claims.locate_quote(text, cand["source_quote"])
    cand["source_ranges"] = [list(located)]
    result = cu.understand_candidates(text, [cand], semantic_response=case.get("semantic"))
    claim = result["claims"][0]
    exp = case["expect"]
    checks: list[tuple[str, bool, str]] = []
    codes = [w["code"] for w in claim["fidelity_warnings"]] + [w["code"] for s in claim["atomic_subclaims"] for w in s["fidelity_warnings"]]

    def check(key: str, ok: bool, got: Any) -> None:
        checks.append((key, bool(ok), repr(got)[:160]))

    for key, want in exp.items():
        if key == "grounding_status":
            check(key, claim["grounding_status"] == want, claim["grounding_status"])
        elif key == "decomposition_status":
            check(key, claim["decomposition_status"] == want, claim["decomposition_status"])
        elif key == "operator":
            check(key, claim["logical_structure"]["operator"] == want, claim["logical_structure"]["operator"])
        elif key == "subclaims":
            check(key, len(claim["atomic_subclaims"]) == want, len(claim["atomic_subclaims"]))
        elif key == "independent":
            got = [s["independently_verifiable"] for s in claim["atomic_subclaims"]]
            check(key, got == want, got)
        elif key == "warnings_include":
            for code in want:
                check(f"warnings_include:{code}", code in codes, codes)
        elif key == "warnings_exclude":
            for code in want:
                check(f"warnings_exclude:{code}", code not in codes, codes)
        elif key == "temporal_status":
            check(key, claim["temporal_scope"]["status"] == want, claim["temporal_scope"]["status"])
        elif key == "temporal_kinds":
            got = [e["kind"] for e in claim["temporal_scope"]["expressions"]]
            check(key, all(k in got for k in want), got)
        elif key == "quantities":
            got = [{k: q[k] for k in ("value", "unit", "qualifier")} for q in claim["quantities"]]
            check(key, all(w in got for w in want), got)
        elif key == "attribution":
            check(key, claim["attribution"]["status"] == want, claim["attribution"])
        elif key == "assertion_kind":
            check(key, claim["assertion_kind"] == want, claim["assertion_kind"])
        elif key == "dependency_kinds":
            got = [d["kind"] for d in claim["context_dependencies"]]
            check(key, all(k in got for k in want), got)
        elif key == "resolution":
            got = [d["resolution"]["status"] for d in claim["context_dependencies"] if d["kind"] in {"pronoun", "demonstrative", "definite_reference"}]
            check(key, want in got, got)
        elif key == "sub_resolution":
            got = [d["resolution"]["status"] for s in claim["atomic_subclaims"] for d in s["context_dependencies"]]
            check(key, want in got, got)
        elif key == "sub_grounding":
            got = [s["grounding_status"] for s in claim["atomic_subclaims"]]
            check(key, want in got, got)
        elif key == "context_spans":
            got = claim["context_spans"]
            check(key, len(got) == want and all(text[s["start"]:s["end"]] == s["text"] for s in got), got)
        elif key == "aggregate":
            got = cu.aggregate(claim["logical_structure"]["operator"], want["labels"])
            check(key, got["label"] == want["label"], got)
        elif key == "distinct_ids":
            ids = [s["claim_id"] for s in claim["atomic_subclaims"]]
            spans = {tuple((x["start"], x["end"]) for x in s["source_spans"]) for s in claim["atomic_subclaims"]}
            check(key, len(set(ids)) == len(ids) and len(spans) == 1, {"ids": ids, "spans": spans})
        elif key == "merged_notes":
            check(key, any("merged" in n for n in claim["semantic"]["notes"]), claim["semantic"]["notes"])
        elif key == "semantic_status":
            check(key, claim["semantic"]["status"] == want, claim["semantic"])
        elif key == "entities":
            got = [e["text"] for s in claim["atomic_subclaims"] for e in s["entities"]]
            check(key, got == want, got)
        elif key == "semantic_notes_contain":
            check(key, any(want in n for n in claim["semantic"]["notes"]), claim["semantic"]["notes"])
        else:
            check(key, False, "unknown expectation key")
    # provenance invariant on every case: every span is an exact slice of the source
    spans = claim["source_spans"] + claim["context_spans"] + [x for s in claim["atomic_subclaims"] for x in s["source_spans"] + s["context_spans"]]
    check("provenance", all(text[s["start"]:s["end"]] == s["text"] for s in spans), len(spans))
    # no new verdict field anywhere in the structure
    check("no_verdict_field", "verdict" not in json.dumps(claim), "")
    return claim, checks


def evaluate() -> dict[str, Any]:
    data = json.loads(DEV_SET.read_text(encoding="utf-8"))
    rows, by_dim = [], {d: [0, 0] for d in DIMENSIONS}
    for case in data["cases"]:
        _, checks = run_case(case)
        rows.append({"id": case["id"], "category": case["category"], "passed": all(ok for _, ok, _ in checks),
                     "failed": [(k, got) for k, ok, got in checks if not ok]})
        for key, ok, _ in checks:
            for dim, keys in DIMENSIONS.items():
                if key in keys or key.split(":")[0] in keys:
                    by_dim[dim][0] += ok
                    by_dim[dim][1] += 1
    return {"dev_set": data["version"], "cases": len(rows), "cases_passed": sum(r["passed"] for r in rows),
            "dimensions": {d: {"passed": p, "checks": n} for d, (p, n) in by_dim.items()}, "rows": rows,
            "caveat": "synthetic development set with hand-written semantic responses; not a measure of model quality"}


if __name__ == "__main__":
    report = evaluate()
    if "--json" in sys.argv:
        print(json.dumps(report, indent=1))
    else:
        print(f"{report['dev_set']}: {report['cases_passed']}/{report['cases']} cases pass")
        for dim, v in report["dimensions"].items():
            print(f"  {dim:28s} {v['passed']}/{v['checks']}")
        for row in report["rows"]:
            if not row["passed"]:
                print("  FAIL", row["id"], row["failed"])
        print(report["caveat"])
