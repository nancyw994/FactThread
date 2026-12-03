"""Semantic Generation Architecture Comparison, offline (Arm B required same-call, Arm C batched independent).

Every reply is synthetic; no model, network or ledger is used. Passing says the interfaces, coverage accounting and
the existing deterministic checks behave as designed; it says nothing about how well a model would write entries."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import articles  # noqa: E402
import claim_understanding as cu  # noqa: E402
import claim_understanding_exp as cux  # noqa: E402
from network_guard import no_network  # noqa: E402
from test_claim_understanding_product_paths import DEFAULT_PROMPT_SHA, FakeLLM, run_article  # noqa: E402

ALL_FLAGS = (cu.ENV, cu.SEMANTIC_ENV, cux.REQUIRED_ENV, cux.BATCHED_ENV)


@contextmanager
def flags(**values):
    """cu / semantic / required / batched = "on"; anything not given is removed from the environment."""
    names = {"cu": cu.ENV, "semantic": cu.SEMANTIC_ENV, "required": cux.REQUIRED_ENV, "batched": cux.BATCHED_ENV}
    env = {names[k]: v for k, v in values.items()}
    with mock.patch.dict(os.environ, env, clear=False):
        for name in ALL_FLAGS:
            if name not in env:
                os.environ.pop(name, None)
        yield


# A made-up article (no third-party text). Q1..Q4 are exact sentences of it.
Q1 = "The Fjord Trust was founded in 2004."
Q2 = "It manages 30 reserves, and it employs 12 rangers."
Q3 = "In dry years, visits fell by about 20%, according to a survey of 1,200 visitors."
Q4 = "Officials said the new trail did not increase erosion."
TEXT = " ".join((Q1, Q2, Q3, Q4))
NORM = {Q2: "The Fjord Trust manages 30 reserves and employs 12 rangers."}


def reply(*quotes, block=None):
    body = {"claims": [{"id": f"c{i + 1}", "source_quote": q, "normalized_claim": NORM.get(q, q),
                        "category": "checkable_fact", "missing_context": [], "verification_scope": "external_fact"}
                       for i, q in enumerate(quotes)]}
    if block is not None:
        body["claim_understanding"] = block
    return json.dumps(body, ensure_ascii=False)


def trust_subs():
    return [{"text": "The Fjord Trust manages 30 reserves.", "source_quotes": ["It manages 30 reserves"],
             "role": "conjunct", "asserted": True,
             "context": [{"quote": Q1, "resolves": "It", "resolved_to": "Fjord Trust"}]},
            {"text": "The Fjord Trust employs 12 rangers.", "source_quotes": ["it employs 12 rangers"],
             "role": "conjunct", "asserted": True,
             "context": [{"quote": Q1, "resolves": "it", "resolved_to": "Fjord Trust"}]}]


REQ_BLOCK = {"schema": cux.REQUIRED_SCHEMA, "claims": [
    {"id": "c1", "logical_operator": "atomic", "assertion_kind": "factual", "subclaims": []},
    {"id": "c2", "logical_operator": "and", "assertion_kind": "factual", "subclaims": trust_subs()},
    {"id": "c3", "not_processed": "attribution scope unclear"},
]}                                  # c4 has no entry at all


class DefaultBehaviourTests(unittest.TestCase):
    def test_all_switches_default_off_and_default_prompt_unchanged(self) -> None:
        with flags():
            self.assertFalse(cu.enabled())
            self.assertFalse(cu.semantic_generation_enabled())
            self.assertFalse(cux.required_enabled())
            self.assertFalse(cux.batched_enabled())
            self.assertEqual(articles.extraction_prompt(), articles.PROMPT.read_text(encoding="utf-8"))
        self.assertEqual(hashlib.sha256(articles.PROMPT.read_bytes()).hexdigest(), DEFAULT_PROMPT_SHA)

    def test_default_run_stores_no_understanding_and_sends_one_default_request(self) -> None:
        fake = FakeLLM(reply(Q1, Q2))
        with flags():
            snap, saved = run_article(TEXT, fake)
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(fake.requests[0]["instructions"], articles.PROMPT.read_text(encoding="utf-8"))
        self.assertNotIn("claim_understanding", snap)
        self.assertNotIn("claim_understanding", saved)

    def test_batched_switch_alone_changes_nothing_on_the_extraction_path(self) -> None:
        with flags():
            off = articles._extraction_fingerprint()
        with flags(batched="on"):
            self.assertEqual(articles._extraction_fingerprint(), off)
            self.assertEqual(articles.extraction_prompt(), articles.PROMPT.read_text(encoding="utf-8"))

    def test_required_refuses_to_combine_with_the_closed_optional_experiment(self) -> None:
        with flags(cu="on", semantic="on", required="on"):
            with self.assertRaises(RuntimeError):
                cux.required_enabled()
            with self.assertRaises(RuntimeError):
                articles._extraction_fingerprint()


class ArmBRequiredTests(unittest.TestCase):
    def test_prompt_is_default_plus_required_addendum_same_request_parameters(self) -> None:
        base = articles.PROMPT.read_text(encoding="utf-8")
        with flags(required="on"):
            prompt = articles.extraction_prompt()
            fp_b = articles._extraction_fingerprint()
        with flags():
            fp_off = articles._extraction_fingerprint()
        with flags(cu="on", semantic="on"):
            fp_a = articles._extraction_fingerprint()
        self.assertTrue(prompt.startswith(base.rstrip("\n")))
        self.assertIn(cux.REQUIRED_SCHEMA, prompt)
        self.assertIn("claim-understanding-required-exp2", prompt)
        self.assertEqual(len({fp_b, fp_off, fp_a}), 3)

    def run_b(self, content):
        fake = FakeLLM(content)
        with flags(required="on"):
            snap, saved = run_article(TEXT, fake)
        with flags():
            base_snap, _ = run_article(TEXT, FakeLLM(reply(Q1, Q2, Q3, Q4)))
        return snap, saved, fake, base_snap

    def test_coverage_states_and_candidates_unchanged(self) -> None:
        snap, saved, fake, base_snap = self.run_b(reply(Q1, Q2, Q3, Q4, block=REQ_BLOCK))
        self.assertEqual(len(fake.requests), 1)                           # no extra request
        self.assertEqual(snap["candidates"], base_snap["candidates"])     # same published candidates
        for key in ("max_completion_tokens", "response_format", "reasoning_effort", "model"):
            self.assertIn(key, fake.requests[0])
        und = snap["claim_understanding"]
        gen = und["semantic_generation"]
        cov = gen["coverage"]
        self.assertEqual(und["prompt_version"], cux.REQUIRED_PROMPT_VERSION)
        self.assertEqual(cov["c1"]["state"], cux.STATE_ATOMIC)
        self.assertEqual(cov["c2"]["state"], cux.STATE_VALIDATED)
        self.assertEqual(cov["c3"]["state"], cux.STATE_NOT_PROCESSED)
        self.assertEqual(cov["c4"]["state"], cux.STATE_MISSING)
        self.assertEqual(gen["status"], "partial")
        self.assertEqual(gen["unprocessed_ids"], ["c3", "c4"])
        self.assertEqual(gen["deterministic_analysis_status"], "ok")      # reported apart from generation
        self.assertFalse(gen["self_report_used"])
        self.assertEqual(gen["problems"]["reply_claims_without_entry"][0]["ids"], ["c4"])
        c2 = next(c for c in und["claims"] if c["source"]["candidate_id"] == "c2")
        self.assertEqual(len(c2["atomic_subclaims"]), 2)
        self.assertEqual(c2["field_provenance"]["atomic_subclaims"], "semantic_validated")
        self.assertEqual(saved["claim_understanding"]["semantic_generation"]["status"], "partial")

    def test_missing_block_is_a_generation_failure_not_an_extraction_failure(self) -> None:
        snap, _, fake, base_snap = self.run_b(reply(Q1, Q2, Q3, Q4))
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(snap["candidates"], base_snap["candidates"])
        gen = snap["claim_understanding"]["semantic_generation"]
        self.assertEqual(gen["status"], "missing_required")
        self.assertEqual(gen["claims_generated"], 0)
        self.assertEqual(gen["counts"][cux.STATE_MISSING], 4)
        self.assertEqual(gen["deterministic_analysis_status"], "ok")

    def test_unknown_duplicate_and_altering_entries_are_ignored(self) -> None:
        block = {"schema": cux.REQUIRED_SCHEMA, "claims": [
            {"id": "c1", "logical_operator": "atomic", "assertion_kind": "factual", "subclaims": [],
             "normalized_claim": "The Fjord Trust was founded in 1990.", "verified": True},
            {"id": "c1", "not_processed": "second entry"},
            {"id": "c9", "logical_operator": "atomic", "subclaims": []},
            {"id": "c2", "logical_operator": "and", "subclaims": trust_subs(), "source_ranges": [[0, 5]]}]}
        snap, _, _, base_snap = self.run_b(reply(Q1, Q2, block=block))
        self.assertEqual(snap["candidates"][0]["normalized_claim"], Q1)
        gen = snap["claim_understanding"]["semantic_generation"]
        probs = gen["problems"]
        self.assertEqual([p["item"] for p in probs["unknown_ids"]], ["c9"])
        self.assertEqual([p["item"] for p in probs["duplicate_ids"]], ["c1"])
        self.assertEqual({tuple(p["item"]["fields"]) for p in probs["alteration_attempts"]},
                         {("normalized_claim",), ("source_ranges",)})
        self.assertEqual([p["item"]["fields"] for p in probs["ignored_fields"]], [["verified"]])
        self.assertEqual(gen["coverage"]["c1"]["state"], cux.STATE_ATOMIC)
        c2 = next(c for c in snap["claim_understanding"]["claims"] if c["source"]["candidate_id"] == "c2")
        self.assertEqual(c2["source_spans"][0]["start"], TEXT.index(Q2))   # offsets from code, not the model

    def test_declared_atomic_on_an_open_reference_is_disputed(self) -> None:
        block = {"schema": cux.REQUIRED_SCHEMA, "claims": [
            {"id": "c1", "logical_operator": "atomic", "subclaims": []}]}
        snap, _, _, _ = self.run_b(reply(Q2, block=block))
        row = snap["claim_understanding"]["semantic_generation"]["coverage"]["c1"]
        self.assertEqual(row["state"], cux.STATE_ATOMIC_DISPUTED)
        self.assertTrue(row["dispute"])

    def test_intake_states(self) -> None:
        claims = [{"id": "c1", "source_quote": Q1}]
        self.assertEqual(cux.intake_required(REQ_BLOCK, claims, finish_reason="length")["status"], "truncated")
        self.assertEqual(cux.intake_required(None, claims)["status"], "missing_required")
        self.assertEqual(cux.intake_required({"schema": cu.SEMANTIC_SCHEMA, "claims": []}, claims)["status"], "malformed")
        self.assertEqual(cux.intake_required(REQ_BLOCK, claims, limits={"max_chars": 50})["status"], "oversized")
        self.assertEqual(cux.intake_required(REQ_BLOCK, claims)["status"], "accepted")

    def test_required_block_is_never_taken_for_the_extraction(self) -> None:
        broken_outer = '{"claims": [ BROKEN , "claim_understanding": ' + json.dumps(REQ_BLOCK)
        self.assertEqual(articles._parse_extract(broken_outer)["schema"], cux.REQUIRED_SCHEMA)   # old guard off
        with self.assertRaises(articles.extract_claims.ExtractionParseError):
            articles._parse_extract(broken_outer, skip_semantic=True)


class ArmCBatchedTests(unittest.TestCase):
    CANDS = [
        {"id": "c1", "source_quote": Q1, "source_ranges": [[0, len(Q1)]], "normalized_claim": Q1, "fact_type": "checkable_fact"},
        {"id": "c2", "source_quote": Q2, "source_ranges": [[TEXT.index(Q2), TEXT.index(Q2) + len(Q2)]],
         "normalized_claim": NORM[Q2], "fact_type": "checkable_fact"},
        {"id": "c3", "source_quote": Q3, "source_ranges": [[TEXT.index(Q3), TEXT.index(Q3) + len(Q3)]],
         "normalized_claim": Q3, "fact_type": "checkable_fact"},
    ]

    def test_input_has_fixed_claims_exact_context_and_no_offsets(self) -> None:
        payload = cux.batched_input(TEXT, self.CANDS)
        self.assertEqual([c["id"] for c in payload["claims"]], ["c1", "c2", "c3"])
        dumped = json.dumps({"claims": payload["claims"], "context": payload["context"]})
        self.assertNotIn("source_ranges", dumped)
        self.assertNotIn("start", dumped)
        for p in payload["context"]:
            self.assertIn(p["text"], TEXT)
        for c in payload["claims"]:
            self.assertTrue(c["context_ids"])
        limited = cux.batched_input(TEXT, self.CANDS, limits={"max_claims": 2})
        self.assertEqual([n["id"] for n in limited["not_sent"]], ["c3"])

    def outcome(self, entries, finish="stop"):
        return {"content": json.dumps({"schema": cux.BATCHED_SCHEMA, "claims": entries}), "finish_reason": finish,
                "content_source": "content"}

    def test_alterations_new_claims_and_bad_quotes_never_change_candidates(self) -> None:
        cands = copy.deepcopy(self.CANDS)
        frozen = copy.deepcopy(cands)
        payload = cux.batched_input(TEXT, cands)
        entries = [
            {"id": "c1", "logical_operator": "atomic", "assertion_kind": "factual", "subclaims": [],
             "source_quote": "The Fjord Trust was founded in 1990."},
            {"id": "c2", "logical_operator": "and", "assertion_kind": "factual", "subclaims": trust_subs()},
            {"id": "c3", "logical_operator": "and", "subclaims": [
                {"text": "Visits fell by about 20% in dry years.", "source_quotes": ["visits fell by about 20%"],
                 "role": "conjunct", "asserted": True},
                {"text": "The trust employs 12 rangers.", "source_quotes": ["it employs 12 rangers"],
                 "role": "conjunct", "asserted": True}]},          # quote outside its parent claim -> rejected
            {"id": "c4", "logical_operator": "atomic", "subclaims": [], "new_claim": True}]
        result = cux.understand_batched(TEXT, cands, payload, self.outcome(entries))
        self.assertEqual(cands, frozen)
        gen = result["semantic_generation"]
        self.assertEqual(gen["coverage"]["c1"]["state"], cux.STATE_ATOMIC)
        self.assertEqual(gen["coverage"]["c2"]["state"], cux.STATE_VALIDATED)
        self.assertEqual(gen["coverage"]["c3"]["state"], cux.STATE_REJECTED)
        self.assertEqual(gen["problems"]["unknown_ids"], ["c4"])
        self.assertEqual(gen["problems"]["alteration_attempts"], [{"id": "c1", "fields": ["source_quote"]}])
        self.assertEqual(gen["status"], "partial")
        self.assertEqual(gen["model_calls_added"], 1)
        c1 = next(c for c in result["claims"] if c["source"]["candidate_id"] == "c1")
        self.assertEqual(c1["source_text"], Q1)

    def test_grounded_but_meaning_changing_entry_is_flagged_not_counted(self) -> None:
        cands = self.CANDS[:1] + [dict(self.CANDS[0], id="c4", source_quote=Q4,
                                       source_ranges=[[TEXT.index(Q4), len(TEXT)]], normalized_claim=Q4)]
        payload = cux.batched_input(TEXT, cands)
        entries = [{"id": "c1", "logical_operator": "atomic", "subclaims": []},
                   {"id": "c4", "logical_operator": "atomic", "subclaims": [
                       {"text": "Officials said the new trail increased erosion.", "role": "whole", "asserted": True,
                        "source_quotes": ["Officials said the new trail did not increase erosion."]}]}]
        result = cux.understand_batched(TEXT, cands, payload, self.outcome(entries))
        row = result["semantic_generation"]["coverage"]["c4"]
        self.assertEqual(row["semantic_status"], "validated")          # quotes are exact: grounding check passes
        self.assertEqual(row["state"], cux.STATE_FLAGGED)              # but the dropped negation is flagged
        self.assertIn("negation_changed", row["warnings"])
        self.assertEqual(result["semantic_generation"]["status"], "partial")

    def test_complete_only_when_every_claim_is_generated(self) -> None:
        payload = cux.batched_input(TEXT, self.CANDS[:2])
        entries = [{"id": "c1", "logical_operator": "atomic", "assertion_kind": "factual", "subclaims": []},
                   {"id": "c2", "logical_operator": "and", "assertion_kind": "factual", "subclaims": trust_subs()}]
        result = cux.understand_batched(TEXT, self.CANDS[:2], payload, self.outcome(entries))
        self.assertEqual(result["semantic_generation"]["status"], "complete")
        self.assertEqual(result["semantic_generation"]["unprocessed_ids"], [])

    def test_truncated_malformed_missing_and_over_limit(self) -> None:
        payload = cux.batched_input(TEXT, self.CANDS, limits={"max_claims": 2})
        entries = [{"id": "c1", "logical_operator": "atomic", "subclaims": []}]
        cut = cux.understand_batched(TEXT, self.CANDS, payload, self.outcome(entries, finish="length"))
        self.assertEqual(cut["semantic_generation"]["status"], "truncated")
        self.assertEqual(cut["semantic_generation"]["claims_generated"], 0)
        self.assertEqual(cut["semantic_generation"]["coverage"]["c3"]["state"], cux.STATE_OVER_LIMIT)
        bad = cux.understand_batched(TEXT, self.CANDS, payload, {"content": '{"claims": []}', "finish_reason": "stop"})
        self.assertEqual(bad["semantic_generation"]["status"], "malformed")
        none = cux.understand_batched(TEXT, self.CANDS, payload, {"content": "", "finish_reason": "stop"})
        self.assertEqual(none["semantic_generation"]["status"], "missing")
        for r in (cut, bad, none):
            self.assertEqual(r["status"], "ok")                    # deterministic analysis still produced
            self.assertEqual(len(r["claims"]), 3)

    def test_provider_refuses_when_off_and_sends_exactly_one_request_when_on(self) -> None:
        fake = FakeLLM(json.dumps({"schema": cux.BATCHED_SCHEMA, "claims": [
            {"id": "c1", "logical_operator": "atomic", "subclaims": []}]}))
        with mock.patch.dict(sys.modules, {"llm_client": fake}), no_network() as guard:
            with flags():
                with self.assertRaises(RuntimeError):
                    articles.provider_batched_understanding(TEXT, self.CANDS)
            self.assertEqual(fake.requests, [])
            with flags(batched="on"):
                out = articles.provider_batched_understanding(TEXT, self.CANDS)
            self.assertEqual(guard.attempts, [])
        self.assertEqual(len(fake.requests), 1)
        req = fake.requests[0]
        self.assertEqual(req["instructions"], cux.batched_prompt())
        self.assertEqual(req["max_completion_tokens"], articles.EXTRACTION_MAX_COMPLETION_TOKENS)
        self.assertEqual(req["response_format"], articles.EXTRACTION_RESPONSE_FORMAT)
        self.assertEqual(out["understanding"]["semantic_generation"]["coverage"]["c1"]["state"], cux.STATE_ATOMIC)
        self.assertEqual(out["understanding"]["semantic_generation"]["counts"][cux.STATE_MISSING], 2)


class ArmASummaryTests(unittest.TestCase):
    def test_absent_optional_block_summarised_as_missing(self) -> None:
        cands = ArmCBatchedTests.CANDS
        result = cu.understand_candidates(TEXT, cands, semantic_intake=[{"attempt": "initial", "status": "absent"}],
                                          link_by_quote=True, semantic_requested=True)
        gen = cux.summarize_optional(result, cands)
        self.assertEqual(gen["status"], "missing")
        self.assertEqual(gen["counts"][cux.STATE_MISSING], 3)
        self.assertEqual(gen["model_calls_added"], 0)


if __name__ == "__main__":
    unittest.main()
