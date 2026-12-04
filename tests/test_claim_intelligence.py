"""Claim Intelligence Engine (experimental, FACTTHREAD_CLAIM_INTELLIGENCE, default off): LLM-first planning with
deterministic guardrails. Every claim and model reply here is synthetic; no model, network, search or ledger is used.
Passing says the guard, the fallbacks and the product wiring behave as designed, not how well a model plans."""

from __future__ import annotations

import copy
import json
import os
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
    def test_circular_question_dropped_and_article_demoted(self):
        it = item(STUDY)
        out = check(raw(STUDY, "research_finding", [
            q("Q1", "Does the article state that walkers had fewer falls?"),
            q("Q2", "What does the original study report for falls among daily walkers?",
              primary=("the article", "original paper results table"))]), it)
        self.assertNotIn("Q1", [x["id"] for x in out["questions"]])
        q2 = next(x for x in out["questions"] if x["id"] == "Q2")
        self.assertEqual(q2["evidence"]["primary"], ["original paper results table"])
        self.assertIn("the article", q2["evidence"]["input_source"])
        self.assertIn("Q1:circular_question", out["guard"]["dropped"])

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
        self.assertIn("judgment_replaced(uses_further:['Q2'])", out["guard"]["repairs"])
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
        self.assertEqual(out["status"], "llm")                          # forward reference is legal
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
