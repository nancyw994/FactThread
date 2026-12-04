"""Experimental evidence reasoning path (FACTTHREAD_EVIDENCE_REASONING, default off): adaptive reading -> Evidence IDs
-> the existing LLM judge answered only from recorded replies. Claims, pages and judge replies here are synthetic
fixtures; no model, network, search or ledger is used. Passing shows wiring and gate behaviour, not judge quality."""

from __future__ import annotations

import copy
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "tests")]

import claim_intelligence as ci  # noqa: E402
import evidence_ids  # noqa: E402
import evidence_reasoning as er  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402

ON = {er.ENV: "offline"}
CLAIM = "The Hubble Space Telescope was launched on April 24, 1990."
SENT = "The Hubble Space Telescope was launched on April 24, 1990, aboard the space shuttle Discovery."
FILL = " Engineers spent years preparing the observatory for flight and testing its instruments on the ground."


def doc(sid, url, body, prov="cached_page"):
    return {"source_id": sid, "url": url, "title": sid, "provenance": prov, "body": body}


def two_sources():
    return [doc("src_nasa", "https://www.nasa.gov/hubble-history", SENT + FILL),
            doc("src_ap", "https://apnews.com/article/hubble-launch", FILL + " " + SENT)]


def item(claim=CLAIM):
    return {"claim_id": "x1", "claim": claim, "document": None}


def record(claim, corpus, verdict="supported", *, content=None, attribution="not_applicable", which=None):
    """Synthetic 'recorded' judge output: the prompt the existing judge would send for this packet plus a reply."""
    rd = er.read_evidence(claim, corpus, item(claim), er._policy())
    ids = [s["evidence_id"] for s in rd["spans"] if which is None or s["source_id"] in which]
    seen = {}

    def capture(system, user):
        seen.update(system=system, user=user)
        return json.dumps({"verdict": verdict, "attribution_check": attribution, "content_check": content or verdict,
                           "explanation": "fixture", "evidence_ids": ids, "limitations": []})

    reply = capture  # build the prompt through the real judge path once
    evidence_ids.judge_with_ids(er._row("x1", claim, rd), dict(rd["bodies"]), complete=reply, pages=rd["page_meta"])
    raw = json.dumps({"verdict": verdict, "attribution_check": attribution, "content_check": content or verdict,
                      "explanation": "fixture", "evidence_ids": ids, "limitations": []})
    return {"claim": claim, "calls": [{"system": seen["system"], "user": seen["user"], "reply": raw}], "source": "fixture"}


class DefaultOff(NoNetworkTestCase):
    def test_default_off_and_run_refuses(self):
        self.assertEqual(er.mode({}), "off")
        self.assertEqual(er.mode({er.ENV: "on"}), "off")
        with self.assertRaises(RuntimeError):
            er.run(item(), None, two_sources(), env={})


