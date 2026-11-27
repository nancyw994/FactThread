"""Citation audit layer 2 (pipeline/citation_audit.py) and its wiring (rule R10, card, public view).

OFFLINE FIXTURES with invented names; no search, fetch or model call.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import check_server  # noqa: E402
import citation_audit  # noqa: E402
import verdicts  # noqa: E402
from schema_lite import validate  # noqa: E402
from test_verdicts_and_cards import record  # noqa: E402

SCHEMA = json.loads((ROOT / "config" / "schemas" / "claim_card.v1.json").read_text(encoding="utf-8"))
CLAIM = "The Varnholt Prize in Geology was awarded to Mira Selt in 2031 for mapping the Ostrava Rift."
GOOD = "In 2031 Mira Selt received the Varnholt Prize in Geology for her mapping of the Ostrava Rift."
WRONG_YEAR = "In 2029 Mira Selt received the Varnholt Prize in Geology for her mapping of the Ostrava Rift."
SAME_PAGE_OTHER_TOPIC = "Selt grew up near the coast and studied chemistry before moving to fieldwork."
UNRELATED = "The city council approved a new bus timetable for the winter season."


def ref(quote: str, sid: str = "src_1") -> dict:
    return {"source_id": sid, "quote": quote, "start": 0, "end": len(quote)}


class AnchorTests(unittest.TestCase):
    def test_numbers_cover_percent_scale_words_and_separators(self) -> None:
        values = citation_audit._value_set("40% of 1.2 million users, 3,500 sites, three regions")
        for want in (40, 0.4, 1_200_000, 3500, 3):
            self.assertIn(float(want), values)
        mention = citation_audit._numeric_mentions("a result of 0.40")[0]
        self.assertTrue(citation_audit._matches(mention, citation_audit._value_set("scored 40%")))

    def test_names_skip_sentence_starting_function_words(self) -> None:
        self.assertEqual(citation_audit.names("The bulletin says Cedar scored on Pike-Logic."), ["cedar", "pike", "logic"])


class AuditTests(unittest.TestCase):
    def test_supported_with_a_quote_that_states_the_claim_passes(self) -> None:
        out = citation_audit.audit(CLAIM, "supported", [ref(GOOD)])
        self.assertEqual((out["status"], out["reasons"]), ("passed", []))

    def test_supported_with_a_different_number_is_flagged(self) -> None:
        out = citation_audit.audit(CLAIM, "supported", [ref(WRONG_YEAR)])
        self.assertEqual(out["status"], "flagged")
        self.assertIn("number_not_in_citation", out["reasons"])
        self.assertEqual(out["missing_numbers"], ["2031"])

    def test_refuted_with_a_different_number_is_the_expected_shape_and_passes(self) -> None:
        self.assertEqual(citation_audit.audit(CLAIM, "refuted", [ref(WRONG_YEAR)])["status"], "passed")

    def test_unrelated_quote_is_flagged_for_every_asserting_verdict(self) -> None:
        for verdict in ("supported", "refuted", "conflicting_evidence"):
            out = citation_audit.audit(CLAIM, verdict, [ref(UNRELATED)])
            self.assertEqual(out["status"], "flagged", verdict)
            self.assertIn("unrelated_citation", out["reasons"])

    def test_same_page_paragraph_on_another_topic_does_not_support(self) -> None:
        out = citation_audit.audit(CLAIM, "supported", [ref(SAME_PAGE_OTHER_TOPIC)])
        self.assertEqual(out["status"], "flagged")

    def test_anchors_may_be_spread_over_several_cited_passages(self) -> None:
        refs = [ref("Mira Selt received the Varnholt Prize in Geology in 2031.", "a"),
                ref("Selt's prize citation names her mapping of the Ostrava Rift.", "b")]
        self.assertEqual(citation_audit.audit(CLAIM, "supported", refs)["status"], "passed")

    def test_non_asserting_verdicts_are_not_applicable_and_no_text_is_flagged(self) -> None:
        for verdict in ("insufficient_evidence", None, "partially_supported"):
            self.assertEqual(citation_audit.audit(CLAIM, verdict, [ref(UNRELATED)])["status"], "not_applicable")
        self.assertEqual(citation_audit.audit(CLAIM, "supported", [])["reasons"], ["no_cited_text"])

    def test_quotes_are_never_modified(self) -> None:
        refs = [ref(WRONG_YEAR), ref(GOOD, "src_2")]
        before = copy.deepcopy(refs)
        citation_audit.audit(CLAIM, "supported", refs)
        self.assertEqual(refs, before)

    def test_mode_defaults_to_flag_and_rejects_unknown_values(self) -> None:
        self.assertEqual(citation_audit.mode_from_env({}), "flag")
        self.assertEqual(citation_audit.mode_from_env({citation_audit.ENV: "Enforce"}), "enforce")
        self.assertEqual(citation_audit.mode_from_env({citation_audit.ENV: "off"}), "off")
        self.assertEqual(citation_audit.mode_from_env({citation_audit.ENV: "yes"}), "flag")


URL_A = "https://example.org/a"
URL_B = "https://example.net/b"


def l2_record(quote: str, verdict: str = "supported") -> dict:
    """A finished record whose one fetched page (URL_A) contains ``quote``; the citation is consistent."""
    return record(
        claim=CLAIM, verdict=verdict,
        fetches=[{"url": URL_A, "final_url": URL_A, "fetch_status": "ok", "fetched_at": "2026-11-27T10:00:00Z"}],
        sources=[{"source_id": "src_1", "url": URL_A, "title": "A"}],
        passages=[{**ref(quote), "url": URL_A}],
        evidence_refs=[{**ref(quote), "url": URL_A}],
    )


class RuleTests(unittest.TestCase):
    def test_default_is_display_only_flag(self) -> None:
        out = verdicts.assess(l2_record(WRONG_YEAR))
        self.assertEqual((out["label"], out["rule"], out["audit_l2"]["mode"], out["audit_l2"]["status"]), ("supported", "R4", "flag", "flagged"))

    def test_off_leaves_the_label_and_says_not_run(self) -> None:
        out = verdicts.assess(l2_record(WRONG_YEAR), citation_l2="off")
        self.assertEqual((out["label"], out["rule"], out["audit_l2"]["status"]), ("supported", "R4", "not_run"))

    def test_flag_mode_attaches_the_result_without_changing_the_label(self) -> None:
        out = verdicts.assess(l2_record(WRONG_YEAR), citation_l2="flag")
        self.assertEqual((out["label"], out["rule"], out["audit_l2"]["status"]), ("supported", "R4", "flagged"))

    def test_enforce_downgrades_a_flagged_label_and_keeps_a_passed_one(self) -> None:
        bad = verdicts.assess(l2_record(WRONG_YEAR), citation_l2="enforce")
        self.assertEqual((bad["label"], bad["rule"], bad["reason_code"]), ("insufficient_evidence", "R10", "citation_entailment_flagged"))
        good = verdicts.assess(l2_record(GOOD), citation_l2="enforce")
        self.assertEqual((good["label"], good["rule"]), ("supported", "R4"))
        refuted = verdicts.assess(l2_record(UNRELATED, "refuted"), citation_l2="enforce")
        self.assertEqual(refuted["rule"], "R10")

    def test_layer_one_failure_still_wins_and_layer_two_is_not_run(self) -> None:
        out = verdicts.assess(l2_record(GOOD) | {"citation_passed": False}, citation_l2="enforce")
        self.assertEqual((out["rule"], out["audit_l2"]["status"]), ("R2", "not_run"))

    def test_unfinished_judgement_is_not_audited(self) -> None:
        out = verdicts.assess(l2_record(GOOD) | {"judge_status": "rate_limited"}, citation_l2="enforce")
        self.assertEqual((out["label"], out["audit_l2"]["status"]), (None, "not_run"))


PAGE_A = "Intro line.\n" + GOOD + "\nClosing line."
PAGE_B = "Another site. " + WRONG_YEAR
SHA_A, SHA_B = "sha_a", "sha_b"
BODIES = {SHA_A: PAGE_A, SHA_B: PAGE_B}


def l1_record(verdict: str = "supported", **ref_over) -> dict:
    """Two pages were read in this run (A and B); the judge cites A. ``ref_over`` makes it adversarial."""
    start = PAGE_A.index(GOOD)
    good_ref = {"source_id": "src_a", "url": URL_A, "quote": GOOD, "start": start, "end": start + len(GOOD)}
    return record(
        claim=CLAIM, verdict=verdict,
        fetches=[
            {"url": URL_A, "final_url": URL_A, "fetch_status": "ok", "content_sha256": SHA_A, "fetched_at": "2026-11-27T10:00:00Z"},
            {"url": URL_B, "final_url": URL_B, "fetch_status": "ok", "content_sha256": SHA_B, "fetched_at": "2026-11-27T10:00:01Z"},
            {"url": "https://blocked.example/c", "final_url": "https://blocked.example/c", "fetch_status": "fetch_failed", "content_sha256": None},
        ],
        sources=[{"source_id": "src_a", "url": URL_A}, {"source_id": "src_b", "url": URL_B},
                 {"source_id": "src_c", "url": "https://blocked.example/c"}],
        passages=[dict(good_ref), {"source_id": "src_b", "url": URL_B, "quote": PAGE_B, "start": 0, "end": len(PAGE_B)}],
        evidence_refs=[{**good_ref, **ref_over}],
    )


class LayerOneAdversarialFixtures(unittest.TestCase):
    """Fabricated URL, altered quote, quote from another page: each fails closed, for every verdict type."""

    def codes(self, rec: dict, bodies=BODIES) -> list[str]:
        return [f["code"] for f in citation_audit.layer1(rec, bodies)["failures"]]

    def test_consistent_citation_passes_with_and_without_page_text(self) -> None:
        self.assertEqual(citation_audit.layer1(l1_record(), BODIES)["status"], "passed")
        self.assertEqual(citation_audit.layer1(l1_record(), None)["status"], "passed")

    def test_fake_url_is_blocked(self) -> None:
        self.assertEqual(self.codes(l1_record(url="https://invented.example/report")), ["url_mismatch"])
        self.assertEqual(self.codes(l1_record(source_id="src_invented", url="https://invented.example/report")), ["unknown_source"])

    def test_url_that_was_selected_but_never_read_is_blocked(self) -> None:
        self.assertEqual(self.codes(l1_record(source_id="src_c", url="https://blocked.example/c")), ["url_not_fetched"])

    def test_altered_quote_is_rejected_not_repaired(self) -> None:
        altered = GOOD.replace("2031", "2030")
        rec = l1_record(quote=altered)
        self.assertEqual(self.codes(rec), ["quote_not_in_page"])
        self.assertEqual(self.codes(rec, None), ["quote_not_in_stored_passage"])
        self.assertEqual(rec["evidence_refs"][0]["quote"], altered)
        shifted = l1_record(start=0, end=len(GOOD))
        self.assertEqual(self.codes(shifted), ["quote_not_in_page"])
        self.assertEqual(self.codes(l1_record(end=10)), ["bad_offsets"])

    def test_quote_from_another_page_is_rejected(self) -> None:
        # page B's text and offsets, but attributed to source A / URL A
        start = PAGE_B.index(WRONG_YEAR)
        self.assertEqual(self.codes(l1_record(quote=WRONG_YEAR, start=start, end=start + len(WRONG_YEAR))), ["quote_not_in_page"])
        # source B's id with page A's URL
        self.assertEqual(self.codes(l1_record(source_id="src_b")), ["url_mismatch"])

    def test_every_verdict_type_is_audited_and_failures_follow_r2(self) -> None:
        bad = {"url": "https://invented.example/report"}
        for verdict in ("supported", "refuted", "insufficient_evidence", "conflicting_evidence"):
            out = verdicts.assess(l1_record(verdict, **bad), bodies=BODIES)
            self.assertEqual((out["label"], out["rule"], out["reason_code"], out["audit_status"]),
                             ("insufficient_evidence", "R2", "citation_audit_failed", "failed"), verdict)
            self.assertEqual(out["audit_l2"]["status"], "not_run")
        ok = verdicts.assess(l1_record("refuted"), bodies=BODIES)
        self.assertEqual((ok["label"], ok["rule"], ok["audit_l1"]["status"]), ("refuted", "R4", "passed"))

    def test_asserting_verdict_without_any_citation_fails(self) -> None:
        rec = l1_record()
        rec["evidence_refs"] = []
        self.assertEqual(self.codes(rec), ["no_citation"])
        rec["verdict"] = "insufficient_evidence"
        self.assertEqual(citation_audit.layer1(rec, BODIES)["status"], "passed")

    def test_records_without_a_fetch_log_keep_their_stored_audit(self) -> None:
        rec = l1_record(url="https://invented.example/report")
        rec["fetches"] = []
        out = verdicts.assess(rec)
        self.assertEqual((out["audit_l1"]["status"], out["rule"]), ("not_run", "R4"))

    def test_public_view_unpublishes_and_shows_retrieved_passages_only(self) -> None:
        rec = l1_record(url="https://invented.example/report")
        view = check_server.public_view(rec)
        self.assertIsNone(view["verdict"])
        self.assertIsNone(view["explanation"])
        self.assertEqual(view["assessment"]["rule"], "R2")
        self.assertFalse(any(c["cited"] for c in view["citations"]))
        self.assertNotIn("invented.example", json.dumps(view, ensure_ascii=False))
        self.assertTrue(any("引用复核未通过" in item["text"] for item in view["card"]["q5_uncertain"]))
        validate(view["card"], SCHEMA)


class CardTests(unittest.TestCase):
    def view(self, quote: str, mode: str) -> dict:
        with mock.patch.dict(os.environ, {citation_audit.ENV: mode}):
            return check_server.public_view(l2_record(quote))

    def test_cards_validate_in_every_mode(self) -> None:
        for mode in citation_audit.MODES:
            for quote in (GOOD, WRONG_YEAR):
                validate(self.view(quote, mode)["card"], SCHEMA)

    def test_off_card_says_entailment_was_not_checked(self) -> None:
        notes = [item["text"] for item in self.view(GOOD, "off")["card"]["q5_uncertain"]]
        self.assertTrue(any("未做蕴含核查" in text for text in notes))

    def test_flagged_card_keeps_label_in_flag_mode_and_names_the_missing_anchor(self) -> None:
        view = self.view(WRONG_YEAR, "flag")
        card = view["card"]
        self.assertEqual((view["verdict"], card["assessment"]["label"]), ("supported", "supported"))
        self.assertEqual(card["q3_reliability"]["dimensions"]["directness"]["level"], "low")
        self.assertTrue(any("2031" in item["text"] for item in card["q5_uncertain"]))

    def test_enforce_downgrades_legacy_fields_hides_rationale_and_keeps_quotes(self) -> None:
        view = self.view(WRONG_YEAR, "enforce")
        self.assertEqual(view["verdict"], "insufficient_evidence")
        self.assertIsNone(view["explanation"])
        self.assertIsNone(view["card"]["q6_rationale"]["text"])
        self.assertEqual([c["quote"] for c in view["citations"] if c.get("cited")], [WRONG_YEAR])


if __name__ == "__main__":
    unittest.main()
