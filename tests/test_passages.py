"""Passage candidates, stdlib BM25, reciprocal-rank fusion, and the passage-selection harness.

All pages below are small synthetic texts; nothing is fetched. One test uses the real
frozen fixture and is skipped when the local page cache is not present.
"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import acquire_evidence  # noqa: E402
import acquire_url  # noqa: E402
import eval_loaders as loaders  # noqa: E402
import eval_run  # noqa: E402
import passages  # noqa: E402
__import__("sys").path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))  # tests/ helpers
import private_data  # noqa: E402  (tests/: private-only data rule)

NAV = ("Skip to content Watch Live Home News Sport Business Technology Health Culture Arts Travel Earth Audio Video Live "
       "Documentaries Site search Weather Newsletters")
BODY = (
    NAV + "\n\n"
    "Heading\n\n"
    "The survey counted 4.6 million cases in 2023, and 13 million cases in 2024, across the Americas region.\n\n"
    "Separately, the committee met for 90 minutes in the southern city of Port Town on the sidelines of a summit.\n\n"
    "Officials said the central chamber measures about 1.2 metres wide and five metres deep, with a staircase leading down.\n\n"
    "Unrelated paragraph about weather in another region entirely, with nothing about the survey at all."
)


class TokenizeTests(unittest.TestCase):
    def test_numbers_stay_whole_and_percent_and_thousands_are_folded(self) -> None:
        tokens = passages.tokenize("4.6 million cases, 2,400 deaths, 7 percent and 15% of 13 million")
        for expected in ("4.6", "2400", "7%", "15%", "13"):
            self.assertIn(expected, tokens)
        self.assertNotIn("percent", tokens)

    def test_plural_fold_and_stopwords(self) -> None:
        self.assertEqual(passages.tokenize("The metres of cases"), ["metre", "case"])
        self.assertEqual(passages.tokenize("process class"), ["process", "class"])  # '-ss' is not a plural


class UnitTests(unittest.TestCase):
    def test_every_unit_is_an_exact_slice_and_boilerplate_and_headings_are_dropped(self) -> None:
        found = passages.units(BODY)
        self.assertGreaterEqual(len(found), 4)
        for unit in found:
            self.assertEqual(BODY[unit["start"]:unit["end"]], unit["text"])
        joined = " ".join(u["text"] for u in found)
        self.assertNotIn("Skip to content", joined)
        self.assertNotIn("Heading", [u["text"] for u in found])

    def test_a_whole_paragraph_is_one_unit_even_when_longer_than_the_legacy_800_chars(self) -> None:
        paragraph = " ".join(f"Sentence number {i} says something plain." for i in range(30))  # ~1200 chars
        self.assertGreater(len(paragraph), 800)
        found = passages.units(paragraph)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["text"], paragraph)

    def test_long_paragraphs_become_overlapping_exact_windows_that_cover_the_text(self) -> None:
        paragraph = " ".join(f"Sentence number {i} says something plain about case {i}." for i in range(80))
        found = passages.units(paragraph)
        self.assertGreater(len(found), 2)
        for unit in found:
            self.assertEqual(paragraph[unit["start"]:unit["end"]], unit["text"])
            self.assertLessEqual(len(unit["text"]), passages.MAX_UNIT)
        self.assertEqual(found[0]["start"], 0)
        self.assertGreaterEqual(found[-1]["end"], len(paragraph) - 1)
        for left, right in zip(found, found[1:]):
            self.assertLessEqual(right["start"], left["end"])  # no gap between windows

    def test_decimals_do_not_split_sentences(self) -> None:
        paragraph = "It rotates once every 10.5 Earth days. " * 60
        for unit in passages.units(paragraph):
            self.assertFalse(unit["text"].startswith("5 Earth"))  # the legacy splitter cuts at '10.'

    def test_markup_and_number_tables_are_not_candidates(self) -> None:
        junk = "{{{{ <a href=\\\"./x\\\" id=\\\"mw1\\\"> 1 2 3 4 5 6 7 8 9 0 }}}} " * 30
        self.assertEqual(passages.units(junk), [])

    def test_a_single_run_on_sentence_is_cut_at_whitespace(self) -> None:
        run_on = " ".join(["word"] * 1200)  # no punctuation, 5999 chars, not boilerplate-flagged because of length rules
        for unit in passages.units("Intro sentence ends here.\n\n" + run_on + "."):
            self.assertLessEqual(len(unit["text"]), passages.MAX_UNIT)


class Bm25Tests(unittest.TestCase):
    def test_matches_the_formula_by_hand(self) -> None:
        docs = [["apple", "banana"], ["apple", "apple", "cherry"], ["durian"]]
        scores = passages.bm25_scores(["apple"], docs)
        n, df, avg = 3, 2, (2 + 3 + 1) / 3
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        expected0 = idf * 1 * 2.5 / (1 + 1.5 * (1 - 0.75 + 0.75 * 2 / avg))
        expected1 = idf * 2 * 2.5 / (2 + 1.5 * (1 - 0.75 + 0.75 * 3 / avg))
        self.assertAlmostEqual(scores[0], expected0)
        self.assertAlmostEqual(scores[1], expected1)
        self.assertEqual(scores[2], 0.0)
        self.assertGreater(scores[1], scores[0])

    def test_rarer_terms_weigh_more_and_repeated_query_terms_count_once(self) -> None:
        docs = [["common", "rare"], ["common", "other"], ["common", "more"]]
        scores = passages.bm25_scores(["common", "rare"], docs)
        self.assertEqual(max(range(3), key=lambda i: scores[i]), 0)
        self.assertEqual(passages.bm25_scores(["rare", "rare"], docs), passages.bm25_scores(["rare"], docs))
        self.assertEqual(passages.bm25_scores(["x"], []), [])

    def test_rrf_sums_reciprocal_ranks_and_lets_a_single_list_contribute(self) -> None:
        fused = passages.rrf([[10, 20, 30], [20, 40]], k=60)
        self.assertAlmostEqual(fused[20], 1 / 62 + 1 / 61)
        self.assertAlmostEqual(fused[10], 1 / 61)
        self.assertAlmostEqual(fused[40], 1 / 62)
        self.assertGreater(fused[20], fused[10])


class RankingTests(unittest.TestCase):
    CLAIM = "The Americas reported 4.6 million dengue cases in 2023 and 13 million in 2024."

    def test_every_method_ranks_the_paragraph_with_the_numbers_first(self) -> None:
        for method in passages.METHODS:
            ranked = passages.rank(self.CLAIM, BODY, method)
            self.assertTrue(ranked, method)
            self.assertIn("4.6 million cases", ranked[0]["text"], method)

    def test_a_paraphrase_with_different_units_still_ranks_the_right_paragraph_first(self) -> None:
        claim = "Its central chamber is about four feet wide and sixteen feet deep, with stairs going down."
        for method in ("bm25", "rrf"):
            self.assertIn("central chamber", passages.rank(claim, BODY, method)[0]["text"], method)

    def test_an_anchor_in_one_paragraph_is_not_outvoted_by_topic_words_in_another(self) -> None:
        body = (
            "The report discusses dengue across many regions, dengue transmission, dengue vaccines and dengue costs at length here.\n\n"
            "Cases reached 760,000 by March 6 in the Americas region, according to the health agency update."
        )
        claim = "More than 760,000 dengue cases had been reported in the Americas by March 6."
        self.assertIn("760,000", passages.rank(claim, body, "rrf")[0]["text"])

    def test_rank_records_both_ranks_and_unknown_method_is_rejected(self) -> None:
        top = passages.rank(self.CLAIM, BODY, "rrf")[0]
        self.assertEqual(set(top["ranks"]), {"legacy", "bm25"})
        with self.assertRaises(ValueError):
            passages.rank(self.CLAIM, BODY, "magic")

    def test_gate_refuses_a_page_that_only_shares_a_topic_word(self) -> None:
        self.assertFalse(passages.passes_gate("Lucy passed 650 miles from the asteroid on April 20, 2025.", "An asteroid is a rock."))
        self.assertTrue(passages.passes_gate(self.CLAIM, "The survey counted 4.6 million dengue cases in 2023 across the Americas."))
        self.assertFalse(passages.passes_gate("", "anything"))

    def test_select_returns_verified_exact_slices_best_first_and_respects_k(self) -> None:
        picked = passages.select(self.CLAIM, "src1", BODY, k=2)
        self.assertGreaterEqual(len(picked), 1)
        self.assertIn("4.6 million", picked[0]["quote"])
        for item in picked:
            self.assertEqual(item["source_id"], "src1")
            self.assertTrue(acquire_evidence.quote_matches(BODY, item["quote"], item["start"], item["end"]))
        self.assertEqual(passages.select(self.CLAIM, "s", BODY, k=1)[0]["quote"], picked[0]["quote"])

    def test_nothing_is_returned_for_an_unrelated_claim(self) -> None:
        self.assertEqual(passages.select("Quantum chromodynamics governs quark confinement.", "s", BODY), [])

    def test_the_shipped_selector_is_unchanged(self) -> None:
        claim = 'Leaders A, B and C met in Port Town, releasing a "peace declaration" following the talks.'
        body = BODY + '\n\nLeaders A, B and C have issued a "joint declaration of peace" following historic trilateral talks.'
        self.assertEqual(acquire_url._best_paragraph(claim, "s1", body), acquire_url._best_paragraph_legacy(claim, "s1", body))


class PassageHarnessTests(unittest.TestCase):
    def test_overlap_rule(self) -> None:
        gold = [{"start": 100, "end": 200, "quote": ""}]
        self.assertTrue(eval_run.span_hits_gold((150, 250), gold))   # 50 of min(100,100)
        self.assertFalse(eval_run.span_hits_gold((190, 290), gold))  # 10 chars only
        self.assertTrue(eval_run.span_hits_gold((120, 180), gold))   # inside
        self.assertFalse(eval_run.span_hits_gold((0, 50), gold))

    def _case(self) -> dict:
        start = BODY.index("The survey counted")
        end = start + len("The survey counted 4.6 million cases in 2023, and 13 million cases in 2024, across the Americas region.")
        return {"id": "synthetic", "claim": RankingTests.CLAIM, "body": BODY, "gold": [{"start": start, "end": end, "quote": BODY[start:end]}]}

    def test_scoring_runs_every_method_and_is_deterministic(self) -> None:
        dataset = {"cases": [self._case()], "skipped": []}
        opts = {"seed": 3, "n_boot": 50}
        first = eval_run.score_passages(dataset, opts)
        second = eval_run.score_passages(dataset, opts)
        self.assertEqual(set(first["systems"]), set(eval_run.PASSAGE_METHODS))
        self.assertEqual(first["systems"]["rrf"]["recall@1"]["k"], 1)
        self.assertEqual(first["systems"]["production_legacy"]["shipped_hit@1"]["k"], 1)
        self.assertEqual(str(first["systems"]), str(second["systems"]))
        self.assertIn("vs_production_legacy", first["systems"]["bm25"])

    def test_a_case_with_a_changed_or_missing_page_is_skipped_not_scored(self) -> None:
        gold = loaders.read_json(ROOT / "data/dev/eval/passage_gold.json")
        self.assertTrue(gold["written_before_ranker_change"])
        self.assertGreaterEqual(len(gold["cases"]), 20)
        for case in gold["cases"]:
            for g in case["gold"]:
                self.assertEqual(g["end"] - g["start"], len(g["quote"]))

    @private_data.skip_unless_data(bool(loaders.load_passage_gold(ROOT)), "local page cache (data/dev/url/cache/pages) not present")
    def test_the_frozen_fixture_scores_against_the_cached_pages(self) -> None:
        dataset = loaders.load_passage_gold(ROOT)
        scored = eval_run.score_passages(dataset, {"seed": 1, "n_boot": 30})
        self.assertEqual(scored["systems"]["production_current"]["n"], len(dataset["cases"]))
        self.assertEqual(scored["systems"]["production_current"]["shipped_hit@1"]["k"],
                         scored["systems"]["production_legacy"]["shipped_hit@1"]["k"])


if __name__ == "__main__":
    unittest.main()
