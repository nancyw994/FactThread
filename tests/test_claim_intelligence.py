"""Claim Intelligence Engine (experimental, FACTTHREAD_CLAIM_INTELLIGENCE, default off): LLM-first planning with
deterministic guardrails. Every claim and model reply here is synthetic; no model, network, search or ledger is used.
Passing says the guard, the fallbacks and the product wiring behave as designed, not how well a model plans."""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import articles  # noqa: E402
import check_server  # noqa: E402
import claim_intelligence as ci  # noqa: E402
import claim_intelligence_guard as guard  # noqa: E402
from network_guard import no_network  # noqa: E402
from test_claim_understanding_product_paths import (  # noqa: E402
    FakeLLM, SENTENCE, Counting, _judge_supported, _page, _search, _stable, _wait_article, _wait_job)

SIMPLE = "The Harbor Bridge opened in 1932."
SAID = "The Ministry of Water said the new reservoir will cut shortages by 30% by 2030."
STUDY = "Researchers found that adults who walked daily had a 40% lower risk of falls than those who did not."
FORMAL = "The summit's formal decision included a plan to phase out coal."


@contextmanager
def flag(value=None):
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop(ci.ENV, None)
        if value is not None:
            os.environ[ci.ENV] = value
        yield


def item(claim, cid="c1", passages=None):
    return {"claim_id": cid, "claim": claim, "document": {"title": "Synthetic report", "publisher": "Example Daily",
                                                           "date": "2026-01-02"}, "passages": passages or []}


def q(qid, text, role="primary", kind="literal", serves=(), deps=(), primary=("the original record",), counter=()):
    return {"id": qid, "role": role, "kind": kind, "question": text, "serves": list(serves), "depends_on": list(deps),
            "evidence": {"primary": list(primary), "corroborating": [], "counter": list(counter)}}


def raw(claim, otype, questions, cid="c1", judgment=None, further=None, speaker=""):
    return {"claim_id": cid, "original_claim": claim,
            "primary": {"object_type": otype, "speaker": speaker, "proposition": "p", "relations": [],
                        "judgment": judgment or {"supported_if": "Q1 yes", "refuted_if": "Q1 no",
                                                 "insufficient_evidence_if": "no record"}},
            "further": further or [], "grounding": {"claim_facts": [], "context_inferences": [], "assumptions": []},
            "ambiguities": [], "questions": questions, "misleading": {"risk": "low", "conditions": ""}, "tier": "multi_part"}


def check(r, it):
    return guard.validate(r, it, ci.signals(it["claim"]), effort="medium")


class FlagTests(unittest.TestCase):
    def test_default_is_off_and_modes_parse(self):
        with flag():
            self.assertEqual(ci.mode(), "off")
            self.assertFalse(ci.enabled())
            self.assertEqual(ci.plan_claims([item(SAID)], complete=lambda *a: 1 / 0),
                             {"mode": "off", "plans": {}, "requests": []})
        for v, want in (("rules", "rules"), ("llm", "llm"), ("LLM", "llm"), ("bogus", "off"), ("", "off")):
            self.assertEqual(ci.mode({ci.ENV: v}), want)

    def test_provider_refuses_unless_llm(self):
        with flag("rules"), self.assertRaises(RuntimeError):
            articles.provider_claim_intelligence("s", "u", {"max_completion_tokens": 10, "reasoning_effort": "low"})


