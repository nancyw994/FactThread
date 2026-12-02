"""Sprint 2 item 3: account-level shared quota, the unknown-request admin CLI, and the flag-off /api/unified 404
not spending a rate-limit slot. Fake clock + fake provider only: no network, no model call, no key read."""

from __future__ import annotations

import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import scheduler as sch  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402
from test_scheduler import FakeClock, FakeProvider, RateLimitedError  # noqa: E402


def two_models(shared_limits, *, model_limits=None, park=True, fail_a=None, tokens=None):
    clock = FakeClock()
    pool = sch.SharedQuota("pool__cerebras__KEY", shared_limits, clock=clock, park_members_on_429=park)
    pa, pb = FakeProvider(clock, fail_a, tokens), FakeProvider(clock, None, tokens)
    lim = model_limits or sch.Limits(rpm=60, safety=1.0)
    a = sch.Scheduler("cerebras", "model-a", lim, pa, clock=clock, sleep=clock.sleep, shared=[pool])
    b = sch.Scheduler("cerebras", "model-b", lim, pb, clock=clock, sleep=clock.sleep, shared=[pool])
    return a, b, pa, pb, pool, clock


def r(i, model, tokens=100):
    return sch.Request(f"{model}-{i}", "cerebras", model, tokens, payload=i)


