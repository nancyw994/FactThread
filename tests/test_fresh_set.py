"""Held-out fresh set: candidates integrity, label validation, freeze, run ledger and the eval_hard gate. Offline; no model call."""

from __future__ import annotations

import csv
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import eval_hard  # noqa: E402
import fresh_set  # noqa: E402
__import__("sys").path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))  # tests/ helpers
import private_data  # noqa: E402  (tests/: private-only data rule)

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


# --- additions for fresh_set_v2 (appended to tests/test_fresh_set.py) ---

REAL_V2 = ROOT / "data/dev/eval/fresh_set_v2"
V1_TOPIC_BANNED = [
    "Halzen", "IceCube", "Python 3.14", "Artemis", "Seahawks", "Hurricane Melissa", "iPhone 17",
    "Milan Cortina", "Federal Open Market", "World Cup", "Super Bowl", "Chan Chan", "Heatwave",
    "heatwave", "Donaldjohanson", "dengue", "Harbor", "Nobel",
    "Nintendo", "Switch 2", "World Series", "Yamamoto", "Ohtani", "Dodgers", "Blue Jays",
    "Knicks", "Spurs", "Brunson", "Windows 10", "Extended Security Updates",
    "Yeztugo", "lenacapavir", "Gilead", "Ballon d'Or", "Dembélé", "Yamal",
    "3I/ATLAS", "Learning Resources", "IEEPA", "Wimbledon", "Sinner", "Zverev",
    "EU AI Act", "Cheyava", "Sapphire Canyon", "Perseverance",
    "Bitcoin", "TikTok spent", "unemployment rate for October 2025",
    "PFAS", "first-time homebuyer", "Rubio",
]