class SignalTests(unittest.TestCase):
    def test_simple_claim_gets_no_model_call(self):
        self.assertEqual(ci.signals(SIMPLE)["tier"], "simple")
        calls = Counting(lambda *a: {"content": "{}", "finish_reason": "stop"})
        out = ci.plan_claims([item(SIMPLE)], complete=calls, env={ci.ENV: "llm"})
        self.assertEqual(calls.calls, 0)
        self.assertEqual(out["plans"]["c1"]["status"], "rules_simple")
        self.assertEqual(out["requests"], [])

    def test_object_types_follow_attribution_and_research(self):
        self.assertEqual(ci.signals(SAID)["expected_object_types"][0], "source_statement")
        self.assertEqual(ci.signals(STUDY)["expected_object_types"][0], "research_finding")
        self.assertEqual(ci.signals('"We will not raise taxes," the mayor said.')["expected_object_types"][0], "quotation")
        self.assertNotEqual(ci.signals(SAID)["tier"], "simple")

    def test_budget_follows_tier(self):
        items = [{**item(SAID, f"c{i}"), "_tier": "multi_part"} for i in range(5)]
        b = ci.batches(items)
        self.assertEqual([len(x["claim_ids"]) for x in b], [4, 1])
        self.assertEqual(b[0]["max_completion_tokens"], 600 + 1700 * 4)
        self.assertEqual(b[0]["reasoning_effort"], "medium")
        user = json.loads(b[0]["user"])
        self.assertLessEqual(set(user["claims"][0]), {"claim_id", "claim", "document", "passages"})   # no rule draft
        self.assertNotIn("rule", ci.prompt().lower().split("output")[0].replace("rules", ""))  # prompt carries no draft


class AnchorAndNumberTests(unittest.TestCase):
    def test_anchor_kinds(self):
        c = "The city council approved the budget on Monday after a long debate."
        self.assertEqual(guard.anchor("approved the budget", c)[1], "verbatim")
        self.assertEqual(guard.anchor("approved the budget … long debate", c)[1], "ellipsis")
        self.assertEqual(guard.anchor("council approved budget Monday", c)[1], "paraphrase")
        self.assertEqual(guard.anchor("the mayor resigned", c)[1], "unanchored")
        self.assertEqual(guard.anchor("approved the budget on Monday", c.replace(" ", "\u00a0", 2))[1], "verbatim")

    def test_numbers(self):
        cn = {"40"}
        kinds = {d["value"]: d["class"] for d in guard.classify_numbers(
            "Is the 40% (0.6 relative risk, 95% confidence interval, p < 0.05) above 7.5 points?", cn, cn)}
        self.assertNotIn("40", kinds)                                   # grounded in the claim: not listed
        self.assertEqual(kinds["0.6"], "derived")
        self.assertEqual(kinds["95"], "statistical_requirement")
        self.assertEqual(kinds["0.05"], "statistical_requirement")
        self.assertEqual(kinds["7.5"], "invented")

    def test_invented_threshold_question_dropped_others_kept(self):
        it = item(STUDY)
        out = check(raw(STUDY, "research_finding", [
            q("Q1", "What does the study report for the fall risk of daily walkers versus non-walkers?",
              serves=["40% lower risk of falls"]),
            q("Q2", "Did the study only count falls above 3.5 metres?", kind="implied"),
            q("Q3", "What confidence interval (e.g. 95%) and p-value does the study give for the 40% figure?",
              kind="implied")]), it)
        ids = [x["id"] for x in out["questions"]]
        self.assertIn("Q1", ids); self.assertIn("Q3", ids); self.assertNotIn("Q2", ids)
        self.assertIn("Q2:invented_condition:['3.5']", out["guard"]["dropped"])
        self.assertEqual((out["status"], out["guard"]["fallback"]), ("llm_repaired", "field"))


