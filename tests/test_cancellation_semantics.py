"""Release Readiness B: user-facing job status vs the provider's real request status (no network, stub model).

Race rule (web/check_server.py App._run / web/articles.py ArticleJobs._check): ``cancel()`` and the worker's
final decision both run under the same lock. A cancel accepted while the job is running sets the token; the
worker ends ``cancelled`` iff the token is set at its finalisation point, whether the last request completed,
timed out or failed. If the worker finalised first, ``cancel()`` answers 409. A timeout with no cancel stays an
error. The provider outcome is kept (``meta.cancel`` / ``cancel_record``), a late verdict is never published,
requests already sent stay charged, nothing is resent automatically.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import cancellation  # noqa: E402
import check_server  # noqa: E402
import offline_adapters  # noqa: E402
import scheduler as sch  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402
from test_conversations import SENTENCE, Calls, Env, _fakes  # noqa: E402
from test_scheduler import FakeClock  # noqa: E402

ARTICLE = f"Notes on domains. {SENTENCE} More commentary follows here."
OFFLINE_CLAIM = "Mira Selt won the Varnholt Prize in Geology in 2031."


class GatedJudge:
    """A judge that blocks until released, then answers, times out or fails."""

    def __init__(self, calls: Calls, outcome: str = "answer") -> None:
        self.gate = threading.Event()
        self.outcome = outcome
        _, _, self.inner = _fakes(calls)
        self.calls = calls

    def __call__(self, system, user):
        if "skeptic" in system:
            return self.inner(system, user)
        self.calls.judge += 1
        self.gate.wait(5)
        if self.outcome == "timeout":
            raise TimeoutError("judge request timed out")
        if self.outcome == "error":
            raise RuntimeError("provider 500")
        self.calls.judge -= 1          # inner counts it again
        return self.inner(system, user)


def _env(outcome: str) -> tuple[Env, GatedJudge]:
    env = Env()
    env.close()
    calls = Calls()
    judge = GatedJudge(calls, outcome)
    tmp = tempfile.TemporaryDirectory()
    search, getter, _ = _fakes(calls)
    env.tmp, env.root, env.calls = tmp, Path(tmp.name), calls
    env.app = check_server.App(search=search, getter=getter, complete=judge, jobs_dir=env.root / "jobs",
                               cache_dir=env.root / "pages", sleeper=lambda s: None, rng=lambda: 0)
    env.server = check_server.serve(env.app, 0)
    env.base = f"http://127.0.0.1:{env.server.server_address[1]}"
    return env, judge


def _wait_judge(calls: Calls, n: int = 1) -> None:
    deadline = time.time() + 5
    while calls.judge < n and time.time() < deadline:
        time.sleep(0.01)
    assert calls.judge >= n, "judge never started"


class JobCancelSemanticsTests(unittest.TestCase):
    def tearDown(self) -> None:
        self.env.close()

    def _cancel_then(self, outcome: str):
        self.env, judge = _env(outcome)
        _, run = self.env.req("POST", "/api/jobs", {"claim": SENTENCE})
        _wait_judge(self.env.calls)
        status, out = self.env.req("POST", f"/api/jobs/{run['id']}/cancel", {})
        self.assertEqual(status, 202)
        self.assertEqual(out["status"], "cancelling")
        judge.gate.set()
        view = self.env.wait(run["id"], ("cancelled", "error", "done"))
        return run, view

    def test_cancel_then_provider_timeout_ends_cancelled_and_keeps_timeout(self) -> None:
        run, view = self._cancel_then("timeout")
        self.assertEqual(view["status"], "cancelled")
        self.assertIsNone(view["verdict"])
        self.assertEqual(view["cancel"]["provider_status"], "timeout")
        self.assertIn("timed out", view["cancel"]["provider_error"])
        self.assertFalse(view["cancel"]["verdict_discarded"])
        row = self.env.app.store.get_run(run["id"])
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["meta"]["cancel"]["provider_status"], "timeout")
        self.assertEqual(self.env.calls.judge, 1)   # never resent

    def test_cancel_then_provider_error_ends_cancelled_and_keeps_error(self) -> None:
        _, view = self._cancel_then("error")
        self.assertEqual(view["status"], "cancelled")
        self.assertEqual(view["cancel"]["provider_status"], "model_error")   # the judge stage records the failure

    def test_cancel_then_completion_discards_the_late_verdict(self) -> None:
        run, view = self._cancel_then("answer")
        self.assertEqual(view["status"], "cancelled")
        self.assertIsNone(view["verdict"])
        self.assertIsNone(view["explanation"])
        self.assertIn(view["cancel"]["provider_status"], ("completed", "stopped_before_next_request"))
        row = self.env.app.store.get_run(run["id"])
        self.assertIsNone(row["view"]["verdict"])
        self.assertEqual(self.env.calls.judge, 1)

    def test_timeout_without_cancel_stays_an_error(self) -> None:
        self.env, judge = _env("timeout")
        judge.gate.set()
        _, run = self.env.req("POST", "/api/jobs", {"claim": SENTENCE})
        view = self.env.wait(run["id"], ("cancelled", "error", "done"))
        self.assertEqual(view["status"], "error")
        self.assertNotIn("cancel", view)
        self.assertEqual(self.env.app.store.get_run(run["id"])["status"], "error")

    def test_completion_before_cancel_wins_and_cancel_gets_409(self) -> None:
        self.env, judge = _env("answer")
        judge.gate.set()
        _, run = self.env.req("POST", "/api/jobs", {"claim": SENTENCE})
        view = self.env.wait(run["id"], ("done",))
        self.assertEqual(view["verdict"], "supported")
        status, _ = self.env.req("POST", f"/api/jobs/{run['id']}/cancel", {})
        self.assertEqual(status, 409)
        self.assertEqual(self.env.wait(run["id"], ("done",))["verdict"], "supported")
        self.assertNotIn("cancel", view)

    def test_cancelled_view_and_provider_status_survive_a_restart(self) -> None:
        run, view = self._cancel_then("timeout")
        root = self.env.root
        tmp = self.env.tmp
        self.env.tmp = None
        self.env.close()
        self.env = Env(root=root)
        self.env.tmp = tmp
        again = self.env.wait(run["id"], ("cancelled",))
        self.assertIsNone(again["verdict"])
        self.assertEqual(again["cancel"]["provider_status"], "timeout")


class ArticleCancelSemanticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls = Calls()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.store.close()
        self.tmp.cleanup()

    def _start(self, outcome):
        self.judge = GatedJudge(self.calls, outcome)
        search, getter, _ = _fakes(self.calls)
        extract = lambda text, repair: {"claims": [{"source_quote": SENTENCE, "normalized_claim": SENTENCE,  # noqa: E731
                                                     "category": "checkable_fact", "missing_context": []}]}
        self.app = check_server.App(search=search, getter=getter, complete=self.judge, extract=extract,
                                    jobs_dir=self.root / "jobs", cache_dir=self.root / "pages",
                                    sleeper=lambda s: None, rng=lambda: 0)
        self.server = check_server.serve(self.app, 0)
        self.env = Env.__new__(Env)
        self.env.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _article(self):
        _, started = Env.req(self.env, "POST", "/api/articles", {"text": ARTICLE})
        aid = started["id"]
        snap = self._wait(aid)
        cid = snap["candidates"][0]["id"]
        status, _ = Env.req(self.env, "POST", f"/api/articles/{aid}/check", {"ids": [cid]})
        self.assertEqual(status, 202)
        return aid

    def _wait(self, aid):
        deadline = time.time() + 5
        while time.time() < deadline:
            _, snap = Env.req(self.env, "GET", f"/api/articles/{aid}")
            if snap["status"] != "running":
                return snap
            time.sleep(0.02)
        raise AssertionError("article stayed running")

    def _cancel_then(self, outcome):
        self._start(outcome)
        aid = self._article()
        _wait_judge(self.calls)
        status, out = Env.req(self.env, "POST", f"/api/articles/{aid}/cancel", {})
        self.assertEqual(status, 202, out)
        self.judge.gate.set()
        return self._wait(aid)

    def test_article_cancel_then_timeout_ends_cancelled_not_error(self) -> None:
        snap = self._cancel_then("timeout")
        self.assertTrue(snap["cancelled"])
        self.assertNotEqual(snap["status"], "error")
        self.assertIsNone(snap["error"])
        self.assertEqual(snap["cancel_record"]["provider_status"], "timeout")
        self.assertIsNone(snap["claims"][0].get("verdict"))

    def test_article_cancel_then_completion_publishes_no_verdict(self) -> None:
        snap = self._cancel_then("answer")
        self.assertTrue(snap["cancelled"])
        self.assertIsNone(snap["claims"][0].get("verdict"))
        self.assertEqual(self.calls.judge, 1)

    def test_article_timeout_without_cancel_stays_an_error(self) -> None:
        self._start("timeout")
        self.judge.gate.set()
        aid = self._article()
        snap = self._wait(aid)
        self.assertFalse(snap["cancelled"])
        self.assertNotIn("cancel_record", snap)
        self.assertTrue(snap["status"] == "error" or snap["claims"][0].get("verdict") is None)


class SchedulerCancelAccountingTests(unittest.TestCase):
    def _run(self, send_outcome):
        clock = FakeClock()
        tok = cancellation.Token()
        sent = []

        def send(payload, timeout):
            sent.append(payload)
            tok.cancel()
            if send_outcome == "timeout":
                raise TimeoutError("slow")
            return {"text": "late answer"}

        s = sch.Scheduler("p", "m", sch.Limits(rpm=5), send, clock=clock, sleep=clock.sleep)
        return s.submit(sch.Request("r0", "p", "m", 40), tok), sent

    def test_in_flight_cancel_keeps_charge_and_provider_status(self) -> None:
        out, sent = self._run("ok")
        self.assertEqual(out.status, "cancelled")
        self.assertIsNone(out.result)
        self.assertGreater(out.tokens_charged, 0)       # sent requests still count against quota
        self.assertIn("provider: completed", out.detail)
        self.assertEqual(len(sent), 1)                   # never resent

    def test_in_flight_cancel_after_timeout_reports_timeout(self) -> None:
        out, sent = self._run("timeout")
        self.assertEqual(out.status, "cancelled")
        self.assertIn("provider: timeout", out.detail)
        self.assertGreater(out.tokens_charged, 0)
        self.assertEqual(len(sent), 1)

    def test_cancelled_with_carries_the_provider_status(self) -> None:
        exc = cancellation.cancelled_with("timeout")
        self.assertIsInstance(exc, cancellation.Cancelled)
        self.assertEqual(exc.provider_status, "timeout")
        self.assertIsNone(cancellation.Cancelled("user").provider_status)


class OfflineCancelE2ETests(NoNetworkTestCase):
    """Offline dev mode end to end over HTTP: synthetic corpus + dry-run judge in its ``timeout`` scenario."""

    def _app(self, env):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.ad = offline_adapters.OfflineAdapters(scenario="timeout", env=env)
        self.ad.provider.hang_s = 0.6
        self.app = check_server.App(**self.ad.app_kwargs(), jobs_dir=base / "jobs", cache_dir=base / "cache",
                                    uploads_dir=base / "uploads", db_path=base / "factthread.db")
        self.server = check_server.serve(self.app, 0)
        self.env = Env.__new__(Env)
        self.env.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.store.close()
        self.tmp.cleanup()
        super().tearDown()

    def _cancel_during_hang(self):
        _, run = Env.req(self.env, "POST", "/api/jobs", {"claim": OFFLINE_CLAIM})
        deadline = time.time() + 5
        while not self.ad.provider.calls and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(self.ad.provider.calls, "dry-run judge never called")
        status, _ = Env.req(self.env, "POST", f"/api/jobs/{run['id']}/cancel", {})
        self.assertEqual(status, 202)
        return Env.wait(self.env, run["id"], ("cancelled", "error", "done"), timeout=8)

    def test_offline_cancel_during_timeout_direct_provider(self) -> None:
        self._app({})
        view = self._cancel_during_hang()
        self.assertEqual(view["status"], "cancelled")
        self.assertIsNone(view["verdict"])
        self.assertEqual(view["cancel"]["provider_status"], "timeout")
        self.assertEqual(len(self.ad.provider.calls), 1)

    def test_offline_cancel_during_timeout_through_the_scheduler(self) -> None:
        self._app({"FACTTHREAD_SCHEDULER": "on", "FACTTHREAD_SCHED_DRY_RUN_RPM": "600"})
        view = self._cancel_during_hang()
        self.assertEqual(view["status"], "cancelled")
        self.assertIsNone(view["verdict"])
        self.assertEqual(view["cancel"]["provider_status"], "timeout")
        self.assertEqual(len(self.ad.provider.calls), 1)

    def test_offline_timeout_without_cancel_stays_error(self) -> None:
        self._app({})
        self.ad.provider.hang_s = 0.05
        _, run = Env.req(self.env, "POST", "/api/jobs", {"claim": OFFLINE_CLAIM})
        view = Env.wait(self.env, run["id"], ("cancelled", "error", "done"), timeout=8)
        self.assertEqual(view["status"], "error")
        self.assertNotIn("cancel", view)


class CancelledUiTests(unittest.TestCase):
    def test_unified_page_shows_cancelled_and_the_provider_status(self) -> None:
        html = (ROOT / "web" / "unified.html").read_text(encoding="utf-8")
        self.assertIn("function providerNote(c)", html)
        self.assertIn("providerNote(v.cancel)", html)
        self.assertIn("providerNote(a.cancel_record)", html)
        self.assertIn("Provider status:", html)
        self.assertIn("nothing is resent automatically", html)


if __name__ == "__main__":
    unittest.main()
