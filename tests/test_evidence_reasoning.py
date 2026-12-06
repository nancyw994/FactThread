"""Experimental evidence intelligence path (FACTTHREAD_EVIDENCE_REASONING / FACTTHREAD_EVIDENCE_UNITS, default off).
Claims, pages, searches and judge replies here are synthetic fixtures built through the real judge path; no model,
network, search or ledger is used. Passing shows wiring, gate and loop behaviour, not judge or retrieval quality."""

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
OTHER = "Hubble Space Telescope history and science operations overview." + FILL


def doc(sid, url, body, prov="cached_page"):
    return {"source_id": sid, "url": url, "title": sid, "provenance": prov, "body": body}


def two_sources():
    return [doc("src_nasa", "https://www.nasa.gov/hubble-history", SENT + FILL),
            doc("src_ap", "https://apnews.com/article/hubble-launch", FILL + " " + SENT)]


def item(claim=CLAIM):
    return {"claim_id": "x1", "claim": claim, "document": None}


def call(claim, corpus, verdict="supported", *, which=None, units=None, it=None):
    """One synthetic recorded call: the prompt the existing judge sends for this packet + a fixture reply."""
    rd = er.read_evidence(claim, corpus, it or item(claim), er._policy())
    ids = [s["evidence_id"] for s in rd["spans"] if which is None or s["source_id"] in which]
    body = {"verdict": verdict, "attribution_check": "not_applicable", "content_check": verdict, "explanation": "fixture",
            "evidence_ids": ids, "limitations": []}
    if units is not None:
        body["verification_units"] = units(ids) if callable(units) else units
    raw = json.dumps(body)
    seen = {}

    def capture(system, user):
        seen.update(system=system, user=user)
        return raw

    evidence_ids.judge_with_ids(er._row(str((it or item(claim))["claim_id"]), claim, rd), dict(rd["bodies"]), complete=capture, pages=rd["page_meta"])
    return {"system": seen["system"], "user": seen["user"], "reply": raw}, rd


def recorded(claim, *calls):
    return {"claim": claim, "calls": list(calls), "source": "fixture"}


class DefaultOff(NoNetworkTestCase):
    def test_default_off_and_run_refuses(self):
        self.assertEqual(er.mode({}), "off")
        self.assertEqual(er.mode({er.ENV: "on"}), "off")
        with self.assertRaises(RuntimeError):
            er.run(item(), None, two_sources(), env={})

    def test_units_prompt_extension_is_off_by_default(self):
        base = evidence_ids.system_prompt(env={})
        self.assertNotIn("verification_units", base)
        self.assertNotIn("Verification units", base)
        on = evidence_ids.system_prompt(env={evidence_ids.UNITS_ENV: "1"})
        self.assertIn("verification_units", on)
        self.assertIn("attribution unit", on)
        self.assertEqual(on.replace("\n" + evidence_ids.UNITS_RULES + "\n", "").count("Return only JSON"), 1)


