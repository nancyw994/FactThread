"""Verification-Oriented Claim Understanding (Arm C architecture, revised task), offline.

Every reply is synthetic and the article is made up; no model, network or ledger is used. Passing says the contract,
the code-derived classification and the existing deterministic checks behave as designed. It is NOT evidence of how
well a model would write fact units."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import articles  # noqa: E402
import claim_understanding as cu  # noqa: E402
import claim_understanding_exp as cux  # noqa: E402
import claim_understanding_verify as v  # noqa: E402
from network_guard import no_network  # noqa: E402
from test_claim_understanding_product_paths import FakeLLM  # noqa: E402

HISTORICAL_PROMPTS = {
    "claim_understanding_batched_exp1.md": "b63413b28ca0fc6e784823b3a5d0bbe7967d5b6ab2370124046061ff3f206b74",
    "claim_understanding_required_exp2.md": "b3296d9da02196f7a7eafa2ae63bed272e1b8a041c6b9b9e684dae1ed9a949be",
}
ALL_FLAGS = (cu.ENV, cu.SEMANTIC_ENV, cux.REQUIRED_ENV, cux.BATCHED_ENV, v.VERIFY_ENV)

S = [
    "Visits to the Fjord reserves have been counted since 2010.",
    "In dry years, visits fell by about 20%, and in drought years by roughly 35%.",
    "The increase was largest in July.",
    "Trail fees and the shuttle program had no measurable effect on crowding.",
    '"Fees cut crowding at first," said ranger Ola Dahl.',
    '"Shuttles did not."',
    "Rain cut the risk for hikers but left the risk for climbers largely intact.",
    "If the bridge closes, most visitors will use the ferry or the bus.",
    "Most visitors came by car, bus or bike.",
    "Officials said the new trail did not increase erosion.",
]
TEXT = " ".join(S)


def cand(i, cid, mc=None):
    q = S[i]
    a = TEXT.index(q)
    return {"id": cid, "source_quote": q, "source_ranges": [[a, a + len(q)]], "normalized_claim": q,
            "fact_type": "checkable_fact", "missing_context": mc or []}


CANDS = [cand(1, "c1"), cand(2, "c2", ["'The increase' has no stated subject"]), cand(3, "c3"),
         cand(5, "c4", ["quotation has no speaker"]), cand(6, "c5"), cand(7, "c6"), cand(8, "c7"), cand(9, "c8")]


def U(text, quotes, role="whole", asserted=True, refs=None):
    return {"text": text, "source_quotes": quotes, "role": role, "asserted": asserted, "context_refs": refs or []}


def E(cid, units, operator="single", context=None, kind="factual"):
    return {"id": cid, "context": context or [], "logical_operator": operator, "assertion_kind": kind, "fact_units": units}


SPEAKER = {"reference": "speaker of the quotation", "status": "resolved", "quote": "said ranger Ola Dahl",
           "resolved_to": "Ola Dahl"}


def run(entries, cands=None):
    cands = cands if cands is not None else CANDS
    payload = v.build_input(TEXT, cands)
    out = {"content": json.dumps({"schema": v.SCHEMA, "claims": entries}), "finish_reason": "stop", "content_source": "content"}
    return v.understand(TEXT, cands, payload, out)


def state(result, cid):
    return result["semantic_generation"]["coverage"][cid]


class SwitchAndPromptTests(unittest.TestCase):
    def test_switch_default_off_and_historical_prompts_unchanged(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in ALL_FLAGS:
                os.environ.pop(name, None)
            self.assertFalse(v.enabled())
        for name, want in HISTORICAL_PROMPTS.items():
            got = hashlib.sha256((ROOT / "config" / "prompts" / name).read_bytes()).hexdigest()
            self.assertEqual(got, want, name)
        self.assertNotEqual(v.PROMPT.name, "claim_understanding_batched_exp1.md")

    def test_prompt_offers_no_atomic_shortcut(self) -> None:
        text = v.prompt()
        self.assertNotIn('"logical_operator":"atomic"', text.replace(" ", ""))
        self.assertIn("fact_units is never empty", text)
        self.assertIn('There is no "atomic" answer', text)
        self.assertLess(text.index("STEP 1, CONTEXT"), text.index("STEP 2, VERIFIABLE FACT UNITS"))

    def test_provider_refuses_when_off_and_sends_one_request_when_on(self) -> None:
        fake = FakeLLM(json.dumps({"schema": v.SCHEMA, "claims": [E("c8", [U(S[9], [S[9]])])]}))
        with mock.patch.dict(sys.modules, {"llm_client": fake}), no_network() as guard:
            with mock.patch.dict(os.environ, {}, clear=False):
                for name in ALL_FLAGS:
                    os.environ.pop(name, None)
                with self.assertRaises(RuntimeError):
                    articles.provider_verification_understanding(TEXT, CANDS)
                self.assertEqual(fake.requests, [])
                os.environ[v.VERIFY_ENV] = "on"
                out = articles.provider_verification_understanding(TEXT, CANDS)
            self.assertEqual(guard.attempts, [])
        self.assertEqual(len(fake.requests), 1)
        req = fake.requests[0]
        self.assertEqual(req["instructions"], v.prompt())
        self.assertEqual(req["max_completion_tokens"], articles.EXTRACTION_MAX_COMPLETION_TOKENS)
        self.assertEqual(req["response_format"], articles.EXTRACTION_RESPONSE_FORMAT)
        self.assertEqual(state(out["understanding"], "c8")["state"], v.STATE_VALIDATED)
        self.assertEqual(out["understanding"]["semantic_generation"]["counts"][v.STATE_MISSING], 7)


class InputTests(unittest.TestCase):
    def test_missing_context_is_sent_and_claims_are_fixed(self) -> None:
        cands = copy.deepcopy(CANDS)
        frozen = copy.deepcopy(cands)
        payload = v.build_input(TEXT, cands)
        by_id = {c["id"]: c for c in payload["claims"]}
        self.assertEqual(by_id["c2"]["missing_context"], ["'The increase' has no stated subject"])
        self.assertEqual(by_id["c1"]["missing_context"], [])
        self.assertEqual(list(by_id["c2"]), ["id", "source_quote", "normalized_claim", "missing_context", "context_ids"])
        self.assertNotIn("source_ranges", json.dumps(payload["claims"]))
        # same passages and limits as the historical Arm C input
        base = cux.batched_input(TEXT, cands)
        self.assertEqual(payload["context"], base["context"])
        self.assertEqual(cands, frozen)


class ContractTests(unittest.TestCase):
    def test_atomic_shortcut_is_no_answer(self) -> None:
        r = run([{"id": "c8", "logical_operator": "atomic", "assertion_kind": "factual", "subclaims": []},
                 {"id": "c7", "logical_operator": "atomic", "fact_units": []}])
        gen = r["semantic_generation"]
        self.assertEqual(state(r, "c8")["state"], v.STATE_NO_UNITS)
        self.assertEqual(state(r, "c7")["state"], v.STATE_NO_UNITS)
        self.assertEqual(gen["generated"], 0)
        self.assertEqual(gen["structurally_validated"], 0)
        self.assertEqual(sorted(gen["problems"]["atomic_label_not_accepted"]), ["c7", "c8"])

    def test_single_fact_is_one_unit_and_code_derives_the_class(self) -> None:
        r = run([E("c7", [U(S[8], [S[8]])]), E("c8", [U(S[9], [S[9]])])])
        for cid in ("c7", "c8"):
            row = state(r, cid)
            self.assertEqual((row["state"], row["classification"], row["units_valid"]),
                             (v.STATE_VALIDATED, "single_fact", 1))
            self.assertEqual(row["semantic_quality"], "unverified")
        gen = r["semantic_generation"]
        self.assertEqual((gen["generated"], gen["structurally_validated"], gen["semantic_quality_unverified"]), (2, 2, 2))

    def test_numbers_bound_to_their_conditions(self) -> None:
        good = run([E("c1", [U("In dry years, visits fell by about 20%.", ["In dry years, visits fell by about 20%"], "conjunct"),
                             U("In drought years, visits fell by roughly 35%.", ["in drought years by roughly 35%"], "conjunct")], "and")])
        self.assertEqual((state(good, "c1")["state"], state(good, "c1")["classification"]), (v.STATE_VALIDATED, "multi_fact:and"))
        swapped = run([E("c1", [U("In dry years, visits fell by roughly 35%.", ["In dry years, visits fell by about 20%"], "conjunct"),
                                U("In drought years, visits fell by about 20%.", ["in drought years by roughly 35%"], "conjunct")], "and")])
        row = state(swapped, "c1")
        self.assertEqual(row["state"], v.STATE_FLAGGED)
        self.assertIn("number_not_in_unit_quote", row["review_flags"])

    def test_independent_interventions_split_keeps_the_shared_negation(self) -> None:
        r = run([E("c3", [U("Trail fees had no measurable effect on crowding.",
                            ["Trail fees", "had no measurable effect on crowding"], "conjunct"),
                          U("The shuttle program had no measurable effect on crowding.",
                            ["the shuttle program had no measurable effect on crowding"], "conjunct")], "and")])
        row = state(r, "c3")
        self.assertEqual(row["state"], v.STATE_VALIDATED)
        self.assertEqual(row["notes"], ["negation shared by split units; each unit keeps it"])
        dropped = run([E("c3", [U("Trail fees had a measurable effect on crowding.", ["Trail fees"], "conjunct"),
                                U("The shuttle program had no measurable effect on crowding.",
                                  ["the shuttle program had no measurable effect on crowding"], "conjunct")], "and")])
        self.assertEqual(state(dropped, "c3")["state"], v.STATE_FLAGGED)
        self.assertIn("negation_not_carried", state(dropped, "c3")["review_flags"])

    def test_context_reference_resolved_unresolved_and_unsupported(self) -> None:
        unresolved = run([{"id": "c2", "context": [{"reference": "The increase", "status": "unresolved",
                                                    "reason": "no increase is named nearby"}],
                           "unresolved": "subject of the increase not stated"}])
        row = state(unresolved, "c2")
        self.assertEqual(row["state"], v.STATE_UNRESOLVED_ONLY)
        self.assertEqual(row["unresolved_context"]["reported_by_model"], ["The increase"])
        guessed = run([E("c2", [U("Visits to the Fjord reserves increased most in July in Norway.", [S[2]])])])
        row = state(guessed, "c2")
        self.assertEqual(row["state"], v.STATE_FLAGGED)
        self.assertIn("unsupported_addition", row["warnings"])
        self.assertIn("extraction_missing_context_not_addressed", row["review_flags"])
        fake_resolution = run([E("c2", [U("Visits increased most in July.", [S[2]], refs=[0])], context=[
            {"reference": "The increase", "status": "resolved", "quote": "visits rose sharply", "resolved_to": "visits"}])])
        row = state(fake_resolution, "c2")
        self.assertEqual(row["context_reported"][0]["status"], "unresolved")       # never disguised as resolved
        self.assertNotEqual(row["state"], v.STATE_VALIDATED)

    def test_researcher_attribution(self) -> None:
        good = run([E("c4", [U('Ola Dahl said: "Shuttles did not."', ['"Shuttles did not."'], refs=[0])], context=[SPEAKER])])
        self.assertEqual(state(good, "c4")["state"], v.STATE_VALIDATED)
        wrong = run([E("c4", [U("Mayor Berg said shuttles did not.", [S[5]], refs=[0])], context=[
            {"reference": "speaker", "status": "resolved", "quote": "said Mayor Berg", "resolved_to": "Mayor Berg"}])])
        self.assertNotEqual(state(wrong, "c4")["state"], v.STATE_VALIDATED)
        dropped = run([E("c8", [U("The new trail did not increase erosion.", [S[9]])])])
        self.assertIn("attribution_dropped", state(dropped, "c8")["uncovered_facts"])
        self.assertNotEqual(state(dropped, "c8")["state"], v.STATE_VALIDATED)

    def test_comparison_condition_disjunction_and_quantifier(self) -> None:
        cmp_ = run([E("c5", [U("Rain cut the risk for hikers.", ["Rain cut the risk for hikers"], "comparison"),
                             U("Rain left the risk for climbers largely intact.",
                               ["left the risk for climbers largely intact"], "comparison")], "compare")])
        self.assertEqual(state(cmp_, "c5")["state"], v.STATE_VALIDATED)
        cond = run([E("c6", [U("The bridge closes.", ["If the bridge closes"], "condition", False),
                             U("Most visitors will use the ferry or the bus.",
                               ["most visitors will use the ferry or the bus"], "consequent", False)], "if", kind="prediction")])
        self.assertEqual(state(cond, "c6")["state"], v.STATE_VALIDATED)
        broken = run([E("c6", [U("The bridge closes.", ["If the bridge closes"], "conjunct"),
                               U("Visitors will use the ferry.", ["most visitors will use the ferry or the bus"], "conjunct")], "and")])
        row = state(broken, "c6")
        self.assertEqual(row["state"], v.STATE_FLAGGED)
        self.assertIn("disjunction_split_as_conjunction", row["review_flags"])
        self.assertIn("quantifier_dropped", row["uncovered_facts"])

    def test_over_splitting_a_list_under_one_quantifier_is_flagged(self) -> None:
        r = run([E("c7", [U("Most visitors came by car.", ["Most visitors came by car"], "conjunct"),
                          U("Most visitors came by bus.", ["bus"], "conjunct"),
                          U("Most visitors came by bike.", ["bike"], "conjunct")], "and")])
        self.assertIn("disjunction_split_as_conjunction", state(r, "c7")["review_flags"])

    def test_known_false_negative_dropped_hedge_word(self) -> None:
        # "largely" is not in the deterministic qualifier lists: dropping it is NOT caught (documented false negative)
        r = run([E("c5", [U("Rain cut the risk for hikers.", ["Rain cut the risk for hikers"], "comparison"),
                          U("Rain left the risk for climbers intact.", ["left the risk for climbers largely intact"],
                            "comparison")], "compare")])
        self.assertEqual(state(r, "c5")["state"], v.STATE_VALIDATED)

    def test_unknown_altering_and_missing_entries(self) -> None:
        cands = copy.deepcopy(CANDS)
        frozen = copy.deepcopy(cands)
        r = run([dict(E("c8", [U(S[9], [S[9]])]), normalized_claim="changed"), E("c99", [U(S[9], [S[9]])]),
                 {"id": "c7", "not_processed": "list scope unclear"}], cands)
        self.assertEqual(cands, frozen)
        gen = r["semantic_generation"]
        self.assertEqual(gen["problems"]["unknown_ids"], ["c99"])
        self.assertEqual(gen["problems"]["alteration_attempts"], [{"id": "c8", "fields": ["normalized_claim"]}])
        self.assertEqual(state(r, "c7")["state"], v.STATE_NOT_PROCESSED)
        self.assertEqual(gen["counts"][v.STATE_MISSING], 6)
        self.assertEqual(gen["status"], "partial")

    def test_truncated_reply_uses_nothing(self) -> None:
        payload = v.build_input(TEXT, CANDS)
        out = {"content": json.dumps({"schema": v.SCHEMA, "claims": [E("c8", [U(S[9], [S[9]])])]}),
               "finish_reason": "length", "content_source": "content"}
        r = v.understand(TEXT, CANDS, payload, out)
        self.assertEqual(r["semantic_generation"]["status"], "truncated")
        self.assertEqual(r["semantic_generation"]["generated"], 0)
        self.assertEqual(r["status"], "ok")              # deterministic analysis still produced

    def test_historical_exp1_reply_does_not_parse_as_the_new_contract(self) -> None:
        payload = v.build_input(TEXT, CANDS)
        old = {"content": json.dumps({"schema": cux.BATCHED_SCHEMA, "claims": [
            {"id": "c8", "logical_operator": "atomic", "assertion_kind": "factual", "subclaims": []}]}),
               "finish_reason": "stop", "content_source": "content"}
        r = v.understand(TEXT, CANDS, payload, old)
        self.assertEqual(r["semantic_generation"]["status"], "malformed")
        self.assertEqual(r["semantic_generation"]["generated"], 0)


class ContextResolvedLabelTests(unittest.TestCase):
    def test_words_restored_from_the_parent_claim_are_not_context_resolution(self) -> None:
        q = S[1]
        sem = {"schema": cu.SEMANTIC_SCHEMA, "claims": [{"candidate_id": "c1", "logical_operator": "and", "subclaims": [
            {"text": "In dry years, visits fell by about 20%.", "source_quotes": ["In dry years, visits fell by about 20%"],
             "role": "conjunct", "asserted": True},
            {"text": "In drought years, visits fell by roughly 35%.", "source_quotes": ["in drought years by roughly 35%"],
             "role": "conjunct", "asserted": True}]}]}
        c = cu.understand_candidates(TEXT, [cand(1, "c1")], semantic_response=sem)["claims"][0]
        self.assertEqual(c["semantic"]["status"], "validated")
        self.assertEqual([s["grounding_status"] for s in c["atomic_subclaims"]], ["directly_grounded"] * 2)
        self.assertEqual(c["grounding_status"], "directly_grounded")
        self.assertEqual(q, c["source_text"])

    def test_a_real_resolution_from_another_sentence_is_still_context_resolved(self) -> None:
        sem = {"schema": cu.SEMANTIC_SCHEMA, "claims": [{"candidate_id": "c4", "logical_operator": "atomic", "subclaims": [
            {"text": 'Ola Dahl said: "Shuttles did not."', "source_quotes": ['"Shuttles did not."'], "role": "whole",
             "asserted": True, "context": [{"quote": "said ranger Ola Dahl", "resolves": "speaker", "resolved_to": "Ola Dahl"}]}]}]}
        c = cu.understand_candidates(TEXT, [cand(5, "c4")], semantic_response=sem)["claims"][0]
        self.assertEqual(c["grounding_status"], "context_resolved")


if __name__ == "__main__":
    unittest.main()