class Semantic(NoNetworkTestCase):
    def test_replayed_support_with_two_independent_sources(self):
        it, corpus = item(), two_sources()
        r = er.run(it, ci.rule_plan(it), corpus, recorded_judge=record(CLAIM, corpus), env=ON)
        self.assertEqual(r["semantic"]["status"], "replayed")
        self.assertTrue(r["semantic"]["replay_checks"][0]["user_prompt_identical"])
        self.assertEqual(r["adjudication"]["semantic_relation"], "support")
        self.assertEqual(r["adjudication"]["label"], "supported", r["adjudication"])
        self.assertEqual(r["mapping"]["status"], "valid")
        self.assertTrue(all(e["relation"] == "supported" for e in r["mapping"]["edges"]))
        self.assertEqual((r["network_requests"], r["model_calls"]), (0, 0))
        self.assertEqual(list(self.net.attempts), [])
        self.assertEqual(r["reading"]["config"], er.adaptive_reading.PRODUCT)

    def test_evidence_ids_are_the_stable_span_ids(self):
        r = er.run(item(), None, two_sources(), env=ON)
        for e in r["evidence"]:
            body = {d["source_id"]: d["body"] for d in two_sources()}[e["source_id"]]
            self.assertEqual(e["evidence_id"], evidence_ids.span_id(e["source_id"], evidence_ids.sha256_text(body), e["start"], e["end"]))

    def test_no_recorded_output_means_no_semantic_judgment(self):
        r = er.run(item(), None, two_sources(), recorded_assessment={"label": "supported"}, env=ON)
        self.assertEqual(r["semantic"]["status"], "not_available")
        self.assertEqual(r["adjudication"]["semantic_relation"], "not_available")
        self.assertTrue(r["adjudication"]["withheld"])
        self.assertEqual(r["adjudication"]["label"], "insufficient_evidence")

    def test_prompt_mismatch_is_not_used(self):
        corpus = two_sources()
        rec = record(CLAIM, corpus)
        rec["calls"][0]["user"] += " "
        r = er.run(item(), None, corpus, recorded_assessment={"label": "supported"}, recorded_judge=rec, env=ON)
        self.assertEqual(r["semantic"]["status"], "not_available")
        self.assertFalse(r["semantic"]["replay_checks"][0]["user_prompt_identical"])
        self.assertTrue(r["adjudication"]["withheld"])

    def test_recorded_output_for_another_claim_is_not_used(self):
        corpus = two_sources()
        rec = record(CLAIM, corpus)
        rec["claim"] = "Hubble was launched in 1991."
        r = er.run(item(), None, corpus, recorded_judge=rec, env=ON)
        self.assertEqual(r["semantic"]["status"], "not_available")

    def test_existing_adjudication_disagreeing_withholds(self):
        corpus = two_sources()
        r = er.run(item(), None, corpus, recorded_assessment={"label": "refuted"}, recorded_judge=record(CLAIM, corpus), env=ON)
        self.assertTrue(r["adjudication"]["withheld"])
        self.assertTrue(any(x.startswith("existing_adjudication_disagrees") for x in r["adjudication"]["withheld_reasons"]))

    def test_replayed_insufficient_stays_insufficient(self):
        corpus = two_sources()
        r = er.run(item(), None, corpus, recorded_judge=record(CLAIM, corpus, "insufficient_evidence"), env=ON)
        self.assertEqual(r["adjudication"]["semantic_relation"], "insufficient")
        self.assertEqual(r["adjudication"]["label"], "insufficient_evidence")
        self.assertTrue(any(g.startswith("judge: evidence does not settle") for g in r["missing"]["gaps"]))
        self.assertTrue(all(f["status"] == "proposed_not_executed" for f in r["missing"]["follow_up"]))