class CircularAndAttributionTests(unittest.TestCase):
    def test_input_question_becomes_context_step_and_article_demoted(self):
        it = item(STUDY)
        out = check(raw(STUDY, "research_finding", [
            q("Q1", "Does the article state that walkers had fewer falls?"),
            q("Q2", "What does the original study report for falls among daily walkers?",
              primary=("the article", "original paper results table"))]), it)
        q1 = next(x for x in out["questions"] if x["id"] == "Q1")
        self.assertEqual((q1["role"], q1["purpose"], q1["affects_verdict"]), ("context", "input_fidelity", False))
        self.assertEqual(q1["evidence"]["primary"], [])
        q2 = next(x for x in out["questions"] if x["id"] == "Q2")
        self.assertEqual(q2["evidence"]["primary"], ["original paper results table"])
        self.assertIn("the article", q2["evidence"]["input_source"])
        self.assertIn("Q1:converted_to_context(input_fidelity)", out["guard"]["repairs"])
        self.assertNotIn("Q1", json.dumps(out["primary"]["judgment"]))

    def test_attributed_claim_truth_question_moves_to_further_and_judgment_replaced(self):
        it = item(SAID)
        out = check(raw(SAID, "world_fact", [
            q("Q1", "Did the Ministry of Water say the reservoir will cut shortages by 30% by 2030?",
              serves=["said the new reservoir will cut shortages by 30% by 2030"]),
            q("Q2", "Will the reservoir actually cut shortages by 30% by 2030 according to independent hydrology data?",
              kind="implied")], judgment={"supported_if": "Q1 and Q2 yes", "refuted_if": "Q2 no",
                                          "insufficient_evidence_if": "none"}), it)
        self.assertEqual(out["primary"]["object_type"], "source_statement")             # relabelled, not rejected
        self.assertEqual([x["id"] for x in out["questions"] if x["role"] == "primary"][0], "Q1")
        self.assertTrue(any("Q2" in f["question_ids"] and f["affects_verdict"] is False for f in out["further"]))
        self.assertIn("judgment_replaced(uses_non_primary:['Q2'])", out["guard"]["repairs"])
        self.assertNotIn("Q2", json.dumps(out["primary"]["judgment"]))

    def test_core_intent_wrong_is_whole_fallback(self):
        claim = "Studies show that coastal towns lose more beaches than inland lakes do."
        it = item(claim)
        out = check(raw(claim, "world_fact", [q("Q1", "Do coastal towns lose more beach area than inland lakes?")]), it)
        self.assertEqual((out["status"], out["guard"]["fallback"]), ("rules_fallback", "whole"))
        self.assertTrue(out["guard"]["reason"].startswith("core_intent_wrong"))
        self.assertIn(out["primary"]["object_type"], ("research_finding", "source_statement"))

    def test_changed_claim_is_whole_fallback(self):
        out = check(raw("Something else.", "world_fact", [q("Q1", "x?")]), item(SIMPLE))
        self.assertEqual(out["guard"]["fallback"], "whole")


class DependencyAndJudgmentTests(unittest.TestCase):
    def test_forward_dependency_allowed_cycle_edge_removed(self):
        claim = "The new rail line cut average commute times by 12 minutes compared with the old bus route in 2025."
        qs = [q("Q1", "What average commute time was recorded on the rail line in 2025?", serves=["The new rail line"]),
              q("Q2", "What is the difference between the two averages, measured the same way for the same period?",
                deps=["Q3"], serves=["cut average commute times by 12 minutes"]),
              q("Q3", "What average commute time was recorded on the old bus route?",
                serves=["compared with the old bus route"])]
        out = check(raw(claim, "world_fact", qs), item(claim))
        self.assertFalse([r for r in out["guard"]["repairs"] if "deps" in r or "cycle" in r])   # forward ref is legal
        self.assertLess(out["order"].index("Q3"), out["order"].index("Q2"))
        cyc = copy.deepcopy(qs); cyc[2]["depends_on"] = ["Q2"]
        out = check(raw(claim, "world_fact", cyc), item(claim))
        deps = {x["id"]: x["depends_on"] for x in out["questions"]}
        self.assertFalse("Q3" in deps["Q2"] and "Q2" in deps["Q3"])
        self.assertEqual(sorted(out["order"])[:3], ["Q1", "Q2", "Q3"])

    def test_verdict_keys_limited(self):
        j = {"supported_if": "Q1 yes", "refuted_if": "Q1 no", "insufficient_evidence_if": "no record",
             "partially_supported_if": "some"}
        out = check(raw(SIMPLE, "world_fact", [q("Q1", "When did the Harbor Bridge open?", serves=["opened in 1932"])],
                        judgment=j), item(SIMPLE))
        self.assertEqual(set(out["primary"]["judgment"]), {"supported_if", "refuted_if", "insufficient_evidence_if"})
        self.assertIn("misleading", out["primary"])

    def test_implicit_checks_are_pattern_based(self):
        out = check(raw(FORMAL, "world_fact", [q("Q1", "Did the summit adopt a formal decision?")]), item(FORMAL))
        self.assertTrue(any(x.get("pattern") == "formal_act" for x in out["questions"]))
        covered = check(raw(FORMAL, "world_fact", [
            q("Q1", "Did the summit adopt a formal decision?"),
            q("Q2", "Is the coal plan in the adopted text itself or only in a separate announcement?",
              kind="implied")]), item(FORMAL))
        self.assertFalse(any(x.get("pattern") == "formal_act" for x in covered["questions"]))

    def test_output_is_retrieval_ready(self):
        out = check(raw(SAID, "source_statement", [q("Q1", "Did the Ministry of Water say this?",
                                                     serves=["The Ministry of Water said"])]), item(SAID))
        self.assertEqual(out["schema"], ci.PLAN_SCHEMA)
        for x in out["questions"]:
            self.assertIn("must_match", x["retrieval"])
            self.assertIn("primary", x["evidence"])
        self.assertEqual(out["order"][0], out["questions"][0]["id"])


