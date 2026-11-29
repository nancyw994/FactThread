import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import acquire_evidence  # noqa: E402
import acquire_url  # noqa: E402
import failure_modes  # noqa: E402
import recovery  # noqa: E402
import search_evidence  # noqa: E402

CLAIM = "Zorvex Labs reported revenue of 4200 million in 2025, a 17 percent rise, and 9100 employees in Lisbon."
A = (
    "Zorvex Labs announced results today in a statement to investors and the press.\n\n"
    "Revenue reached 4,200 million in 2025, the company said, after a strong second half of trading.\n\n"
    "The rise of 17 percent was the largest since the company listed, analysts noted in their weekly summaries.\n\n"
    "Unrelated paragraph about the weather in the northern hemisphere during the coming autumn season."
)
B = (
    "Zorvex Labs and its Lisbon office were profiled in a long feature about growth in the region this year.\n\n"
    "Headcount stood at 9,100 employees, most of them based in Lisbon, after a year of steady recruiting.\n\n"
    "A closing paragraph with no figures at all, only words about the company culture and its hopes."
)
REV = "Revenue reached 4,200 million in 2025, the company said, after a strong second half of trading."
RISE = "The rise of 17 percent was the largest since the company listed, analysts noted in their weekly summaries."
HEAD = "Headcount stood at 9,100 employees, most of them based in Lisbon, after a year of steady recruiting."
URL_A, URL_B = "https://a.example/r", "https://b.example/f"
PAGES = [{"url": URL_A, "source_id": "src_a", "body": A}, {"url": URL_B, "source_id": "src_b", "body": B}]


def shipped(url, body, text):
    start = body.index(text)
    return {"url": url, "quote": text, "start": start, "end": start + len(text)}


class FlagTests(unittest.TestCase):
    def test_default_off_and_env_switch(self):
        self.assertFalse(recovery.coverage_enabled({}))
        self.assertTrue(recovery.coverage_enabled({"FACTTHREAD_PASSAGE_COVERAGE": "on"}))
        self.assertFalse(recovery.coverage_enabled({"FACTTHREAD_PASSAGE_COVERAGE": "off"}))

    def test_term_extraction_matches_the_analysis_script(self):
        for claim in (CLAIM, "At the 98th Academy Awards, Cassandra Kulukundis won the casting Oscar on March 15, 2026.",
                      "Carlos Alcaraz beat Novak Djokovic 2-6, 6-2, 6-3, 7-5 in 3 hours 2 minutes."):
            self.assertEqual(recovery.coverage_terms(claim), failure_modes.key_terms(claim))

    def test_preregistered_constants(self):
        self.assertEqual(recovery.COVERAGE_MAX_ADDED, 3)
        self.assertEqual(recovery.COVERAGE_VERSION, "passage-coverage-2")