class SemanticAndSources(NoNetworkTestCase):
    def test_replayed_support_two_independent_sources_settles(self):
        c, _ = call(CLAIM, two_sources())
        r = er.run(item(), ci.rule_plan(item()), two_sources(), recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertEqual(r["adjudication"]["label"], "supported", r["adjudication"])
        self.assertEqual(r["investigation"]["stop"], "settled")
        self.assertEqual(r["accounting"]["initial_judge_calls"], 1)
        self.assertEqual(r["source_assessment"]["underlying_fact_proposition"], "sufficient")
        self.assertEqual(list(self.net.attempts), [])

    def test_domain_tier_does_not_veto_a_direct_contradiction(self):
        claim = "The Hubble Space Telescope was launched on April 24, 1991."
        corpus = [doc("src_w", "https://en.wikipedia.org/wiki/Hubble", SENT + FILL)]
        c, _ = call(claim, corpus, "refuted")
        r = er.run(item(claim), None, corpus, recorded_judge=recorded(claim, c), env=ON)
        src = r["source_assessment"]
        self.assertEqual(src["sources"][0]["authority"], "secondary")
        self.assertEqual(src["sources"][0]["directness"], "direct")
        self.assertEqual(r["adjudication"]["label"], "refuted", r["adjudication"])

    def test_single_secondary_support_is_not_sufficient_and_triggers_investigation(self):
        corpus = [doc("src_w", "https://en.wikipedia.org/wiki/Hubble", SENT + FILL)]
        c, _ = call(CLAIM, corpus)
        r = er.run(item(), None, corpus, recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertEqual(r["source_assessment"]["underlying_fact_proposition"], "insufficient")
        self.assertEqual(r["adjudication"]["label"], "insufficient_evidence")
        self.assertIn("decisive_but_evidence_not_sufficient", r["investigation"]["rounds"][0]["gaps"])
        self.assertEqual(r["investigation"]["stop"], "search_unavailable")   # nothing recorded -> no live search

    def test_original_document_settles_attribution_not_the_underlying_fact(self):
        claim = "NASA said the Hubble Space Telescope was launched on April 24, 1990."
        it = {"claim_id": "x1", "claim": claim, "document": {"url": "https://www.nasa.gov/hubble-history"}}
        corpus = [doc("src_in", "https://www.nasa.gov/hubble-history", SENT + FILL, prov="input_document")]
        plan = ci.rule_plan(it)
        plan["primary"] = dict(plan["primary"], object_type="source_statement")
        c, _ = call(claim, corpus, it=it)
        r = er.run(it, plan, corpus, recorded_judge=recorded(claim, c), env=ON)
        src = r["source_assessment"]
        self.assertEqual(src["claim_kind"], "attribution")
        self.assertEqual(src["sources"][0]["authority"], "original_source")
        self.assertFalse(src["sources"][0]["independent"])
        self.assertEqual(src["attribution_proposition"], "sufficient")
        self.assertEqual(src["underlying_fact_proposition"], "insufficient")
        self.assertEqual(r["adjudication"]["label"], "supported")

    def test_input_document_alone_does_not_establish_a_fact_claim(self):
        corpus = [doc("src_in", "https://www.nasa.gov/hubble-history", SENT + FILL, prov="input_document")]
        c, _ = call(CLAIM, corpus)
        r = er.run(item(), None, corpus, recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertEqual(r["source_assessment"]["claim_kind"], "fact")
        self.assertEqual(r["adjudication"]["label"], "insufficient_evidence")

    def test_no_recorded_output_means_no_semantic_judgment(self):
        r = er.run(item(), None, two_sources(), recorded_assessment={"label": "supported"}, env=ON)
        self.assertEqual(r["semantic"]["status"], "not_available")
        self.assertTrue(r["adjudication"]["withheld"])

    def test_prompt_mismatch_is_not_used(self):
        c, _ = call(CLAIM, two_sources())
        c["user"] += " "
        r = er.run(item(), None, two_sources(), recorded_assessment={"label": "supported"}, recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertEqual(r["semantic"]["status"], "not_available")
        self.assertTrue(r["adjudication"]["withheld"])


class Units(NoNetworkTestCase):
    def test_valid_units_give_per_unit_mapping(self):
        units = lambda ids: [{"id": "U1", "text": "Hubble was launched", "material": True, "relation": "supported", "evidence_ids": ids[:1]},
                             {"id": "U2", "text": "on April 24, 1990", "material": True, "relation": "supported", "evidence_ids": ids}]
        c, _ = call(CLAIM, two_sources(), units=units)
        r = er.run(item(), None, two_sources(), recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertEqual(r["semantic"]["units"]["status"], "valid")
        self.assertEqual(r["mapping"]["granularity"], "judge_units")
        self.assertEqual(r["mapping"]["original_claim"], CLAIM)
        self.assertEqual({s["id"] for s in r["mapping"]["subclaims"]}, {"U1", "U2"})
        self.assertEqual(r["adjudication"]["label"], "supported")

    def test_unverified_material_unit_contradicts_supported_verdict(self):
        units = lambda ids: [{"id": "U1", "text": "Hubble was launched", "relation": "supported", "evidence_ids": ids},
                             {"id": "U2", "text": "aboard Atlantis", "relation": "unverified", "evidence_ids": []}]
        c, _ = call(CLAIM, two_sources(), units=units)
        r = er.run(item(), None, two_sources(), recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertEqual(r["semantic"]["units"]["status"], "invalid")
        self.assertTrue(r["adjudication"]["withheld"])

    def test_unit_citing_unknown_evidence_is_invalid(self):
        units = [{"id": "U1", "text": "Hubble was launched", "relation": "supported", "evidence_ids": ["ev_0000000000000000"]}]
        c, _ = call(CLAIM, two_sources(), units=units)
        r = er.run(item(), None, two_sources(), recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertEqual(r["semantic"]["units"]["status"], "invalid")
        self.assertEqual(r["adjudication"]["label"], "insufficient_evidence")

    def test_reply_without_units_is_reported_absent_not_derived(self):
        c, _ = call(CLAIM, two_sources())
        r = er.run(item(), None, two_sources(), recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertEqual(r["semantic"]["units"]["status"], "absent")
        self.assertEqual(r["mapping"]["granularity"], "whole_claim")


class Investigation(NoNetworkTestCase):
    def _setup(self):
        start = [doc("src_blog", "https://example-blog.net/hubble", OTHER)]
        new = doc("src_nasa", "https://www.nasa.gov/hubble-history", SENT + FILL)
        c1, rd0 = call(CLAIM, start, "insufficient_evidence")
        sem0 = er.semantic_judgment("x1", CLAIM, rd0, er.RecordedJudge(recorded(CLAIM, c1)))
        qs = er.investigation_queries(CLAIM, None, sem0, rd0, er.search_evidence.build_queries(CLAIM))
        return start, new, c1, qs

    def test_loop_reaches_follow_up_judge_and_settles(self):
        start, new, c1, qs = self._setup()
        self.assertTrue(qs)
        c2, _ = call(CLAIM, start + [dict(new, provenance="investigation")])
        r = er.run(item(), None, start, recorded_judge=recorded(CLAIM, c1, c2),
                   recorded_searches={qs[0]: [{"url": new["url"], "title": "NASA"}]}, cached_pages=[new], env=ON)
        inv = r["investigation"]
        self.assertEqual(inv["stop"], "settled", inv)
        self.assertEqual(inv["rounds"][0]["new_urls"], [new["url"]])
        self.assertEqual(r["adjudication"]["label"], "supported")
        self.assertEqual((r["accounting"]["initial_judge_calls"], r["accounting"]["followup_reasoning_calls"]), (1, 1))
        self.assertLessEqual(inv["used"]["search_requests"], inv["budgets"]["max_search_requests"])

    def test_no_recorded_follow_up_reply_stops_without_inventing(self):
        start, new, c1, qs = self._setup()
        r = er.run(item(), None, start, recorded_judge=recorded(CLAIM, c1),
                   recorded_searches={qs[0]: [{"url": new["url"]}]}, cached_pages=[new], env=ON)
        self.assertEqual(r["investigation"]["stop"], "judge_unavailable")
        self.assertEqual(r["adjudication"]["label"], "insufficient_evidence")
        self.assertEqual(r["accounting"]["followup_reasoning_calls"], 0)

    def test_uncached_page_stops_unreadable(self):
        start, new, c1, qs = self._setup()
        r = er.run(item(), None, start, recorded_judge=recorded(CLAIM, c1),
                   recorded_searches={qs[0]: [{"url": new["url"]}]}, cached_pages=[], env=ON)
        self.assertEqual(r["investigation"]["stop"], "pages_unreadable")

    def test_round_budget_is_enforced(self):
        start, new, c1, qs = self._setup()
        r = er.run(item(), None, start, recorded_judge=recorded(CLAIM, c1), max_rounds=0, env=ON)
        self.assertEqual(r["investigation"]["stop"], "max_rounds")
        self.assertEqual(r["investigation"]["used"]["search_requests"], 0)

    def test_optional_targets_never_generate_queries(self):
        it = item()
        plan = copy.deepcopy(ci.rule_plan(it))
        plan["questions"].append({"id": "Q9", "target_id": "T9", "role": "optional", "affects_verdict": False, "origin": "llm",
                                  "question": "Which shuttle carried Hubble into orbit?", "evidence": {"primary": ["NASA"]}})
        r = er.run(it, plan, [doc("src_blog", "https://example-blog.net/hubble", OTHER)], env=ON)
        qs = [q for st in r["investigation"]["rounds"] for q in st.get("queries") or []]
        self.assertFalse(any("shuttle" in q.lower() for q in qs), qs)


class Gate(NoNetworkTestCase):
    def test_plan_with_different_claim_is_ignored(self):
        r = er.run(item(), ci.rule_plan(item("Hubble was launched in 1991.")), two_sources(), env=ON)
        self.assertIn("plan_ignored: its original_claim is not the application claim", r["notes"])
        self.assertEqual(r["original_claim"], CLAIM)

    def test_material_issue_withholds_decisive_label(self):
        it = item()
        p = copy.deepcopy(ci.rule_plan(it))
        p["unresolved_issues"] = [{"code": "scope_narrowed", "material": True}]
        c, _ = call(CLAIM, two_sources())
        r = er.run(it, p, two_sources(), recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertEqual(r["adjudication"]["label"], "insufficient_evidence")
        self.assertTrue(any("material_plan_issues" in x for x in r["adjudication"]["gate_reasons"]))

    def test_no_known_blocker_does_not_establish_correctness(self):
        p = ci.rule_plan(item())
        p["verdict_gate"] = {"state": "no_known_blocker", "blocking": [], "semantic_review": "not_performed_by_guard"}
        self.assertNotEqual(er.run(item(), p, two_sources(), env=ON)["adjudication"]["label"], "supported")

    def test_existing_adjudication_disagreeing_withholds(self):
        c, _ = call(CLAIM, two_sources())
        r = er.run(item(), None, two_sources(), recorded_assessment={"label": "refuted"}, recorded_judge=recorded(CLAIM, c), env=ON)
        self.assertTrue(r["adjudication"]["withheld"])

    def test_apply_to_assessment_preserves_original(self):
        rec = {"label": "supported", "rule": "R4"}
        r = er.run(item(), None, two_sources(), recorded_assessment=rec, env=ON)
        out = er.apply_to_assessment(rec, r)
        self.assertEqual(rec, {"label": "supported", "rule": "R4"})
        self.assertEqual(out["label"], "insufficient_evidence")
        self.assertEqual(out["assessment_before_evidence_gate"], rec)


class Isolation(unittest.TestCase):
    def test_no_module_imports_the_experiment(self):
        pat = re.compile(r"\bimport\s+evidence_reasoning\b|\bfrom\s+evidence_reasoning\b")
        hits = [p.name for folder in ("pipeline", "web", "scripts") for p in (ROOT / folder).glob("*.py")
                if p.name not in ("evidence_reasoning.py", "integrated_verification.py", "integrated_verification_candidate.py", "replay_candidate.py") and pat.search(p.read_text(encoding="utf-8"))]
        self.assertEqual(hits, [])

    def test_no_fixed_rule_stance_or_tier_veto(self):
        text = (ROOT / "pipeline" / "evidence_reasoning.py").read_text(encoding="utf-8")
        self.assertNotIn("judge_one(", text)
        self.assertNotIn("can_support\"] and", text)
        self.assertNotIn("def sufficient(", text)

    def test_flags_absent_from_env_example(self):
        example = ROOT / ".env.example"
        if example.exists():
            text = example.read_text(encoding="utf-8")
            self.assertNotIn(er.ENV, text)
            self.assertNotIn(evidence_ids.UNITS_ENV, text)


if __name__ == "__main__":
    unittest.main()
