"""Offline tests for the §3A.9g decision script and the iterative_coverage variant (synthetic; no model/search/network)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts", "tests"):
    sys.path.insert(0, str(ROOT / sub))

import eval_hard  # noqa: E402
import eval_v4_decide as d  # noqa: E402
import fresh_set  # noqa: E402
import search_evidence  # noqa: E402

OPTS = {"seed": 1, "n_boot": 200}
GOLD = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]
GOOD = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]


def recs(preds):
    return [{"id": f"c{i}", "gold": g, "pred": p} for i, (g, p) in enumerate(zip(GOLD, preds))]


def raw(tokens):
    return [{"id": f"c{i}", "judge_status": "completed", "call_usage": {"prompt_tokens": t, "completion_tokens": 0}}
            for i, t in enumerate(tokens)]


def run(base, arm, base_tokens=(1000,) * 6, arm_tokens=(1200,) * 6):
    return d.decide({"iterative": recs(base), "iterative_coverage": recs(arm)}, {"iterative": True, "iterative_coverage": True},
                    OPTS, raw={"iterative": raw(base_tokens), "iterative_coverage": raw(arm_tokens)})["decisions"][d.FLAG]


class DecisionTests(unittest.TestCase):
    def test_passes_with_more_correct_verdicts_and_modest_token_growth(self):
        out = run([None, "supported", "refuted", None, "insufficient_evidence", None], GOOD)
        self.assertTrue(out["passes"], out)
        self.assertEqual(out["action"], "turn on")

    def test_token_rule_blocks_more_than_fifty_percent_growth(self):
        out = run([None, "supported", "refuted", None, "insufficient_evidence", None], GOOD, arm_tokens=(1600,) * 6)
        self.assertFalse(out["checks"]["judge_tokens_rise_at_most_50_percent"])
        self.assertFalse(out["passes"])
        edge = run([None, "supported", "refuted", None, "insufficient_evidence", None], GOOD, arm_tokens=(1500,) * 6)
        self.assertTrue(edge["checks"]["judge_tokens_rise_at_most_50_percent"])      # exactly +50% is allowed

    def test_the_five_checks_still_apply(self):
        lost = ["supported", "supported", "refuted", None, "insufficient_evidence", "insufficient_evidence"]
        self.assertFalse(run(GOOD, lost)["passes"])
        false_sup = ["supported", "supported", "supported", "refuted", "insufficient_evidence", "insufficient_evidence"]
        self.assertFalse(run(GOOD, false_sup)["passes"])
        res = run([None] * 6, ["supported", "supported", "refuted", "refuted", "refuted", "refuted"])
        self.assertFalse(res["checks"]["decisive_wrong_not_up_by_more_than_one"])

    def test_not_decidable_until_both_finished(self):
        out = d.decide({"iterative": recs(GOOD), "iterative_coverage": recs(GOOD)}, {"iterative": True, "iterative_coverage": False}, OPTS, raw={})
        self.assertEqual(out["decisions"][d.FLAG]["action"], "not decidable yet")

    def test_judge_tokens_counts_only_judged_claims(self):
        claims = raw([100, 300]) + [{"id": "x", "judge_status": "not_run", "call_usage": {"prompt_tokens": 9999}}]
        self.assertEqual(d.judge_tokens(claims), {"judged": 2, "mean": 200.0})


class VariantTests(unittest.TestCase):
    def test_variant_is_registered_coverage_only_and_replayed(self):
        self.assertIn("iterative_coverage", eval_hard.VARIANTS)
        self.assertIn("iterative_coverage", eval_hard.ITERATIVE_VARIANTS)
        self.assertIn("iterative_coverage", eval_hard.RESELECT_PAGES)
        self.assertIn("iterative_coverage", eval_hard.REPLAY_ROUND2)
        self.assertNotIn("iterative_coverage", eval_hard.KEEP_JUDGEMENT)
        self.assertEqual(eval_hard.DEFAULT_SEED_FILE["iterative_coverage"], "pipeline_iterative.json")

    def test_only_the_coverage_flag_is_on_inside_the_variant(self):
        import recovery

        with eval_hard.VARIANTS["iterative_coverage"]():
            self.assertEqual(os.environ[recovery.COVERAGE_ENV], "on")
            self.assertEqual(os.environ[recovery.FALLBACK_ENV], "off")
            self.assertEqual(os.environ[recovery.SUBSPAN_ENV], "off")
        for name in ("iterative_fallback", "iterative_subspan", "iterative_both"):
            with eval_hard.VARIANTS[name]():
                self.assertEqual(os.environ[recovery.COVERAGE_ENV], "off", name)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(recovery.COVERAGE_ENV, None)
            with eval_hard.VARIANTS["iterative"]():
                self.assertFalse(recovery.coverage_enabled(), "the baseline arm runs with the default (off)")

    def test_seeded_arm_replays_round_two_without_any_live_search(self):
        from test_slice7 import CLAIM, Script, html

        cases = [{"id": "c1", "claim": CLAIM, "gold": "supported", "kind": "supported", "label_strength": "primary-source",
                  "sources": [{"url": "https://gov.example/c"}]}]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            live = Script()
            first = eval_hard.run_pipeline(cases, name="iterative", out_path=base / "pipeline_iterative.json", search=live.search,
                                           getter=html, complete=live.complete, cache_dir=base / "cache")
            self.assertEqual(first["claims"][0]["retrieval_rounds"]["status"], "adopted")

            def no_live_search(*a, **k):
                raise AssertionError("configured_search must not be called by a replayed arm")

            with mock.patch.object(search_evidence, "configured_search", no_live_search):
                second = eval_hard.run_pipeline(cases, name="iterative_coverage", out_path=base / "pipeline_iterative_coverage.json",
                                                seed=base / "pipeline_iterative.json", getter=html, complete=Script().complete,
                                                cache_dir=base / "cache")
            self.assertEqual(second["claims"][0]["retrieval_rounds"]["status"], "adopted")
            self.assertEqual(second["claims"][0]["verdict"], "supported")


class SetRegistrationTests(unittest.TestCase):
    def test_v4_runs_exactly_these_two_systems(self):
        self.assertEqual(fresh_set.SETS["fresh_set_v4"]["systems"], ("iterative", "iterative_coverage"))
        for older in ("fresh_set_v1", "fresh_set_v2", "fresh_set_v3"):
            self.assertNotIn("iterative_coverage", fresh_set.SETS[older]["systems"])


if __name__ == "__main__":
    unittest.main()
