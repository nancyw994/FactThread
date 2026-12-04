"""Experimental evidence retrieval & reasoning path (FACTTHREAD_EVIDENCE_REASONING, default off). Synthetic claims and
documents only; no model, network, search or ledger. Passing shows the gate and wiring behave as designed, not
retrieval quality."""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "tests")]

import claim_intelligence as ci  # noqa: E402
import evidence_reasoning as er  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402

ON = {er.ENV: "offline"}
CLAIM = "The Hubble Space Telescope was launched on April 24, 1990."
SENT = "The Hubble Space Telescope was launched on April 24, 1990, aboard the space shuttle Discovery."
FILL = " Engineers spent years preparing the observatory for flight and testing its instruments on the ground."


def doc(sid, url, body, prov="cached_page"):
    return {"source_id": sid, "url": url, "title": sid, "publisher": None, "provenance": prov, "body": body}


def two_sources():
    return [doc("nasa", "https://www.nasa.gov/hubble-history", SENT + FILL),
            doc("ap", "https://apnews.com/article/hubble-launch", FILL + " " + SENT)]


def item(claim=CLAIM):
    return {"claim_id": "x1", "claim": claim, "document": None}


def plan_for(it):
    return ci.rule_plan(it)


class DefaultOff(NoNetworkTestCase):
    def test_default_off_and_run_refuses(self):
        self.assertEqual(er.mode({}), "off")
        with self.assertRaises(RuntimeError):
            er.run(item(), None, two_sources(), env={})
        self.assertEqual(er.mode({er.ENV: "something"}), "off")


