"""Claim Intelligence Engine (experimental, FACTTHREAD_CLAIM_INTELLIGENCE, default off): LLM-first planning with
deterministic guardrails. Every claim and model reply here is synthetic; no model, network, search or ledger is used.
Passing says the guard, the fallbacks and the product wiring behave as designed, not how well a model plans."""

from __future__ import annotations

import copy
import hashlib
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
        self.assertIn("Q2:ungrounded_number:['3.5']", out["guard"]["dropped"])
        self.assertEqual((out["status"], out["guard"]["fallback"]), ("llm_repaired", "field"))


QID_RE = re.compile(r"\b[QR]\d+\b")
DOC = {"title": "Synthetic report on city services", "publisher": "Example Daily", "date": "2026-01-02",
       "url": "https://example.com/synthetic-report"}


def ditem(claim, passages=None, document=None):
    return {"claim_id": "c1", "claim": claim, "document": document or DOC, "passages": passages or []}


class UnifiedTargetTests(unittest.TestCase):
    """Requirement 1: one stable primary target T0; questions/judgment reference it; optional targets never decide."""

    def test_targets_and_references(self):
        out = check(raw(SAID, "source_statement", [
            q("Q1", "Did the Ministry of Water say the reservoir will cut shortages by 30% by 2030?", serves=["The Ministry of Water said"]),
            q("Q2", "Do hydrology models project a 30% cut by 2030?", role="further")],
            further=[{"object": "whether the projection is realistic", "question_ids": ["Q2"], "judgment": "x"}]), item(SAID))
        t = {x["id"]: x for x in out["targets"]}
        self.assertEqual((t["T0"]["role"], t["T0"]["affects_verdict"], t["T0"]["question_ids"]), ("primary", True, ["Q1"]))
        self.assertEqual((t["T1"]["role"], t["T1"]["affects_verdict"], t["T1"]["question_ids"]), ("optional", False, ["Q2"]))
        qs = {x["id"]: x for x in out["questions"]}
        self.assertEqual((qs["Q1"]["target_id"], qs["Q1"]["affects_verdict"]), ("T0", True))
        self.assertEqual((qs["Q2"]["target_id"], qs["Q2"]["affects_verdict"]), ("T1", False))
        self.assertEqual(out["primary"]["target_id"], "T0")

    def test_judgment_naming_optional_question_is_replaced_by_baseline(self):
        out = check(raw(SAID, "source_statement", [
            q("Q1", "Did the Ministry of Water say the reservoir will cut shortages by 30% by 2030?", serves=["The Ministry of Water said"]),
            q("Q2", "Do hydrology models project a 30% cut?", role="further")],
            judgment={"supported_if": "Q1 and Q2 yes", "refuted_if": "Q2 no", "insufficient_evidence_if": "none"}), item(SAID))
        self.assertTrue(any(r.startswith("judgment_replaced_by_baseline(references_non_T0") for r in out["guard"]["repairs"]))
        self.assertEqual(set(QID_RE.findall(json.dumps(out["primary"]["judgment"]))), {"Q1"})
        self.assertEqual(out["guard"]["outcome"], "partial_fallback")

    def test_no_semantic_moves(self):
        # a primary question about the content of an attributed statement is NOT moved; it is flagged
        out = check(raw(SAID, "source_statement", [
            q("Q1", "Did the Ministry of Water say the reservoir will cut shortages by 30% by 2030?", serves=["The Ministry of Water said"]),
            q("Q2", "Will the reservoir cut shortages by 30% by 2030?")]), item(SAID))
        self.assertEqual(next(x for x in out["questions"] if x["id"] == "Q2")["role"], "primary")
        self.assertFalse(any(x.get("origin") in ("rule", "rule_augment") for x in out["questions"]))

    def test_no_statement_verb_whitelist(self):
        # t197u: statement questions phrased with report/conclude/show (or none of the listed verbs) keep the model plan
        for text in ("Did the Ministry of Water report that the reservoir will cut shortages by 30% by 2030?",
                     "Did the Ministry of Water conclude that shortages fall by 30% by 2030?",
                     "Will the reservoir cut shortages by 30% by 2030?"):
            out = check(raw(SAID, "source_statement", [q("Q1", text, serves=["The Ministry of Water said"])]), item(SAID))
            self.assertNotEqual(out["guard"]["outcome"], "baseline_fallback", text)
            self.assertEqual(out["questions"][0]["question"], text)
            self.assertFalse(any("content_not_statement" in r for r in out["warnings"]))

    def test_object_type_differing_from_claim_wording_is_a_material_issue_not_a_fallback(self):
        claim = "Studies show that coastal towns lose more beach area than inland lakes do."
        out = check(raw(claim, "world_fact", [q("Q1", "Do coastal towns lose more beach area than inland lakes?")]), item(claim))
        self.assertNotEqual(out["guard"]["outcome"], "baseline_fallback")
        self.assertEqual(out["primary"]["object_type"], "world_fact")          # model plan kept, not relabelled
        self.assertIn("object_type_differs_from_claim_wording", [u["code"] for u in out["unresolved_issues"]])
        self.assertEqual(out["verdict_gate"]["state"], "requires_resolution")

    def test_inferred_attribution_is_visible_and_gates_the_verdict(self):
        claim = "Unemployment among adult women was 3.6 percent in October."
        out = check(raw(claim, "source_statement", [q("Q1", "Did the Labor Office report 3.6 percent for adult women in October?",
                                                       serves=["3.6 percent"])], speaker="Labor Office"),
                    item(claim, passages=[{"id": "P1", "text": "The Labor Office released its monthly report."}]))
        u = {x["code"]: x for x in out["unresolved_issues"]}
        self.assertTrue(u["attribution_not_in_claim_text"]["material"])
        self.assertEqual(out["verdict_gate"]["blocking"], ["attribution_not_in_claim_text"])
        self.assertEqual(out["verdict_gate"]["semantic_review"], "not_performed_by_guard")

    def test_original_claim_is_application_data(self):
        model_copy = SIMPLE.rstrip(".") + "!”"
        out = check(raw(model_copy, "world_fact", [q("Q1", "When did the Harbor Bridge open?", serves=["opened in 1932"])]), item(SIMPLE))
        self.assertNotEqual(out["guard"]["outcome"], "baseline_fallback")
        self.assertEqual((out["original_claim"], out["original_claim_source"]), (SIMPLE, "application_input"))
        self.assertEqual(out["original_claim_sha256"], hashlib.sha256(SIMPLE.encode()).hexdigest())
        u = {x["code"]: x for x in out["unresolved_issues"]}
        self.assertFalse(u["model_claim_copy_differs"]["material"])            # punctuation only
        other = check(raw("Something else.", "world_fact", [q("Q1", "When did the Harbor Bridge open?", serves=["opened in 1932"])]), item(SIMPLE))
        self.assertEqual(other["original_claim"], SIMPLE)
        self.assertEqual(other["verdict_gate"]["state"], "requires_resolution")

    def test_structural_violations_still_fall_back(self):
        self.assertEqual(check(raw(SIMPLE, "not_a_type", [q("Q1", "x?")]), item(SIMPLE))["guard"]["reason"], "primary_target_missing")
        self.assertEqual(check(raw(SIMPLE, "world_fact", []), item(SIMPLE))["guard"]["reason"], "no_questions")
        bad = raw(SIMPLE, "world_fact", [q("Q1", "When did the Harbor Bridge open?")]); bad["claim_id"] = "other"
        self.assertEqual(check(bad, item(SIMPLE))["guard"]["reason"], "claim_id_mismatch")


