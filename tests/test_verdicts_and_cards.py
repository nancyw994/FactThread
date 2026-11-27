"""Verdict taxonomy rules and six-question claim cards.

All records below are OFFLINE FIXTURES shaped like saved pipeline records
(data/web/jobs/*.json); no search, fetch or model call happens here.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import check_server  # noqa: E402
import claim_card  # noqa: E402
import verdicts  # noqa: E402
from schema_lite import validate  # noqa: E402

SCHEMA = json.loads((ROOT / "config" / "schemas" / "claim_card.v1.json").read_text(encoding="utf-8"))
CLAIM = "RFC 2606 reserves example.com for documentation examples."
RFC = "https://www.rfc-editor.org/rfc/rfc2606"
QUOTE = "example.com, example.net, and example.org are reserved for use as examples."


def record(**over):
    base = {
        "id": "job1",
        "claim": CLAIM,
        "search_status": "ok",
        "fetch_status": "ok",
        "judge_status": "completed",
        "verdict": "supported",
        "citation_passed": True,
        "evidence_found": True,
        "created_at": "2026-11-19T10:00:00+00:00",
        "fetches": [{"url": RFC, "final_url": RFC, "fetch_status": "ok", "fetched_at": "2026-11-19T10:00:05Z", "title": "RFC 2606"}],
        "sources": [{"source_id": "src_1", "url": RFC, "title": "RFC 2606"}],
        "passages": [{"source_id": "src_1", "url": RFC, "quote": QUOTE, "start": 0, "end": len(QUOTE)}],
        "evidence_refs": [{"source_id": "src_1", "url": RFC, "quote": QUOTE, "start": 0, "end": len(QUOTE)}],
        "named_sources": [{"url": RFC, "host": "rfc-editor.org", "role": "original", "fetch_status": "ok"}],
        "explanation": "The passage states example.com is reserved for examples.",
        "limitations": [],
    }
    base.update(over)
    return base


class TaxonomyTests(unittest.TestCase):
    def test_taxonomy_matches_the_spec_and_keeps_workflow_separate(self) -> None:
        self.assertEqual(
            set(verdicts.LABELS),
            {"supported", "partially_supported", "refuted", "misleading", "disputed", "insufficient_evidence", "outdated", "not_verifiable"},
        )
        self.assertFalse(set(verdicts.LABELS) & set(verdicts.WORKFLOW_STATES))
        self.assertEqual(verdicts.RESERVED, {"partially_supported", "misleading", "outdated"})
        self.assertTrue(set(verdicts.LABEL_ZH) == set(verdicts.LABELS))

    def test_unfinished_judgments_have_workflow_state_and_no_label(self) -> None:
        cases = {"not_run": "not_started", "rate_limited": "pending", "pending": "pending", "failed": "failed", "validation_failed": "failed", "model_error": "failed"}
        for status, state in cases.items():
            result = verdicts.assess(record(judge_status=status, verdict=None))
            self.assertIsNone(result["label"], status)
            self.assertEqual((result["workflow_state"], result["rule"]), (state, "R0"), status)
        running = verdicts.assess(record(judge_status="not_run", verdict=None), active="search")
        self.assertEqual(running["workflow_state"], "running")

    def test_finished_search_with_no_source_is_insufficient_but_a_failed_search_is_not_a_finding(self) -> None:
        bare = dict(judge_status="not_run", verdict=None, citation_passed=None, fetches=[], passages=[], evidence_refs=[], evidence_found=False)
        none = verdicts.assess(record(search_status="source_not_found", **bare))
        self.assertEqual((none["label"], none["rule"], none["reason_code"], none["workflow_state"]), ("insufficient_evidence", "R8", "no_source_found", "completed"))
        broken = verdicts.assess(record(search_status="search_unavailable", **bare))
        self.assertEqual((broken["label"], broken["rule"], broken["reason_code"], broken["workflow_state"]), (None, "R9", "retrieval_failed", "failed"))
        unread = verdicts.assess(record(search_status="ok", **{**bare, "fetches": [{"url": RFC, "fetch_status": "fetch_failed"}]}))
        self.assertEqual((unread["label"], unread["rule"]), (None, "R9"))
        still_running = verdicts.assess(record(search_status="search_unavailable", **bare), active="search")
        self.assertEqual((still_running["rule"], still_running["workflow_state"]), ("R0", "running"))

    def test_opinion_prediction_intention_are_not_verifiable_not_a_verdict(self) -> None:
        for fact_type in ("opinion", "prediction", "intention"):
            result = verdicts.assess(record(judge_status="not_run", verdict=None), {"fact_type": fact_type})
            self.assertEqual((result["label"], result["workflow_state"], result["rule"]), ("not_verifiable", "skipped", "R1"))
        # A completed judgment is never overwritten by the extraction type.
        done = verdicts.assess(record(), {"fact_type": "opinion"})
        self.assertEqual(done["label"], "supported")

    def test_judge_labels_map_through_unchanged(self) -> None:
        for judged in ("supported", "refuted"):
            result = verdicts.assess(record(verdict=judged))
            self.assertEqual((result["label"], result["rule"], result["audit_status"]), (judged, "R4", "passed"))
            self.assertEqual(result["evidence_ids"], ["src_1"])
            self.assertEqual(result["as_of"], "2026-11-19T10:00:05Z")

    def test_failed_citation_audit_downgrades_instead_of_publishing(self) -> None:
        result = verdicts.assess(record(citation_passed=False))
        self.assertEqual((result["label"], result["rule"], result["reason_code"], result["audit_status"]), ("insufficient_evidence", "R2", "citation_audit_failed", "failed"))

    def test_supported_without_sufficient_evidence_is_downgraded(self) -> None:
        result = verdicts.assess(record(sufficient_evidence_found=False))
        self.assertEqual((result["label"], result["rule"]), ("insufficient_evidence", "R3"))

    def test_insufficient_separates_failed_retrieval_from_nothing_found(self) -> None:
        base = {"verdict": "insufficient_evidence"}
        failed = verdicts.assess(record(search_status="search_unavailable", fetches=[], passages=[], evidence_found=False, **base))
        self.assertEqual(failed["reason_code"], "retrieval_failed")
        # every page failed to read, so nothing could be passed to the judge or cited
        # (a citation of an unread page is a layer-1 audit failure, see test_citation_audit)
        unread = verdicts.assess(record(fetches=[{"url": RFC, "fetch_status": "fetch_failed"}], passages=[], evidence_refs=[], **base))
        self.assertEqual(unread["reason_code"], "retrieval_failed")
        none = verdicts.assess(record(search_status="source_not_found", fetches=[], passages=[], evidence_found=False, **base))
        self.assertEqual(none["reason_code"], "no_source_found")
        weak = verdicts.assess(record(**base))
        self.assertEqual(weak["reason_code"], "evidence_not_decisive")

    def test_conflicting_evidence_becomes_disputed(self) -> None:
        result = verdicts.assess(record(verdict="conflicting_evidence"))
        self.assertEqual((result["label"], result["rule"]), ("disputed", "R5"))

    def test_reserved_labels_are_accepted_only_from_a_judge_with_a_passed_audit(self) -> None:
        for label in ("misleading", "partially_supported", "outdated"):
            ok = verdicts.assess(record(verdict=label))
            self.assertEqual((ok["label"], ok["rule"]), (label, "R6"))
            unaudited = verdicts.assess(record(verdict=label, citation_passed=None))
            self.assertIsNone(unaudited["label"])
            self.assertEqual((unaudited["rule"], unaudited["workflow_state"]), ("R7", "failed"))
        self.assertEqual(verdicts.assess(record())["reserved_labels_not_produced"], ["misleading", "outdated", "partially_supported"])

    def test_unknown_judge_label_is_never_guessed(self) -> None:
        result = verdicts.assess(record(verdict="probably_true"))
        self.assertIsNone(result["label"])
        self.assertEqual(result["rule"], "R7")

    def test_saved_first_generation_badges_map_onto_the_taxonomy(self) -> None:
        self.assertEqual(
            {badge: verdicts.from_legacy(badge) for badge in ("supported", "contradicted", "misleading", "unverifiable", "opinion")},
            {"supported": "supported", "contradicted": "refuted", "misleading": "misleading", "unverifiable": "insufficient_evidence", "opinion": "not_verifiable"},
        )
        self.assertIsNone(verdicts.from_legacy("???"))

    def test_saved_record_without_citation_flag_keeps_its_label(self) -> None:
        old = record(citation_passed=None)
        result = verdicts.assess(old)
        self.assertEqual((result["label"], result["audit_status"]), ("supported", "not_run"))


class CardTests(unittest.TestCase):
    def card(self, rec=None, candidate=None):
        view = check_server.public_view(rec or record(), candidate=candidate)
        return view["card"]

    def assertValid(self, card):
        self.assertEqual(validate(card, SCHEMA), [])

    def test_supported_card_answers_all_six_questions_and_matches_the_schema(self) -> None:
        card = self.card()
        self.assertValid(card)
        self.assertEqual(card["q1_claimed"]["normalized"], CLAIM)
        self.assertEqual(card["q2_evidence"]["status"], "cited")
        self.assertEqual(card["q2_evidence"]["items"][0]["quote"], QUOTE)
        self.assertEqual(card["q2_evidence"]["items"][0]["url"], RFC)
        self.assertEqual(card["q2_evidence"]["items"][0]["stance"], "supports")
        self.assertEqual(card["q3_reliability"]["level"], "high")
        self.assertEqual(card["q6_rationale"]["text"], record()["explanation"])
        self.assertEqual(card["q6_rationale"]["grounded_in"], ["src_1"])
        kinds = {item["kind"] for item in card["q5_uncertain"]}
        self.assertIn("temporal", kinds)
        self.assertIn("inference", kinds)

    def test_no_counter_search_is_never_presented_as_no_counterevidence(self) -> None:
        q4 = self.card()["q4_contradiction"]
        self.assertEqual(q4["status"], "not_found_in_retrieved")
        self.assertFalse(q4["independent_counter_search"])
        self.assertIn("不等于反证不存在", q4["note"])

    def test_failed_search_is_distinguished_from_nothing_found(self) -> None:
        failed = self.card(record(search_status="search_unavailable", verdict="insufficient_evidence", fetches=[], passages=[], evidence_refs=[], evidence_found=False))
        self.assertEqual(failed["q4_contradiction"]["status"], "search_failed")
        self.assertValid(failed)
        empty = self.card(record(search_status="source_not_found", verdict="insufficient_evidence", fetches=[], passages=[], evidence_refs=[], evidence_found=False))
        self.assertEqual(empty["q4_contradiction"]["status"], "not_found_in_retrieved")
        self.assertEqual(empty["q2_evidence"]["status"], "none")
        self.assertEqual(empty["q3_reliability"]["level"], "unknown")
        self.assertValid(empty)
        unsearched = self.card(record(search_status="not_run", judge_status="not_run", verdict=None, fetches=[], passages=[], evidence_refs=[]))
        self.assertEqual(unsearched["q4_contradiction"]["status"], "not_searched")

    def test_refuted_card_lists_the_conflicting_evidence(self) -> None:
        card = self.card(record(verdict="refuted"))
        self.assertEqual(card["q4_contradiction"]["status"], "found")
        self.assertEqual(card["q4_contradiction"]["items"][0]["stance"], "refutes")
        self.assertValid(card)

    def test_pending_card_has_no_label_no_rationale_and_marks_passages_as_not_cited(self) -> None:
        card = self.card(record(judge_status="rate_limited", verdict=None, explanation=None, citation_passed=None, evidence_refs=[]))
        self.assertIsNone(card["assessment"]["label"])
        self.assertEqual(card["assessment"]["workflow_state"], "pending")
        self.assertEqual(card["q2_evidence"]["status"], "retrieved_not_cited")
        self.assertEqual(card["q2_evidence"]["items"][0]["stance"], "considered")
        self.assertFalse(card["q2_evidence"]["items"][0]["cited"])
        self.assertIsNone(card["q6_rationale"]["text"])
        self.assertIn("限流", card["q6_rationale"]["note"])
        self.assertValid(card)

    def test_failed_audit_hides_the_models_rationale(self) -> None:
        card = self.card(record(citation_passed=False))
        self.assertEqual(card["assessment"]["label"], "insufficient_evidence")
        self.assertIsNone(card["q6_rationale"]["text"])
        self.assertValid(card)

    def test_input_article_only_support_is_low_reliability_and_flagged(self) -> None:
        article = "https://news.example/story"
        rec = record(
            article_source_url=article,
            fetches=[{"url": article, "final_url": article, "fetch_status": "ok"}],
            sources=[{"source_id": "src_1", "url": article, "title": "Story", "source_role": "input_article"}],
            passages=[{"source_id": "src_1", "url": article, "quote": QUOTE}],
            evidence_refs=[{"source_id": "src_1", "url": article, "quote": QUOTE}],
            named_sources=[],
        )
        card = self.card(rec)
        self.assertEqual(card["q3_reliability"]["level"], "low")
        self.assertEqual(card["q3_reliability"]["dimensions"]["independence"]["level"], "low")
        self.assertIn("source", {item["kind"] for item in card["q5_uncertain"]})
        self.assertValid(card)

    def test_tier_table_is_read_without_the_optional_bs4_dependency(self) -> None:
        self.assertEqual(claim_card._tier("https://www.nih.gov/news")[0], 1)
        self.assertEqual(claim_card._tier("https://random-blog.example/x")[0], 5)
        official = "https://www.nih.gov/news/release"
        rec = record(
            fetches=[{"url": official, "final_url": official, "fetch_status": "ok"}],
            sources=[{"source_id": "src_1", "url": official}],
            passages=[{"source_id": "src_1", "url": official, "quote": QUOTE, "start": 0, "end": len(QUOTE)}],
            evidence_refs=[{"source_id": "src_1", "url": official, "quote": QUOTE, "start": 0, "end": len(QUOTE)}],
            named_sources=[],
        )
        card = self.card(rec)
        self.assertEqual(card["q3_reliability"]["per_source"][0]["authority"], "high")
        self.assertEqual(card["q3_reliability"]["level"], "high")

    def test_unrecognised_external_page_does_not_get_credit_it_has_not_earned(self) -> None:
        url = "https://blog.example.net/post"
        rec = record(
            fetches=[{"url": url, "final_url": url, "fetch_status": "ok"}],
            sources=[{"source_id": "src_1", "url": url}],
            passages=[{"source_id": "src_1", "url": url, "quote": QUOTE}],
            evidence_refs=[{"source_id": "src_1", "url": url, "quote": QUOTE}],
            named_sources=[],
        )
        level = self.card(rec)["q3_reliability"]["level"]
        self.assertIn(level, {"unknown", "low"})
        self.assertNotEqual(level, "high")

    def test_extraction_candidate_supplies_original_span_and_gaps_without_inventing_attribution(self) -> None:
        candidate = {
            "id": "c4", "source_quote": "That's a 14-point spread on the House ballot.", "source_ranges": [[297, 342]],
            "normalized_claim": "That's a 14-point spread on the House ballot", "fact_type": "checkable_fact",
            "missing_context": ["声明以指代不明的代词开头，需要说明所指对象"], "normalization_notes": ["note-x"],
        }
        card = self.card(candidate=candidate)
        q1 = card["q1_claimed"]
        self.assertEqual(q1["original_span"], {"text": candidate["source_quote"], "ranges": [[297, 342]]})
        self.assertEqual(q1["context_gaps"], candidate["missing_context"])
        self.assertIsNone(q1["attribution"])
        self.assertIn("attribution", q1["not_extracted"])
        texts = [item["text"] for item in card["q5_uncertain"] if item["kind"] == "extraction"]
        self.assertIn(candidate["missing_context"][0], texts)
        self.assertIn("note-x", texts)
        self.assertValid(card)

    def test_unfinished_page_read_is_reported_as_retrieval_uncertainty(self) -> None:
        rec = record(
            fetches=[{"url": RFC, "final_url": RFC, "fetch_status": "fetch_failed", "error": "HTTP 403"}],
            verdict="insufficient_evidence", passages=[], evidence_refs=[], evidence_found=False,
        )
        card = self.card(rec)
        self.assertIn("retrieval", {item["kind"] for item in card["q5_uncertain"]})
        self.assertEqual(card["q4_contradiction"]["status"], "search_failed")

    def test_public_view_keeps_the_existing_fields_and_adds_the_new_ones(self) -> None:
        view = check_server.public_view(record())
        self.assertEqual(view["verdict"], "supported")
        self.assertEqual(view["verdict_label"], "支持")
        self.assertEqual(view["assessment"]["label"], "supported")
        self.assertEqual(view["card"]["assessment"], view["assessment"])
        json.dumps(view)  # serialisable

    def test_secret_like_values_do_not_enter_the_card(self) -> None:
        text = json.dumps(self.card(), ensure_ascii=False)
        for needle in ("gsk_", "sk-or-", "api_key"):
            self.assertNotIn(needle, text)


if __name__ == "__main__":
    unittest.main()