class Gate(NoNetworkTestCase):
    def test_plan_with_different_claim_is_ignored(self):
        r = er.run(item(), ci.rule_plan(item("Hubble was launched in 1991.")), two_sources(), env=ON)
        self.assertIn("plan_ignored: its original_claim is not the application claim", r["notes"])
        self.assertEqual(r["original_claim"], CLAIM)
        self.assertEqual(r["search_plan"][0]["queries"], er.search_evidence.build_queries(CLAIM))

    def test_material_issue_withholds_decisive_label(self):
        it, corpus = item(), two_sources()
        p = copy.deepcopy(ci.rule_plan(it))
        p["unresolved_issues"] = [{"code": "scope_narrowed", "material": True, "detail": "synthetic"}]
        r = er.run(it, p, corpus, recorded_judge=record(CLAIM, corpus), env=ON)
        self.assertEqual(r["adjudication"]["base_label"], "supported")
        self.assertTrue(r["adjudication"]["withheld"])
        self.assertTrue(any("material_plan_issues" in x for x in r["adjudication"]["withheld_reasons"]))
        self.assertTrue(any(f["why"] == "resolve_plan_issue" for f in r["missing"]["follow_up"]))

    def test_non_material_issue_does_not_block(self):
        it, corpus = item(), two_sources()
        p = copy.deepcopy(ci.rule_plan(it))
        p["unresolved_issues"] = [{"code": "wording_note", "material": False}]
        self.assertEqual(er.run(it, p, corpus, recorded_judge=record(CLAIM, corpus), env=ON)["adjudication"]["label"], "supported")

    def test_no_known_blocker_does_not_establish_correctness(self):
        it = item()
        p = ci.rule_plan(it)
        p["verdict_gate"] = {"state": "no_known_blocker", "blocking": [], "semantic_review": "not_performed_by_guard"}
        r = er.run(it, p, two_sources(), env=ON)
        self.assertNotEqual(r["adjudication"]["label"], "supported")

    def test_optional_task_does_not_change_packet_or_verdict(self):
        it, corpus = item(), two_sources()
        base = ci.rule_plan(it)
        extra = copy.deepcopy(base)
        extra.setdefault("questions", []).append({"id": "Q9", "target_id": "T9", "role": "optional", "affects_verdict": False,
                                                 "question": "Which shuttle carried Hubble into orbit?", "evidence": {}})
        rec = record(CLAIM, corpus)
        a = er.run(it, base, corpus, recorded_judge=rec, env=ON)
        b = er.run(it, extra, corpus, recorded_judge=rec, env=ON)
        self.assertEqual(a["reading"]["packet_digest"], b["reading"]["packet_digest"])
        self.assertEqual(a["adjudication"], b["adjudication"])
        self.assertEqual([o["task"] for o in b["optional_tasks"]], ["S_Q9"])

    def test_input_document_only_is_withheld(self):
        corpus = [doc("src_in", "https://www.nasa.gov/hubble-history", SENT + FILL, prov="input_document")]
        r = er.run(item(), None, corpus, recorded_judge=record(CLAIM, corpus), env=ON)
        self.assertEqual(r["sources"][0]["independent"], False)
        self.assertTrue(r["adjudication"]["withheld"])
        self.assertIn("cited_evidence_is_only_the_input_document", r["adjudication"]["withheld_reasons"])

    def test_source_policy_disallowed_cannot_carry_decisive(self):
        corpus = [doc("src_w1", "https://en.wikipedia.org/wiki/Hubble", SENT + FILL),
                  doc("src_w2", "https://en.wikipedia.org/wiki/HST", FILL + " " + SENT)]
        r = er.run(item(), None, corpus, recorded_judge=record(CLAIM, corpus), env=ON)
        self.assertEqual(r["adjudication"]["semantic_relation"], "support")
        self.assertTrue(r["adjudication"]["withheld"])

    def test_apply_to_assessment_preserves_original(self):
        rec = {"label": "supported", "rule": "R4"}
        r = er.run(item(), None, two_sources(), recorded_assessment=rec, env=ON)
        out = er.apply_to_assessment(rec, r)
        self.assertEqual(rec, {"label": "supported", "rule": "R4"})
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertEqual(out["assessment_before_evidence_gate"], rec)
        self.assertEqual(out["evidence_gate"]["withheld_from"], "supported")


class Isolation(unittest.TestCase):
    def test_no_module_imports_the_experiment(self):
        pat = re.compile(r"\bimport\s+evidence_reasoning\b|\bfrom\s+evidence_reasoning\b")
        hits = [p.name for folder in ("pipeline", "web", "scripts") for p in (ROOT / folder).glob("*.py")
                if p.name != "evidence_reasoning.py" and pat.search(p.read_text(encoding="utf-8"))]
        self.assertEqual(hits, [])

    def test_no_fixed_rule_stance_in_the_experiment(self):
        text = (ROOT / "pipeline" / "evidence_reasoning.py").read_text(encoding="utf-8")
        self.assertNotIn("judge_one(", text)
        self.assertNotIn('judge="fixed_rules"', text)

    def test_flag_absent_from_env_example(self):
        example = ROOT / ".env.example"
        if example.exists():
            self.assertNotIn(er.ENV, example.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