def statement_raw(claim, otype, qs, **kw):
    return raw(claim, otype, qs, **kw)


class TargetConsistencyTests(unittest.TestCase):
    """Defect 1: original claim, object, speaker, questions, evidence and judgment stay one target."""
    QUOTED = "\u201cThis new survey shows that most riders prefer the night bus and demands a review,\u201d the mayor said."
    UNCLOSED = "\u201cThis new survey shows that most riders prefer the night bus and demands a review."

    def test_cue_inside_quote_is_not_the_claims_attribution(self):
        s = ci.signals(self.UNCLOSED)
        self.assertIsNone(s["attribution"])                              # "survey shows" belongs to the quoted words
        self.assertEqual(s["expected_object_types"][0], "quotation")
        s2 = ci.signals(self.QUOTED)
        self.assertEqual(s2["attribution"]["speaker"].lower(), "the mayor")

    def test_fallback_obeys_the_same_target(self):
        plan = ci.rule_plan(item(self.UNCLOSED), status="rules_fallback")
        q1 = plan["questions"][0]
        self.assertNotRegex(q1["question"], r"(?i)did (the )?(survey|study)")
        self.assertTrue(q1["question"].startswith("Who made this statement"))
        self.assertEqual(plan["primary"]["target"]["speaker_basis"], "unresolved")
        for q in plan["questions"][1:]:
            if q.get("pattern") in ("statistical_scope", "comparison_scope", "overall_vs_subgroup", "formal_act"):
                self.assertEqual((q["role"], q["affects_verdict"]), ("further", False))
        self.assertEqual(sorted(set(re.findall(r"\b[QR]\d+", json.dumps(plan["primary"]["judgment"])))),
                         [q["id"] for q in plan["questions"] if q["role"] == "primary"])

    def test_inserted_question_uses_the_context_speaker(self):
        it = item(self.UNCLOSED, passages=[{"id": "P1", "text": "Mayor Dana Ortiz said the city would act."}])
        out = check(raw(self.UNCLOSED, "quotation", [
            q("Q1", "Does passage P1 contain the quoted sentence?"),
            q("Q2", "Do riders really prefer the night bus?")], speaker="Mayor Dana Ortiz (quoted in the release)"), it)
        self.assertEqual((out["primary"]["target"]["speaker"], out["primary"]["target"]["speaker_basis"]),
                         ("Mayor Dana Ortiz", "context"))
        prim = [x for x in out["questions"] if x["role"] == "primary"]
        self.assertTrue(prim and all("Ortiz" in x["question"] for x in prim if x.get("origin") == "rule"))
        self.assertFalse(any(x.get("pattern") == "statistical_scope" and x["role"] == "primary" for x in out["questions"]))
        jt = json.dumps(out["primary"]["judgment"])
        for x in out["questions"]:
            if x["role"] != "primary":
                self.assertNotRegex(jt, rf"\b{x['id']}\b")
                self.assertFalse(x["affects_verdict"])

    def test_question_naming_another_speaker_is_not_primary(self):
        out = check(raw(SAID, "source_statement", [
            q("Q1", "Did the Ministry of Water say the reservoir will cut shortages by 30% by 2030?", serves=["The Ministry of Water said"]),
            q("Q2", "Did the Regional Farmers Union say the reservoir will cut shortages?")]), item(SAID))
        q2 = next(x for x in out["questions"] if x["id"] == "Q2")
        self.assertEqual(q2["role"], "further")
        self.assertTrue(any("speaker_mismatch" in r for r in out["guard"]["repairs"]))