class Path_(NoNetworkTestCase):
    def test_supported_with_two_independent_sources(self):
        it = item()
        r = er.run(it, plan_for(it), two_sources(), env=ON)
        self.assertEqual(r["adjudication"]["label"], "supported", r["adjudication"])
        self.assertFalse(r["adjudication"]["withheld"])
        self.assertEqual(r["verification_target"], "original_claim")
        self.assertEqual((r["network_requests"], r["model_calls"]), (0, 0))
        self.assertEqual(list(self.net.attempts), [])
        self.assertTrue(all(e["evidence_id"].startswith("ev_") for e in r["evidence"]))

    def test_plan_with_different_claim_is_ignored(self):
        it = item()
        other = plan_for(item("Hubble was launched in 1991."))
        r = er.run(it, other, two_sources(), env=ON)
        self.assertIn("plan_ignored: its original_claim is not the application claim", r["notes"])
        self.assertEqual(r["search_plan"][0]["queries"], er.search_evidence.build_queries(CLAIM))
        self.assertEqual(r["original_claim"], CLAIM)

    def test_material_issue_withholds_decisive_label(self):
        it = item()
        p = copy.deepcopy(plan_for(it))
        p["unresolved_issues"] = [{"code": "scope_narrowed", "material": True, "detail": "synthetic"}]
        r = er.run(it, p, two_sources(), env=ON)
        self.assertEqual(r["adjudication"]["base_label"], "supported")
        self.assertTrue(r["adjudication"]["withheld"])
        self.assertEqual(r["adjudication"]["label"], "insufficient_evidence")
        self.assertTrue(any("material_plan_issues" in x for x in r["adjudication"]["withheld_reasons"]))
        self.assertTrue(any(f.get("why", "").startswith("resolve") or "scope_narrowed" in str(f) for f in r["missing"]["follow_up"]))

    def test_non_material_issue_does_not_block(self):
        it = item()
        p = copy.deepcopy(plan_for(it))
        p["unresolved_issues"] = [{"code": "wording_note", "material": False}]
        self.assertEqual(er.run(it, p, two_sources(), env=ON)["adjudication"]["label"], "supported")

    def test_no_known_blocker_does_not_establish_correctness(self):
        it = item()
        p = plan_for(it)
        p["verdict_gate"] = {"state": "no_known_blocker", "blocking": [], "semantic_review": "not_performed_by_guard"}
        r = er.run(it, p, [doc("blog", "https://example-blog.net/hubble", SENT)], env=ON)
        self.assertNotEqual(r["adjudication"]["label"], "supported")

    def test_optional_task_does_not_change_verdict(self):
        it = item()
        base = plan_for(it)
        extra = copy.deepcopy(base)
        extra.setdefault("questions", []).append({"id": "Q9", "target_id": "T9", "role": "optional", "affects_verdict": False,
                                                 "question": "Which shuttle carried Hubble into orbit?", "evidence": {}})
        a = er.run(it, base, two_sources(), env=ON)["adjudication"]
        r = er.run(it, extra, two_sources(), env=ON)
        self.assertEqual(r["adjudication"]["label"], a["label"])
        self.assertEqual(r["adjudication"]["gate_reasons"], a["gate_reasons"])
        self.assertEqual([o["task"] for o in r["optional_findings"]], ["S_Q9"])
        self.assertTrue(all(o["affects_verdict"] is False for o in r["optional_findings"]))

    def test_input_document_is_not_eligible(self):
        it = item()
        corpus = [doc("in", "https://www.nasa.gov/hubble-history", SENT + FILL, prov="input_document")]
        r = er.run(it, plan_for(it), corpus, env=ON)
        self.assertFalse(any(s["eligible"] for s in r["sources"]))
        self.assertNotEqual(r["adjudication"]["label"], "supported")
        self.assertTrue(any(g.startswith("relevant_text_only_in_the_input_document") for g in r["missing"]["gaps"]))

    def test_uncovered_part_withholds_supported(self):
        claim = CLAIM[:-1] + " and the Chandra X-ray Observatory was launched in 1999."
        it = item(claim)
        rec = {"label": "supported", "rule": "R4"}
        r = er.run(it, plan_for(it), two_sources(), recorded_assessment=rec, env=ON)
        self.assertFalse(r["coverage"]["all_covered"])
        self.assertTrue(r["adjudication"]["withheld"])
        self.assertTrue(any(x.startswith("claim_parts_not_covered") for x in r["adjudication"]["withheld_reasons"]))
        self.assertTrue(r["missing"]["follow_up"])
        self.assertTrue(all(f["status"] == "proposed_not_executed" for f in r["missing"]["follow_up"]))

    def test_policy_disallowed_source_cannot_support(self):
        it = item()
        corpus = [doc("w1", "https://en.wikipedia.org/wiki/Hubble", SENT), doc("w2", "https://en.wikipedia.org/wiki/HST", SENT)]
        r = er.run(it, plan_for(it), corpus, recorded_assessment={"label": "supported"}, env=ON)
        self.assertTrue(r["adjudication"]["withheld"])

    def test_recorded_supported_without_supporting_edge_is_withheld(self):
        it = item()
        corpus = [doc("nasa", "https://www.nasa.gov/hubble", "Hubble Space Telescope history and science." + FILL)]
        r = er.run(it, plan_for(it), corpus, recorded_assessment={"label": "supported"}, env=ON)
        self.assertTrue(r["adjudication"]["withheld"])

    def test_apply_to_assessment_preserves_original(self):
        it = item()
        rec = {"label": "supported", "rule": "R4"}
        r = er.run(it, plan_for(it), [doc("in", None, SENT, prov="input_document")], recorded_assessment=rec, env=ON)
        out = er.apply_to_assessment(rec, r)
        self.assertEqual(rec, {"label": "supported", "rule": "R4"})
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertEqual(out["assessment_before_evidence_gate"], rec)
        self.assertEqual(out["evidence_gate"]["withheld_from"], "supported")


class Isolation(unittest.TestCase):
    def test_no_module_imports_the_experiment(self):
        import re
        pat = re.compile(r"\bimport\s+evidence_reasoning\b|\bfrom\s+evidence_reasoning\b")
        hits = [p.name for folder in ("pipeline", "web", "scripts") for p in (ROOT / folder).glob("*.py")
                if p.name != "evidence_reasoning.py" and pat.search(p.read_text(encoding="utf-8"))]
        self.assertEqual(hits, [])

    def test_flag_absent_from_env_example(self):
        example = ROOT / ".env.example"
        if example.exists():
            self.assertNotIn(er.ENV, example.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
