"""Sprint 1 B: scheduler integration (pipeline/scheduler.py + pipeline/dry_run_provider.py + scripts/llm_client.py).

Dry-run provider and fake clock only: no network (NoNetworkTestCase), no provider key read, no model call.
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import cancellation  # noqa: E402
import dry_run_provider as dry  # noqa: E402
import llm_client  # noqa: E402
import scheduler as sch  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402


class FakeClock:
    def __init__(self, start: float = 2_000_000.0):
        self.now = start
        self.lock = threading.Lock()

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        with self.lock:
            self.now += seconds


def make(limits: sch.Limits, provider=None, clock=None, **kw):
    clock = clock or FakeClock()
    provider = provider or dry.DryRunProvider()
    s = sch.Scheduler("cerebras", "m", limits, lambda payload, timeout: provider(payload, timeout=timeout),
                      clock=clock, sleep=clock.sleep, **kw)
    return s, provider, clock


def req(rid: str, tokens: int = 10, payload="x" * 40) -> sch.Request:
    return sch.Request(rid, "cerebras", "m", tokens, payload=payload)


class QuotaTests(NoNetworkTestCase):
    def test_concurrent_reservations_never_exceed_the_request_quota(self) -> None:
        s, provider, _ = make(sch.Limits(rpd=5, safety=0.9, max_wait_s=0))   # 4.5 -> 4 requests a day
        barrier = threading.Barrier(20)
        outcomes = []

        def go(i):
            barrier.wait()
            outcomes.append(s.submit(req(f"r{i}")).status)

        threads = [threading.Thread(target=go, args=(i,)) for i in range(20)]
        [t.start() for t in threads]
        [t.join(10) for t in threads]
        self.assertEqual(outcomes.count("ok"), 4)
        self.assertEqual(outcomes.count("max_wait_exceeded"), 16)
        self.assertEqual(len(provider.calls), 4)
        self.assertEqual(s.requests_sent, 4)

    def test_concurrent_reservations_never_exceed_the_token_quota(self) -> None:
        s, provider, _ = make(sch.Limits(tpm=1000, safety=1.0, max_wait_s=0),
                              provider=dry.DryRunProvider(completion_tokens=0))
        barrier = threading.Barrier(10)
        outcomes = []

        def go(i):
            barrier.wait()
            outcomes.append(s.submit(req(f"t{i}", tokens=300, payload="y" * 1200)).status)   # usage == estimate

        threads = [threading.Thread(target=go, args=(i,)) for i in range(10)]
        [t.start() for t in threads]
        [t.join(10) for t in threads]
        self.assertEqual(outcomes.count("ok"), 3)
        self.assertEqual(len(provider.calls), 3)

    def test_rpm_spaces_calls_and_rpd_tpd_cap_the_day(self) -> None:
        s, provider, clock = make(sch.Limits(rpm=5, safety=1.0))
        start = clock.now
        for i in range(3):
            self.assertEqual(s.submit(req(f"a{i}")).status, "ok")
        self.assertAlmostEqual(clock.now - start, 24.0, delta=1.01)   # 12 s spacing after the first
        s2, _, _ = make(sch.Limits(rpd=2, safety=1.0, max_wait_s=60))
        self.assertEqual([s2.submit(req(f"d{i}")).status for i in range(3)], ["ok", "ok", "max_wait_exceeded"])
        s3, _, _ = make(sch.Limits(tpd=100, safety=1.0, max_wait_s=60), provider=dry.DryRunProvider(completion_tokens=0))
        self.assertEqual([s3.submit(req(f"e{i}", tokens=40, payload="z" * 160)).status for i in range(3)],
                         ["ok", "ok", "max_wait_exceeded"])

    def test_actual_usage_is_reconciled_with_the_reservation(self) -> None:
        s, _, _ = make(sch.Limits(tpm=10_000, safety=1.0), provider=dry.DryRunProvider(completion_tokens=64))
        out = s.submit(req("over", tokens=500, payload="x" * 40))   # real usage 10 + 64 = 74
        self.assertEqual(out.tokens_charged, 74)
        self.assertEqual(s.tokens_charged, 74)
        out = s.submit(req("under", tokens=10, payload="x" * 40))   # real usage above the estimate is charged too
        self.assertEqual(out.tokens_charged, 74)
        self.assertEqual(s.tokens_charged, 148)
        self.assertLessEqual(s.token_buckets[0].level, 10_000 - 148 + 1e-6)

    def test_provider_specific_limits_override_the_generic_ones(self) -> None:
        env = {"FACTTHREAD_SCHED_RPM": "10", "FACTTHREAD_SCHED_CEREBRAS_RPM": "5", "FACTTHREAD_SCHED_GROQ_TPM": "off"}
        self.assertEqual(sch.limits_for("cerebras", env).rpm, 5)
        self.assertEqual(sch.limits_for("groq", env).rpm, 10)
        self.assertIsNone(sch.limits_for("groq", env).tpm)
        self.assertEqual(sch.limits_for("dry_run", {}).rpm, sch.limits_for("dry_run", {}).rpm)   # no crash, no default


class FairnessTests(NoNetworkTestCase):
    def test_queue_is_strict_fifo(self) -> None:
        clock = FakeClock()
        order = []
        s = sch.Scheduler("cerebras", "m", sch.Limits(rpm=60, safety=1.0), lambda p, timeout: order.append(p) or {},
                          clock=clock, sleep=clock.sleep, wait_slice_s=0.25)
        s.submit(req("warm", payload="warm"))   # empties the request bucket: the next five must queue
        threads = []
        for i in range(5):
            t = threading.Thread(target=s.submit, args=(req(f"q{i}", payload=f"q{i}"),))
            t.start()
            threads.append(t)
            for _ in range(500):   # the next thread starts only after this one holds its ticket
                if len(s._queue) >= 1 and s._tickets_issued == i + 2:
                    break
                threading.Event().wait(0.002)
        [t.join(10) for t in threads]
        self.assertEqual(order, ["warm", "q0", "q1", "q2", "q3", "q4"])


class CancellationTests(NoNetworkTestCase):
    def test_cancel_before_dispatch_sends_nothing_and_charges_nothing(self) -> None:
        s, provider, _ = make(sch.Limits(rpm=5))
        token = cancellation.Token()
        token.cancel("user")
        out = s.submit(req("c0"), token)
        self.assertEqual(out.status, "cancelled")
        self.assertEqual(provider.calls, [])
        self.assertEqual(s.requests_sent, 0)

    def test_cancel_while_queued(self) -> None:
        clock = FakeClock()
        provider = dry.DryRunProvider()
        token = cancellation.Token()

        def sleep(seconds):
            clock.sleep(seconds)
            token.cancel("user")

        s = sch.Scheduler("cerebras", "m", sch.Limits(rpm=5, safety=1.0), lambda p, timeout: provider(p, timeout),
                          clock=clock, sleep=sleep)
        self.assertEqual(s.submit(req("first")).status, "ok")
        out = s.submit(req("second"), token)
        self.assertEqual((out.status, out.detail), ("cancelled", "before send"))
        self.assertEqual(len(provider.calls), 1)

    def test_cancel_after_dispatch_discards_the_answer(self) -> None:
        s, provider, _ = make(sch.Limits(rpm=5), provider=dry.DryRunProvider(script=["cancel"]))
        token = cancellation.Token()
        out = s.submit(req("c1"), token)
        self.assertEqual(out.status, "cancelled")
        self.assertIsNone(out.result)
        self.assertEqual(len(provider.calls), 1)   # it was sent: the quota stays charged
        self.assertEqual(s.requests_sent, 1)


class RecoveryTests(NoNetworkTestCase):
    def test_unknown_in_flight_request_is_never_resent_automatically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            crash = {}

            def send(payload, timeout):
                crash["state"] = sch.load_state(path)   # what a crash at this instant would leave behind
                return {"usage": {"total_tokens": 5}}

            clock = FakeClock()
            s = sch.Scheduler("cerebras", "m", sch.Limits(rpm=5), send, clock=clock, sleep=clock.sleep, state_path=path)
            self.assertEqual(s.submit(req("job-1")).status, "ok")
            self.assertEqual(crash["state"]["ledger"]["job-1"]["status"], "in_flight")
            calls = []
            s2 = sch.Scheduler("cerebras", "m", sch.Limits(rpm=5), lambda p, timeout: calls.append(p) or {},
                               clock=clock, sleep=clock.sleep, state_path=path)
            s2.restore(crash["state"])
            self.assertEqual(s2.unknown_requests(), ["job-1"])
            self.assertEqual(sch.load_state(path)["ledger"]["job-1"]["status"], "unknown")   # persisted
            self.assertEqual(s2.submit(req("job-1")).status, "unknown_needs_resolution")
            batch = s2.run_batch([req("job-1"), req("job-2")])
            self.assertEqual(batch["halted"], "unknown_needs_resolution")
            self.assertEqual(calls, [])
            with self.assertRaises(ValueError):
                s2.resolve("job-2", "resend")   # only unknown entries can be resolved
            s2.resolve("job-1", "abandon")
            self.assertEqual(s2.submit(req("job-1")).status, "abandoned")
            self.assertEqual(calls, [])
            self.assertEqual(s2.run_batch([req("job-1"), req("job-2")])["skipped_completed"], 1)
            self.assertEqual(len(calls), 1)   # job-2 only

    def test_explicit_resend_and_completed_resolutions(self) -> None:
        clock = FakeClock()
        calls = []
        s = sch.Scheduler("cerebras", "m", sch.Limits(rpm=60), lambda p, timeout: calls.append(p) or {},
                          clock=clock, sleep=clock.sleep)
        s.restore({**s.snapshot(), "ledger": {"a": {"request_id": "a", "status": "in_flight"},
                                              "b": {"request_id": "b", "status": "in_flight"}}})
        self.assertEqual(s.unknown_requests(), ["a", "b"])
        s.resolve("a", "resend")
        s.resolve("b", "completed")
        self.assertEqual(s.submit(req("a", payload="A")).status, "ok")
        self.assertEqual(s.run_batch([req("b", payload="B")])["skipped_completed"], 1)
        self.assertEqual(calls, ["A"])

    def test_snapshot_restores_buckets_park_and_budget(self) -> None:
        s, _, clock = make(sch.Limits(rpm=5, safety=1.0, max_requests=3))
        s.submit(req("s1"))
        snap = s.snapshot()
        s2, provider, _ = make(sch.Limits(rpm=5, safety=1.0, max_requests=3), clock=clock)
        s2.restore(snap)
        self.assertEqual(s2.requests_sent, 1)
        start = clock.now
        self.assertEqual(s2.submit(req("s2")).status, "ok")
        self.assertGreaterEqual(clock.now - start, 11.0)   # the restored bucket was empty
        self.assertEqual(s2.submit(req("s3")).status, "ok")
        self.assertEqual(s2.submit(req("s4")).status, "budget_exhausted")


class RetryAfterAndScenarioTests(NoNetworkTestCase):
    def test_retry_after_parks_then_resumes(self) -> None:
        s, provider, clock = make(sch.Limits(rpm=60, on_rate_limit="park", max_wait_s=0),
                                  provider=dry.DryRunProvider(script=["rate_limit"], retry_after=30.0))
        out = s.submit(req("p1"))
        self.assertEqual(out.status, "rate_limited")
        self.assertAlmostEqual(out.retry_at - clock.now, 30.0, delta=0.01)
        self.assertIsInstance(out.error, dry.DryRunRateLimit)
        self.assertEqual(s.submit(req("p2")).status, "parked")
        clock.now += 31
        self.assertEqual(s.submit(req("p3")).status, "ok")
        self.assertEqual(len(provider.calls), 2)   # the 429 is never retried by the scheduler

    def test_stop_policy_needs_an_explicit_resume(self) -> None:
        s, _, clock = make(sch.Limits(rpm=60, on_rate_limit="stop"), provider=dry.DryRunProvider(script=["rate_limit"],
                                                                                                  retry_after=5.0))
        self.assertEqual(s.submit(req("x1")).status, "rate_limited")
        clock.now += 60
        self.assertEqual(s.submit(req("x2")).status, "stopped")
        s.resume()
        self.assertEqual(s.submit(req("x3")).status, "ok")

    def test_dry_run_scenarios(self) -> None:
        provider = dry.DryRunProvider(script=["ok", "invalid_json", "error", "timeout"], hang_s=2.0, content="{}")
        s, _, _ = make(sch.Limits(rpm=600, request_timeout_s=0.05), provider=provider)
        self.assertEqual(s.submit(req("o")).result.content, "{}")
        bad = s.submit(req("j"))
        self.assertEqual(bad.status, "ok")   # transport fine; the caller's JSON parsing decides
        self.assertEqual(bad.result.content, "this is not JSON {")
        err = s.submit(req("e"))
        self.assertEqual((err.status, err.error.status_code), ("error", 500))
        slow = s.submit(req("t"))
        self.assertEqual(slow.status, "timeout")
        provider.release()
        self.assertEqual([c["scenario"] for c in provider.calls], ["ok", "invalid_json", "error", "timeout"])
        self.assertTrue(provider.client().chat.completions.create(messages=[]).dry_run)


class LlmClientIntegrationTests(NoNetworkTestCase):
    """The real call_with_fallback / _complete code path with a dry-run client injected (no key, no network)."""

    TARGETS = [{"provider": "cerebras", "model": "m1", "api_key": "dry", "base_url": "http://dry.invalid",
                "route_reason": "test", "key_name": "X"},
               {"provider": "groq", "model": "m2", "api_key": "dry", "base_url": "http://dry.invalid",
                "route_reason": "test", "key_name": "Y"}]

    def setUp(self) -> None:
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for name in list(os.environ):
            if name.startswith("FACTTHREAD_SCHED") or name == "FACTTHREAD_OFFLINE":
                os.environ.pop(name)
        llm_client._SCHEDULERS.clear()
        llm_client._POOLS.clear()
        self.providers = {"cerebras": dry.DryRunProvider(content="{\"ok\": true}"),
                          "groq": dry.DryRunProvider(content="{\"ok\": true}")}
        self.client_calls = []

        def fake_client(target, *args, **kwargs):
            self.client_calls.append((target["provider"], args, kwargs))
            return self.providers[target["provider"]].client()

        self.patches = [mock.patch.object(llm_client, "available_targets",
                                          side_effect=lambda model: [dict(t) for t in self.TARGETS]),
                        mock.patch.object(llm_client, "_client", side_effect=fake_client)]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        self.env.stop()
        llm_client._SCHEDULERS.clear()
        llm_client._POOLS.clear()

    def _call(self):
        return llm_client._complete([{"role": "user", "content": "hello"}], "m", 0.0, False)

    def test_flag_off_path_is_unchanged(self) -> None:
        result, target = self._call()
        self.assertEqual(result.content if hasattr(result, "content") else None, "{\"ok\": true}")
        self.assertEqual(self.client_calls, [("cerebras", (), {})])   # one positional arg, no timeout
        self.assertEqual(llm_client._SCHEDULERS, {})
        self.assertNotIn("scheduler", target)

    def test_flag_on_routes_through_the_scheduler(self) -> None:
        os.environ["FACTTHREAD_SCHEDULER"] = "on"
        result, target = self._call()
        self.assertEqual(target["scheduler"]["status"], "ok")
        self.assertIn(("cerebras", "m1"), llm_client._SCHEDULERS)
        sched = llm_client._SCHEDULERS[("cerebras", "m1")]
        self.assertEqual(sched.limits.on_rate_limit, "park")
        self.assertEqual(self.client_calls[0][2], {"timeout": sched.limits.request_timeout_s})
        self.assertEqual(len(self.providers["cerebras"].calls), 1)

    def test_flag_on_429_never_falls_through_to_another_provider(self) -> None:
        os.environ["FACTTHREAD_SCHEDULER"] = "on"
        self.providers["cerebras"] = dry.DryRunProvider(script=["rate_limit"], retry_after=20.0)
        with self.assertRaises(llm_client.RateLimited) as ctx:
            self._call()
        self.assertIn("No other provider was tried", str(ctx.exception))
        self.assertEqual(self.providers["groq"].calls, [])
        self.assertEqual(len(ctx.exception.attempts), 1)
        self.assertGreater(ctx.exception.retry_after or 0, 0)
        with self.assertRaises(llm_client.RateLimited):   # parked: the next call is refused without sending
            self._call()
        self.assertEqual(len(self.providers["cerebras"].calls), 1)

    def test_provider_errors_keep_the_existing_fallback_rules(self) -> None:
        outcomes = {}
        for flag in ("off", "on"):
            os.environ["FACTTHREAD_SCHEDULER"] = flag
            llm_client._SCHEDULERS.clear()
            llm_client._POOLS.clear()
            self.providers = {"cerebras": dry.DryRunProvider(script=["error"]), "groq": dry.DryRunProvider(content="{}")}
            try:
                _, target = self._call()
                outcomes[flag] = ("ok", target["provider"])
            except RuntimeError as exc:
                outcomes[flag] = ("raised", type(exc).__name__)
            outcomes[flag] += (len(self.providers["groq"].calls),)
        self.assertEqual(outcomes["off"], outcomes["on"])

    def test_offline_mode_refuses_before_any_key_lookup(self) -> None:
        os.environ["FACTTHREAD_OFFLINE"] = "1"
        with self.assertRaises(RuntimeError) as ctx:
            self._call()
        self.assertIn("Offline mode", str(ctx.exception))
        llm_client.available_targets.assert_not_called()
        self.assertEqual(self.client_calls, [])


if __name__ == "__main__":
    unittest.main()