class RealCandidatesV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = json.loads((REAL_V2 / "candidates.json").read_text(encoding="utf-8"))
        cls.cases = cls.doc["cases"]

    def test_shape_and_balance(self) -> None:
        self.assertEqual(len(self.cases), 40)
        self.assertEqual(len({c["id"] for c in self.cases}), 40)
        counts = {k: sum(1 for c in self.cases if c["drafter_suggestion"]["label"] == k) for k in fresh_set.LABELS}
        self.assertEqual(sum(counts.values()), 40)
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 4, counts)
        self.assertEqual(counts["supported"], 13)
        self.assertEqual(counts["refuted"], 13)
        self.assertEqual(counts["insufficient_evidence"], 14)

    def test_every_claim_has_sources_and_notes_and_no_human_label(self) -> None:
        for c in self.cases:
            self.assertTrue(1 <= len(c["suggested_sources"]) <= 3, c["id"])
            for s in c["suggested_sources"]:
                self.assertTrue(s["url"].startswith("https://"), c["id"])
            self.assertTrue(c["tricky_note"].strip() and c["drafter_suggestion"]["basis"].strip(), c["id"])
            self.assertIn(c["drafter_suggestion"]["label"], fresh_set.LABELS)
            self.assertIn(c["domain"], {"science", "policy", "sports", "tech", "economics"})
            self.assertIsNone(c["human_label"], "candidates.json never carries labels; Nancy's go in the sheet")
        self.assertEqual(fresh_set.read_candidates(REAL_V2 / "candidates.json")["version"], "fresh-set-v2")

    def test_no_overlap_with_hard_set_v1_or_fixtures(self) -> None:
        hard = json.loads((ROOT / "data/dev/eval/hard_set.json").read_text(encoding="utf-8"))
        v1 = json.loads((REAL / "candidates.json").read_text(encoding="utf-8"))
        taken = {c["claim"] for c in hard["cases"]} | {c["claim"] for c in v1["cases"]}
        for c in self.cases:
            self.assertNotIn(c["claim"], taken, c["id"])
            for word in V1_TOPIC_BANNED:
                self.assertNotIn(word, c["claim"], f"{c['id']} contains banned topic {word!r}")

    def test_sheet_is_blind_and_matches_candidates(self) -> None:
        with (REAL_V2 / "labelling_sheet.csv").open(newline="", encoding="utf-8-sig") as h:
            rows = list(csv.DictReader(h))
        self.assertEqual(list(rows[0]), ["id", "claim", "suggested_sources", "notes", "human_label", "human_basis"])
        self.assertEqual([r["id"] for r in rows], [c["id"] for c in self.cases])
        text = (REAL_V2 / "labelling_sheet.csv").read_text(encoding="utf-8-sig").lower()
        self.assertNotIn("drafter", text)
        for r, c in zip(rows, self.cases):
            self.assertEqual(r["claim"], c["claim"])
            self.assertIn((r.get("human_label") or "").strip(), ("",) + tuple(fresh_set.LABELS))  # blank until labelled, then human labels only

    def test_twins_are_not_adjacent_in_the_sheet(self) -> None:
        pairs: dict[str, list[int]] = {}
        for i, c in enumerate(self.cases):
            if c["pair"]:
                pairs.setdefault(c["pair"], []).append(i)
        for name, idx in pairs.items():
            self.assertEqual(len(idx), 2, name)
        self.assertGreater(sum(1 for idx in pairs.values() if abs(idx[0] - idx[1]) > 1), len(pairs) // 2)

    def test_real_set_is_labelled_or_refused(self) -> None:
        result = fresh_set.check(fresh_set.read_candidates(REAL_V2 / "candidates.json"), fresh_set.read_sheet(REAL_V2 / "labelling_sheet.csv"))
        if result["unlabelled"]:
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.validate(set_name="fresh_set_v2")
        else:
            self.assertEqual(fresh_set.validate(set_name="fresh_set_v2")["n"], 40)

    def test_status_cli_distinguishes_the_two_sets(self) -> None:
        status = fresh_set.status(set_name="fresh_set_v2")
        self.assertIn("fresh_set_v2:", status)
        self.assertTrue("NOT ready" in status or "READY to run" in status)


class V2LedgerAndEvalGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        _write_set(self.dir, ["supported", "refuted", "insufficient_evidence"])

    def test_v2_only_accepts_its_preregistered_systems(self) -> None:
        run = self.dir / "run1"
        fresh_set.reserve_run("iterative", run, self.dir, set_name="fresh_set_v2")
        fresh_set.reserve_run("iterative", run, self.dir, set_name="fresh_set_v2")
        fresh_set.reserve_run("iterative_subspan", run, self.dir, set_name="fresh_set_v2")
        fresh_set.reserve_run("iterative_both", run, self.dir, set_name="fresh_set_v2")
        for name in ("direct", "shipped", "skeptic", "multi_passage"):
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.reserve_run(name, run, self.dir, set_name="fresh_set_v2")
        with self.assertRaises(fresh_set.FreshSetError):
            fresh_set.reserve_run("iterative_subspan", self.dir / "run2", self.dir, set_name="fresh_set_v2")
        ledger = json.loads((self.dir / "runs_ledger.json").read_text())
        self.assertEqual([r["system"] for r in ledger["runs"]], ["iterative", "iterative_subspan", "iterative_both"])

    def test_v1_still_refuses_the_v2_systems(self) -> None:
        for name in ("iterative_subspan", "iterative_both"):
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.reserve_run(name, self.dir / "run1", self.dir)  # default = v1

    def test_eval_hard_v2_refuses_unlabelled_and_foreign_systems_and_limit(self) -> None:
        _write_set(self.dir, [None, None])
        with mock.patch.dict(fresh_set.SETS["fresh_set_v2"], {"dir": self.dir}):
            with self.assertRaises(SystemExit) as ctx:
                eval_hard.load_cases("fresh_set_v2")
            self.assertIn("refusing to run", str(ctx.exception))
            with mock.patch.object(eval_hard, "run_pipeline") as pipe, mock.patch.object(eval_hard, "run_direct"):
                with self.assertRaises(SystemExit):
                    eval_hard.main(["--set", "fresh_set_v2", "--systems", "iterative"])
            pipe.assert_not_called()
            self.assertFalse((self.dir / "runs_ledger.json").exists())
            _write_set(self.dir, ["supported", "refuted"])
            with mock.patch.object(eval_hard, "run_pipeline") as pipe, mock.patch.object(eval_hard, "run_direct"):
                with self.assertRaises(SystemExit):
                    eval_hard.main(["--set", "fresh_set_v2", "--systems", "direct", "--run-dir", str(self.dir / "r")])
            pipe.assert_not_called()
            with self.assertRaises(SystemExit):
                eval_hard.main(["--set", "fresh_set_v2", "--systems", "iterative", "--limit", "1"])

    def test_labelled_v2_loads_and_scores(self) -> None:
        _write_set(self.dir, ["supported", "refuted", "insufficient_evidence"])
        with mock.patch.dict(fresh_set.SETS["fresh_set_v2"], {"dir": self.dir}):
            doc = eval_hard.load_cases("fresh_set_v2")
        self.assertEqual(doc["version"], "fresh_set_v2")
        self.assertEqual(len(doc["cases"]), 3)
        recs = [{"id": c["id"], "gold": c["gold"], "pred": c["gold"], "pred_raw": c["gold"], "citation_saved_passed": None,
                 "citation_recheck": None, "score": None, "latency_s": None, "tokens": None} for c in doc["cases"]]
        s = eval_hard.score_system(recs, doc["cases"], OPTS)
        self.assertEqual(s["n"], 3)
        self.assertEqual(s["false_supported"]["k"], 0)
        self.assertTrue((self.dir / "labels_frozen.json").exists())
        frozen = json.loads((self.dir / "labels_frozen.json").read_text())
        self.assertEqual(frozen["version"], "fresh_set_v2")

    def test_recovery_flag_variants_are_registered_as_iterative(self) -> None:
        self.assertIn("iterative_subspan", eval_hard.VARIANTS)
        self.assertIn("iterative_both", eval_hard.VARIANTS)
        self.assertTrue(eval_hard.ITERATIVE_VARIANTS >= {"iterative", "iterative_subspan", "iterative_both"})
        self.assertNotIn("iterative_subspan", eval_hard.KEEP_JUDGEMENT)
        self.assertEqual(eval_hard.DEFAULT_SEED_FILE["iterative_subspan"], "pipeline_iterative.json")
        self.assertEqual(eval_hard.DEFAULT_SEED_FILE["iterative_both"], "pipeline_iterative.json")



class FlagArmSeedingTests(unittest.TestCase):
    """The flag arms reuse the round-1 SEARCH of the iterative run but re-read pages and re-select passages."""

    def test_reselect_seed_keeps_search_drops_pages_and_round2(self) -> None:
        import json as _json
        import eval_hard

        row = {"id": "c1", "queries": [{"query": "q"}], "candidates": [{"url": "u"}], "selected": [{"url": "u"}],
               "fetches": [{"url": "u", "passage": None}], "passages": [{"quote": "x"}], "sources": [1],
               "retrieval_rounds": {"status": "adopted"}, "fetch_status": "ok", "verdict": "supported", "judge_status": "completed"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pipeline_iterative.json"
            path.write_text(_json.dumps({"claims": [row]}), encoding="utf-8")
            seeded = eval_hard.seed_from(path, "v", keep_judgement=False, reselect_pages=True)["claims"][0]
        self.assertEqual((seeded["queries"], seeded["candidates"], seeded["selected"]), (row["queries"], row["candidates"], row["selected"]))
        for key in ("fetches", "passages", "sources", "retrieval_rounds", "fetch_status", "verdict"):
            self.assertNotIn(key, seeded)
        self.assertEqual(seeded["judge_status"], "not_run")
        self.assertTrue({"iterative_subspan", "iterative_both"} <= eval_hard.RESELECT_PAGES)
        self.assertNotIn("iterative", eval_hard.RESELECT_PAGES)

    def test_flag_arm_does_not_search_round_one_again(self) -> None:
        import eval_hard

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_slice7 import CLAIM, Script, html

        cases = [{"id": "c1", "claim": CLAIM, "gold": "supported", "kind": "supported", "label_strength": "primary-source",
                  "sources": [{"url": "https://gov.example/c"}]}]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            live = Script()
            eval_hard.run_pipeline(cases, name="iterative", out_path=base / "pipeline_iterative.json", search=live.search,
                                   getter=html, complete=live.complete, cache_dir=base / "cache")
            round1_queries = len(live.queries) - len(live.round2_queries)
            arm = Script()
            saved = eval_hard.run_pipeline(cases, name="iterative_subspan", out_path=base / "pipeline_iterative_subspan.json",
                                           seed=base / "pipeline_iterative.json", search=arm.search, getter=html,
                                           complete=arm.complete, cache_dir=base / "cache")
            self.assertEqual(len(arm.queries), len(arm.round2_queries), "the seeded arm searched only for round 2")
            self.assertGreaterEqual(round1_queries, 1)
            self.assertEqual(saved["claims"][0]["judge_status"], "completed")
            self.assertTrue(saved["claims"][0]["fetches"], "pages were read again from the cache")



REAL_V3 = ROOT / "data/dev/eval/fresh_set_v3"
# Topics already used by the hard set, fresh_set_v1 or fresh_set_v2 (v3 must not reuse them).
V2_TOPIC_BANNED = [
    "Champions League", "Paris Saint-Germain", "Arsenal", "Formula One", "Norris", "Verstappen", "Stanley Cup", "Golden Knights",
    "Carolina", "Tour de France", "Pogacar", "Bank of England", "Bank Rate", "ECB", "European Central Bank", "Ubuntu", "Canonical",
    "Copernicus", "ERA5", "WMO", "World Meteorological", "Digital Markets Act", "COP30", "Belém", "JDK", "Oracle", "Juice", "ESA's Juice",
    "Pixel", "Consumer Prices Index", "ONS", "McLaren", "UAE Team Emirates",
]


class RealCandidatesV3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = json.loads((REAL_V3 / "candidates.json").read_text(encoding="utf-8"))
        cls.cases = cls.doc["cases"]

    def test_shape_and_balance(self) -> None:
        self.assertEqual(len(self.cases), 40)
        self.assertEqual(len({c["id"] for c in self.cases}), 40)
        counts = {k: sum(1 for c in self.cases if c["drafter_suggestion"]["label"] == k) for k in fresh_set.LABELS}
        self.assertEqual((counts["supported"], counts["refuted"], counts["insufficient_evidence"]), (13, 13, 14))
        self.assertEqual(self.doc["version"], "fresh-set-v3")

    def test_every_claim_has_sources_and_notes_and_no_human_label(self) -> None:
        for c in self.cases:
            self.assertTrue(1 <= len(c["suggested_sources"]) <= 3, c["id"])
            for s in c["suggested_sources"]:
                self.assertTrue(s["url"].startswith("https://"), c["id"])
            self.assertTrue(c["tricky_note"].strip() and c["drafter_suggestion"]["basis"].strip() and c["sheet_note"].strip(), c["id"])
            self.assertIn(c["drafter_suggestion"]["label"], fresh_set.LABELS)
            self.assertIsNone(c["human_label"])
        self.assertEqual(fresh_set.read_candidates(REAL_V3 / "candidates.json")["version"], "fresh-set-v3")

    def test_no_overlap_with_earlier_sets_or_fixtures(self) -> None:
        hard = json.loads((ROOT / "data/dev/eval/hard_set.json").read_text(encoding="utf-8"))
        earlier = [c["claim"] for c in hard["cases"]]
        for path in (REAL, REAL_V2):
            earlier += [c["claim"] for c in json.loads((path / "candidates.json").read_text(encoding="utf-8"))["cases"]]
        taken = set(earlier)

        def grams(text: str) -> set[tuple[str, ...]]:
            w = text.lower().split()
            return {tuple(w[i:i + 6]) for i in range(len(w) - 5)}

        old_grams = set().union(*(grams(x) for x in earlier))
        for c in self.cases:
            self.assertNotIn(c["claim"], taken, c["id"])
            self.assertFalse(grams(c["claim"]) & old_grams, f"{c['id']} shares a 6-word phrase with an earlier set")
            for word in V1_TOPIC_BANNED + V2_TOPIC_BANNED:  # whole words ("Sinners" the film is not "Sinner" the tennis player)
                self.assertIsNone(re.search(r"\b" + re.escape(word) + r"\b", c["claim"]), f"{c['id']} contains banned topic {word!r}")

    def test_mix_of_hard_types_and_pairs(self) -> None:
        types = [t for c in self.cases for t in c["types"]]
        for needed in ("compound", "numeric_near_miss", "time_qualified", "attribution", "unverifiable_internal"):
            self.assertGreaterEqual(types.count(needed), 5, needed)
        pairs: dict[str, list[dict]] = {}
        for c in self.cases:
            if c["pair"]:
                pairs.setdefault(c["pair"], []).append(c)
        self.assertEqual(len(pairs), 10)
        for name, two in pairs.items():
            self.assertEqual(sorted(x["drafter_suggestion"]["label"] for x in two), ["refuted", "supported"], name)

    def test_sheet_is_blind_and_matches_candidates(self) -> None:
        with (REAL_V3 / "labelling_sheet.csv").open(newline="", encoding="utf-8-sig") as h:
            rows = list(csv.DictReader(h))
        self.assertEqual(list(rows[0]), ["id", "claim", "suggested_sources", "notes", "human_label", "human_basis"])
        self.assertEqual([r["id"] for r in rows], [c["id"] for c in self.cases])
        raw = (REAL_V3 / "labelling_sheet.csv").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "utf-8 with BOM, like v2")
        text = raw.decode("utf-8-sig").lower()
        for leak in ("drafter", "suggestion"):
            self.assertNotIn(leak, text)
        for r, c in zip(rows, self.cases):
            self.assertEqual(r["claim"], c["claim"])
            self.assertIn((r.get("human_label") or "").strip(), ("",) + tuple(fresh_set.LABELS))

    def test_twins_and_same_topic_claims_are_not_adjacent(self) -> None:
        by_topic: dict[str, list[int]] = {}
        for i, c in enumerate(self.cases):
            by_topic.setdefault(c["topic"], []).append(i)
        for topic, idx in by_topic.items():
            for a, b in zip(idx, idx[1:]):
                self.assertGreater(b - a, 1, f"{topic} claims are adjacent")
        pair_idx = {}
        for i, c in enumerate(self.cases):
            if c["pair"]:
                pair_idx.setdefault(c["pair"], []).append(i)
        for name, (a, b) in pair_idx.items():
            self.assertGreaterEqual(abs(a - b), 4, name)

    def test_real_set_is_labelled_or_refused(self) -> None:
        result = fresh_set.check(fresh_set.read_candidates(REAL_V3 / "candidates.json"), fresh_set.read_sheet(REAL_V3 / "labelling_sheet.csv"))
        if result["unlabelled"]:
            self.assertEqual(len(result["unlabelled"]), 40)
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.validate(set_name="fresh_set_v3")
            self.assertIn("NOT ready", fresh_set.status(set_name="fresh_set_v3"))
        else:
            self.assertEqual(fresh_set.validate(set_name="fresh_set_v3")["n"], 40)

    def test_builder_refuses_to_overwrite_a_labelled_sheet(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("build_v3", REAL_V3 / "build_candidates.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            with mock.patch.object(mod, "OUT_JSON", out / "c.json"), mock.patch.object(mod, "OUT_CSV", out / "s.csv"):
                self.assertEqual(mod.main(), 0)
                rows = list(csv.reader((out / "s.csv").open(encoding="utf-8-sig", newline="")))
                rows[1][4] = "supported"
                with (out / "s.csv").open("w", newline="", encoding="utf-8-sig") as h:
                    csv.writer(h).writerows(rows)
                self.assertEqual(mod.main(), 1)


class V3LedgerAndEvalGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        _write_set(self.dir, ["supported", "refuted", "insufficient_evidence"])

    def test_v3_accepts_only_its_two_systems_once_each(self) -> None:
        run = self.dir / "run1"
        fresh_set.reserve_run("iterative", run, self.dir, set_name="fresh_set_v3")
        fresh_set.reserve_run("iterative", run, self.dir, set_name="fresh_set_v3")  # resume in the same run dir
        fresh_set.reserve_run("iterative_fallback", run, self.dir, set_name="fresh_set_v3")
        for name in ("direct", "shipped", "iterative_subspan", "iterative_both"):
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.reserve_run(name, run, self.dir, set_name="fresh_set_v3")
        with self.assertRaises(fresh_set.FreshSetError):
            fresh_set.reserve_run("iterative_fallback", self.dir / "run2", self.dir, set_name="fresh_set_v3")
        ledger = json.loads((self.dir / "runs_ledger.json").read_text())
        self.assertEqual([r["system"] for r in ledger["runs"]], ["iterative", "iterative_fallback"])

    def test_earlier_sets_refuse_the_new_system(self) -> None:
        for set_name in ("fresh_set_v1", "fresh_set_v2"):
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.reserve_run("iterative_fallback", self.dir / "r", self.dir, set_name=set_name)

    def test_eval_hard_v3_refuses_unlabelled_foreign_systems_and_limit(self) -> None:
        _write_set(self.dir, [None, None])
        with mock.patch.dict(fresh_set.SETS["fresh_set_v3"], {"dir": self.dir}):
            with self.assertRaises(SystemExit) as ctx:
                eval_hard.load_cases("fresh_set_v3")
            self.assertIn("refusing to run", str(ctx.exception))
            with mock.patch.object(eval_hard, "run_pipeline") as pipe, mock.patch.object(eval_hard, "run_direct"):
                with self.assertRaises(SystemExit):
                    eval_hard.main(["--set", "fresh_set_v3", "--systems", "iterative"])
            pipe.assert_not_called()
            self.assertFalse((self.dir / "runs_ledger.json").exists())
            _write_set(self.dir, ["supported", "refuted"])
            with mock.patch.object(eval_hard, "run_pipeline") as pipe, mock.patch.object(eval_hard, "run_direct"):
                with self.assertRaises(SystemExit):
                    eval_hard.main(["--set", "fresh_set_v3", "--systems", "iterative_both", "--run-dir", str(self.dir / "r")])
            pipe.assert_not_called()
            with self.assertRaises(SystemExit):
                eval_hard.main(["--set", "fresh_set_v3", "--systems", "iterative", "--limit", "1"])

    def test_labelled_v3_loads_and_freezes(self) -> None:
        _write_set(self.dir, ["supported", "refuted", "insufficient_evidence"])
        with mock.patch.dict(fresh_set.SETS["fresh_set_v3"], {"dir": self.dir}):
            doc = eval_hard.load_cases("fresh_set_v3")
        self.assertEqual(doc["version"], "fresh_set_v3")
        self.assertEqual(len(doc["cases"]), 3)
        self.assertEqual(json.loads((self.dir / "labels_frozen.json").read_text())["version"], "fresh_set_v3")

REAL_V4 = ROOT / "data/dev/eval/fresh_set_v4"
# Topics already used by fresh_set_v3 (v4 must not reuse them).
V3_TOPIC_BANNED = [
    "Atlantic hurricane", "Australian Open", "Alcaraz", "Djokovic", "Masters Tournament", "Augusta", "Six Nations", "House midterm",
    "eastern Pacific", "Academy Awards", "Oscar", "Oscars", "Eurovision", "Hungary", "Hungarian", "Tisza", "Orban", "BepiColombo",
    "Mercury", "Booker", "Nvidia", "Starship", "SpaceX", "NOAA", "Hurricane", "World Rugby", "Democratic leaders",
]


class RealCandidatesV4Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = json.loads((REAL_V4 / "candidates.json").read_text(encoding="utf-8"))
        cls.cases = cls.doc["cases"]

    def test_shape_and_balance(self) -> None:
        self.assertEqual(len(self.cases), 40)
        self.assertEqual(len({c["id"] for c in self.cases}), 40)
        counts = {k: sum(1 for c in self.cases if c["drafter_suggestion"]["label"] == k) for k in fresh_set.LABELS}
        self.assertEqual((counts["supported"], counts["refuted"], counts["insufficient_evidence"]), (13, 13, 14))
        self.assertEqual(self.doc["version"], "fresh-set-v4")
        self.assertEqual(len({c["pair"] for c in self.cases if c["pair"]}), 10)

    def test_every_claim_has_sources_and_notes_and_no_human_label(self) -> None:
        for c in self.cases:
            self.assertTrue(1 <= len(c["suggested_sources"]) <= 3, c["id"])
            for s in c["suggested_sources"]:
                self.assertTrue(s["url"].startswith("https://"), c["id"])
            self.assertTrue(c["tricky_note"].strip() and c["drafter_suggestion"]["basis"].strip() and c["sheet_note"].strip(), c["id"])
            self.assertIn(c["drafter_suggestion"]["label"], fresh_set.LABELS)
            self.assertIsNone(c["human_label"])
        self.assertEqual(fresh_set.read_candidates(REAL_V4 / "candidates.json")["version"], "fresh-set-v4")

    def test_no_overlap_with_earlier_sets_or_fixtures(self) -> None:
        hard = json.loads((ROOT / "data/dev/eval/hard_set.json").read_text(encoding="utf-8"))
        earlier = [c["claim"] for c in hard["cases"]]
        for path in (REAL, REAL_V2, REAL_V3):
            earlier += [c["claim"] for c in json.loads((path / "candidates.json").read_text(encoding="utf-8"))["cases"]]
        taken = set(earlier)

        def grams(text: str) -> set[tuple[str, ...]]:
            w = text.lower().split()
            return {tuple(w[i:i + 6]) for i in range(len(w) - 5)}

        old_grams = set().union(*(grams(x) for x in earlier))
        for c in self.cases:
            self.assertNotIn(c["claim"], taken, c["id"])
            self.assertFalse(grams(c["claim"]) & old_grams, f"{c['id']} shares a 6-word phrase with an earlier set")
            for word in V1_TOPIC_BANNED + V2_TOPIC_BANNED + V3_TOPIC_BANNED:  # whole words ("Sinners" the film is not "Sinner" the tennis player)
                self.assertIsNone(re.search(r"\b" + re.escape(word) + r"\b", c["claim"]), f"{c['id']} contains banned topic {word!r}")

    def test_mix_of_hard_types_and_pairs(self) -> None:
        types = [t for c in self.cases for t in c["types"]]
        for needed in ("compound", "numeric_near_miss", "time_qualified", "attribution", "unverifiable_internal"):
            self.assertGreaterEqual(types.count(needed), 5, needed)
        pairs: dict[str, list[dict]] = {}
        for c in self.cases:
            if c["pair"]:
                pairs.setdefault(c["pair"], []).append(c)
        self.assertEqual(len(pairs), 10)
        for name, two in pairs.items():
            self.assertEqual(sorted(x["drafter_suggestion"]["label"] for x in two), ["refuted", "supported"], name)

    def test_sheet_is_blind_and_matches_candidates(self) -> None:
        with (REAL_V4 / "labelling_sheet.csv").open(newline="", encoding="utf-8-sig") as h:
            rows = list(csv.DictReader(h))
        self.assertEqual(list(rows[0]), ["id", "claim", "suggested_sources", "notes", "human_label", "human_basis"])
        self.assertEqual([r["id"] for r in rows], [c["id"] for c in self.cases])
        raw = (REAL_V4 / "labelling_sheet.csv").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "utf-8 with BOM, like v2")
        text = raw.decode("utf-8-sig").lower()
        for leak in ("drafter", "suggestion"):
            self.assertNotIn(leak, text)
        for r, c in zip(rows, self.cases):
            self.assertEqual(r["claim"], c["claim"])
            self.assertIn((r.get("human_label") or "").strip(), ("",) + tuple(fresh_set.LABELS))

    def test_twins_and_same_topic_claims_are_not_adjacent(self) -> None:
        by_topic: dict[str, list[int]] = {}
        for i, c in enumerate(self.cases):
            by_topic.setdefault(c["topic"], []).append(i)
        for topic, idx in by_topic.items():
            for a, b in zip(idx, idx[1:]):
                self.assertGreater(b - a, 1, f"{topic} claims are adjacent")
        pair_idx = {}
        for i, c in enumerate(self.cases):
            if c["pair"]:
                pair_idx.setdefault(c["pair"], []).append(i)
        for name, (a, b) in pair_idx.items():
            self.assertGreaterEqual(abs(a - b), 4, name)

    def test_real_set_is_labelled_or_refused(self) -> None:
        result = fresh_set.check(fresh_set.read_candidates(REAL_V4 / "candidates.json"), fresh_set.read_sheet(REAL_V4 / "labelling_sheet.csv"))
        if result["unlabelled"]:
            self.assertEqual(len(result["unlabelled"]), 40)
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.validate(set_name="fresh_set_v4")
            self.assertIn("NOT ready", fresh_set.status(set_name="fresh_set_v4"))
        else:
            self.assertEqual(fresh_set.validate(set_name="fresh_set_v4")["n"], 40)

    def test_builder_refuses_to_overwrite_a_labelled_sheet(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("build_v4", REAL_V4 / "build_candidates.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            with mock.patch.object(mod, "OUT_JSON", out / "c.json"), mock.patch.object(mod, "OUT_CSV", out / "s.csv"):
                self.assertEqual(mod.main(), 0)
                rows = list(csv.reader((out / "s.csv").open(encoding="utf-8-sig", newline="")))
                rows[1][4] = "supported"
                with (out / "s.csv").open("w", newline="", encoding="utf-8-sig") as h:
                    csv.writer(h).writerows(rows)
                self.assertEqual(mod.main(), 1)


class V4LedgerAndEvalGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        _write_set(self.dir, ["supported", "refuted", "insufficient_evidence"])

    def test_v4_accepts_only_its_two_systems_once_each(self) -> None:
        run = self.dir / "run1"
        fresh_set.reserve_run("iterative", run, self.dir, set_name="fresh_set_v4")
        fresh_set.reserve_run("iterative", run, self.dir, set_name="fresh_set_v4")  # resume in the same run dir
        fresh_set.reserve_run("iterative_coverage", run, self.dir, set_name="fresh_set_v4")
        for name in ("direct", "shipped", "iterative_subspan", "iterative_both", "iterative_fallback"):
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.reserve_run(name, run, self.dir, set_name="fresh_set_v4")
        with self.assertRaises(fresh_set.FreshSetError):
            fresh_set.reserve_run("iterative_coverage", self.dir / "run2", self.dir, set_name="fresh_set_v4")
        ledger = json.loads((self.dir / "runs_ledger.json").read_text())
        self.assertEqual([r["system"] for r in ledger["runs"]], ["iterative", "iterative_coverage"])

    def test_earlier_sets_refuse_the_new_system(self) -> None:
        for set_name in ("fresh_set_v1", "fresh_set_v2", "fresh_set_v3"):
            with self.assertRaises(fresh_set.FreshSetError):
                fresh_set.reserve_run("iterative_coverage", self.dir / "r", self.dir, set_name=set_name)

    def test_eval_hard_v4_refuses_unlabelled_foreign_systems_and_limit(self) -> None:
        _write_set(self.dir, [None, None])
        with mock.patch.dict(fresh_set.SETS["fresh_set_v4"], {"dir": self.dir}):
            with self.assertRaises(SystemExit) as ctx:
                eval_hard.load_cases("fresh_set_v4")
            self.assertIn("refusing to run", str(ctx.exception))
            with mock.patch.object(eval_hard, "run_pipeline") as pipe, mock.patch.object(eval_hard, "run_direct"):
                with self.assertRaises(SystemExit):
                    eval_hard.main(["--set", "fresh_set_v4", "--systems", "iterative"])
            pipe.assert_not_called()
            self.assertFalse((self.dir / "runs_ledger.json").exists())
            _write_set(self.dir, ["supported", "refuted"])
            with mock.patch.object(eval_hard, "run_pipeline") as pipe, mock.patch.object(eval_hard, "run_direct"):
                with self.assertRaises(SystemExit):
                    eval_hard.main(["--set", "fresh_set_v4", "--systems", "iterative_fallback", "--run-dir", str(self.dir / "r")])
            pipe.assert_not_called()
            with self.assertRaises(SystemExit):
                eval_hard.main(["--set", "fresh_set_v4", "--systems", "iterative", "--limit", "1"])

    def test_labelled_v4_loads_and_freezes(self) -> None:
        _write_set(self.dir, ["supported", "refuted", "insufficient_evidence"])
        with mock.patch.dict(fresh_set.SETS["fresh_set_v4"], {"dir": self.dir}):
            doc = eval_hard.load_cases("fresh_set_v4")
        self.assertEqual(doc["version"], "fresh_set_v4")
        self.assertEqual(len(doc["cases"]), 3)
        self.assertEqual(json.loads((self.dir / "labels_frozen.json").read_text())["version"], "fresh_set_v4")


# sha256 of (spec, to_eval_doc(validate()), status(), sheet sha256) for v1-v4, computed with HEAD 1141e71's
# pipeline/fresh_set.py (before fresh_set_v5 was registered) against the same data/ directory.
V1_V4_DIGESTS = {
    "fresh_set_v1": "834d3cdd10d571a7ee3c6d3f09f80e4ee21deb49cce9cd309985e4d5bdbab813",
    "fresh_set_v2": "29fdcd0f4e9ead12dcb0b1acc98248f0e1066cfb576bb9543c93ea78c3bb776d",
    "fresh_set_v3": "e386f64e8b389488fec1f121a488f6c2f1ab81c94edfbbff32ad82d41b3a7d63",
    "fresh_set_v4": "ef16c7bba8eefaa3048c5287fe5a0725931516941e1754f82aad8ed44b976763"
}


def _digest(name: str) -> str:
    import hashlib

    n, d, systems = fresh_set.spec(name)
    row = {"spec": [n, d.name, list(systems)]}
    try:
        row["doc"] = fresh_set.to_eval_doc(fresh_set.validate(set_name=name))
    except fresh_set.FreshSetError as exc:
        row["error"] = str(exc)
    try:
        row["status"] = fresh_set.status(set_name=name)
    except fresh_set.FreshSetError as exc:
        row["status_error"] = str(exc)
    row["sheet_sha256"] = fresh_set.sheet_sha256(set_name=name)
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class FreshSetV5DraftTests(unittest.TestCase):
    """v5 (adaptive-reading blind test) is registered as DRAFT; v1-v4 loading is unchanged."""

    V5 = ROOT / "data/dev/eval/fresh_set_v5"

    @unittest.skipUnless(all((ROOT / f"data/dev/eval/{n}/labelling_sheet.csv").exists() for n in V1_V4_DIGESTS),
                         "v1-v4 sheets not on this machine")
    def test_v1_to_v4_loads_are_unchanged(self) -> None:
        for name, digest in V1_V4_DIGESTS.items():
            with self.subTest(set=name):
                self.assertEqual(_digest(name), digest)

    def test_v1_to_v4_registry_entries_are_unchanged(self) -> None:
        self.assertEqual(list(fresh_set.SETS)[:4], ["fresh_set_v1", "fresh_set_v2", "fresh_set_v3", "fresh_set_v4"])
        self.assertEqual({n: fresh_set.SETS[n]["systems"] for n in list(fresh_set.SETS)[:4]}, {
            "fresh_set_v1": ("direct", "shipped", "iterative"),
            "fresh_set_v2": ("iterative", "iterative_subspan", "iterative_both"),
            "fresh_set_v3": ("iterative", "iterative_fallback"),
            "fresh_set_v4": ("iterative", "iterative_coverage")})
        self.assertFalse(any(fresh_set.is_draft(n) for n in list(fresh_set.SETS)[:4]))
        self.assertEqual(fresh_set.SET_NAME, "fresh_set_v1")

    def test_v5_is_registered_as_a_draft_with_the_two_production_systems(self) -> None:
        name, directory, systems = fresh_set.spec("fresh_set_v5")
        self.assertEqual(directory, self.V5)
        self.assertEqual(systems, ("production_flag_off", "production_flag_on"))
        self.assertTrue(fresh_set.is_draft(name))
        self.assertIn("fresh_set_v5", eval_hard.fresh_set.SET_NAMES)

    @private_data.skip_unless_data((ROOT / "data/dev/eval/fresh_set_v5/candidates.json").exists(), "v5 candidates not on this machine")
    def test_v5_candidates_are_blind_and_exposed_without_labels(self) -> None:
        doc = fresh_set.read_candidates(self.V5 / "candidates.json")
        self.assertEqual(len(doc["cases"]), 40)
        self.assertTrue(all(set(case) == {"id", "claim"} for case in doc["cases"]))
        self.assertEqual(len({case["id"] for case in doc["cases"]}), 40)
        self.assertIn("DRAFT", doc["status"])
        self.assertEqual(set(doc), {"version", "status", "role", "drafted_on", "note", "cases"})
        text = json.dumps(doc["cases"]).lower()
        for leak in ("human_label", "proposed_label", "gold", "rationale", "evidence_url", "drafter_suggestion"):
            self.assertNotIn(leak, text)
        for name in ("labelling_sheet.csv", "labels_frozen.json", "runs_ledger.json"):
            self.assertFalse((self.V5 / name).exists(), name)
        self.assertIn("DRAFT, 40 blind claims", fresh_set.status(set_name="fresh_set_v5"))

    def test_v5_refuses_validate_freeze_load_and_runs_while_draft_even_with_a_sheet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_set(d, ["supported", "refuted"])
            with mock.patch.dict(fresh_set.SETS["fresh_set_v5"], {"dir": d}):
                for call in (lambda: fresh_set.validate(set_name="fresh_set_v5"),
                             lambda: fresh_set.freeze(set_name="fresh_set_v5"),
                             lambda: fresh_set.load_for_run(set_name="fresh_set_v5"),
                             lambda: fresh_set.reserve_run("production_flag_on", d / "run", set_name="fresh_set_v5")):
                    with self.assertRaisesRegex(fresh_set.FreshSetError, "DRAFT"):
                        call()
                self.assertEqual(sorted(p.name for p in d.iterdir()), ["candidates.json", "labelling_sheet.csv"])
                with self.assertRaises(SystemExit):
                    eval_hard.load_cases("fresh_set_v5")
                self.assertEqual(fresh_set.main(["validate", "--set", "fresh_set_v5"]), 1)


if __name__ == "__main__":
    unittest.main()
