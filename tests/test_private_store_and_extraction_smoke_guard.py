"""Private article store permissions (700 dir / 600 files, also after the atomic replace) and the ``extraction-smoke``
Private Alpha sub-phase (alpha_guard + per-request purpose check). Offline: no network, no model, no real ledger."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import alpha_guard as ag  # noqa: E402
import articles  # noqa: E402
import cancellation  # noqa: E402
import llm_client  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402
from test_alpha_guard import REAL  # noqa: E402
from test_extraction_observability import ARTICLE, GOOD, ExtractionCase, reply  # noqa: E402

SMOKE = {**REAL, "FACTTHREAD_ALPHA_PHASE": "2", "FACTTHREAD_ALPHA_SUBPHASE": "extraction-smoke",
         "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "33", "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "178785",
         "FACTTHREAD_SCHED_CEREBRAS_TPD": "200000", "FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS": "4096"}


def without(env, *names):
    return {k: v for k, v in env.items() if k not in names}


def refused(env, needle):
    return any(needle in p for p in ag.errors(env, port=8220))


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class PrivateStoreModeTests(ExtractionCase):
    def test_directory_700_and_files_600_after_create_and_after_atomic_replace(self) -> None:
        old_umask = os.umask(0o022)   # a permissive umask must not leak into the private store
        self.addCleanup(os.umask, old_umask)
        self.fake(reply(GOOD))
        folder = Path(self.tmp.name) / "articles"
        book = articles.ArticleBook(view=lambda *a, **k: {}, articles_dir=folder)
        snap = book.start_extract(ARTICLE)
        import time
        for _ in range(500):
            snap = book.snapshot(snap["id"])
            if snap["status"] != "running":
                break
            time.sleep(0.01)
        path = folder / f"{snap['id']}.json"
        for _ in range(500):
            if path.exists() and json.loads(path.read_text(encoding="utf-8")).get("status") == snap["status"]:
                break
            time.sleep(0.01)
        self.assertEqual(oct(mode(folder)), oct(0o700))
        self.assertEqual(oct(mode(path)), oct(0o600))
        self.assertTrue(json.loads(path.read_text(encoding="utf-8"))["extraction_calls"])   # the private record is in this file
        # replacement: a file that was 644 is replaced by a 600 file, and the folder stays 700
        os.chmod(path, 0o644)
        os.chmod(folder, 0o755)
        book._save(book.articles[snap["id"]])
        self.assertEqual(oct(mode(path)), oct(0o600))
        self.assertEqual(oct(mode(folder)), oct(0o700))
        self.assertEqual([p.name for p in folder.iterdir()], [path.name])   # no temp file is left behind

    def test_write_private_replaces_atomically_and_cleans_up_on_failure(self) -> None:
        folder = Path(self.tmp.name) / "w"
        folder.mkdir()
        target = folder / "a.json"
        articles._write_private(target, "one")
        articles._write_private(target, "two")
        self.assertEqual((target.read_text(), oct(mode(target))), ("two", oct(0o600)))
        with mock.patch.object(os, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                articles._write_private(target, "three")
        self.assertEqual(target.read_text(), "two")                       # the old file is intact
        self.assertEqual([p.name for p in folder.iterdir()], ["a.json"])  # the temp file is removed


class ExtractionSmokeGuardTests(NoNetworkTestCase):
    def test_extraction_smoke_admits_33_requests_and_178785_tokens(self) -> None:
        self.assertEqual(ag.errors(SMOKE, port=8220), [])
        self.assertTrue(refused({**SMOKE, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "34"}, "at most 33"))
        self.assertTrue(refused({**SMOKE, "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "178786"}, "at most 178785"))
        self.assertTrue(refused(without(SMOKE, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS"), "MAX_REQUESTS"))

    def test_2a_still_refuses_33_and_2b_is_unchanged_and_unknown_is_refused(self) -> None:
        base = {**SMOKE, "FACTTHREAD_ALPHA_SUBPHASE": "2A"}
        self.assertTrue(refused(base, "at most 23"))
        self.assertEqual(ag.errors({**base, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "23"}, port=8220), [])
        two_b = {**SMOKE, "FACTTHREAD_ALPHA_SUBPHASE": "2B-authorized", "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "35"}
        self.assertEqual(ag.errors(two_b, port=8220), [])
        self.assertTrue(refused({**two_b, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "36"}, "at most 35"))
        for bad in ("2E-extraction", "extraction", "Extraction-Smoke", "extraction-smoke-2", "extraction_smoke"):
            self.assertTrue(refused({**SMOKE, "FACTTHREAD_ALPHA_SUBPHASE": bad}, "unknown sub-phase"), bad)

    def test_adaptive_and_every_experiment_flag_is_refused(self) -> None:
        flags = ("FACTTHREAD_ADAPTIVE_READING", "FACTTHREAD_ALPHA_ADAPTIVE_AUTHORIZED", "FACTTHREAD_CITATION_PROMPT_EXPERIMENT",
                 "FACTTHREAD_CLAIM_EVIDENCE_MAP", "FACTTHREAD_CITATION_SUBSPAN", "FACTTHREAD_PASSAGE_FALLBACK",
                 "FACTTHREAD_PASSAGE_COVERAGE", "FACTTHREAD_NO_RELEVANT_PASSAGE", "FACTTHREAD_COMPOUND_POLICY",
                 "FACTTHREAD_PROVENANCE_VERDICTS", "FACTTHREAD_SOME_NEW_EXPERIMENT")
        for name in flags:
            self.assertTrue(refused({**SMOKE, name: "1"}, name), name)

    def test_extraction_completion_budget_is_4096_and_effort_is_low_medium_high_or_unset(self) -> None:
        name = "FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS"
        for bad in ("4097", "2048", "8192"):
            self.assertTrue(refused({**SMOKE, name: bad}, name), bad)
        self.assertEqual(ag.errors(without(SMOKE, name), port=8220), [])   # unset = the 4096 default
        self.assertEqual(ag.errors({**SMOKE, name: "4096"}, port=8220), [])
        # the ordinary default completion cap is not given a new constraint here (the alpha guard's own rule still applies)
        self.assertEqual(ag.errors({**SMOKE, "FACTTHREAD_DEFAULT_MAX_COMPLETION_TOKENS": "2048"}, port=8220), [])
        for ok in ("", "low", "medium", "high", "LOW"):
            self.assertEqual(ag.errors({**SMOKE, "FACTTHREAD_ARTICLE_REASONING_EFFORT": ok}, port=8220), [], ok)
        for bad in ("none", "x"):
            self.assertTrue(refused({**SMOKE, "FACTTHREAD_ARTICLE_REASONING_EFFORT": bad}, "REASONING_EFFORT"), bad)
        self.assertEqual(articles.EXTRACTION_MAX_COMPLETION_TOKENS, 4096)

    def test_existing_rate_limits_cannot_be_loosened_and_the_stop_stays(self) -> None:
        for key, bad in (("RPM", "5"), ("TPM", "24001"), ("RPD", "41"), ("TPD", "200001")):
            self.assertTrue(refused({**SMOKE, f"FACTTHREAD_SCHED_CEREBRAS_{key}": bad}, key), key)
        self.assertTrue(refused({**SMOKE, "FACTTHREAD_SCHED_ON_SERVER_ERROR": "continue"}, "must be stop"))

    def test_only_cerebras_no_paid_no_openrouter(self) -> None:
        self.assertTrue(refused({**SMOKE, "FACTTHREAD_PROVIDER": "openrouter"}, "must be cerebras"))
        self.assertTrue(refused({**SMOKE, "FACTTHREAD_OPENROUTER_FALLBACK": "1"}, "OPENROUTER_FALLBACK"))
        self.assertTrue(refused({**SMOKE, "FACTTHREAD_ALLOW_PAID": "1"}, "ALLOW_PAID"))

    def test_purpose_check_allows_only_extraction_requests(self) -> None:
        for purpose in ("extraction", "extraction_repair"):
            self.assertEqual(ag.purpose_errors(SMOKE, {"purpose": purpose}), [])
        for labels in ({"purpose": "initial"}, {"purpose": "repair"}, {"purpose": "judge"}, {"purpose": "followup"}, {}, None):
            self.assertTrue(ag.purpose_errors(SMOKE, labels), labels)
        # nothing changes outside extraction-smoke
        self.assertEqual(ag.purpose_errors({**SMOKE, "FACTTHREAD_ALPHA_SUBPHASE": "2A"}, {"purpose": "initial"}), [])
        self.assertEqual(ag.purpose_errors({}, {}), [])

    def test_a_judge_request_is_refused_before_any_provider_is_called(self) -> None:
        sent = mock.Mock()
        with mock.patch.dict(os.environ, SMOKE, clear=True), mock.patch.object(llm_client, "_alpha_guard_errors", return_value=[]):
            for labels in ({"purpose": "initial"}, {"purpose": "repair"}, {}):
                token = cancellation.Token()
                token.labels = dict(labels)
                with cancellation.scope(token), self.assertRaises(llm_client.AlphaGuardError):
                    llm_client.call_with_fallback("openai/gpt-oss-120b", sent)
        sent.assert_not_called()

    def test_a_non_cerebras_provider_is_refused_in_extraction_smoke(self) -> None:
        sent = mock.Mock()
        env = {**SMOKE, "FACTTHREAD_PROVIDER": "groq"}
        with mock.patch.dict(os.environ, env, clear=True):
            token = cancellation.Token()
            token.labels = {"purpose": "extraction"}
            with cancellation.scope(token), self.assertRaises(llm_client.AlphaGuardError):
                llm_client.call_with_fallback("openai/gpt-oss-120b", sent)
        sent.assert_not_called()


class SmokeRunnerStaysDisabledTests(unittest.TestCase):
    RUNNER = Path.home() / ".factthread_local" / "alpha" / "smoke_extraction" / "smoke_extraction.py"

    @unittest.skipUnless(RUNNER.is_file(), "private smoke runner is only on the alpha machine")
    def test_live_is_disabled_and_run_mode_refuses(self) -> None:
        import subprocess
        text = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("LIVE_ENABLED = False", text)
        out = subprocess.run([sys.executable, str(self.RUNNER), "run", "--arm", "1"], capture_output=True, text=True,
                             env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}, timeout=60)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("REFUSED", out.stderr + out.stdout)


if __name__ == "__main__":
    unittest.main()