class ClaimLevelTests(unittest.TestCase):
    def test_claim_complete_across_pages_is_untouched(self):
        # page A's passage holds 4,200 and 17; page B's passage holds 9,100: nothing is missing at claim level
        ship = [shipped(URL_A, A, REV), shipped(URL_A, A, RISE), shipped(URL_B, B, HEAD)]
        self.assertEqual(recovery.claim_coverage(CLAIM, PAGES, ship), [])

    def test_missing_number_is_added_from_any_relevant_page(self):
        ship = [shipped(URL_A, A, REV), shipped(URL_A, A, RISE)]
        added = recovery.claim_coverage(CLAIM, PAGES, ship)
        self.assertEqual([a["quote"] for a in added], [HEAD])
        self.assertEqual((added[0]["url"], added[0]["source_id"], added[0]["selector"]), (URL_B, "src_b", "passage-coverage-2"))
        body = B
        self.assertTrue(acquire_evidence.quote_matches(body, added[0]["quote"], added[0]["start"], added[0]["end"]))

    def test_shipped_passages_are_never_displaced_or_duplicated(self):
        ship = [shipped(URL_A, A, REV)]
        added = recovery.claim_coverage(CLAIM, PAGES, ship)
        quotes = [a["quote"] for a in added]
        self.assertNotIn(REV, quotes)
        self.assertEqual(set(quotes), {RISE, HEAD})

    def test_no_shipped_passage_first_added_is_for_the_caller_to_promote(self):
        added = recovery.claim_coverage(CLAIM, PAGES, [])
        text = " ".join(a["quote"] for a in added)
        for number in ("4,200", "17 percent", "9,100"):
            self.assertIn(number, text)
        self.assertLessEqual(len(added), 3)

    def test_each_added_paragraph_brings_a_missing_number(self):
        claim = "Zorvex Labs reported revenue of 4200 million in 2025."
        added = recovery.claim_coverage(claim, PAGES, [shipped(URL_B, B, HEAD)])
        self.assertEqual([a["quote"] for a in added], [REV])

    def test_irrelevant_page_never_supplies_numbers(self):
        junk = {"url": "https://c.example/x", "source_id": "src_c",
                "body": "Cooking tips for a long weekend dinner party with 4200 guests and 17 desserts every single night."}
        self.assertEqual(recovery.claim_coverage(CLAIM, [junk], []), [])

    def test_claim_without_specific_numbers_is_untouched(self):
        self.assertEqual(recovery.claim_coverage("Zorvex Labs opened an office in Lisbon.", PAGES, []), [])

    def test_cap_is_three_added_per_claim(self):
        body = "\n\n".join(f"Paragraph number {n} says the figure {1000 + n} was recorded in the annual report today."
                          for n in range(8))
        claim = "Orion Group recorded " + ", ".join(str(1000 + n) for n in range(8)) + " in the annual report."
        added = recovery.claim_coverage(claim, [{"url": "https://o.example/", "source_id": "s", "body": body}], [])
        self.assertEqual(len(added), 3)

    def test_packet_budget_drops_extras_but_keeps_a_lone_primary(self):
        ship = [shipped(URL_A, A, REV)]
        self.assertEqual(recovery.claim_coverage(CLAIM, PAGES, ship, room=10), [])
        self.assertEqual(len(recovery.claim_coverage(CLAIM, PAGES, [], room=10)), 1)


class AssemblyTests(unittest.TestCase):
    def test_coverage_additions_reads_only_the_cache_and_flags_new_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            fetches = []
            for url, body, sid in ((URL_A, A, "src_a"), (URL_B, B, "src_b")):
                page = {"original_url": url, "final_url": url, "title": "t", "body": body, "fetch_status": "ok",
                        "http_status": 200, "source_id": sid, "content_sha256": hashlib.sha256(body.encode()).hexdigest()}
                path = cache / "pages" / f"{hashlib.sha256(url.encode()).hexdigest()}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(page), encoding="utf-8")
                fetches.append({"url": url, "fetch_status": "ok"})
            record = {"claim": CLAIM, "fetches": fetches}
            page_a = {"url": URL_A, "final_url": URL_A, "source_id": "src_a", "body": A, "title": "t"}
            ship = [{**shipped(URL_A, A, REV), "source_id": "src_a"}, {**shipped(URL_A, A, RISE), "source_id": "src_a"}]
            out = search_evidence._coverage_additions(record, [page_a], ship, cache)
        self.assertEqual([o["quote"] for o in out], [HEAD])
        self.assertEqual(out[0]["url_page"], URL_B)           # page B had no shipped passage: caller adds page + source

    def test_flag_does_not_change_the_per_page_evidence_row(self):
        page = {"source_id": "src_1", "body": A, "fetch_status": "ok", "truncated": False, "final_url": URL_A,
                "url": URL_A, "title": "t", "http_status": 200}
        with mock.patch.dict(os.environ, {"FACTTHREAD_PASSAGE_COVERAGE": "off"}):
            off = acquire_url.evidence_for_claim(CLAIM, dict(page), claim_id="c1")
        with mock.patch.dict(os.environ, {"FACTTHREAD_PASSAGE_COVERAGE": "on"}):
            on = acquire_url.evidence_for_claim(CLAIM, dict(page), claim_id="c1")
        self.assertEqual(off, on)      # coverage acts at claim level, after every page's shipped selection


if __name__ == "__main__":
    unittest.main()