class GroundingAndIntegrityTests(unittest.TestCase):
    """Requirement 2: deterministic code checks grounding, ids, graph and budget; doubts are risks."""

    def test_forward_dependency_allowed_cycle_edge_removed(self):
        claim = "The new rail line cut average commute times by 12 minutes compared with the old bus route in 2025."
        qs = [q("Q1", "What average commute time was recorded on the rail line in 2025?", serves=["The new rail line"]),
              q("Q2", "What is the difference between the two averages?", deps=["Q3"], serves=["cut average commute times by 12 minutes"]),
              q("Q3", "What average commute time was recorded on the old bus route?", serves=["compared with the old bus route"])]
        out = check(raw(claim, "world_fact", qs), item(claim))
        self.assertEqual(out["guard"]["outcome"], "raw_accepted")
        self.assertLess(out["order"].index("Q3"), out["order"].index("Q2"))
        cyc = copy.deepcopy(qs); cyc[2]["depends_on"] = ["Q2"]
        out = check(raw(claim, "world_fact", cyc), item(claim))
        deps = {x["id"]: x["depends_on"] for x in out["questions"]}
        self.assertFalse("Q3" in deps["Q2"] and "Q2" in deps["Q3"])

    def test_verdict_keys_limited(self):
        j = {"supported_if": "Q1 yes", "refuted_if": "Q1 no", "insufficient_evidence_if": "no record", "partially_supported_if": "x"}
        out = check(raw(SIMPLE, "world_fact", [q("Q1", "When did the Harbor Bridge open?", serves=["opened in 1932"])], judgment=j), item(SIMPLE))
        self.assertEqual(set(out["primary"]["judgment"]), {"supported_if", "refuted_if", "insufficient_evidence_if"})

    def test_outcome_labels(self):
        clean = check(raw(SIMPLE, "world_fact", [q("Q1", "When did the Harbor Bridge open?", serves=["opened in 1932"])]), item(SIMPLE))
        self.assertEqual(clean["guard"]["outcome"], "raw_accepted")
        spans = check(raw(SIMPLE, "world_fact", [q("Q1", "When did the Harbor Bridge open?", serves=["Harbor Bridge … 1932"])]), item(SIMPLE))
        self.assertEqual(spans["guard"]["outcome"], "repaired")

    def test_output_is_retrieval_ready(self):
        out = check(raw(SAID, "source_statement", [q("Q1", "Did the Ministry of Water say this?", serves=["The Ministry of Water said"])]), item(SAID))
        self.assertEqual(out["schema"], ci.PLAN_SCHEMA)
        for x in out["questions"]:
            self.assertIn("must_match", x["retrieval"])
            self.assertIn("target_id", x)


