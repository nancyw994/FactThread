"""Evaluation harness: offline scoring of saved artifacts, determinism, and live-mode guards.

No test here calls a model, a search engine or the network. Live paths are
exercised only through injected stand-ins.
"""

from __future__ import annotations

import contextlib
import io
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import eval_loaders as loaders  # noqa: E402
import eval_metrics as m  # noqa: E402
import eval_run  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
from private_data import private  # noqa: E402

# Saved model-run outputs, last-run summaries and the local page cache (third-party page text); not in the repo.
PRIVATE_ARTIFACTS = ("data/dev/extract/last_verdict_llm.json", "data/dev/extract/last_verdict_compare.json", "data/dev/search/last_search.json", "data/dev/url/last_url*.json", "data/dev/url/cache/pages/")

OPTS = {"seed": 11, "n_boot": 200}


def _no_network(*args, **kwargs):  # pragma: no cover - only runs if a test touches the network
    raise AssertionError("the offline harness must not open a network connection")


@private(*PRIVATE_ARTIFACTS)
class OfflineScoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with mock.patch.object(socket, "socket", _no_network), mock.patch.object(socket, "create_connection", _no_network):
            cls.datasets = loaders.load_all(ROOT)
            cls.results = eval_run.evaluate(cls.datasets, OPTS)

    def test_harness_reproduces_the_numbers_saved_in_the_artifact(self) -> None:
        saved = json.loads((ROOT / "data/dev/extract/last_verdict_llm.json").read_text(encoding="utf-8"))
        for dataset_id, block in (
            ("judge_packets_dev", saved["evaluation"]),
            ("judge_packets_regression", saved["heldout"]["llm"]),
            ("judge_packets_final", saved["final"]["llm"]),
        ):
            metrics = self.results["datasets"][dataset_id]["systems"]["llm_judge"]["metrics"]
            self.assertEqual(metrics["n"], block["accuracy"]["total"])
            self.assertAlmostEqual(metrics["accuracy"]["point"], block["accuracy"]["correct"] / block["accuracy"]["total"])
            self.assertEqual(metrics["false_supported"]["k"], block["false_support"])

    def test_extraction_counts_match_the_saved_summaries(self) -> None:
        held = self.results["datasets"]["extraction_heldout_v2"]["systems"]["extract_claims_v2"]["metrics"]
        self.assertEqual(held["counts"], {"faithful": 14, "partial": 7})
        replay = self.results["datasets"]["extraction_heldout_v2_replay"]["systems"]["extract_claims_v2"]
        self.assertTrue(replay["replay"])
        self.assertEqual(replay["metrics"]["counts"], {"faithful": 16, "partial": 5})
        reg = self.results["datasets"]["extraction_regression_v2"]["systems"]["extract_claims_v2"]["metrics"]
        self.assertEqual(reg["counts"], {"faithful": 3, "missing": 2, "partial": 2})  # the "GOLD: 6/6" tally is not a checkpoint
        self.assertEqual(reg["quote_validity"]["k"], 31 + 34)
        self.assertEqual(reg["quote_validity"]["n"], 31 + 34 + 1)

    def test_every_row_carries_a_provider_era_and_openrouter_is_never_pooled_with_groq(self) -> None:
        eras = {s["era"] for d in self.results["datasets"].values() for s in d["systems"].values()}
        self.assertIn("openrouter", eras)
        self.assertIn("groq", eras)
        self.assertNotIn("unknown", eras)
        for key in self.results["pooled"]:
            self.assertIn("| era=", key)
        self.assertTrue(any("llm_judge | era=openrouter" in key for key in self.results["pooled"]))
        self.assertFalse(any("llm_judge | era=groq" in key for key in self.results["pooled"]))

    def test_replay_and_run2_rows_are_not_pooled(self) -> None:
        pools = eval_run.pooled_verdict_systems(self.datasets)
        for key, records in pools.items():
            self.assertFalse(key.startswith("llm_judge_run2"))
        dev = next(d for d in self.datasets if d["id"] == "judge_packets_dev")
        pooled_llm = next(v for k, v in pools.items() if k.startswith("llm_judge | era=openrouter"))
        expected = sum(len(d["systems"]["llm_judge"]["records"]) for d in self.datasets if d["id"].startswith("judge_packets"))
        self.assertEqual(len(pooled_llm), expected)
        self.assertIn("llm_judge_run2", dev["systems"])

    def test_citation_recheck_runs_against_saved_page_text_for_web_cases(self) -> None:
        metrics = self.results["datasets"]["web_search_cases"]["systems"]["pipeline_judge"]["metrics"]
        self.assertGreater(metrics["citation"]["verbatim_recheck"]["n"], 0)
        self.assertEqual(metrics["citation"]["verbatim_recheck"]["k"], metrics["citation"]["verbatim_recheck"]["n"])

    def test_risk_coverage_is_only_a_curve_where_a_score_exists(self) -> None:
        packets = self.results["datasets"]["judge_packets_dev"]["systems"]["llm_judge"]["metrics"]["risk_coverage"]
        self.assertEqual(packets["points"], [])
        self.assertIn("single operating point", packets["note"])
        gold = self.results["datasets"]["human_gold_essay_demo"]["systems"]["legacy_qwen2.5-3b"]["metrics"]["risk_coverage"]
        self.assertGreater(len(gold["points"]), 0)

    def test_human_gold_is_matched_by_quote_and_unreached_claims_are_listed(self) -> None:
        gold = loaders.load_human_gold(ROOT)
        system = gold["systems"]["legacy_qwen2.5-3b"]
        self.assertEqual(len(system["records"]) + len(system["unmatched_gold"]), 12)
        row = next(r for r in system["records"] if r["id"].startswith("g02"))
        self.assertEqual(row["gold"], "insufficient_evidence")  # human: anecdote, unverifiable
        self.assertEqual(row["pred"], "supported")  # the documented false-supported
        self.assertIn(row["pred"], {"supported"})

    def test_chan_chan_review_is_parsed_from_the_markdown_unedited(self) -> None:
        review = loaders.load_chan_chan_review(ROOT)["systems"]["chan_chan_baseline_groq_8192"]["records"]
        self.assertEqual(len(review), 29)
        status = {r["id"]: r["status"] for r in review}
        self.assertEqual(status["claim24"], "fault")
        self.assertEqual(status["claim22"], "overlap_only")
        self.assertEqual(status["claim1"], "ok")

    def test_results_are_deterministic(self) -> None:
        again = eval_run.evaluate(loaders.load_all(ROOT), OPTS)
        self.assertEqual(json.dumps(again, sort_keys=True), json.dumps(self.results, sort_keys=True))

    def test_labels_are_never_modified_by_scoring(self) -> None:
        before = loaders.read_json(ROOT / "data/dev/judge/eval_expected.json")
        eval_run.evaluate(loaders.load_all(ROOT), OPTS)
        self.assertEqual(before, loaders.read_json(ROOT / "data/dev/judge/eval_expected.json"))


