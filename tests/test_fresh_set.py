"""Held-out fresh set: candidates integrity, label validation, freeze, run ledger and the eval_hard gate. Offline; no model call."""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import eval_hard  # noqa: E402
import fresh_set  # noqa: E402

REAL = ROOT / "data/dev/eval/fresh_set_v1"
OPTS = {"seed": 1, "n_boot": 50}


def _case(i: int, claim: str, **extra) -> dict:
    return {"id": f"x{i:02d}", "claim": claim, "topic": "t", "types": ["compound"], "pair": None,
            "suggested_sources": [{"url": "https://example.org/a"}],
            "drafter_suggestion": {"label": "supported", "confidence": "high", "basis": "b"},
            "human_label": None, "human_basis": None, **extra}


def _write_set(d: Path, labels: list[str | None], *, claims: list[str] | None = None) -> None:
    claims = claims or [f"Claim number {i} about something." for i in range(len(labels))]
    cases = [_case(i, c) for i, c in enumerate(claims)]
    (d / "candidates.json").write_text(json.dumps({"version": "t", "cases": cases}), encoding="utf-8")
    with (d / "labelling_sheet.csv").open("w", newline="", encoding="utf-8-sig") as h:
        w = csv.writer(h)
        w.writerow(["id", "claim", "suggested_sources", "notes", "human_label", "human_basis"])
        for case, lab in zip(cases, labels):
            w.writerow([case["id"], case["claim"], "u", "n", lab or "", "basis" if lab else ""])


class RealCandidatesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = json.loads((REAL / "candidates.json").read_text(encoding="utf-8"))
        cls.cases = cls.doc["cases"]

    def test_shape_and_balance(self) -> None:
        self.assertGreaterEqual(len(self.cases), 36)
        self.assertEqual(len({c["id"] for c in self.cases}), len(self.cases))
        counts = {k: sum(1 for c in self.cases if c["drafter_suggestion"]["label"] == k) for k in fresh_set.LABELS}
        self.assertEqual(sum(counts.values()), len(self.cases))
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 4, counts)

    def test_every_claim_has_sources_and_notes_and_no_human_label(self) -> None:
        for c in self.cases:
            self.assertTrue(1 <= len(c["suggested_sources"]) <= 3, c["id"])
            for s in c["suggested_sources"]:
                self.assertTrue(s["url"].startswith("https://"), c["id"])
            self.assertTrue(c["tricky_note"].strip() and c["drafter_suggestion"]["basis"].strip(), c["id"])
            self.assertIn(c["drafter_suggestion"]["label"], fresh_set.LABELS)
            self.assertIn(c["domain"], {"science", "policy", "sports", "tech", "economics"})
            self.assertIsNone(c["human_label"], "candidates.json never carries labels; Nancy's go in the sheet")
        self.assertEqual(fresh_set.read_candidates(REAL / "candidates.json")["version"], "fresh-set-v1")

    def test_no_overlap_with_hard_set_or_fixtures(self) -> None:
        hard = json.loads((ROOT / "data/dev/eval/hard_set.json").read_text(encoding="utf-8"))
        hard_claims = {c["claim"] for c in hard["cases"]}
        banned = ["Halzen", "IceCube", "Python 3.14", "Artemis", "Seahawks", "Hurricane Melissa", "iPhone 17", "Milan Cortina", "Federal Open Market",
                  "World Cup", "Super Bowl", "Chan Chan", "Heatwave", "heatwave", "Donaldjohanson", "dengue", "Harbor", "Nobel"]
        for c in self.cases:
            self.assertNotIn(c["claim"], hard_claims)
            for word in banned:
                self.assertNotIn(word, c["claim"], c["id"])

    def test_sheet_is_blind_and_matches_candidates(self) -> None:
        with (REAL / "labelling_sheet.csv").open(newline="", encoding="utf-8-sig") as h:
            rows = list(csv.DictReader(h))
        self.assertEqual(list(rows[0]), ["id", "claim", "suggested_sources", "notes", "human_label", "human_basis"])
        self.assertEqual([r["id"] for r in rows], [c["id"] for c in self.cases])
        text = (REAL / "labelling_sheet.csv").read_text(encoding="utf-8-sig").lower()
        self.assertNotIn("drafter", text)
        for r, c in zip(rows, self.cases):
            self.assertEqual(r["claim"], c["claim"])

    def test_twins_are_not_adjacent_in_the_sheet(self) -> None:
        pairs: dict[str, list[int]] = {}
        for i, c in enumerate(self.cases):
            if c["pair"]:
                pairs.setdefault(c["pair"], []).append(i)
        for name, idx in pairs.items():
            self.assertEqual(len(idx), 2, name)
        self.assertGreater(sum(1 for idx in pairs.values() if abs(idx[0] - idx[1]) > 1), len(pairs) // 2)

    def test_real_set_is_either_unlabelled_and_refused_or_fully_labelled(self) -> None:
        result = fresh_set.check(fresh_set.read_candidates(REAL / "candidates.json"), fresh_set.read_sheet(REAL / "labelling_sheet.csv"))
        if result["unlabelled"] or result["problems"]:
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.validate()
        else:
            self.assertEqual(len(result["labels"]), len(self.cases))


class ValidatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_unlabelled_set_is_refused_and_counts_missing(self) -> None:
        _write_set(self.dir, ["supported", None, "refuted", ""])
        with self.assertRaises(fresh_set.FreshSetError) as ctx:
            fresh_set.validate(self.dir)
        self.assertIn("2 of 4 claims have no human_label", str(ctx.exception))
        self.assertIn("x01", str(ctx.exception))

    def test_invalid_label_edited_claim_missing_and_extra_ids_are_all_reported(self) -> None:
        _write_set(self.dir, ["supported", "maybe", "refuted"])
        rows = fresh_set.read_sheet(self.dir / "labelling_sheet.csv")
        rows[2]["claim"] = "Claim number 2 but edited to fit."
        rows.pop(0)
        rows.append({"id": "zzz", "claim": "x", "human_label": "refuted", "human_basis": ""})
        result = fresh_set.check(fresh_set.read_candidates(self.dir / "candidates.json"), rows)
        text = " | ".join(result["problems"])
        self.assertIn("'maybe' is not one of", text)
        self.assertIn("claim text in the sheet differs", text)
        self.assertIn("x00: missing from the sheet", text)
        self.assertIn("zzz: in the sheet but not in candidates.json", text)

    def test_duplicate_sheet_row_is_a_problem(self) -> None:
        _write_set(self.dir, ["supported", "refuted"])
        rows = fresh_set.read_sheet(self.dir / "labelling_sheet.csv")
        result = fresh_set.check(fresh_set.read_candidates(self.dir / "candidates.json"), rows + [rows[0]])
        self.assertTrue(any("more than once" in p for p in result["problems"]))

    def test_label_spelling_is_normalised_and_bom_is_read(self) -> None:
        _write_set(self.dir, ["Supported", " REFUTED ", "Insufficient Evidence", "insufficient-evidence"])
        result = fresh_set.validate(self.dir)
        self.assertEqual(result["counts"], {"supported": 1, "refuted": 1, "insufficient_evidence": 2})

    def test_gold_comes_only_from_the_human_label_never_the_drafter(self) -> None:
        _write_set(self.dir, ["refuted", "insufficient_evidence", "supported"])  # drafter said "supported" for all
        doc = fresh_set.to_eval_doc(fresh_set.validate(self.dir))
        self.assertEqual([c["gold"] for c in doc["cases"]], ["refuted", "insufficient_evidence", "supported"])
        self.assertEqual([c["kind"] for c in doc["cases"]], ["edited_refuted", "unverifiable", "supported"])
        self.assertTrue(all(c["sources"] == [] for c in doc["cases"]), "suggested URLs must not become gold retrieval targets")
        self.assertTrue(doc["held_out"] and doc["written_before_any_system_run"])
        for row in eval_hard.search_cases(doc["cases"]):
            self.assertEqual(set(row), {"id", "claim", "human_label"})

    def test_candidates_with_a_human_label_are_refused(self) -> None:
        _write_set(self.dir, ["supported"])
        doc = json.loads((self.dir / "candidates.json").read_text())
        doc["cases"][0]["human_label"] = "supported"
        (self.dir / "candidates.json").write_text(json.dumps(doc))
        with self.assertRaises(fresh_set.FreshSetError):
            fresh_set.read_candidates(self.dir / "candidates.json")


class FreezeAndLedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        _write_set(self.dir, ["supported", "refuted", "insufficient_evidence"])

    def test_freeze_writes_hash_and_is_idempotent(self) -> None:
        a = fresh_set.freeze(self.dir)
        b = fresh_set.freeze(self.dir)
        self.assertEqual(a, b)
        self.assertEqual(a["sheet_sha256"], fresh_set.sheet_sha256(self.dir))
        self.assertEqual(a["counts"], {"supported": 1, "refuted": 1, "insufficient_evidence": 1})

    def test_labels_cannot_change_after_a_run_started(self) -> None:
        fresh_set.freeze(self.dir)
        fresh_set.reserve_run("shipped", self.dir / "run1", self.dir)
        sheet = self.dir / "labelling_sheet.csv"
        sheet.write_text(sheet.read_text(encoding="utf-8-sig").replace("refuted", "supported", 1), encoding="utf-8")
        with self.assertRaises(fresh_set.FreshSetError) as ctx:
            fresh_set.freeze(self.dir)
        self.assertIn("labels changed after a run", str(ctx.exception))

    def test_labels_may_still_be_corrected_before_any_run(self) -> None:
        old = fresh_set.freeze(self.dir)
        sheet = self.dir / "labelling_sheet.csv"
        sheet.write_text(sheet.read_text(encoding="utf-8-sig").replace("refuted", "supported", 1), encoding="utf-8")
        new = fresh_set.freeze(self.dir)
        self.assertNotEqual(old["sheet_sha256"], new["sheet_sha256"])

    def test_only_preregistered_systems_each_once(self) -> None:
        run = self.dir / "run1"
        fresh_set.reserve_run("direct", run, self.dir)
        fresh_set.reserve_run("direct", run, self.dir)  # resuming the same run directory is fine
        with self.assertRaises(fresh_set.FreshSetError):
            fresh_set.reserve_run("direct", self.dir / "run2", self.dir)
        for name in ("skeptic", "multi_passage", "shipped_compound"):
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.reserve_run(name, run, self.dir)
        ledger = json.loads((self.dir / "runs_ledger.json").read_text())
        self.assertEqual([r["system"] for r in ledger["runs"]], ["direct"])


class EvalHardGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(fresh_set, "SET_DIR", self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_load_cases_refuses_unlabelled_set(self) -> None:
        _write_set(self.dir, ["supported", None])
        with self.assertRaises(SystemExit) as ctx:
            eval_hard.load_cases("fresh_set_v1")
        self.assertIn("refusing to run", str(ctx.exception))

    def test_main_refuses_before_any_work_when_unlabelled(self) -> None:
        _write_set(self.dir, [None, None])
        with mock.patch.object(eval_hard, "run_direct") as direct, mock.patch.object(eval_hard, "run_pipeline") as pipe:
            with self.assertRaises(SystemExit):
                eval_hard.main(["--set", "fresh_set_v1", "--systems", "direct,shipped"])
        direct.assert_not_called()
        pipe.assert_not_called()
        self.assertFalse((self.dir / "runs_ledger.json").exists())
        self.assertFalse((self.dir / "labels_frozen.json").exists())

    def test_labelled_set_loads_and_scores_with_the_existing_scorer(self) -> None:
        _write_set(self.dir, ["supported", "refuted", "insufficient_evidence"])
        doc = eval_hard.load_cases("fresh_set_v1")
        self.assertEqual(len(doc["cases"]), 3)
        recs = [{"id": c["id"], "gold": c["gold"], "pred": c["gold"], "pred_raw": c["gold"], "citation_saved_passed": None,
                 "citation_recheck": None, "score": None, "latency_s": None, "tokens": None} for c in doc["cases"]]
        s = eval_hard.score_system(recs, doc["cases"], OPTS)
        self.assertEqual(s["n"], 3)
        self.assertEqual(s["false_supported"]["k"], 0)
        self.assertTrue((self.dir / "labels_frozen.json").exists())

    def test_live_run_of_a_non_preregistered_system_is_refused(self) -> None:
        _write_set(self.dir, ["supported", "refuted"])
        with mock.patch.object(eval_hard, "run_pipeline") as pipe, mock.patch.object(eval_hard, "run_direct"):
            with self.assertRaises(SystemExit):
                eval_hard.main(["--set", "fresh_set_v1", "--systems", "skeptic", "--run-dir", str(self.dir / "r")])
        pipe.assert_not_called()

    def test_limit_is_not_allowed_on_the_held_out_set(self) -> None:
        _write_set(self.dir, ["supported", "refuted"])
        with self.assertRaises(SystemExit):
            eval_hard.main(["--set", "fresh_set_v1", "--systems", "direct", "--limit", "1"])


if __name__ == "__main__":
    unittest.main()
