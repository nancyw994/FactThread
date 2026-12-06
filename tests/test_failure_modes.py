import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import failure_modes as fm  # noqa: E402
__import__("sys").path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))  # tests/ helpers
import private_data  # noqa: E402  (tests/: private-only data rule)

CLAIM = "Acme Corp reported revenue of 4200 million in 2025, up 17 percent, and named Jane Doe chief executive."
PAGE = "Acme Corp reported revenue of 4,200 million in 2025. Revenue rose 17 percent. Jane Doe is chief executive."
SHEET = {"id": "x1", "claim": CLAIM, "human_label": "supported", "suggested_sources": "https://www.acme.com/ir/results"}


def record(**kw):
    rec = {"id": "x1", "claim": CLAIM, "verdict": None, "search_status": "ok", "fetch_status": "ok",
           "judge_status": "completed", "validation_status": "passed", "citation_passed": True,
           "candidates": [{"url": "https://www.acme.com/ir/results"}], "selected": [{"url": "https://www.acme.com/ir/results"}],
           "fetches": [{"url": "https://www.acme.com/ir/results", "fetch_status": "ok", "content_sha256": "h1"}],
           "passages": [{"url": "https://www.acme.com/ir/results", "quote": PAGE}], "retrieval_rounds": {}}
    rec.update(kw)
    return rec


class TermTests(unittest.TestCase):
    def test_key_terms_numbers_and_names(self):
        terms = fm.key_terms(CLAIM)
        for t in ("corp", "4200", "2025", "17", "jane", "doe"):
            self.assertIn(t, terms)
        self.assertNotIn("acme", terms)          # sentence-initial word is skipped

    def test_number_forms_match(self):
        self.assertEqual(fm.hits(["4200", "98", "17"], "revenue 4,200; the 98th award; 17% up"), {"4200", "98", "17"})

    def test_registered_domain(self):
        self.assertEqual(fm.reg_domain("https://news.bbc.co.uk/a"), "bbc.co.uk")
        self.assertEqual(fm.reg_domain("https://www.nesdis.noaa.gov/x"), "noaa.gov")


class ClassifyTests(unittest.TestCase):
    def run_one(self, rec, bodies=None, drafter=None, sheet=SHEET, strict=True):
        return fm.classify(rec, sheet, {"h1": PAGE} if bodies is None else bodies, drafter, manual={}, set_name="t", strict=strict)

    def test_correct_claim_is_not_a_failure(self):
        self.assertIsNone(self.run_one(record(verdict="supported")))

    def test_search_when_no_page_is_relevant(self):
        row = self.run_one(record(), bodies={"h1": "Totally unrelated page about gardening."})
        self.assertEqual(row["bucket"], "search")

    def test_fetch_when_suggested_page_unreadable(self):
        rec = record(fetch_status="fetch_failed", judge_status="not_run", passages=[],
                     fetches=[{"url": "https://www.acme.com/ir/results", "fetch_status": "fetch_failed", "content_sha256": "e3"}])
        self.assertEqual(self.run_one(rec, bodies={})["bucket"], "fetch")

    def test_passage_when_page_relevant_but_nothing_selected(self):
        rec = record(fetch_status="passage_not_found", judge_status="not_run", passages=[])
        row = self.run_one(rec)
        self.assertEqual((row["bucket"], row["subtype"]), ("passage", "no_passage_selected"))

    def test_ie_label_without_passage_is_its_own_subtype(self):
        rec = record(fetch_status="passage_not_found", judge_status="not_run", passages=[])
        row = self.run_one(rec, sheet={**SHEET, "human_label": "insufficient_evidence"})
        self.assertEqual(row["subtype"], "ie_label_no_passage")

    def test_passage_misses_numbers_the_page_holds(self):
        rec = record(verdict="insufficient_evidence",
                     passages=[{"url": "https://www.acme.com/ir/results", "quote": "Jane Doe is chief executive of Acme Corp."}])
        row = self.run_one(rec)
        self.assertEqual((row["bucket"], row["subtype"]), ("passage", "passages_miss_numbers"))
        self.assertNotEqual(self.run_one(rec, strict=False)["bucket"], "passage")   # the first pass would have blamed the judge

    def test_citation_when_validation_failed(self):
        rec = record(judge_status="validation_failed", validation_status="validation_failed", citation_passed=False)
        self.assertEqual(self.run_one(rec)["bucket"], "citation")

    def test_judge_when_evidence_adequate(self):
        self.assertEqual(self.run_one(record(verdict="refuted"))["bucket"], "judge")

    def test_ambiguity_when_drafter_disagrees_with_label(self):
        row = self.run_one(record(verdict="refuted"), drafter="refuted")
        self.assertEqual(row["bucket"], "ambiguity")

    def test_manual_call_overrides_and_is_recorded(self):
        row = fm.classify(record(verdict="refuted"), SHEET, {"h1": PAGE}, None, set_name="t",
                          manual={("t", "x1"): ("search", "sub", "why")})
        self.assertEqual((row["bucket"], row["method"]), ("search", "manual"))

    def test_one_bucket_per_failed_claim_and_counts(self):
        rows = [self.run_one(record(verdict="refuted")), self.run_one(record())]
        c = fm.counts([dict(r, set="v2") for r in rows])
        self.assertEqual(c["combined"]["total"], 2)
        self.assertEqual(sum(c["combined"][b] for b in fm.BUCKETS), 2)


class SavedRunsTests(unittest.TestCase):
    def test_both_runs_account_for_every_failure(self):
        for rel, _ in fm.RUNS.values():
            if not (fm.ROOT / rel).exists():
                private_data.missing(self, "local run directories are not part of the repository")
        result = fm.analyse()
        self.assertEqual(result["counts"]["combined"]["total"], sum(t["failed"] for t in result["totals"].values()))
        self.assertTrue(all(r["bucket"] in fm.BUCKETS for r in result["rows"]))


if __name__ == "__main__":
    unittest.main()
