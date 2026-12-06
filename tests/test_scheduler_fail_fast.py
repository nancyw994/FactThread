"""Private Alpha preflight D: a request whose token estimate exceeds a token bucket's capacity fails fast.

It is refused before queueing (or as soon as a capacity shrinks while it waits): never sent, never charged, never
retried, no sleeping, and the detail names the estimate and the bucket. The alpha budget (TPM 24,000; TPD 300,000)
is used as the example.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import scheduler as sch  # noqa: E402
from test_scheduler import FakeClock, FakeProvider, make, req  # noqa: E402

ALPHA = sch.Limits(rpm=4, tpm=24000, rpd=40, tpd=300000, safety=1.0)


class FailFastTests(unittest.TestCase):
    def test_estimate_above_the_minute_bucket_is_refused_immediately(self) -> None:
        s, clock, prov = make(ALPHA)
        out = s.submit(req(0, tokens=24001))
        self.assertEqual(out.status, "too_large")
        self.assertIn("estimate 24001 tokens exceeds the", out.detail)
        self.assertIn("24000", out.detail)
        self.assertEqual(prov.calls, [])
        self.assertEqual(clock.sleeps, [])                 # no waiting at all
        self.assertEqual((s.requests_sent, s.tokens_charged), (0, 0))
        self.assertEqual(out.waited_s, 0.0)

    def test_estimate_that_fits_is_admitted(self) -> None:
        s, clock, prov = make(ALPHA)
        self.assertEqual(s.submit(req(0, tokens=24000)).status, "ok")

    def test_shared_pool_capacity_also_fails_fast(self) -> None:
        clock = FakeClock()
        prov = FakeProvider(clock)
        pool = sch.SharedQuota("cerebras:key", sch.Limits(tpm=10000, safety=1.0), clock=clock)
        s = sch.Scheduler("cerebras", "gpt-oss-120b", ALPHA, prov, clock=clock, sleep=clock.sleep, shared=[pool])
        out = s.submit(req(0, tokens=12000))
        self.assertEqual(out.status, "too_large")
        self.assertIn("shared:", out.detail)
        self.assertEqual(prov.calls, [])

    def test_capacity_shrinking_while_queued_stops_the_wait(self) -> None:
        clock = FakeClock()
        prov = FakeProvider(clock)
        holder = {}

        def sleep(seconds):
            clock.sleep(seconds)
            for b in holder["s"].token_buckets:            # e.g. a stricter limit learnt from response headers
                b.capacity = 1000.0
                b.level = min(b.level, b.capacity)

        s = sch.Scheduler("cerebras", "gpt-oss-120b", sch.Limits(tpm=24000, safety=1.0), prov, clock=clock, sleep=sleep)
        holder["s"] = s
        self.assertEqual(s.submit(req(0, tokens=20000)).status, "ok")
        out = s.submit(req(1, tokens=20000))               # must wait for refill, then the capacity shrinks
        self.assertEqual(out.status, "too_large")
        self.assertEqual(len(prov.calls), 1)
        self.assertLess(len(clock.sleeps), 5)              # stopped right after the shrink, not after max_wait_s

    def test_too_large_is_recorded_in_the_persistent_ledger_and_not_counted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "sched.json"
            s, clock, prov = make(ALPHA, state_path=state)
            s.submit(req(7, tokens=999999))
            saved = sch.load_state(state)
            self.assertEqual(saved["ledger"]["r7"]["status"], "too_large")
            self.assertEqual(saved["requests_sent"], 0)

    def test_llm_client_raises_a_non_retryable_request_too_large(self) -> None:
        import llm_client

        self.assertTrue(issubclass(llm_client.RequestTooLarge, RuntimeError))
        source = (ROOT / "scripts" / "llm_client.py").read_text(encoding="utf-8")
        block = source[source.index('elif out.status == "too_large"'):source.index("raise error", source.index('elif out.status == "too_large"'))]
        self.assertIn("RequestTooLarge", block)
        self.assertIn("factthread_no_fallback = True", block)


if __name__ == "__main__":
    unittest.main()