class LoaderRuleTests(unittest.TestCase):
    """Pure loader rules; no saved artifacts needed (public)."""

    def test_a_tampered_quote_fails_the_verbatim_recheck(self) -> None:
        body = "The quick brown fox."
        self.assertTrue(loaders.verbatim(body, {"quote": "quick brown", "start": 4, "end": 15}))
        self.assertFalse(loaders.verbatim(body, {"quote": "quick brown", "start": 5, "end": 16}))
        self.assertFalse(loaders.verbatim(body, {"quote": "quick  brown", "start": 4, "end": 16}))
        self.assertIsNone(loaders.verbatim(None, {"quote": "x", "start": 0, "end": 1}))

    def test_a_failed_citation_audit_downgrades_a_decisive_verdict(self) -> None:
        self.assertEqual(loaders.publish("supported", "failed"), "insufficient_evidence")
        self.assertEqual(loaders.publish("supported", "passed"), "supported")
        self.assertEqual(loaders.publish("insufficient_evidence", "failed"), "insufficient_evidence")
        self.assertIsNone(loaders.publish(None, None))


class CliTests(unittest.TestCase):
    @private(*PRIVATE_ARTIFACTS)
    def test_writes_a_timestamped_directory_with_the_documented_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(socket, "socket", _no_network):
            with contextlib.redirect_stdout(io.StringIO()):
                code = eval_run.main(["--out-dir", tmp, "--timestamp", "20260101T000000Z", "--n-boot", "50"])
            self.assertEqual(code, 0)
            run = Path(tmp) / "20260101T000000Z"
            self.assertEqual({p.name for p in run.iterdir()}, {"results.json", "records.jsonl", "report.md", "manifest.json"})
            manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["mode"], "offline (saved artifacts only)")
            self.assertTrue(all(len(sha) == 64 for _, sha in manifest["artifacts"]))
            self.assertIn("openrouter", (run / "report.md").read_text(encoding="utf-8"))

    def test_baseline_limit_above_the_cap_is_rejected(self) -> None:
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            eval_run.main(["--no-write", "--direct-baseline", "--baseline-limit", "11"])