class SharedQuotaTests(unittest.TestCase):
    def test_two_models_on_one_key_share_the_account_rpm(self):
        # each model alone allows 60/min, the account allows 4/min: four sends spread over both, then waits
        a, b, pa, pb, pool, clock = two_models(sch.Limits(rpm=4, safety=1.0))
        for i in range(2):
            self.assertEqual(a.submit(r(i, "model-a")).status, "ok")
            self.assertEqual(b.submit(r(i, "model-b")).status, "ok")
        times = sorted(t for t, _, _ in pa.calls + pb.calls)
        gaps = [y - x for x, y in zip(times, times[1:])]
        self.assertTrue(all(g >= 15.0 - 1e-6 for g in gaps), gaps)   # 4/min shared = one per 15 s across models
        self.assertEqual(pool.requests_sent, 4)

    def test_without_the_pool_the_two_models_would_burst(self):
        clock = FakeClock()
        lim = sch.Limits(rpm=60, safety=1.0)
        pa, pb = FakeProvider(clock), FakeProvider(clock)
        a = sch.Scheduler("cerebras", "model-a", lim, pa, clock=clock, sleep=clock.sleep)
        b = sch.Scheduler("cerebras", "model-b", lim, pb, clock=clock, sleep=clock.sleep)
        a.submit(r(0, "model-a")); b.submit(r(0, "model-b"))
        self.assertEqual(pa.calls[0][0], pb.calls[0][0])   # control: independent schedulers do not see each other

    def test_shared_tpm_and_too_large(self):
        a, b, pa, pb, pool, clock = two_models(sch.Limits(tpm=1000, safety=1.0))
        self.assertEqual(a.submit(r(0, "model-a", 700)).status, "ok")
        t0 = clock.now
        self.assertEqual(b.submit(r(0, "model-b", 700)).status, "ok")
        self.assertGreater(pb.calls[0][0], t0)              # waited for the shared token bucket
        self.assertEqual(b.submit(r(1, "model-b", 1001)).status, "too_large")
        self.assertEqual(len(pa.calls) + len(pb.calls), 2)

    def test_reported_usage_settles_in_the_pool(self):
        a, b, pa, pb, pool, clock = two_models(sch.Limits(tpm=10_000, safety=1.0), tokens=900)
        a.submit(r(0, "model-a", 100))
        self.assertEqual(pool.tokens_charged, 900)
        self.assertEqual(a.tokens_charged, 900)

    def test_a_429_on_one_model_parks_the_other(self):
        a, b, pa, pb, pool, clock = two_models(sch.Limits(), fail_a={0: RateLimitedError(retry_after=30)})
        out = a.submit(r(0, "model-a"))
        self.assertEqual(out.status, "rate_limited")
        self.assertEqual(pool.parked_by, "cerebras/model-a:model-a-0")
        out_b = b.submit(r(0, "model-b"))
        self.assertEqual(out_b.status, "parked")
        self.assertEqual(pb.calls, [])                      # nothing sent while the account is parked
        clock.now = out.retry_at + 0.01
        self.assertEqual(b.submit(r(1, "model-b")).status, "ok")

    def test_parking_members_can_be_disabled_for_a_truly_per_model_limit(self):
        a, b, pa, pb, pool, clock = two_models(sch.Limits(), park=False, fail_a={0: RateLimitedError(retry_after=30)})
        a.submit(r(0, "model-a"))
        self.assertEqual(b.submit(r(0, "model-b")).status, "ok")

    def test_cancel_after_admission_refunds_the_pool(self):
        a, b, pa, pb, pool, clock = two_models(sch.Limits(rpm=1, safety=1.0))
        import cancellation
        token = cancellation.Token()
        real_take = pool.take

        def take_then_cancel(tokens, now):
            real_take(tokens, now)
            token.cancel("test")
        pool.take = take_then_cancel
        self.assertEqual(a.submit(r(0, "model-a"), token).status, "cancelled")
        pool.take = real_take
        self.assertEqual(pool.requests_sent, 0)
        t0 = clock.now
        self.assertEqual(b.submit(r(0, "model-b")).status, "ok")
        self.assertEqual(pb.calls[0][0], t0)                 # the slot was given back: no wait

    def test_concurrent_threads_never_exceed_the_shared_budget(self):
        clock = FakeClock()
        lock = threading.Lock()
        pool = sch.SharedQuota("pool", sch.Limits(rpm=3, safety=1.0, max_wait_s=0.0), clock=clock)
        sent = []

        def send(payload, timeout):
            with lock:
                sent.append(payload)
            return {"text": "x"}
        lim = sch.Limits(rpm=100, safety=1.0, burst=100, max_wait_s=0.0)
        scheds = [sch.Scheduler("cerebras", f"m{i}", lim, send, clock=clock, sleep=lambda s: None, shared=[pool])
                  for i in range(3)]
        outs = []

        def worker(s, i):
            outs.append(s.submit(sch.Request(f"{s.model}-{i}", "cerebras", s.model, 1, payload=i)).status)
        threads = [threading.Thread(target=worker, args=(s, i)) for s in scheds for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(sent), 1)          # burst 1 on the shared rpm bucket, no clock movement
        self.assertEqual(outs.count("ok"), 1)
        self.assertEqual(outs.count("max_wait_exceeded"), 11)

    def test_pool_state_persists_and_restores(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pool.json"
            clock = FakeClock()
            pool = sch.SharedQuota("pool", sch.Limits(rpm=2, safety=1.0), clock=clock, state_path=path)
            pool.park(clock.now + 50, "x/y:r1")
            again = sch.SharedQuota("pool", sch.Limits(rpm=2, safety=1.0), clock=clock)
            again.restore(sch.load_state(path))
            self.assertEqual(again.blocked(clock.now), clock.now + 50)
            with self.assertRaises(ValueError):
                sch.SharedQuota("other", sch.Limits(), clock=clock).restore(sch.load_state(path))

    def test_shared_limits_env(self):
        lim = sch.shared_limits_for("cerebras", {"FACTTHREAD_SCHED_CEREBRAS_SHARED_RPM": "30",
                                                 "FACTTHREAD_SCHED_CEREBRAS_SHARED_TPD": "off",
                                                 "FACTTHREAD_SCHED_CEREBRAS_SHARED_SAFETY": "0.5"})
        self.assertEqual((lim.rpm, lim.tpd, lim.safety), (30.0, None, 0.5))
        self.assertEqual(sch.shared_limits_for("cerebras", {}).rpm, None)


class LlmClientPoolTests(NoNetworkTestCase):
    def setUp(self):
        import llm_client
        self.llm = llm_client
        self.env = mock.patch.dict(os.environ, {"FACTTHREAD_SCHEDULER": "1"})
        self.env.start()
        llm_client._SCHEDULERS.clear()
        llm_client._POOLS.clear()

    def tearDown(self):
        self.llm._SCHEDULERS.clear()
        self.llm._POOLS.clear()
        self.env.stop()

    def test_models_behind_one_key_share_one_pool(self):
        a = self.llm.scheduler_for("cerebras", "model-a", "CEREBRAS_API_KEY")
        b = self.llm.scheduler_for("cerebras", "model-b", "CEREBRAS_API_KEY")
        c = self.llm.scheduler_for("cerebras", "model-c", "CEREBRAS_API_KEY_2")
        self.assertIs(a.shared[0], b.shared[0])
        self.assertIsNot(a.shared[0], c.shared[0])
        self.assertNotIn("sk-", a.shared[0].name)         # the pool is named by the key's NAME, never its value

    def test_pool_state_file_lives_next_to_scheduler_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"FACTTHREAD_SCHED_STATE_DIR": tmp}):
                s = self.llm.scheduler_for("cerebras", "model-a", "CEREBRAS_API_KEY")
                s.shared[0].park(s.shared[0]._clock() + 5, "t")
                self.assertTrue((Path(tmp) / "pool__cerebras__CEREBRAS_API_KEY.json").exists())