class EvidenceRoleTests(unittest.TestCase):
    """Defect 2: circularity decided from the question's subject and the target, not from fixed sentences."""
    CHASE_LIKE = 'The bank said the outage was caused by "a configuration error" and was "not an attack."'

    def test_generic_source_containment_is_input_fidelity(self):
        out = check(raw(self.CHASE_LIKE, "source_statement", [
            q("Q1", 'Does the source contain the exact statement that the bank said it was caused by "a configuration error"?'),
            q("Q2", "Do independent analyses confirm the outage was a configuration error?")]), item(self.CHASE_LIKE))
        q1 = next(x for x in out["questions"] if x["id"] == "Q1")
        self.assertEqual((q1["role"], q1["purpose"]), ("context", "input_fidelity"))
        prim = [x for x in out["questions"] if x["role"] == "primary"]
        self.assertTrue(any(x["id"] == "R0" and "bank" in x["question"] for x in prim))
        self.assertEqual(next(x for x in out["questions"] if x["id"] == "Q2")["role"], "further")

    def test_claim_wording_in_external_text_is_only_a_wording_check(self):
        claim = "No clear link was found between screen time and sleep quality overall."
        out = check(raw(claim, "research_finding", [
            q("Q1", f'Does the study report the sentence "{claim}"?'),
            q("Q2", "What effect size and confidence interval does the study give for screen time and sleep quality?")]), item(claim))
        q1 = next(x for x in out["questions"] if x["id"] == "Q1")
        self.assertEqual((q1["role"], q1["purpose"]), ("context", "wording_check"))
        self.assertTrue(any(x["id"] == "R0" and x["role"] == "primary" for x in out["questions"]))

    def test_named_original_record_is_not_the_input(self):
        claim = "Researchers found that 12 of 40 sampled wells exceeded the nitrate limit."
        doc_item = {**item(claim), "document": {"title": "County water news", "publisher": "County Water Office"}}
        out = check(raw(claim, "research_finding", [
            q("Q1", "Does the County Water Office monitoring data table report 12 of 40 wells above the nitrate limit?",
              serves=["12 of 40 sampled wells exceeded the nitrate limit"])]), doc_item)
        self.assertEqual(next(x for x in out["questions"] if x["id"] == "Q1")["role"], "primary")

    def test_publishers_own_statement_is_direct_source(self):
        claim = "The County Water Office said the reservoir is 80% full."
        doc_item = {**item(claim), "document": {"title": "Reservoir update", "publisher": "County Water Office"}}
        out = check(raw(claim, "source_statement", [
            q("Q1", "Does the release say the County Water Office stated the reservoir is 80% full?",
              serves=["The County Water Office said"])]), doc_item)
        self.assertTrue(out["input_source"]["role"].startswith("direct_source"))
        self.assertEqual(next(x for x in out["questions"] if x["id"] == "Q1")["role"], "primary")
        self.assertIn("independent proof of the world facts it describes", out["input_source"]["never_used_for"])

    def test_third_party_report_is_not_direct_source_and_never_proves_world_fact(self):
        out = check(raw(STUDY, "research_finding", [q("Q1", "What does the original study report for falls?")]), item(STUDY))
        self.assertEqual(out["input_source"]["role"], "context_only(not_proof_of_described_facts)")
        out = check(raw(SAID, "source_statement", [q("Q1", "Did the Ministry of Water say this?")]), item(SAID))
        self.assertIn("unresolved", out["input_source"]["role"])