class LiveGuardTests(unittest.TestCase):
    def test_baseline_set_is_capped_at_ten_and_labelled_before_the_run(self) -> None:
        cases = eval_run.baseline_cases(None)
        self.assertEqual(len(cases), eval_run.BASELINE_CAP)
        self.assertEqual(len(eval_run.baseline_cases(99)), eval_run.BASELINE_CAP)
        self.assertTrue(json.loads(eval_run.BASELINE_CASES.read_text(encoding="utf-8"))["written_before_run"])
        self.assertEqual(len({c["id"] for c in cases}), len(cases))

    def test_direct_baseline_sends_only_the_claim_and_never_guesses_a_verdict(self) -> None:
        seen = []

        def ask(spec, text, **kwargs):
            seen.append((spec, text, kwargs))
            if len(seen) == 1:
                return {"content": '{"verdict": "supported", "rationale": "x"}', "provider": "groq", "model": "m", "elapsed_s": 0.5,
                        "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
            if len(seen) == 2:
                return {"content": "I think it is true.", "provider": "groq", "model": "m", "elapsed_s": 0.1, "usage": {}}
            raise RuntimeError("429 exhausted")

        dataset = eval_run.run_direct_baseline(3, ask=ask)
        records = dataset["systems"]["direct_llm_no_retrieval"]["records"]
        self.assertEqual([r["pred"] for r in records], ["supported", None, None])
        self.assertEqual(records[1]["problem"], "reply was not JSON")
        self.assertIn("provider error", records[2]["problem"])
        cases = eval_run.baseline_cases(3)
        for (spec, text, _), case in zip(seen, cases):
            self.assertEqual(text, case["claim"])  # no retrieved passage, no gold label, no page text
            self.assertNotIn(case["gold"], text)
            self.assertIn("NO sources", spec["instructions"])
        scored = eval_run.score_verdicts(records, OPTS)
        self.assertEqual(scored["n"], 3)
        self.assertEqual(scored["abstention"]["coverage"]["point"], 1 / 3)

    def test_pacer_spaces_calls_and_backs_off_on_429_then_raises(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        class Limited(RuntimeError):
            retry_after = 2.0

        calls = {"n": 0}

        def flaky() -> str:
            calls["n"] += 1
            if calls["n"] == 2:
                raise Limited("429 rate limit")
            return "ok"

        pacer = eval_run.Pacer(min_interval=10, max_retries=2, sleep=sleep, clock=lambda: now[0],
                               is_rate_limit=lambda exc: isinstance(exc, Limited), retry_after=lambda exc: exc.retry_after)
        self.assertEqual(pacer.call(flaky), "ok")
        self.assertEqual(sleeps, [])  # first call is not delayed
        self.assertEqual(pacer.call(flaky), "ok")  # call 2 raises 429, then call 3 succeeds
        self.assertEqual(pacer.retries, 1)
        self.assertGreaterEqual(max(sleeps), 5.0)  # back-off is at least 5 s even when Retry-After is short
        always = eval_run.Pacer(min_interval=0, max_retries=1, sleep=sleep, clock=lambda: now[0],
                                is_rate_limit=lambda exc: True, retry_after=lambda exc: None)
        with self.assertRaises(RuntimeError):
            always.call(lambda: (_ for _ in ()).throw(RuntimeError("429")))
        other = eval_run.Pacer(min_interval=0, sleep=sleep, clock=lambda: now[0],
                               is_rate_limit=lambda exc: False, retry_after=lambda exc: None)
        with self.assertRaises(RuntimeError):
            other.call(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        self.assertEqual(other.retries, 0)  # non-429 errors are not retried

    def test_parse_baseline_reply(self) -> None:
        self.assertEqual(eval_run.parse_baseline_reply('noise {"verdict": "refuted"} tail')[0], "refuted")
        self.assertIsNone(eval_run.parse_baseline_reply('{"verdict": "maybe"}')[0])
        self.assertIsNone(eval_run.parse_baseline_reply("")[0])

    def test_a_non_groq_provider_is_refused(self) -> None:
        eval_run._check_served(["groq/openai/gpt-oss-120b"])
        with self.assertRaises(SystemExit):
            eval_run._check_served(["openrouter/openai/gpt-oss-120b"])

    def test_live_helpers_force_the_free_tier_policy(self) -> None:
        source = (ROOT / "pipeline" / "eval_run.py").read_text(encoding="utf-8")
        self.assertIn("allow_openrouter_fallback=False, allow_paid=False", source)
        self.assertNotIn("OPENROUTER_API_KEY", source)

    @private(*PRIVATE_ARTIFACTS)
    def test_offline_run_never_imports_the_llm_client(self) -> None:
        sys.modules.pop("llm_client", None)
        eval_run.evaluate(loaders.load_all(ROOT), OPTS)
        self.assertNotIn("llm_client", sys.modules)


if __name__ == "__main__":
    unittest.main()
