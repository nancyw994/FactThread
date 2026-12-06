"""M1 provider-call scheduler (pipeline/scheduler.py, ``call-scheduler-1``). OFFLINE PROTOTYPE.

Fake clock + fake provider only: no network, no model call, no provider key read.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import cancellation  # noqa: E402
import scheduler as sch  # noqa: E402


class FakeClock:
    def __init__(self, start: float = 1_000_000.0):
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class RateLimitedError(RuntimeError):
    def __init__(self, retry_after=None):
        super().__init__("429 Too Many Requests")
        self.status_code = 429
        self.retry_after = retry_after


class FakeProvider:
    """Records the fake-clock time of each call; scripted failures by call index (0-based)."""

    def __init__(self, clock: FakeClock, fail: dict[int, BaseException] | None = None, tokens: int | None = None):
        self.clock, self.fail, self.tokens = clock, fail or {}, tokens
        self.calls: list[tuple[float, object, float]] = []

    def __call__(self, payload, timeout):
        index = len(self.calls)
        self.calls.append((self.clock.now, payload, timeout))
        if index in self.fail:
            raise self.fail[index]
        out = {"text": f"answer {payload}"}
        if self.tokens is not None:
            out["usage"] = {"total_tokens": self.tokens}
        return out


def req(i, tokens=100, provider="cerebras", model="gpt-oss-120b"):
    return sch.Request(f"r{i}", provider, model, tokens, payload=i)


def make(limits=None, fail=None, tokens=None, **kw):
    clock = FakeClock()
    prov = FakeProvider(clock, fail, tokens)
    s = sch.Scheduler("cerebras", "gpt-oss-120b", limits or sch.Limits(rpm=5, safety=1.0), prov,
                      clock=clock, sleep=clock.sleep, **kw)
    return s, clock, prov


class LimitsConfig(unittest.TestCase):
    def test_provider_default_is_the_observed_cerebras_rpm_only(self):
        lim = sch.limits_for("cerebras", {})
        self.assertEqual(lim.rpm, 5)
        self.assertIsNone(lim.tpm)
        self.assertEqual(lim.on_rate_limit, "stop")

    def test_env_overrides_and_off(self):
        env = {"FACTTHREAD_SCHED_RPM": "30", "FACTTHREAD_SCHED_TPM": "60000", "FACTTHREAD_SCHED_RPD": "off",
               "FACTTHREAD_SCHED_ON_RATE_LIMIT": "PARK", "FACTTHREAD_SCHED_MAX_REQUESTS": "24",
               "FACTTHREAD_SCHED_TIMEOUT_S": "45"}
        lim = sch.limits_for("cerebras", env)
        self.assertEqual((lim.rpm, lim.tpm, lim.rpd, lim.on_rate_limit, lim.max_requests, lim.request_timeout_s),
                         (30.0, 60000.0, None, "park", 24, 45.0))
        self.assertEqual(sch.limits_for("cerebras", env, rpm=2).rpm, 2)

    def test_unknown_provider_has_no_implicit_limits(self):
        lim = sch.limits_for("someprovider", {})
        self.assertIsNone(lim.rpm)
        self.assertIsNone(lim.tpm)

    def test_invalid_limits_raise(self):
        for bad in ({"rpm": 0}, {"tpm": -1}, {"safety": 0}, {"safety": 1.5}, {"burst": 0.5},
                    {"on_rate_limit": "fallback"}, {"request_timeout_s": 0}, {"max_requests": -1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sch.Limits(**bad)

    def test_estimate_tokens(self):
        self.assertEqual(sch.estimate_tokens(4000, 1200), 2200)
        self.assertEqual(sch.estimate_tokens(1, 0), 1)
        self.assertEqual(sch.estimate_tokens(-5, -1), 0)

    def test_parse_duration(self):
        cases = {"12": 12.0, "12.5": 12.5, "120ms": 0.12, "1s": 1.0, "6m0s": 360.0, "1h2m3.5s": 3723.5,
                 "": None, None: None, "soon": None}
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                got = sch._parse_duration(raw)
                self.assertIsNone(got) if want is None else self.assertAlmostEqual(got, want)


class RequestAndTokenBuckets(unittest.TestCase):
    def test_5_rpm_spaces_calls_12s_and_never_exceeds_5_in_any_minute(self):
        s, clock, prov = make()
        for i in range(20):
            self.assertEqual(s.submit(req(i)).status, "ok")
        times = [t for t, _, _ in prov.calls]
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertTrue(all(abs(g - 12.0) < 1e-6 for g in gaps), gaps)
        for i, t in enumerate(times):
            self.assertLessEqual(sum(1 for u in times if t <= u < t + 60.0), 5)

    def test_safety_factor_widens_spacing(self):
        s, clock, prov = make(sch.Limits(rpm=5, safety=0.9))
        s.submit(req(0)); s.submit(req(1))
        self.assertAlmostEqual(prov.calls[1][0] - prov.calls[0][0], 60 / 4.5, places=6)

    def test_burst_allows_back_to_back_then_refills(self):
        s, clock, prov = make(sch.Limits(rpm=6, safety=1.0, burst=3))
        for i in range(4):
            s.submit(req(i))
        times = [t - prov.calls[0][0] for t, _, _ in prov.calls]
        self.assertEqual(times[:3], [0.0, 0.0, 0.0])
        self.assertAlmostEqual(times[3], 10.0)

    def test_tpm_bucket_delays_a_large_request(self):
        s, clock, prov = make(sch.Limits(tpm=1000, safety=1.0))
        s.submit(req(0, tokens=600))
        out = s.submit(req(1, tokens=600))
        self.assertEqual(out.status, "ok")
        self.assertAlmostEqual(out.waited_s, 200 / (1000 / 60), places=6)

    def test_real_usage_above_estimate_is_charged(self):
        s, clock, prov = make(sch.Limits(tpm=1000, safety=1.0), tokens=900)
        first = s.submit(req(0, tokens=100))
        self.assertEqual(first.tokens_charged, 900)
        self.assertEqual(s.tokens_charged, 900)
        second = s.submit(req(1, tokens=100))
        self.assertAlmostEqual(second.waited_s, 0.0)   # level 1000-900=100 >= 100
        third = s.submit(req(2, tokens=500))
        self.assertGreater(third.waited_s, 0.0)

    def test_request_larger_than_token_capacity_is_rejected_without_sending(self):
        s, clock, prov = make(sch.Limits(tpm=1000, safety=0.9))
        out = s.submit(req(0, tokens=950))
        self.assertEqual(out.status, "too_large")
        self.assertEqual(prov.calls, [])

    def test_day_bucket(self):
        s, clock, prov = make(sch.Limits(rpd=2, safety=1.0, max_wait_s=10))
        self.assertEqual(s.submit(req(0)).status, "ok")
        self.assertEqual(s.submit(req(1)).status, "ok")
        out = s.submit(req(2))                       # day bucket (capacity 2) refills 1 per 43200 s
        self.assertEqual(out.status, "max_wait_exceeded")
        self.assertAlmostEqual(out.retry_at - clock.now, 43200.0)

    def test_max_wait_exceeded_returns_retry_time_and_does_not_send(self):
        s, clock, prov = make(sch.Limits(rpm=1, safety=1.0, max_wait_s=30))
        s.submit(req(0))
        out = s.submit(req(1))
        self.assertEqual(out.status, "max_wait_exceeded")
        self.assertAlmostEqual(out.retry_at - clock.now, 60.0)
        self.assertEqual(len(prov.calls), 1)


class ProviderHeaders(unittest.TestCase):
    def test_remaining_zero_with_reset_waits_for_reset(self):
        s, clock, prov = make(sch.Limits(rpm=60, safety=1.0))
        s.submit(req(0))
        s.observe_headers({"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "30s"})
        out = s.submit(req(1))
        self.assertAlmostEqual(out.waited_s, 30.0, places=6)

    def test_cerebras_style_token_header_clamps_tpm(self):
        s, clock, prov = make(sch.Limits(tpm=60000, safety=1.0))
        s.observe_headers({"X-RateLimit-Remaining-Tokens-Minute": "100", "x-ratelimit-reset-tokens-minute": "20.0"})
        self.assertLessEqual(s.token_buckets[0].level, 100)
        out = s.submit(req(0, tokens=1100))
        self.assertAlmostEqual(out.waited_s, 1000 / 1000.0, places=6)

    def test_headers_never_add_budget(self):
        s, clock, prov = make(sch.Limits(tpm=1000, safety=1.0))
        s.submit(req(0, tokens=900))
        s.observe_headers({"x-ratelimit-remaining-tokens": "999999", "x-ratelimit-remaining-requests": "junk"})
        self.assertAlmostEqual(s.token_buckets[0].level, 100.0)

    def test_retry_after_header_parks(self):
        s, clock, prov = make(sch.Limits(rpm=60, safety=1.0))
        s.observe_headers({"retry-after": "15"})
        out = s.submit(req(0))
        self.assertEqual(out.status, "parked")
        self.assertAlmostEqual(out.retry_at - clock.now, 15.0)
        self.assertEqual(prov.calls, [])


class RateLimitPolicy(unittest.TestCase):
    def test_429_stop_policy_stops_the_run_and_never_retries_or_switches(self):
        s, clock, prov = make(fail={1: RateLimitedError(retry_after=40)})
        self.assertEqual(s.submit(req(0)).status, "ok")
        out = s.submit(req(1))
        self.assertEqual(out.status, "rate_limited")
        self.assertAlmostEqual(out.retry_at - clock.now, 40.0)
        self.assertEqual(s.submit(req(2)).status, "stopped")
        self.assertEqual(len(prov.calls), 2)                       # no automatic retry
        self.assertEqual({p for _, p, _ in prov.calls}, {0, 1})     # nothing else sent
        s.resume()
        self.assertEqual(s.submit(req(2)).status, "parked")         # resume does not skip the provider's wait
        clock.now = out.retry_at
        self.assertEqual(s.submit(req(2)).status, "ok")

    def test_429_park_policy_returns_parked_until_retry_at(self):
        s, clock, prov = make(sch.Limits(rpm=5, safety=1.0, on_rate_limit="park"), fail={0: RateLimitedError()})
        out = s.submit(req(0))
        self.assertEqual(out.status, "rate_limited")
        self.assertAlmostEqual(out.retry_at - clock.now, 60.0)      # default_park_s when no retry-after
        parked = s.submit(req(1))
        self.assertEqual((parked.status, parked.retry_at), ("parked", out.retry_at))
        clock.now = out.retry_at + 0.001
        self.assertEqual(s.submit(req(1)).status, "ok")
        self.assertEqual(len(prov.calls), 2)

    def test_retry_after_from_response_headers(self):
        exc = RateLimitedError()
        exc.retry_after = None
        exc.response = type("R", (), {"headers": {"retry-after": "1m30s"}})()
        s, clock, prov = make(fail={0: exc})
        self.assertAlmostEqual(s.submit(req(0)).retry_at - clock.now, 90.0)

    def test_llm_client_style_rate_limited_class_is_recognised(self):
        class RateLimited(RuntimeError):
            pass
        s, clock, prov = make(fail={0: RateLimited("x")})
        self.assertEqual(s.submit(req(0)).status, "rate_limited")

    def test_budget_counts_every_attempt_including_429(self):
        s, clock, prov = make(sch.Limits(rpm=60, safety=1.0, max_requests=3, on_rate_limit="park"),
                              fail={1: RateLimitedError(retry_after=1)})
        statuses = []
        for i in range(5):
            statuses.append(s.submit(req(i)).status)
            clock.now += 5
        self.assertEqual(statuses, ["ok", "rate_limited", "ok", "budget_exhausted", "budget_exhausted"])
        self.assertEqual(len(prov.calls), 3)

    def test_other_errors_are_reported_not_retried(self):
        s, clock, prov = make(fail={0: ValueError("bad json")})
        out = s.submit(req(0))
        self.assertEqual((out.status, out.detail), ("error", "ValueError"))
        self.assertEqual(len(prov.calls), 1)
        self.assertIsNone(s.stopped)

    def test_provider_mismatch_is_refused(self):
        s, clock, prov = make()
        out = s.submit(req(0, provider="openrouter"))
        self.assertEqual(out.status, "provider_mismatch")
        self.assertEqual(s.submit(req(1, model="other-model")).status, "provider_mismatch")
        self.assertEqual(prov.calls, [])


class TimeoutAndCancellation(unittest.TestCase):
    def test_timeout_discards_late_answer_and_keeps_tokens_charged(self):
        release = threading.Event()
        clock = FakeClock()

        def slow(payload, timeout):
            release.wait(5)
            return {"text": "late"}

        s = sch.Scheduler("cerebras", "m", sch.Limits(tpm=1000, safety=1.0, request_timeout_s=0.05), slow,
                          clock=clock, sleep=clock.sleep)
        out = s.submit(sch.Request("r0", "cerebras", "m", 300))
        release.set()
        self.assertEqual(out.status, "timeout")
        self.assertIsNone(out.result)
        self.assertEqual(out.tokens_charged, 300)
        self.assertAlmostEqual(s.token_buckets[0].level, 700.0)

    def test_timeout_is_passed_to_send(self):
        s, clock, prov = make(sch.Limits(rpm=5, request_timeout_s=33))
        s.submit(req(0))
        self.assertEqual(prov.calls[0][2], 33)

    def test_cancel_before_queueing_sends_nothing(self):
        s, clock, prov = make()
        tok = cancellation.Token(); tok.cancel()
        out = s.submit(req(0), tok)
        self.assertEqual(out.status, "cancelled")
        self.assertEqual(prov.calls, [])
        self.assertEqual(s.requests_sent, 0)

    def test_cancel_while_waiting_returns_without_taking_budget(self):
        s, clock, prov = make()
        s.submit(req(0))
        tok = cancellation.Token()
        level_before = s.request_buckets[0].level

        def sleep_then_cancel(seconds):
            clock.sleep(seconds)
            tok.cancel()

        s._sleep = sleep_then_cancel
        out = s.submit(req(1), tok)
        self.assertEqual(out.status, "cancelled")
        self.assertEqual(len(prov.calls), 1)
        self.assertEqual(s.requests_sent, 1)
        self.assertGreaterEqual(s.request_buckets[0].level, level_before)

    def test_cancel_in_flight_discards_answer(self):
        clock = FakeClock()
        tok = cancellation.Token()

        def send(payload, timeout):
            tok.cancel()
            return {"text": "discard me"}

        s = sch.Scheduler("p", "m", sch.Limits(rpm=5), send, clock=clock, sleep=clock.sleep)
        out = s.submit(sch.Request("r0", "p", "m", 10), tok)
        self.assertEqual(out.status, "cancelled")
        self.assertIsNone(out.result)

    def test_send_that_checks_cancellation_inside_is_reported_as_cancelled(self):
        clock = FakeClock()
        tok = cancellation.Token()

        def send(payload, timeout):
            tok.cancel()
            cancellation.check()   # the token is visible inside send via cancellation.scope
            return {"text": "never"}

        s = sch.Scheduler("p", "m", sch.Limits(rpm=5), send, clock=clock, sleep=clock.sleep)
        self.assertEqual(s.submit(sch.Request("r0", "p", "m", 10), tok).status, "cancelled")


class RecoveryAndResume(unittest.TestCase):
    def test_batch_halts_on_429_then_resumes_from_saved_state_without_repeating_completed_calls(self):
        s, clock, prov = make(fail={3: RateLimitedError(retry_after=60)})
        batch = [req(i) for i in range(6)]
        first = s.run_batch(batch)
        self.assertEqual(first["halted"], "rate_limited")
        self.assertEqual(first["sent"], 4)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sched_state.json"
            sch.save_state(path, s.snapshot())
            state = sch.load_state(path)
        # a new process: same provider/model, new fake provider, restored state
        clock2 = FakeClock(clock.now)
        prov2 = FakeProvider(clock2)
        s2 = sch.Scheduler("cerebras", "gpt-oss-120b", sch.Limits(rpm=5, safety=1.0), prov2,
                           clock=clock2, sleep=clock2.sleep)
        s2.restore(state)
        self.assertEqual(s2.submit(req(9)).status, "stopped")
        s2.ledger.pop("r9")
        s2.resume()
        clock2.now += 61
        second = s2.run_batch(batch)
        self.assertEqual(second["skipped_completed"], 3)
        self.assertEqual([p for _, p, _ in prov2.calls], [3, 4, 5])
        self.assertIsNone(second["halted"])
        self.assertTrue(all(v["status"] == "ok" for v in s2.ledger.values()))

    def test_restore_cannot_burst_after_restart(self):
        s, clock, prov = make()
        s.submit(req(0))
        state = s.snapshot()
        clock2 = FakeClock(clock.now + 1)
        s2 = sch.Scheduler("cerebras", "gpt-oss-120b", sch.Limits(rpm=5, safety=1.0), FakeProvider(clock2),
                           clock=clock2, sleep=clock2.sleep)
        s2.restore(state)
        self.assertAlmostEqual(s2.submit(req(1)).waited_s, 11.0, places=6)

    def test_clock_going_backwards_never_adds_budget(self):
        s, clock, prov = make()
        s.submit(req(0))
        state = s.snapshot()
        clock2 = FakeClock(clock.now - 3600)
        s2 = sch.Scheduler("cerebras", "gpt-oss-120b", sch.Limits(rpm=5, safety=1.0), FakeProvider(clock2),
                           clock=clock2, sleep=clock2.sleep)
        s2.restore(state)
        self.assertLessEqual(s2.request_buckets[0].level, 0.0 + 1e-9)

    def test_restore_rejects_other_provider_or_version(self):
        s, clock, prov = make()
        state = s.snapshot()
        other = sch.Scheduler("openrouter", "gpt-oss-120b", sch.Limits(rpm=5), prov, clock=clock, sleep=clock.sleep)
        with self.assertRaises(ValueError):
            other.restore(state)
        with self.assertRaises(ValueError):
            s.restore(dict(state, version="call-scheduler-0"))

    def test_snapshot_is_json_and_has_no_payloads_or_results(self):
        s, clock, prov = make()
        s.submit(sch.Request("r0", "cerebras", "gpt-oss-120b", 10, payload={"secret_prompt": "x"}))
        text = json.dumps(s.snapshot())
        self.assertNotIn("secret_prompt", text)
        self.assertNotIn("answer", text)
        self.assertIn('"r0"', text)


class Isolation(unittest.TestCase):
    def test_no_shipped_module_imports_the_scheduler_unless_flag_gated(self):
        # Sprint 1: the scheduler is reached only behind FACTTHREAD_SCHEDULER (scripts/llm_client.py loads it by
        # name inside the flag-on branch) or in offline dev mode (web/offline_adapters.py, a function-level import).
        # No module imports it at import time, so with the flags off it is never loaded.
        top_level = re.compile(r"^(?:import scheduler|from scheduler import)", re.M)
        any_level = re.compile(r"^\s*(?:import scheduler|from scheduler import)", re.M)
        gated = {"offline_adapters.py"}
        admin = {"scheduler_admin.py"}   # stand-alone admin CLI (scripts/); never imported by the product
        for folder in ("pipeline", "web", "scripts"):
            for path in (ROOT / folder).glob("*.py"):
                if path.name == "scheduler.py":
                    continue
                text = path.read_text(encoding="utf-8")
                if path.name in admin:
                    continue
                with self.subTest(path=path.name):
                    self.assertIsNone(top_level.search(text))
                    if path.name not in gated:
                        self.assertIsNone(any_level.search(text))

    def test_scheduler_has_no_network_or_provider_imports(self):
        text = (ROOT / "pipeline" / "scheduler.py").read_text(encoding="utf-8")
        for name in ("llm_client", "openai", "requests", "urllib", "httpx", "socket", "dotenv"):
            with self.subTest(name=name):
                self.assertIsNone(re.search(rf"^\s*(?:import|from)\s+{name}\b", text, re.M))


if __name__ == "__main__":
    unittest.main()