class ImplicitCoverageTests(unittest.TestCase):
    """Defect 3: a keyword in a question is not coverage; unresolved semantics are labelled as such."""
    OVERALL = "No clear association was found between coffee intake and heart disease overall."

    def test_one_side_keyword_does_not_cover_overall_vs_subgroup(self):
        out = check(raw(self.OVERALL, "research_finding", [
            q("Q1", "What association did the study report between coffee intake and overall heart disease risk?",
              serves=["heart disease overall"])]), item(self.OVERALL))
        rec = next(c for c in out["implicit_coverage"] if c["pattern"] == "overall_vs_subgroup")
        self.assertEqual(rec["status"], "rule_check_added")

    def test_all_facets_in_one_question_is_a_candidate_not_a_verification(self):
        out = check(raw(self.OVERALL, "research_finding", [
            q("Q1", "What association did the study report overall, and does it differ for any subgroup such as women?",
              serves=["heart disease overall"])]), item(self.OVERALL))
        rec = next(c for c in out["implicit_coverage"] if c["pattern"] == "overall_vs_subgroup")
        self.assertEqual((rec["status"], rec["semantic_check"]), ("model_question_names_all_facets", "unresolved"))

    def test_facets_spread_over_questions_do_not_count(self):
        out = check(raw(self.OVERALL, "research_finding", [
            q("Q1", "What overall association did the study report?", serves=["heart disease overall"]),
            q("Q2", "Which subgroups did the study analyse?")]), item(self.OVERALL))
        self.assertEqual(next(c for c in out["implicit_coverage"] if c["pattern"] == "overall_vs_subgroup")["status"],
                         "rule_check_added")

    def test_formal_word_alone_does_not_cover_formal_vs_announcement(self):
        out = check(raw(FORMAL, "world_fact", [q("Q1", "Was the formal decision adopted with a coal plan?")]), item(FORMAL))
        self.assertEqual(next(c for c in out["implicit_coverage"] if c["pattern"] == "formal_act")["status"], "rule_check_added")

    def test_attribution_layers(self):
        claim = "Lopez said the delay was minor, explaining that the transit agency believes the fault was in a signal relay."
        s = ci.signals(claim)
        self.assertGreaterEqual(len(s["layers"]), 2)
        out = check(raw(claim, "source_statement", [q("Q1", "Did Lopez say the delay was minor?", serves=["Lopez said"])]), item(claim))
        rec = next(c for c in out["implicit_coverage"] if c["pattern"] == "attribution_layers")
        self.assertEqual((rec["status"], rec["role"]), ("rule_check_added", "primary"))

    def test_comparison_scope_names_the_comparand(self):
        claim = "Electric buses in the city cost 20% less to run than diesel buses in 2024."
        out = check(raw(claim, "world_fact", [q("Q1", "What did electric buses cost to run in 2024?", serves=["Electric buses"])]),
                    item(claim))
        self.assertEqual(next(c for c in out["implicit_coverage"] if c["pattern"] == "comparison_scope")["status"], "rule_check_added")
        out = check(raw(claim, "world_fact", [q("Q1", "Were electric and diesel running costs measured on the same basis in 2024?",
                                                serves=["than diesel buses"])]), item(claim))
        self.assertEqual(next(c for c in out["implicit_coverage"] if c["pattern"] == "comparison_scope")["status"],
                         "model_question_names_all_facets")

    def test_outcome_labels(self):
        clean = check(raw(SIMPLE, "world_fact", [q("Q1", "When did the Harbor Bridge open?", serves=["opened in 1932"])]), item(SIMPLE))
        self.assertEqual(clean["guard"]["outcome"], "raw_accepted")
        spans = check(raw(SIMPLE, "world_fact", [q("Q1", "When did the Harbor Bridge open?", serves=["Harbor Bridge … 1932"])]),
                      item(SIMPLE))
        self.assertEqual(spans["guard"]["outcome"], "repaired")