class SourceIdentityTests(unittest.TestCase):
    """Requirement 3: input source by identity (passage ids, the document's title/URL, the protocol's 'the article'),
    not by genre words."""

    def test_genre_words_alone_do_not_make_input_source(self):
        claim = 'The bank said the outage was caused by "a configuration error."'
        out = check(raw(claim, "source_statement", [q("Q1", "Did the bank say the outage was caused by a configuration error?",
                                                       serves=["The bank said"], primary=("the bank's press release or statement",))]), ditem(claim))
        self.assertEqual(out["questions"][0]["evidence"]["primary"], ["the bank's press release or statement"])
        self.assertEqual(out["questions"][0]["evidence"]["input_source"], [])

    def test_identity_references_are_input_source(self):
        claim = 'The bank said the outage was caused by "a configuration error."'
        pas = [{"id": "P3", "text": 'The bank said the outage was caused by "a configuration error."'}]
        out = check(raw(claim, "source_statement", [
            q("Q1", "Did the bank say the outage was caused by a configuration error?", serves=["The bank said"],
              primary=("passage P3", "https://example.com/synthetic-report", "the bank's own statement")),
            q("Q2", "Does passage P3 contain the quoted words?")]), ditem(claim, pas))
        q1 = next(x for x in out["questions"] if x["id"] == "Q1")
        self.assertEqual(q1["evidence"]["primary"], ["the bank's own statement"])
        self.assertEqual(len(q1["evidence"]["input_source"]), 2)
        q2 = next(x for x in out["questions"] if x["id"] == "Q2")
        self.assertEqual((q2["role"], q2["purpose"], q2["affects_verdict"]), ("context", "input_fidelity", False))

    def test_publisher_name_only_is_a_risk_not_a_role(self):
        claim = "Researchers found that 12 of 40 sampled wells exceeded the nitrate limit."
        out = check(raw(claim, "research_finding", [q("Q1", "What did researchers report for the 40 sampled wells?",
                                                      serves=["12 of 40 sampled wells"], primary=("Example Daily coverage",))]), ditem(claim))
        self.assertEqual(out["questions"][0]["evidence"]["primary"], ["Example Daily coverage"])
        self.assertTrue(any("evidence_names_input_publisher" in r for r in out["guard"]["risks"]))

    def test_judgment_resting_on_input_is_replaced(self):
        claim = 'The bank said the outage was caused by "a configuration error."'
        out = check(raw(claim, "source_statement", [q("Q1", "Did the bank say this?", serves=["The bank said"])],
                        judgment={"supported_if": "Q1 confirms wording matching the passage", "refuted_if": "the article does not contain it",
                                  "insufficient_evidence_if": "no record"}), ditem(claim))
        self.assertIn("judgment_replaced_by_baseline(verdict_rests_on_input_document)", out["guard"]["repairs"])

    def test_publishers_own_statement_is_direct_source(self):
        claim = "The County Water Office said the reservoir is 80% full."
        doc = {"title": "Reservoir update", "publisher": "County Water Office"}
        out = check(raw(claim, "source_statement", [q("Q1", "Did the County Water Office say the reservoir is 80% full?",
                                                      serves=["The County Water Office said"])]), ditem(claim, document=doc))
        self.assertEqual(out["input_source"]["role"], "direct_source_of_statement")
        self.assertIn("independent proof of the world facts it describes", out["input_source"]["never_used_for"])


