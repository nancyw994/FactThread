"""Offline tests for the §3A.9e decision script and the round-2 replay seeding (synthetic; no model, search or network)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts", "tests"):
    sys.path.insert(0, str(ROOT / sub))

import eval_hard  # noqa: E402
import eval_v3_decide as d  # noqa: E402
import search_evidence  # noqa: E402

OPTS = {"seed": 1, "n_boot": 200}
GOLD = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]


def recs(preds):
    return [{"id": f"c{i}", "gold": g, "pred": p} for i, (g, p) in enumerate(zip(GOLD, preds))]


def run(base, arm):
    return d.decide({"iterative": recs(base), "iterative_fallback": recs(arm)}, {"iterative": True, "iterative_fallback": True}, OPTS)


class DecisionTests(unittest.TestCase):
    def test_passes_when_it_only_adds_correct_verdicts(self) -> None:
        base = [None, "supported", "refuted", None, "insufficient_evidence", None]
        arm = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]
        out = run(base, arm)["decisions"][d.FLAG]
        self.assertTrue(out["passes"], out)
        self.assertEqual(out["action"], "turn on")

    def test_each_blocker_keeps_it_off(self) -> None:
        good = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]
        lost = ["supported", "supported", "refuted", None, "insufficient_evidence", "insufficient_evidence"]
        self.assertFalse(run(good, lost)["decisions"][d.FLAG]["passes"])  # lost verdict (also lower accuracy)
        false_sup = ["supported", "supported", "supported", "refuted", "insufficient_evidence", "insufficient_evidence"]
        self.assertFalse(run(good, false_sup)["decisions"][d.FLAG]["passes"])
        base = [None, None, None, None, None, None]
        two_confident_errors = ["supported", "supported", "refuted", "refuted", "refuted", "refuted"]  # 2 wrong decisive, accuracy up
        res = run(base, two_confident_errors)["decisions"][d.FLAG]
        self.assertEqual(res["decisive_wrong_change"], 2)
        self.assertFalse(res["checks"]["decisive_wrong_not_up_by_more_than_one"])
        self.assertFalse(res["passes"])

    def test_one_new_confident_error_is_tolerated_if_everything_else_passes(self) -> None:
        base = [None, None, None, None, None, None]
        arm = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "refuted"]
        res = run(base, arm)["decisions"][d.FLAG]
        self.assertEqual(res["decisive_wrong_change"], 1)
        self.assertTrue(res["passes"])

    def test_not_decidable_until_both_finished(self) -> None:
        out = d.decide({"iterative": recs(GOLD), "iterative_fallback": recs(GOLD)}, {"iterative": True, "iterative_fallback": False}, OPTS)
        self.assertEqual(out["decisions"][d.FLAG]["action"], "not decidable yet")


class GapTests(unittest.TestCase):
    def test_replay_gap_lists_claims_triggered_only_in_the_arm(self) -> None:
        base = [{"id": "a", "retrieval_rounds": {"round2": {"new_urls": ["u"]}}}, {"id": "b", "retrieval_rounds": {"trigger": None}}, {"id": "c"}]
        arm = [{"id": "a", "retrieval_rounds": {"trigger": "x", "round2": {"status": "judged"}}},
               {"id": "b", "retrieval_rounds": {"trigger": "no_relevant_passage", "round2": {"status": "no_new_pages"}}},
               {"id": "c", "retrieval_rounds": {"trigger": None}}]
        self.assertEqual(d.replay_gap(base, arm), ["b"])


class ReplayTests(unittest.TestCase):
    def _saved(self, base: Path) -> Path:
        saved = {"claims": [
            {"id": "c1", "fetches": [{"url": "https://gov.example/c", "title": "Gov record", "round": 2}],
             "retrieval_rounds": {"round2": {"queries": ["q one", "q two"], "new_urls": ["https://gov.example/c"]}}},
            {"id": "c2", "fetches": [], "retrieval_rounds": {"round2": {"queries": ["q three"], "new_urls": []}}},
            {"id": "c3", "fetches": []},
        ]}
        path = base / "pipeline_iterative.json"
        path.write_text(json.dumps(saved), encoding="utf-8")
        return path

    def test_replay_maps_round2_queries_to_saved_pages_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            replay = eval_hard.round2_replay(self._saved(Path(tmp)))
        self.assertEqual(set(replay), {"q one", "q two"})
        self.assertEqual(replay["q one"], [{"url": "https://gov.example/c", "title": "Gov record", "quote": ""}])
        search = eval_hard.replay_search(replay)
        self.assertEqual(search("q two", 5)[1], None)
        self.assertEqual(search("never ran", 5), ([], None))
        self.assertEqual(len(search("q one", 0)[0]), 0)

    def test_variant_is_registered_fallback_only_and_replayed(self) -> None:
        self.assertIn("iterative_fallback", eval_hard.VARIANTS)
        self.assertIn("iterative_fallback", eval_hard.ITERATIVE_VARIANTS)
        self.assertIn("iterative_fallback", eval_hard.RESELECT_PAGES)
        self.assertIn("iterative_fallback", eval_hard.REPLAY_ROUND2)
        self.assertNotIn("iterative_fallback", eval_hard.KEEP_JUDGEMENT)
        self.assertEqual(eval_hard.DEFAULT_SEED_FILE["iterative_fallback"], "pipeline_iterative.json")
        self.assertNotIn("iterative_subspan", eval_hard.REPLAY_ROUND2, "the v2 arms ran with a live round 2 and stay as run")

    def test_only_the_fallback_flag_is_on_inside_the_variant(self) -> None:
        import os
        import recovery

        with eval_hard.VARIANTS["iterative_fallback"]():
            self.assertEqual(os.environ[recovery.FALLBACK_ENV], "on")
            self.assertEqual(os.environ[recovery.SUBSPAN_ENV], "off")

    def test_seeded_arm_replays_round_two_without_any_live_search(self) -> None:
        from test_slice7 import CLAIM, Script, html

        cases = [{"id": "c1", "claim": CLAIM, "gold": "supported", "kind": "supported", "label_strength": "primary-source",
                  "sources": [{"url": "https://gov.example/c"}]}]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            live = Script()
            first = eval_hard.run_pipeline(cases, name="iterative", out_path=base / "pipeline_iterative.json", search=live.search,
                                           getter=html, complete=live.complete, cache_dir=base / "cache")
            self.assertEqual(first["claims"][0]["retrieval_rounds"]["status"], "adopted")
            self.assertTrue(live.round2_queries, "baseline round 2 searched live")
            arm = Script()

            def no_live_search(*a, **k):
                raise AssertionError("configured_search must not be called by a replayed arm")

            with mock.patch.object(search_evidence, "configured_search", no_live_search):
                second = eval_hard.run_pipeline(cases, name="iterative_fallback", out_path=base / "pipeline_iterative_fallback.json",
                                                seed=base / "pipeline_iterative.json", getter=html, complete=arm.complete,
                                                cache_dir=base / "cache")
            claim = second["claims"][0]
            self.assertEqual(claim["retrieval_rounds"]["status"], "adopted", claim["retrieval_rounds"])
            self.assertEqual(claim["verdict"], "supported")
            self.assertEqual(claim["retrieval_rounds"]["round2"]["new_urls"], first["claims"][0]["retrieval_rounds"]["round2"]["new_urls"])


if __name__ == "__main__":
    unittest.main()
