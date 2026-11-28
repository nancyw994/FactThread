"""Offline tests for the §3A.9d decision script (synthetic records; no run files, model or network)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts"):
    sys.path.insert(0, str(ROOT / sub))

import eval_v2_decide as d  # noqa: E402

OPTS = {"seed": 1, "n_boot": 200}
GOLD = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]


def recs(preds):
    return [{"id": f"c{i}", "gold": g, "pred": p} for i, (g, p) in enumerate(zip(GOLD, preds))]


def run(base, sub, both=None):
    r = {"iterative": recs(base), "iterative_subspan": recs(sub)}
    done = {"iterative": True, "iterative_subspan": True}
    if both is not None:
        r["iterative_both"], done["iterative_both"] = recs(both), True
    return d.decide(r, done, OPTS)


class DecisionTests(unittest.TestCase):
    def test_subspan_passes_when_it_only_adds_correct_verdicts(self) -> None:
        base = [None, "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]
        sub = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]
        out = run(base, sub)
        self.assertTrue(out["decisions"]["FACTTHREAD_CITATION_SUBSPAN"]["passes"])
        self.assertEqual(out["decisions"]["FACTTHREAD_PASSAGE_FALLBACK"]["action"], "not decidable yet")

    def test_a_lost_verdict_or_extra_false_supported_blocks(self) -> None:
        base = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]
        lost = ["supported", "supported", "refuted", None, "insufficient_evidence", "insufficient_evidence"]
        self.assertFalse(run(base, lost)["decisions"]["FACTTHREAD_CITATION_SUBSPAN"]["passes"])
        fs = ["supported", "supported", "supported", "refuted", "insufficient_evidence", "insufficient_evidence"]
        self.assertFalse(run(base, fs)["decisions"]["FACTTHREAD_CITATION_SUBSPAN"]["passes"])

    def test_fallback_alone_never_turns_subspan_on(self) -> None:
        base = [None, None, "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]
        sub = list(base)
        both = ["supported", "supported", "refuted", "refuted", "insufficient_evidence", "insufficient_evidence"]
        out = run(base, sub, both)
        self.assertFalse(out["decisions"]["FACTTHREAD_CITATION_SUBSPAN"]["passes"])  # equal accuracy, equal decisive recall
        self.assertTrue(out["decisions"]["FACTTHREAD_PASSAGE_FALLBACK"]["passes"])
        self.assertTrue(out["decisions"]["FACTTHREAD_PASSAGE_FALLBACK"]["action"].startswith("stay off"))

    def test_unfinished_arm_is_not_decidable(self) -> None:
        r = {"iterative": recs(GOLD), "iterative_subspan": recs(GOLD)}
        out = d.decide(r, {"iterative": True, "iterative_subspan": False}, OPTS)
        self.assertEqual(out["decisions"]["FACTTHREAD_CITATION_SUBSPAN"]["action"], "not decidable yet")

    def test_finished_requires_settled_claims(self) -> None:
        ok = {"judge_status": "completed", "fetch_status": "ok", "retrieval_rounds": {"status": "not_triggered"}}
        none = {"judge_status": "not_run", "fetch_status": "passage_not_found", "retrieval_rounds": {"status": "no_new_pages"}}
        waiting = {"judge_status": "not_run", "fetch_status": None}
        pending = {**ok, "retrieval_rounds": {"status": "pending"}}
        self.assertTrue(d.finished([ok, none], 2))
        self.assertFalse(d.finished([ok, waiting], 2))
        self.assertFalse(d.finished([ok, pending], 2))
        self.assertFalse(d.finished([ok], 2))


if __name__ == "__main__":
    unittest.main()
