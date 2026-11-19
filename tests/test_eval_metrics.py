"""Metric formulas, checked against hand-computed values (no files, no network)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import eval_metrics as m  # noqa: E402

GOLD = ["supported", "supported", "refuted", "insufficient_evidence", "insufficient_evidence", "refuted"]
PRED = ["supported", "refuted", "refuted", "supported", "insufficient_evidence", None]


class VerdictMetricTests(unittest.TestCase):
    def test_accuracy_counts_missing_verdict_as_wrong(self) -> None:
        self.assertAlmostEqual(m.accuracy(GOLD, PRED), 3 / 6)

    def test_per_class_and_macro_f1(self) -> None:
        labels = m.label_set(GOLD, PRED)
        self.assertEqual(labels, ["insufficient_evidence", "refuted", "supported"])
        table = m.per_class(GOLD, PRED, labels)
        self.assertAlmostEqual(table["supported"]["f1"], 0.5)
        self.assertAlmostEqual(table["refuted"]["f1"], 0.5)  # the None prediction is a false negative, not a class
        self.assertAlmostEqual(table["insufficient_evidence"]["precision"], 1.0)
        self.assertAlmostEqual(table["insufficient_evidence"]["f1"], 2 * 1.0 * 0.5 / 1.5)
        self.assertAlmostEqual(m.macro_f1(GOLD, PRED), (0.5 + 0.5 + 2 / 3) / 3)

    def test_label_absent_from_a_resample_is_skipped_not_zero(self) -> None:
        self.assertEqual(m.per_class(["supported"], ["supported"], ["supported", "refuted"])["refuted"]["f1"], None)
        self.assertAlmostEqual(m.macro_f1(["supported"], ["supported"], ["supported", "refuted"]), 1.0)

    def test_false_supported_counts_only_published_supported_on_non_supported_gold(self) -> None:
        self.assertEqual(m.false_supported(GOLD, PRED), (1, 4))
        self.assertAlmostEqual(m.false_supported_rate(GOLD, PRED), 0.25)
        self.assertIsNone(m.false_supported_rate(["supported"], ["supported"]))

    def test_coverage_and_selective_risk(self) -> None:
        self.assertAlmostEqual(m.coverage(PRED), 4 / 6)  # insufficient_evidence and None are abstentions
        self.assertAlmostEqual(m.selective_risk(GOLD, PRED), 2 / 4)
        self.assertTrue(m.is_decisive("not_verifiable"))  # a decision about claim type, not an abstention
        self.assertFalse(m.is_decisive("insufficient_evidence"))
        self.assertIsNone(m.selective_risk(["supported"], ["insufficient_evidence"]))

    def test_abstention_profile(self) -> None:
        profile = m.abstention_profile(GOLD, PRED)
        self.assertAlmostEqual(profile["abstained_when_gold_insufficient"], 1 / 2)
        self.assertAlmostEqual(profile["abstained_when_gold_decisive"], 1 / 4)

    def test_confusion_matrix(self) -> None:
        table = m.confusion(GOLD, PRED)
        self.assertEqual(table["refuted"], {"no_verdict": 1, "refuted": 1})
        self.assertEqual(table["insufficient_evidence"], {"insufficient_evidence": 1, "supported": 1})


class RiskCoverageTests(unittest.TestCase):
    def test_curve_points_and_area(self) -> None:
        gold = ["supported", "supported", "refuted", "refuted"]
        pred = ["supported", "supported", "supported", "refuted"]
        curve = m.risk_coverage_curve(gold, pred, [0.9, 0.8, 0.7, 0.6])
        self.assertEqual([p["answered"] for p in curve["points"]], [1, 2, 3, 4])
        self.assertAlmostEqual(curve["points"][2]["risk"], 1 / 3)
        self.assertAlmostEqual(curve["points"][3]["risk"], 1 / 4)
        self.assertAlmostEqual(curve["aurc"], 0.25 * (1 / 3) / 2 + 0.25 * (1 / 3 + 0.25) / 2)

    def test_ties_are_answered_together_and_unscored_items_never(self) -> None:
        curve = m.risk_coverage_curve(["supported", "refuted", "supported"], ["supported", "supported", "supported"], [0.5, 0.5, None])
        self.assertEqual(len(curve["points"]), 1)
        self.assertEqual(curve["points"][0]["answered"], 2)
        self.assertAlmostEqual(curve["points"][0]["coverage"], 2 / 3)

    def test_empty_when_nothing_is_scored(self) -> None:
        self.assertEqual(m.risk_coverage_curve(["supported"], ["supported"], [None])["points"], [])


class RetrievalMetricTests(unittest.TestCase):
    def test_recall_at_k_and_mrr(self) -> None:
        ranked = [["a", "b", "c"], ["d", "e"], ["x"]]
        relevant = [{"c"}, {"d"}, set()]  # a query without a gold item is skipped
        self.assertAlmostEqual(m.recall_at_k(ranked, relevant, 1), 0.5)
        self.assertAlmostEqual(m.recall_at_k(ranked, relevant, 3), 1.0)
        self.assertAlmostEqual(m.mean_reciprocal_rank(ranked, relevant), (1 / 3 + 1) / 2)


class IntervalTests(unittest.TestCase):
    def test_percentile_interpolates(self) -> None:
        self.assertAlmostEqual(m.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertAlmostEqual(m.percentile([1, 2, 3, 4], 95), 3.85)
        self.assertIsNone(m.percentile([], 50))

    def test_wilson_interval_for_zero_successes(self) -> None:
        ci = m.wilson_ci(0, 10)
        self.assertEqual(ci["lo"], 0.0)
        self.assertAlmostEqual(ci["hi"], 1.96**2 / (10 + 1.96**2), places=4)
        self.assertEqual(m.wilson_ci(0, 0)["point"], None)

    def test_bootstrap_is_deterministic_for_a_seed_and_varies_across_seeds(self) -> None:
        items = [1.0, 0.0, 1.0, 1.0, 0.0, 1.0, 0.0, 1.0, 1.0, 1.0, 0.0, 1.0]
        stat = lambda s: sum(s) / len(s)  # noqa: E731
        a = m.bootstrap_ci(items, stat, n_boot=300, seed=7)
        b = m.bootstrap_ci(items, stat, n_boot=300, seed=7)
        c = m.bootstrap_ci(items, stat, n_boot=300, seed=8)
        self.assertEqual(a, b)
        self.assertNotEqual((a["lo"], a["hi"]), (c["lo"], c["hi"]))
        self.assertLessEqual(a["lo"], a["point"])
        self.assertGreaterEqual(a["hi"], a["point"])

    def test_bootstrap_of_constant_data_collapses_and_small_n_is_flagged(self) -> None:
        ci = m.bootstrap_ci([1.0, 1.0, 1.0], lambda s: sum(s) / len(s), n_boot=50, seed=1)
        self.assertEqual((ci["lo"], ci["hi"]), (1.0, 1.0))
        self.assertIn("not meaningful", ci["ci_note"])
        self.assertIsNone(m.ci_note(100))

    def test_bootstrap_handles_empty_input(self) -> None:
        self.assertIsNone(m.bootstrap_ci([], lambda s: 1.0)["point"])


if __name__ == "__main__":
    unittest.main()