class SpeakerTests(unittest.TestCase):
    QUOTED = "\u201cThis new survey shows that most riders prefer the night bus and demands a review,\u201d the mayor said."
    UNCLOSED = "\u201cThis new survey shows that most riders prefer the night bus and demands a review."

    def test_cue_inside_quote_is_not_attribution_and_full_name_kept(self):
        self.assertIsNone(ci.signals(self.UNCLOSED)["attribution"])
        self.assertEqual(ci.signals(self.QUOTED)["attribution"]["speaker"].lower(), "the mayor")
        c = "Payrolls rose by 9,000 in May, the Regional Office of Labor Statistics reported today."
        self.assertEqual(ci.signals(c)["attribution"]["speaker"], "Regional Office of Labor Statistics")

    def test_baseline_never_invents_a_speaker(self):
        plan = ci.rule_plan(item(self.UNCLOSED), status="baseline_fallback")
        self.assertTrue(plan["questions"][0]["question"].startswith("Who made this statement"))
        self.assertEqual(plan["primary"]["speaker_basis"], "unresolved")
        self.assertEqual(len(plan["questions"]), 1)

    def test_context_grounded_speaker_kept_ungrounded_left_unresolved(self):
        pas = [{"id": "P1", "text": "Mayor Dana Ortiz spoke at the depot."}]
        ok = check(raw(self.UNCLOSED, "quotation", [q("Q1", "Did Mayor Dana Ortiz say these words?")], speaker="Mayor Dana Ortiz"),
                   item(self.UNCLOSED, passages=pas))
        self.assertEqual((ok["primary"]["speaker"], ok["primary"]["speaker_basis"]), ("Mayor Dana Ortiz", "context"))
        no = check(raw(self.UNCLOSED, "quotation", [q("Q1", "Did the speaker say these words?")], speaker="Governor Lee Park"),
                   item(self.UNCLOSED, passages=pas))
        self.assertEqual(no["primary"]["speaker_basis"], "unresolved")
        self.assertIn("speaker_model_speaker_not_grounded", [u["code"] for u in no["unresolved_issues"]])

    def test_judgment_naming_a_speaker_outside_the_target_is_kept_and_flagged(self):
        out = check(raw(self.UNCLOSED, "quotation", [q("Q1", "Did the speaker say these words?")], speaker="quoted speaker",
                        judgment={"supported_if": "Q1 identifies Governor Lee Park and the words", "refuted_if": "Q1 no",
                                  "insufficient_evidence_if": "no record"}), item(self.UNCLOSED))
        self.assertIn("judgment_names_person_not_in_target", [u["code"] for u in out["unresolved_issues"]])
        self.assertIn("Park", json.dumps(out["primary"]["judgment"]))            # not rewritten
        self.assertEqual(out["verdict_gate"]["state"], "requires_resolution")


class ImplicitRelationTests(unittest.TestCase):
    """Requirement 4: lexical cues are unresolved hints; nothing is marked covered; nothing is auto-added."""

    def test_hints_are_unresolved_and_nothing_added(self):
        claim = "No clear association was found between coffee intake and heart disease overall."
        out = check(raw(claim, "research_finding", [q("Q1", "What overall association and subgroup results did the study report?",
                                                      serves=["heart disease overall"])]), item(claim))
        self.assertEqual({r["status"] for r in out["implicit_relations"]}, {"unresolved"})
        self.assertEqual([x["id"] for x in out["questions"]], ["Q1"])

    def test_total_is_not_overall_vs_subgroup(self):
        self.assertFalse(ci.signals("Total employment rose by 165,000 in October.")["patterns"]["overall_vs_subgroup"])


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
            self.assertEqual(out["plans"]["c1"]["status"], "baseline_fallback")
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
