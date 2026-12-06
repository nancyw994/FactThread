"""Claim-Evidence Mapping offline prototype (pipeline/claim_evidence_map.py, ``claim-evidence-mapping-1``).

SYNTHETIC FIXTURES ONLY (tests/fixtures/cem_synthetic_cases.json): invented names, no third-party text, no model
call, no network. CEM is default off and display-only: these tests also check that it never changes a verdict.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import claim_evidence_map as cem  # noqa: E402
import evidence_ids  # noqa: E402

FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "cem_synthetic_cases.json").read_text(encoding="utf-8"))


def build_spans():
    bodies = {sid: body for sid, body in FIXTURE["sources"].items()}
    raw, alias_order = [], []
    for alias, (sid, text) in FIXTURE["evidence"].items():
        start = bodies[sid].find(text)
        assert start >= 0, alias
        raw.append({"source_id": sid, "quote": text, "start": start, "end": start + len(text),
                    "url": f"https://example.invalid/{sid.lower()}"})
        alias_order.append(alias)
    spans, rejected = evidence_ids.build_spans(raw, bodies)
    assert not rejected, rejected
    alias = {a: s["evidence_id"] for a, s in zip(alias_order, spans)}
    return spans, alias, bodies


SPANS, ALIAS, BODIES = build_spans()
REAL_TO_ALIAS = {v: k for k, v in ALIAS.items()}


def resolve(mapping):
    if not isinstance(mapping, dict):
        return mapping
    m = copy.deepcopy(mapping)
    for e in m.get("edges", []) if isinstance(m.get("edges"), list) else []:
        if isinstance(e, dict) and e.get("evidence_id") in ALIAS:
            e["evidence_id"] = ALIAS[e["evidence_id"]]
    return m


def run(case):
    cited = [ALIAS[a] for a in case["cited"]] if "cited" in case else None
    return cem.build(case["claim"], resolve(case["mapping"]), SPANS, verdict=case["verdict"], cited_ids=cited)


class SyntheticCases(unittest.TestCase):
    def test_every_case_matches_its_expectation(self):
        for case in FIXTURE["cases"]:
            with self.subTest(case=case["id"]):
                out = run(case)
                exp = case["expect"]
                self.assertEqual(out["status"], exp["status"], out.get("errors"))
                self.assertEqual(out["display_state"], cem.UNAVAILABLE if exp["status"] != "valid" else "mapping available")
                if "display" in exp:
                    self.assertEqual(out["display_state"], exp["display"])
                if "error_codes" in exp:
                    self.assertTrue(set(exp["error_codes"]) <= {e["code"] for e in out["errors"]}, out["errors"])
                if "verdict_unchanged" in exp:
                    self.assertEqual(out["verdict_unchanged"], exp["verdict_unchanged"])
                if exp["status"] != "valid":
                    self.assertNotIn("subclaims", out)
                    continue
                statuses = {s["id"]: s["status"] for s in out["subclaims"]}
                for sid, st in exp.get("statuses", {}).items():
                    self.assertEqual(statuses[sid], st)
                cov = out["coverage"]
                if "fully_verified" in exp:
                    self.assertEqual(cov["fully_verified"], exp["fully_verified"])
                if "completeness" in exp:
                    self.assertEqual(cov["decomposition_completeness"], exp["completeness"])
                if "summary_contains" in exp:
                    self.assertIn(exp["summary_contains"], cov["summary"])
                for word in exp.get("uncovered_contains", []):
                    self.assertIn(word, cov["uncovered_claim_words"])
                for key, n in exp.get("coverage_counts", {}).items():
                    self.assertEqual(cov["evidence_coverage"][key], n)
                if "sufficiency" in exp:
                    self.assertEqual(cov["verdict_sufficiency_pre_rating"], exp["sufficiency"])
                if "structure" in exp:
                    self.assertEqual(out["logical_structure"], exp["structure"])
                if "aggregation_checked" in exp:
                    self.assertEqual(out["aggregation"]["checked"], exp["aggregation_checked"])
                if "aggregation_warnings" in exp:
                    self.assertEqual(sorted(w["code"] for w in out["aggregation"]["warnings"]),
                                     sorted(exp["aggregation_warnings"]))
                if "risk_codes" in exp:
                    got = {f["code"] for f in out["risk_flags"]}
                    if exp["risk_codes"]:
                        self.assertTrue(set(exp["risk_codes"]) <= got, got)
                    else:
                        self.assertEqual(got, set(), out["risk_flags"])
                for fam in exp.get("risk_families", []):
                    self.assertIn(fam, {f["mismatch_family"] for f in out["risk_flags"]})
                if "warning_codes" in exp:
                    self.assertTrue(set(exp["warning_codes"]) <= {w["code"] for w in out["warnings"]})
                if "edge_count" in exp:
                    self.assertEqual(len(out["edges"]), exp["edge_count"])
                for sid, aliases in exp.get("evidence_ids", {}).items():
                    sub = next(s for s in out["subclaims"] if s["id"] == sid)
                    self.assertEqual([REAL_TO_ALIAS[e] for e in sub["evidence_ids"]], aliases)
                for key, types in exp.get("mismatch_types", {}).items():
                    sid, alias = key.split("|")
                    edge = next(e for e in out["edges"] if e["subclaim_id"] == sid and e["evidence_id"] == ALIAS[alias])
                    self.assertEqual(edge["mismatch_types"], types)
                for key, (a, b) in exp.get("item_offsets", {}).items():
                    sid, alias = key.split("|")
                    edge = next(e for e in out["edges"] if e["subclaim_id"] == sid and e["evidence_id"] == ALIAS[alias])
                    self.assertEqual((edge["reference"]["item_start"], edge["reference"]["item_end"]), (a, b))

    def test_fixture_covers_every_mismatch_type_structure_and_relation(self):
        types, structures, relations = set(), set(), set()
        for case in FIXTURE["cases"]:
            m = case["mapping"] if isinstance(case["mapping"], dict) else {}
            structures.add(m.get("logical_structure", "unknown"))
            for e in m.get("edges", []) if isinstance(m.get("edges"), list) else []:
                types |= set(e.get("mismatch_types") or [])
                relations.add(e.get("relation"))
            for flag in run(case).get("risk_flags", []):
                types |= set(flag["mismatch_family"].replace("/", " ").split()) & set(cem.MISMATCH_TYPES)
        self.assertTrue(set(cem.STRUCTURES) <= structures, structures)
        self.assertTrue(set(cem.RELATIONS) <= relations)
        missing = set(cem.MISMATCH_TYPES) - types
        self.assertEqual(missing, set(), f"no fixture exercises {missing}")

    def test_fixture_text_is_synthetic(self):
        text = json.dumps(FIXTURE)
        self.assertIsNone(re.search(r"https?://(?!example\.invalid)", text))
        self.assertLess(max(len(b) for b in FIXTURE["sources"].values()), 400)


class References(unittest.TestCase):
    def test_reference_is_copied_from_the_stored_span_with_absolute_offsets(self):
        case = next(c for c in FIXTURE["cases"] if c["id"] == "repeated_text_with_offset")
        out = run(case)
        ref = out["edges"][0]["reference"]
        span = next(s for s in SPANS if s["evidence_id"] == ALIAS["E12"])
        body = BODIES[span["source_id"]]
        self.assertEqual(body[ref["doc_start"]:ref["doc_end"]], ref["quote"])
        self.assertEqual(ref["doc_start"], span["start"] + 54)
        self.assertEqual(ref["content_sha256"], span["content_sha256"])
        self.assertEqual(ref["source_id"], span["source_id"])

    def test_model_supplied_offsets_or_urls_are_never_trusted_for_the_reference(self):
        case = copy.deepcopy(next(c for c in FIXTURE["cases"] if c["id"] == "conj_all_supported_complete"))
        case["mapping"]["edges"][0]["url"] = "https://evil.invalid/"
        case["mapping"]["edges"][0]["doc_start"] = 0
        out = run(case)
        ref = out["edges"][0]["reference"]
        self.assertNotEqual(ref["url"], "https://evil.invalid/")
        self.assertNotEqual(ref["doc_start"], 0)

    def test_unverified_edge_without_quote_has_no_reference(self):
        case = next(c for c in FIXTURE["cases"] if c["id"] == "invalid_duplicate_mismatch_type")
        good = {"subclaims": [{"id": "s1", "text": "Selt won"}],
                "edges": [{"subclaim_id": "s1", "evidence_id": ALIAS["E1"], "relation": "unverified",
                           "mismatch_types": ["temporal"], "explanation": ""}]}
        out = cem.build(case["claim"], good, SPANS, verdict="insufficient_evidence")
        self.assertEqual(out["status"], "valid", out.get("errors"))
        self.assertNotIn("reference", out["edges"][0])


class DisplayOnly(unittest.TestCase):
    def test_default_off(self):
        self.assertFalse(cem.enabled({}))
        self.assertFalse(cem.enabled({cem.ENV: "off"}))
        self.assertTrue(cem.enabled({cem.ENV: "on"}))

    def test_build_never_mutates_inputs_or_returns_a_verdict(self):
        for case in FIXTURE["cases"]:
            with self.subTest(case=case["id"]):
                mapping = resolve(case["mapping"])
                before_m, before_s = copy.deepcopy(mapping), copy.deepcopy(SPANS)
                out = cem.build(case["claim"], mapping, SPANS, verdict=case["verdict"])
                self.assertEqual(mapping, before_m)
                self.assertEqual(SPANS, before_s)
                self.assertNotIn("verdict", out)
                self.assertNotIn("label", out)
                self.assertEqual(out["verdict_unchanged"], case["verdict"])

    def test_conflicting_is_internal_only(self):
        self.assertNotIn("conflicting", cem.RELATIONS)
        import judge_evidence
        self.assertNotIn("conflicting", judge_evidence.VERDICTS)

    def test_never_claims_full_verification_when_completeness_unknown(self):
        for case in FIXTURE["cases"]:
            out = run(case)
            if out["status"] != "valid":
                continue
            cov = out["coverage"]
            if cov["decomposition_completeness"] != "complete":
                with self.subTest(case=case["id"]):
                    self.assertFalse(cov["fully_verified"])
                    self.assertNotIn("100%", cov["summary"])
                    self.assertNotIn("All ", cov["summary"])

    def test_risk_flags_are_labelled_as_lexical_risk(self):
        for case in FIXTURE["cases"]:
            for flag in run(case).get("risk_flags", []):
                self.assertEqual((flag["kind"], flag["basis"]), ("risk", "lexical"))
        self.assertIn("does not show", cem.RISK_NOTE)

    def test_schema_enums_match_the_validator(self):
        props = cem.JSON_SCHEMA["properties"]
        self.assertEqual(props["logical_structure"]["enum"], list(cem.STRUCTURES))
        edge = props["edges"]["items"]["properties"]
        self.assertEqual(edge["relation"]["enum"], list(cem.RELATIONS))
        self.assertEqual(edge["mismatch_types"]["items"]["enum"], list(cem.MISMATCH_TYPES))
        self.assertTrue(cem.SEMANTIC_RELATION <= set(cem.MISMATCH_TYPES))
        self.assertNotIn("evidence_quote", props["edges"]["items"]["required"])

    def test_no_shipped_module_imports_cem(self):
        pattern = re.compile(r"^\s*(?:import claim_evidence_map|from claim_evidence_map import)", re.M)
        for folder in ("pipeline", "web", "scripts"):
            for path in (ROOT / folder).glob("*.py"):
                if path.name in ("claim_evidence_map.py", "evidence_reasoning.py"):  # evidence_reasoning: experimental, flag off, imported by no shipped module (tests/test_evidence_reasoning.py)
                    continue
                with self.subTest(path=path.name):
                    self.assertIsNone(pattern.search(path.read_text(encoding="utf-8")))

    def test_cem_has_no_model_or_network_imports(self):
        text = (ROOT / "pipeline" / "claim_evidence_map.py").read_text(encoding="utf-8")
        for name in ("llm_client", "openai", "requests", "urllib", "httpx", "socket", "judge_evidence"):
            with self.subTest(name=name):
                self.assertIsNone(re.search(rf"^\s*(?:import|from)\s+{name}\b", text, re.M))


if __name__ == "__main__":
    unittest.main()