class OrchestrationTests(unittest.TestCase):
    def _reply(self, claim, cid="c1"):
        return json.dumps({"schema": "cie-plan-2", "plans": [raw(claim, "source_statement", [
            q("Q1", "Did the Ministry of Water say the reservoir will cut shortages by 30% by 2030?",
              serves=["The Ministry of Water said"])], cid=cid)]})

    def test_llm_plan_accepted(self):
        calls = Counting(lambda s, u, b: {"content": self._reply(SAID), "finish_reason": "stop"})
        out = ci.plan_claims([item(SAID)], complete=calls, env={ci.ENV: "llm"})
        self.assertEqual(calls.calls, 1)
        self.assertIn(out["plans"]["c1"]["status"], ("llm", "llm_repaired"))
        self.assertEqual(out["requests"][0]["status"], "ok")

    def test_truncation_and_failure_fall_back_without_retry(self):
        for fn, why in ((lambda s, u, b: {"content": self._reply(SAID)[:50], "finish_reason": "length"}, None),
                        (lambda s, u, b: {"content": self._reply(SAID), "finish_reason": "length"}, "truncated"),
                        (lambda s, u, b: (_ for _ in ()).throw(TimeoutError()), "request_failed")):
            calls = Counting(fn)
            out = ci.plan_claims([item(SAID)], complete=calls, env={ci.ENV: "llm"})
            self.assertEqual(calls.calls, 1)                                    # never retried
            self.assertEqual(out["plans"]["c1"]["status"], "rules_fallback")
            if why:
                self.assertEqual(out["plans"]["c1"]["guard"]["reason"], why)

    def test_rules_mode_makes_no_call(self):
        calls = Counting(lambda *a: 1 / 0)
        out = ci.plan_claims([item(SAID)], complete=calls, env={ci.ENV: "rules"})
        self.assertEqual((calls.calls, out["plans"]["c1"]["status"]), (0, "rules_simple"))


def _app(root, judge, extract=None):
    return check_server.App(search=_search, getter=_page, complete=judge, extract=extract, jobs_dir=root / "jobs",
                            cache_dir=root / "pages", sleeper=lambda s: None, rng=lambda: 0)


