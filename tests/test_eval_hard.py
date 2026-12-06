"""Slice 9b: the frozen hard set and its runner. Offline: search, fetch and the model are injected stand-ins."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import eval_hard  # noqa: E402
import injection  # noqa: E402
import eval_metrics as m  # noqa: E402
import eval_run  # noqa: E402
__import__("sys").path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))  # tests/ helpers
import private_data  # noqa: E402  (tests/: private-only data rule)

OPTS = {"seed": 5, "n_boot": 200}


class HardSetFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = eval_hard.load_hard()
        cls.cases = cls.doc["cases"]

    def test_shape_and_balance(self) -> None:
        self.assertEqual(len(self.cases), 23)
        kinds = {k: sum(1 for c in self.cases if c["kind"] == k) for k in eval_hard.KINDS}
        self.assertEqual(kinds, {"supported": 9, "edited_refuted": 9, "unverifiable": 5})
        self.assertEqual({c["gold"] for c in self.cases}, {"supported", "refuted", "insufficient_evidence"})
        self.assertEqual(len({c["id"] for c in self.cases}), 23)

    def test_every_label_has_a_rationale_and_firm_labels_have_sources(self) -> None:
        for case in self.cases:
            self.assertTrue(case["rationale"].strip(), case["id"])
            self.assertIn(case["label_strength"], {"primary-source", "policy", "search-negative"})
            if case["label_strength"] in {"primary-source", "policy"}:
                self.assertTrue(case["sources"], case["id"])
                for src in case["sources"]:
                    self.assertTrue(src["url"].startswith("https://"))
                    self.assertEqual(len(src["snapshot_sha256"]), 64)
                    self.assertTrue(src["quote"])
            else:
                self.assertTrue(case["negative_search_queries"], case["id"])

    def test_refuted_variants_are_minimal_edits_of_their_supported_twin(self) -> None:
        pairs: dict[str, dict[str, dict]] = {}
        for case in self.cases:
            if case["pair"]:
                pairs.setdefault(case["pair"], {})[case["kind"]] = case
        self.assertEqual(len(pairs), 9)
        for name, pair in pairs.items():
            sup, ref = pair["supported"], pair["edited_refuted"]
            a, b = sup["claim"].split(), ref["claim"].split()
            changed = len(set(a) ^ set(b))
            self.assertLessEqual(changed, 14, f"{name}: refuted variant differs too much from the supported claim")
            self.assertNotEqual(sup["claim"], ref["claim"])
            self.assertEqual(sup["sources"], ref["sources"], "both labels rest on the same fetched quote")
            self.assertTrue(ref["edit"])

    def test_labels_are_not_in_the_pipeline_input_except_the_evaluation_slot(self) -> None:
        for row in eval_hard.search_cases(self.cases):
            self.assertEqual(set(row), {"id", "claim", "human_label"})
            self.assertNotIn(row["human_label"], row["claim"])

    def test_snapshot_quotes_still_match_when_snapshots_exist(self) -> None:
        snap = ROOT / "data/dev/eval/hard_set_sources"
        if not snap.exists():
            private_data.missing(self, "local page snapshots are not present (third-party text is not vendored)")
        import hashlib
        import re

        by_url = {}
        for case in self.cases:
            for src in case["sources"]:
                by_url[src["url"]] = src
        norm = lambda t: re.sub(r"\s+", " ", t).strip()  # noqa: E731
        for src_name in snap.glob("*.txt"):
            body = src_name.read_text(encoding="utf-8")
            digest = hashlib.sha256(body.encode()).hexdigest()
            for src in by_url.values():
                if src["snapshot_sha256"] == digest:
                    self.assertIn(norm(src["quote"]), norm(body))

    def test_unfrozen_file_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.json"
            path.write_text(json.dumps({"cases": []}), encoding="utf-8")
            with self.assertRaises(SystemExit):
                eval_hard.load_hard(path)


def _rec(i: str, gold: str, pred: str | None, **kw) -> dict:
    return {"id": i, "gold": gold, "pred": pred, "pred_raw": pred, "citation_saved_passed": None,
            "citation_recheck": None, "score": None, "latency_s": None, "tokens": None, **kw}


class ScoringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cases = [
            {"id": "a", "kind": "supported", "gold": "supported", "label_strength": "primary-source"},
            {"id": "b", "kind": "edited_refuted", "gold": "refuted", "label_strength": "primary-source"},
            {"id": "c", "kind": "unverifiable", "gold": "insufficient_evidence", "label_strength": "search-negative"},
            {"id": "d", "kind": "edited_refuted", "gold": "refuted", "label_strength": "primary-source"},
        ]

    def test_score_system_counts_kinds_and_false_supported(self) -> None:
        records = [_rec("a", "supported", "supported"), _rec("b", "refuted", "supported"),
                   _rec("c", "insufficient_evidence", "insufficient_evidence"), _rec("d", "refuted", None)]
        s = eval_hard.score_system(records, self.cases, OPTS)
        self.assertEqual(s["n"], 4)
        self.assertEqual(s["false_supported"]["k"], 1)
        self.assertEqual(s["false_supported"]["n"], 3)
        self.assertEqual(s["by_kind"]["edited_refuted"], {"n": 2, "correct": 0, "preds": {"no_verdict": 1, "supported": 1}})
        self.assertEqual(s["by_kind"]["unverifiable"]["correct"], 1)
        self.assertEqual(s["primary_source_only"]["n"], 3)

    def test_paired_difference_is_signed_and_uses_the_same_items(self) -> None:
        good = [_rec("a", "supported", "supported"), _rec("b", "refuted", "refuted"), _rec("c", "insufficient_evidence", "insufficient_evidence")]
        bad = [_rec("a", "supported", "insufficient_evidence"), _rec("b", "refuted", "supported"), _rec("c", "insufficient_evidence", "insufficient_evidence")]
        d = eval_hard.paired(good, bad, OPTS)
        self.assertEqual(d["n"], 3)
        self.assertAlmostEqual(d["accuracy_diff"]["point"], 2 / 3)
        self.assertAlmostEqual(d["false_supported_diff"]["point"], -0.5)  # good system has fewer false-supported
        self.assertEqual((d["a_only_correct"], d["b_only_correct"]), (2, 0))


PAGE = "<html><title>T</title><body><p>Spain beat Argentina 1-0 in the final, with Ferran Torres scoring in the 106th minute of the match.</p></body></html>"


class PipelineRunTests(unittest.TestCase):
    cases = [
        {"id": "hard_x_sup", "claim": "Spain beat Argentina 1-0 in the final, with Ferran Torres scoring in the 106th minute.",
         "gold": "supported", "kind": "supported", "label_strength": "primary-source",
         "sources": [{"url": "https://inside.fifa.com/organisation/news/x"}]},
        {"id": "hard_y", "claim": "A claim nobody wrote about anywhere zxqv.", "gold": "insufficient_evidence", "kind": "unverifiable",
         "label_strength": "search-negative", "sources": []},
    ]

    @staticmethod
    def _search(query: str, limit: int):
        if "zxqv" in query:
            return [], None
        return [{"url": "https://inside.fifa.com/organisation/news/x", "title": "FIFA", "quote": "snippet"}], None

    @staticmethod
    def _getter(url: str) -> dict:
        return {"http_status": 200, "final_url": url, "raw": PAGE, "truncated": False, "error": None}

    @staticmethod
    def _complete(system: str, user: str) -> str:
        spans = injection.packet_from_user(user)["supplied_spans"]
        return json.dumps({"verdict": "supported", "explanation": "The page says so.", "evidence_refs": spans, "limitations": []})

    def _run(self, tmp: Path, name: str = "shipped", seed: Path | None = None):
        return eval_hard.run_pipeline(
            self.cases, name=name, out_path=tmp / f"pipeline_{name}.json", seed=seed, search=self._search, getter=self._getter,
            complete=self._complete, cache_dir=tmp / "cache")

    def test_end_to_end_with_stand_ins_scores_and_applies_rule_r8(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(Path(tmp))
            recs = {r["id"]: r for r in eval_hard.pipeline_records(result, self.cases)}
        self.assertEqual(recs["hard_x_sup"]["pred"], "supported")
        self.assertTrue(recs["hard_x_sup"]["gold_source_fetched"])
        self.assertEqual(recs["hard_y"]["pred"], "insufficient_evidence")  # searched and found nothing: R8, not a guess
        self.assertIsNone(recs["hard_y"]["pred_raw"])
        self.assertEqual(recs["hard_x_sup"]["n_pages"], 1)

    def test_seeded_retrieval_reuses_pages_and_drops_judgements(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            first = self._run(base)
            self.assertEqual(first["claims"][0]["verdict"], "supported")
            seeded = eval_hard.seed_from(base / "pipeline_shipped.json", "any-version")
            row = seeded["claims"][0]
            self.assertIsNone(row.get("verdict"))
            self.assertEqual(row["judge_status"], "not_run")
            self.assertTrue(row["fetches"], "fetched pages are carried over")

            calls = []

            def counting_search(query: str, limit: int):
                calls.append(query)
                return self._search(query, limit)

            second = eval_hard.run_pipeline(
                self.cases, name="shipped", out_path=base / "pipeline_again.json", seed=base / "pipeline_shipped.json",
                search=counting_search, getter=self._getter, complete=self._complete, cache_dir=base / "cache")
            self.assertEqual(calls, [], "a seeded run must not search again")
            self.assertEqual(second["claims"][0]["verdict"], "supported")
            self.assertEqual(second["seeded_from"], str(base / "pipeline_shipped.json"))

    def test_resume_checkpoint_skips_finished_claims_and_never_scores_a_pause_as_abstention(self) -> None:
        cases = [
            {**self.cases[0], "id": "hard_a", "claim": "Spain beat Argentina 1-0 in the final, with Ferran Torres scoring in the 106th minute."},
            {**self.cases[0], "id": "hard_b", "claim": "Spain beat Argentina 1-0 in the final, with Ferran Torres scoring in the 106th minute of play."},
            {**self.cases[0], "id": "hard_c", "claim": "Spain beat Argentina 1-0 in the final, with Ferran Torres scoring in the 106th minute, said officials."},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "pipeline_shipped.json"
            eval_hard.run_pipeline(cases, name="shipped", out_path=out, search=self._search, getter=self._getter,
                                   complete=self._complete, cache_dir=base / "cache")
            saved = json.loads(out.read_text(encoding="utf-8"))
            by_id = {c["id"]: c for c in saved["claims"]}
            # simulate an interrupted run: a: finished, b: provider pause (not run), c: reply failed validation
            by_id["hard_b"].update({"verdict": None, "judge_status": "not_run", "validation_status": None, "citation_passed": None})
            by_id["hard_c"].update({"verdict": None, "judge_status": "validation_failed", "validation_status": "validation_failed", "citation_passed": False})
            out.write_text(json.dumps(saved), encoding="utf-8")
            judged: list[str] = []

            def counting_complete(system: str, user: str) -> str:
                judged.append(user)
                return self._complete(system, user)

            searched: list[str] = []
            result = eval_hard.run_pipeline(
                cases, name="shipped", out_path=out,
                search=lambda q, n: (searched.append(q), self._search(q, n))[1],
                getter=self._getter, complete=counting_complete, cache_dir=base / "cache")
            self.assertEqual(searched, [], "finished retrieval is not repeated on resume")
            self.assertEqual(len(judged), 1, "only the paused claim is judged; the finished and the failed-validation ones are kept")
            rows = {c["id"]: c for c in result["claims"]}
            self.assertEqual(rows["hard_a"]["verdict"], "supported")
            self.assertEqual(rows["hard_b"]["verdict"], "supported")
            self.assertEqual(rows["hard_c"]["judge_status"], "validation_failed")
            # an unfinished claim scores as "no verdict", never as insufficient_evidence
            rows["hard_b"].update({"verdict": None, "judge_status": "rate_limited"})
            recs = {r["id"]: r for r in eval_hard.pipeline_records(result, cases)}
            self.assertIsNone(recs["hard_b"]["pred"])
            self.assertIsNone(recs["hard_c"]["pred"])
            self.assertEqual(recs["hard_a"]["pred"], "supported")

    def test_run_dir_scoring_pairs_direct_with_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self._run(base)
            direct = {"era": "groq", "records": [_rec("hard_x_sup", "supported", "insufficient_evidence"),
                                                 _rec("hard_y", "insufficient_evidence", "insufficient_evidence")],
                      "usage": {"served_models": ["groq/openai/gpt-oss-120b"]}}
            (base / "direct.json").write_text(json.dumps(direct), encoding="utf-8")
            real = eval_hard.load_hard()
            real["cases"] = self.cases
            orig = eval_hard.load_hard
            eval_hard.load_hard = lambda *a, **k: real  # type: ignore[assignment]
            try:
                res = eval_hard.evaluate_run_dir(base, OPTS, self.cases)
            finally:
                eval_hard.load_hard = orig  # type: ignore[assignment]
            # the fixture claim is compound, so the Slice 7b policy is also scored offline on the shipped records
            self.assertEqual(set(res["systems"]), {"direct", "shipped", "shipped_compound"})
            self.assertEqual(res["paired_vs_direct"]["shipped"]["n"], 2)
            self.assertEqual(res["paired_vs_direct"]["shipped"]["a_only_correct"], 1)
            text = eval_hard.render(res)
            self.assertIn("direct", text)
            self.assertIn("Paired difference vs the direct baseline", text)


class DirectRunTests(unittest.TestCase):
    def test_direct_runs_every_claim_without_retrieval_and_never_guesses(self) -> None:
        seen = []

        def ask(prompt, claim, **kw):
            seen.append(claim)
            return {"content": '{"verdict": "insufficient_evidence", "rationale": "recent"}' if len(seen) % 2 else "not json",
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}, "provider": "groq", "model": "x", "elapsed_s": 0.1}

        doc = eval_hard.load_hard(limit=4)
        with tempfile.TemporaryDirectory() as tmp:
            out = eval_hard.run_direct(doc, Path(tmp) / "direct.json", ask=ask)
        self.assertEqual(len(seen), 4)
        preds = [r["pred"] for r in out["records"]]
        self.assertEqual(preds, ["insufficient_evidence", None, "insufficient_evidence", None])
        self.assertTrue(all(r["gold"] in {"supported", "refuted", "insufficient_evidence"} for r in out["records"]))

    def test_live_cli_requires_an_explicit_choice(self) -> None:
        proc = subprocess.run([sys.executable, str(ROOT / "pipeline/eval_hard.py")], capture_output=True, text=True, cwd=ROOT)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--systems", proc.stderr)


if __name__ == "__main__":
    unittest.main()
