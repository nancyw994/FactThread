import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import acquire_evidence  # noqa: E402
import acquire_url  # noqa: E402
import failure_modes  # noqa: E402
import recovery  # noqa: E402

CLAIM = "Zorvex Labs reported revenue of 4200 million in 2025, a 17 percent rise, and 9100 employees in Lisbon."
BODY = (
    "Zorvex Labs announced results today in a statement to investors and the press.\n\n"
    "Revenue reached 4,200 million in the financial year, the company said, after a strong second half of trading.\n\n"
    "The rise of 17 percent was the largest since the company listed, analysts noted in their weekly summaries.\n\n"
    "Headcount stood at 9,100 employees, most of them based in Lisbon, after a year of steady recruiting.\n\n"
    "Unrelated paragraph about the weather in the northern hemisphere during the coming autumn season."
)


def span(text):
    start = BODY.index(text)
    return {"source_id": "src_1", "quote": text, "start": start, "end": start + len(text)}


FIRST = "Zorvex Labs announced results today in a statement to investors and the press."
REV = "Revenue reached 4,200 million in the financial year, the company said, after a strong second half of trading."
RISE = "The rise of 17 percent was the largest since the company listed, analysts noted in their weekly summaries."
HEAD = "Headcount stood at 9,100 employees, most of them based in Lisbon, after a year of steady recruiting."


class FlagTests(unittest.TestCase):
    def test_default_off_and_env_switch(self):
        self.assertFalse(recovery.coverage_enabled({}))
        self.assertTrue(recovery.coverage_enabled({"FACTTHREAD_PASSAGE_COVERAGE": "on"}))
        self.assertFalse(recovery.coverage_enabled({"FACTTHREAD_PASSAGE_COVERAGE": "off"}))


class SelectionTests(unittest.TestCase):
    def test_shipped_passage_stays_first_and_missing_numbers_are_added(self):
        primary = span(REV)
        first, extras = recovery.coverage_passages(CLAIM, "src_1", BODY, primary)
        self.assertEqual(first, primary)
        self.assertEqual({e["quote"] for e in extras}, {RISE, HEAD})
        for e in extras:
            self.assertEqual(BODY[e["start"]:e["end"]], e["quote"])          # exact slices
            self.assertTrue(acquire_evidence.quote_matches(BODY, e["quote"], e["start"], e["end"]))
            self.assertEqual(e["selector"], recovery.COVERAGE_VERSION)

    def test_no_shipped_passage_first_pick_becomes_primary(self):
        first, extras = recovery.coverage_passages(CLAIM, "src_1", BODY, None)
        self.assertIsNotNone(first)
        covered = " ".join([first["quote"], *[e["quote"] for e in extras]])
        for number in ("4,200", "17 percent", "9,100"):
            self.assertIn(number, covered)
        self.assertLessEqual(1 + len(extras), recovery.COVERAGE_MAX_PER_PAGE)

    def test_complete_primary_is_unchanged(self):
        claim = "Zorvex Labs reported revenue of 4200 million in the financial year."
        primary = span(REV)
        self.assertEqual(recovery.coverage_passages(claim, "src_1", BODY, primary), (primary, []))

    def test_page_without_any_specific_number_is_unchanged(self):
        claim = "Zorvex Labs reported revenue of 777 million in Oslo."
        self.assertEqual(recovery.coverage_passages(claim, "src_1", BODY, None), (None, []))
        primary = span(FIRST)
        self.assertEqual(recovery.coverage_passages(claim, "src_1", BODY, primary), (primary, []))

    def test_a_unit_is_added_only_when_it_brings_a_missing_number(self):
        claim = "Zorvex Labs reported revenue of 4200 million in the financial year."
        first, extras = recovery.coverage_passages(claim, "src_1", BODY, span(FIRST))
        self.assertEqual([first["quote"]] + [e["quote"] for e in extras], [FIRST, REV])

    def test_cap_is_three_paragraphs_including_the_shipped_one(self):
        body = "\n\n".join(f"Paragraph number {n} says the figure {1000 + n} was recorded in the annual report today."
                          for n in range(8))
        claim = "Orion Group recorded " + ", ".join(str(1000 + n) for n in range(8)) + " in the annual report."
        first, extras = recovery.coverage_passages(claim, "src_1", body, None)
        self.assertEqual(1 + len(extras), recovery.COVERAGE_MAX_PER_PAGE)
        first, extras = recovery.coverage_passages(claim, "src_1", body, {"source_id": "src_1", "quote": body[:60],
                                                                          "start": 0, "end": 60})
        self.assertEqual(1 + len(extras), recovery.COVERAGE_MAX_PER_PAGE)

    def test_extras_never_overlap_the_primary(self):
        primary = span(REV)
        _, extras = recovery.coverage_passages(CLAIM, "src_1", BODY, primary)
        for e in extras:
            self.assertFalse(e["start"] < primary["end"] and primary["start"] < e["end"])

    def test_term_extraction_matches_the_analysis_script(self):
        claims = [CLAIM, "At the 98th Academy Awards, Cassandra Kulukundis won the casting Oscar on March 15, 2026.",
                  "Carlos Alcaraz beat Novak Djokovic 2-6, 6-2, 6-3, 7-5 in 3 hours 2 minutes."]
        for claim in claims:
            self.assertEqual(recovery.coverage_terms(claim), failure_modes.key_terms(claim))


class EvidenceRowTests(unittest.TestCase):
    PAGE = {"source_id": "src_1", "body": BODY, "fetch_status": "ok", "truncated": False,
            "final_url": "https://example.test/a", "url": "https://example.test/a", "title": "t", "http_status": 200}

    def row(self, flag):
        env = {"FACTTHREAD_PASSAGE_COVERAGE": flag} if flag else {}
        with mock.patch.dict(os.environ, env, clear=False):
            if not flag:
                os.environ.pop("FACTTHREAD_PASSAGE_COVERAGE", None)
            return acquire_url.evidence_for_claim(CLAIM, dict(self.PAGE), claim_id="c1")

    def test_flag_off_is_the_shipped_row(self):
        off, unset = self.row("off"), self.row(None)
        self.assertEqual(off, unset)
        self.assertLessEqual(len(off["passages"]), 1)

    def test_flag_on_supplies_all_figures_and_keeps_primary_first(self):
        off, on = self.row("off"), self.row("on")
        if off["status"] == "ready":
            self.assertEqual(on["passages"][0], off["passages"][0])
        self.assertEqual(on["status"], "ready")
        text = " ".join(p["quote"] for p in on["passages"])
        for number in ("4,200", "17 percent", "9,100"):
            self.assertIn(number, text)
        for p in on["passages"]:
            self.assertEqual(BODY[p["start"]:p["end"]], p["quote"])

    def test_flag_on_rescues_a_page_with_no_shipped_passage(self):
        page = dict(self.PAGE, body="Revenue is discussed.\n\nOne line says 4,200 million was booked in total sales for the year.")
        claim = "Zorvex reported sales of 4200 million; 17 percent growth, 9100 staff."
        with mock.patch.dict(os.environ, {"FACTTHREAD_PASSAGE_COVERAGE": "off"}):
            off = acquire_url.evidence_for_claim(claim, dict(page), claim_id="c1")
        with mock.patch.dict(os.environ, {"FACTTHREAD_PASSAGE_COVERAGE": "on"}):
            on = acquire_url.evidence_for_claim(claim, dict(page), claim_id="c1")
        self.assertEqual(off["status"], "passage_not_found")
        self.assertEqual(on["status"], "ready")
        self.assertIn("4,200", on["passages"][0]["quote"])


if __name__ == "__main__":
    unittest.main()