class AdminCliTests(unittest.TestCase):
    def setUp(self):
        import scheduler_admin
        self.admin = scheduler_admin
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        clock = FakeClock()
        sent = []
        s = sch.Scheduler("cerebras", "model-a", sch.Limits(rpm=60, safety=1.0), lambda p, t: sent.append(p),
                          clock=clock, sleep=clock.sleep, state_path=self.dir / "cerebras__model-a.json")
        s.ledger["u1"] = {"request_id": "u1", "status": "unknown", "dispatched_at": 1.0, "tokens_charged": 10}
        s.ledger["u2"] = {"request_id": "u2", "status": "unknown", "dispatched_at": 2.0, "tokens_charged": 10}
        s.ledger["f1"] = {"request_id": "f1", "status": "in_flight", "dispatched_at": 3.0, "tokens_charged": 10}
        s.ledger["ok1"] = {"request_id": "ok1", "status": "ok"}
        s._persist()
        self.sent = sent

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.admin.main(["--state-dir", str(self.dir), *argv])
        return code, out.getvalue(), err.getvalue()

    def ledger(self):
        return sch.load_state(self.dir / "cerebras__model-a.json")["ledger"]

    def test_list_shows_unknown_and_in_flight_only(self):
        code, out, _ = self.run_cli("list")
        self.assertEqual(code, 0)
        rows = json.loads(out)["needs_resolution"]
        self.assertEqual(sorted((x["request_id"], x["status"]) for x in rows),
                         [("f1", "in_flight"), ("u1", "unknown"), ("u2", "unknown")])

    def test_resolutions(self):
        self.assertEqual(self.run_cli("resolve", "cerebras__model-a.json", "u1", "completed")[0], 0)
        self.assertEqual(self.run_cli("resolve", "cerebras__model-a.json", "u2", "abandon")[0], 0)
        led = self.ledger()
        self.assertEqual((led["u1"]["status"], led["u2"]["status"]), ("ok", "abandoned"))
        self.assertEqual(self.sent, [])                    # the CLI never sends

    def test_resend_only_forgets_the_entry_and_sends_nothing(self):
        code, out, _ = self.run_cli("resolve", "cerebras__model-a.json", "u1", "resend")
        self.assertEqual(code, 0)
        self.assertIn("nothing was sent", out)
        self.assertNotIn("u1", self.ledger())
        self.assertEqual(self.sent, [])

    def test_in_flight_needs_process_stopped(self):
        self.assertEqual(self.run_cli("resolve", "cerebras__model-a.json", "f1", "abandon")[0], 3)
        self.assertEqual(self.ledger()["f1"]["status"], "in_flight")
        self.assertEqual(self.run_cli("resolve", "cerebras__model-a.json", "f1", "abandon", "--process-stopped")[0], 0)
        self.assertEqual(self.ledger()["f1"]["status"], "abandoned")

    def test_refuses_finished_and_missing_requests(self):
        self.assertEqual(self.run_cli("resolve", "cerebras__model-a.json", "ok1", "resend")[0], 3)
        self.assertEqual(self.run_cli("resolve", "cerebras__model-a.json", "nope", "resend")[0], 2)
        self.assertEqual(self.run_cli("resolve", "missing.json", "u1", "resend")[0], 2)

    def test_resolved_state_is_honoured_by_a_restarted_scheduler(self):
        self.run_cli("resolve", "cerebras__model-a.json", "u1", "abandon")
        clock = FakeClock()
        sent = []
        s = sch.Scheduler("cerebras", "model-a", sch.Limits(rpm=60, safety=1.0), lambda p, t: sent.append(p),
                          clock=clock, sleep=clock.sleep)
        s.restore(sch.load_state(self.dir / "cerebras__model-a.json"))
        self.assertEqual(s.submit(sch.Request("u1", "cerebras", "model-a", 1)).status, "abandoned")
        self.assertEqual(s.submit(sch.Request("u2", "cerebras", "model-a", 1)).status, "unknown_needs_resolution")
        self.assertEqual(sent, [])

    def test_no_product_module_imports_the_admin_cli(self):
        for folder in ("pipeline", "web", "scripts"):
            for path in (ROOT / folder).glob("*.py"):
                if path.name != "scheduler_admin.py":
                    self.assertNotIn("scheduler_admin", path.read_text(encoding="utf-8"), path.name)


class FlagOffLimiterTests(NoNetworkTestCase):
    def test_flag_off_unified_404_does_not_take_a_rate_limit_slot(self):
        import check_server
        for flag, expect_calls in ((None, 0), ("1", 1)):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as tmp:
                env = {k: v for k, v in os.environ.items() if k not in ("FACTTHREAD_UNIFIED_INPUT",
                                                                         "FACTTHREAD_OFFLINE")}
                if flag:
                    env["FACTTHREAD_UNIFIED_INPUT"] = flag
                with mock.patch.dict(os.environ, env, clear=True):
                    app = check_server.App(jobs_dir=Path(tmp) / "jobs", cache_dir=Path(tmp) / "pages")
                    app.limiter.take = mock.Mock(return_value=None)
                    server = check_server.serve(app, 0)
                    port = server.server_address[1]
                    try:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        conn.request("POST", "/api/unified", body=b"{}",
                                     headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"})
                        res = conn.getresponse()
                        res.read()
                        conn.close()
                        if not flag:
                            self.assertEqual(res.status, 404)
                        self.assertEqual(app.limiter.take.call_count, expect_calls)
                    finally:
                        server.shutdown()
                        server.server_close()

    def test_starts_work_matrix(self):
        import check_server
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FACTTHREAD_UNIFIED_INPUT", None)
            self.assertFalse(check_server._starts_work("/api/unified"))
            self.assertTrue(check_server._starts_work("/api/jobs"))
        with mock.patch.dict(os.environ, {"FACTTHREAD_UNIFIED_INPUT": "1"}):
            self.assertTrue(check_server._starts_work("/api/unified"))


if __name__ == "__main__":
    unittest.main()