class ProductPathTests(unittest.TestCase):
    def test_typed_path_off_unchanged_rules_and_llm_stored(self):
        views, calls = {}, {}
        claim_reply = json.dumps({"schema": "cie-plan-2", "plans": [raw(SENTENCE, "world_fact", [
            q("Q1", "Which document reserves example.com for documentation?", serves=["reserves example.com"])],
            cid="typed")]})
        for name in ("off", "rules", "llm"):
            judge = Counting(_judge_supported)
            fake = FakeLLM(claim_reply)
            with tempfile.TemporaryDirectory() as tmp, flag(None if name == "off" else name), \
                    mock.patch.dict(sys.modules, {"llm_client": fake}), no_network() as g:
                root = Path(tmp)
                app = _app(root, judge)
                job = app.start(SENTENCE)
                views[name] = _wait_job(app, job["id"])
                if name != "off":
                    self.assertEqual(_app(root, judge).snapshot(job["id"])["verification_plan"],
                                     views[name]["verification_plan"])            # persisted and read back
                self.assertEqual(g.attempts, [])
            calls[name] = (judge.calls, len(fake.requests))
        self.assertNotIn("verification_plan", views["off"])
        self.assertEqual(calls["off"], (calls["off"][0], 0))
        self.assertEqual(calls["rules"][1], 0)
        strip = lambda v: _stable({k: x for k, x in v.items() if k != "verification_plan"})   # noqa: E731
        self.assertEqual(strip(views["off"]), strip(views["rules"]))                  # check unchanged
        self.assertEqual(views["off"]["verdict"], views["llm"]["verdict"])
        plan = views["llm"]["verification_plan"]["plan"]
        self.assertEqual(plan["claim_id"], "typed")
        if ci.signals(SENTENCE)["tier"] != "simple":
            self.assertEqual(calls["llm"][1], 1)
            req = fake.requests[0]
            self.assertTrue(req["reasoning_effort"] in ("low", "medium"))

    def test_typed_complex_claim_uses_one_capped_request_through_the_provider(self):
        reply = json.dumps({"schema": "cie-plan-2", "plans": [raw(SAID, "source_statement", [
            q("Q1", "Did the Ministry of Water say the reservoir will cut shortages by 30% by 2030?",
              serves=["The Ministry of Water said"])], cid="typed")]})
        fake = FakeLLM(reply)
        with flag("llm"), mock.patch.dict(sys.modules, {"llm_client": fake}), no_network() as g:
            out = check_server._user_claim_plan(SAID)
            self.assertEqual(g.attempts, [])
        self.assertEqual(len(fake.requests), 1)
        req = fake.requests[0]
        tier = ci.signals(SAID)["tier"]
        self.assertEqual(req["reasoning_effort"], ci.BUDGET[tier][0])
        self.assertEqual(req["max_completion_tokens"], 600 + ci.BUDGET[tier][1])
        self.assertEqual(req["response_format"], {"type": "json_object"})
        self.assertEqual(json.loads(req["user"])["claims"][0], {"claim_id": "typed", "claim": SAID, "document": {"standalone": True}})   # typed text only
        self.assertIn(out["plan"]["status"], ("llm", "llm_repaired"))
        with flag(None):
            self.assertIsNone(check_server._user_claim_plan(SAID))

    def test_typed_path_failure_never_blocks_check(self):
        judge = Counting(_judge_supported)
        with tempfile.TemporaryDirectory() as tmp, flag("rules"), no_network(), \
                mock.patch.object(ci, "plan_claims", side_effect=RuntimeError("boom")):
            app = _app(Path(tmp), judge)
            view = _wait_job(app, app.start(SENTENCE)["id"])
        self.assertEqual(view["verdict"], "supported")
        self.assertEqual(view["verification_plan"]["status"], "failed")

    def test_article_path_off_unchanged_and_on_stored(self):
        text = f"Intro line.\n\n{SAID}\n\nClosing line."

        def extract(t, repair):
            return {"claims": [{"source_quote": SAID, "normalized_claim": SAID, "category": "checkable_fact",
                                "missing_context": []}]}
        seen = {}
        for name in ("off", "llm"):
            reply = json.dumps({"schema": "cie-plan-2", "plans": [raw(SAID, "source_statement", [
                q("Q1", "Did the Ministry of Water say the reservoir will cut shortages by 30% by 2030?",
                  serves=["The Ministry of Water said"])], cid="__CID__")]})
            sent = []

            def plan_fake(system, user, request, reply=reply, sent=sent):
                sent.append((system, user, request))
                cid = json.loads(user)["claims"][0]["claim_id"]
                return {"content": reply.replace("__CID__", cid), "finish_reason": "stop"}
            judge = Counting(_judge_supported)
            with tempfile.TemporaryDirectory() as tmp, flag(None if name == "off" else name), no_network() as g:
                app = _app(Path(tmp), judge, extract=extract)
                app.articles.plan_complete = plan_fake
                art = _wait_article(app, app.articles.start_extract(text)["id"])
                for _ in range(800):   # let the background save finish before the folder goes away
                    files = list((Path(tmp)).rglob(f"{art['id']}.json"))
                    if files and json.loads(files[0].read_text()).get("status") == art["status"]:
                        break
                    time.sleep(0.01)
                if name == "llm":
                    self.assertEqual(json.loads(files[0].read_text())["verification_plan"], art["verification_plan"])
                self.assertEqual(g.attempts, [])
            seen[name] = (art, sent)
        off, on = seen["off"][0], seen["llm"][0]
        self.assertNotIn("verification_plan", off)
        self.assertEqual(seen["off"][1], [])
        self.assertEqual([c["normalized_claim"] for c in off["candidates"]], [c["normalized_claim"] for c in on["candidates"]])
        vp = on["verification_plan"]
        self.assertEqual(len(seen["llm"][1]), 1)
        cid = on["candidates"][0]["id"]
        self.assertIn(vp["plans"][cid]["status"], ("llm", "llm_repaired"))
        sent_claim = json.loads(seen["llm"][1][0][1])["claims"][0]
        self.assertEqual(sent_claim["passages"][-1]["text"], SAID)                       # only the quote's paragraph(s)
        self.assertNotIn("Closing line.", json.dumps(sent_claim))


if __name__ == "__main__":
    unittest.main()
