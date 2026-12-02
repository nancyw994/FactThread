"""Private Alpha final preflight: the phase token limit is a CUMULATIVE hard cap, and a run it stops is shown as
"budget exhausted", never as "done" or as a temporary rate limit.

* scheduler: ``Limits.max_tokens`` (``FACTTHREAD_SCHED_<PROVIDER>_MAX_TOKENS``) is checked at admission against the
  persisted ``tokens_charged``; it does not refill (TPD does) and survives a restart.
* guard: the real alpha configuration must set it, and phase 1 may not exceed 100,000.
* display: the run view, the article report and the markdown export say "预算已用尽" and offer no retry.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts", "web", "tests"):
    sys.path.insert(0, str(ROOT / sub))

import alpha_guard as ag  # noqa: E402
import article_report  # noqa: E402
import check_server  # noqa: E402
import offline_adapters  # noqa: E402
import scheduler as sch  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402
from test_alpha_guard import REAL  # noqa: E402
from test_cancellation_semantics import OFFLINE_CLAIM  # noqa: E402
from test_conversations import Env  # noqa: E402
from test_scheduler import FakeClock, make, req  # noqa: E402

DAY = 86400.0


class CumulativeTokenCapTests(unittest.TestCase):
    LIMITS = sch.Limits(tpd=100000, max_tokens=5000, safety=1.0)

    def test_admission_stops_at_the_cumulative_cap_and_nothing_is_sent_after(self) -> None:
        s, clock, prov = make(self.LIMITS)
        self.assertEqual(s.submit(req(0, tokens=2000)).status, "ok")
        self.assertEqual(s.submit(req(1, tokens=2000)).status, "ok")
        out = s.submit(req(2, tokens=2000))             # 4000 + 2000 > 5000
        self.assertEqual(out.status, "budget_exhausted")
        self.assertTrue(out.detail.startswith("token budget exhausted"), out.detail)
        self.assertIn("5000", out.detail)
        self.assertEqual(len(prov.calls), 2)
        self.assertEqual(s.submit(req(3, tokens=900)).status, "ok")   # a smaller one that still fits is allowed
        self.assertEqual(s.tokens_charged, 4900)

    def test_the_cap_does_not_refill_but_tpd_does(self) -> None:
        s, clock, prov = make(self.LIMITS)
        s.submit(req(0, tokens=2500)); s.submit(req(1, tokens=2500))
        clock.now += 3 * DAY
        self.assertEqual(s.submit(req(2, tokens=100)).status, "budget_exhausted")   # three days later: still capped
        only_tpd, clock2, prov2 = make(sch.Limits(tpd=5000, safety=1.0))
        only_tpd.submit(req(0, tokens=2500)); only_tpd.submit(req(1, tokens=2500))
        clock2.now += DAY
        self.assertEqual(only_tpd.submit(req(2, tokens=100)).status, "ok")          # TPD alone is a daily refill

    def test_the_cap_survives_a_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.json"
            s, clock, prov = make(self.LIMITS, state_path=path)
            s.submit(req(0, tokens=2500)); s.submit(req(1, tokens=2400))
            again, clock2, prov2 = make(self.LIMITS, state_path=path)
            again.restore(sch.load_state(path))
            self.assertEqual(again.tokens_charged, 4900)
            self.assertEqual(again.submit(req(2, tokens=500)).status, "budget_exhausted")
            self.assertEqual(prov2.calls, [])

    def test_real_usage_counts_not_only_the_estimate(self) -> None:
        s, clock, prov = make(sch.Limits(max_tokens=5000, safety=1.0), tokens=4000)   # provider reports 4,000
        self.assertEqual(s.submit(req(0, tokens=100)).status, "ok")
        self.assertEqual(s.tokens_charged, 4000)
        self.assertEqual(s.submit(req(1, tokens=1500)).status, "budget_exhausted")

    def test_request_budget_is_still_reported_as_requests(self) -> None:
        s, clock, prov = make(sch.Limits(max_requests=1, safety=1.0))
        s.submit(req(0))
        out = s.submit(req(1))
        self.assertEqual(out.status, "budget_exhausted")
        self.assertTrue(out.detail.startswith("request budget exhausted"), out.detail)

    def test_env_name(self) -> None:
        lim = sch.limits_for("cerebras", {"FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "100000"})
        self.assertEqual(lim.max_tokens, 100000)
        self.assertIsNone(sch.limits_for("cerebras", {}).max_tokens)


class GuardTests(unittest.TestCase):
    ENV = {**REAL, "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "100000"}

    def test_real_config_needs_a_cumulative_token_cap(self) -> None:
        self.assertEqual(ag.errors(self.ENV, port=8220), [])
        without = {k: v for k, v in self.ENV.items() if k != "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS"}
        self.assertTrue(any("MAX_TOKENS must be set" in p for p in ag.errors(without, port=8220)))

    def test_phase_1_cap_is_100k(self) -> None:
        over = {**self.ENV, "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "100001"}
        self.assertTrue(any("may not exceed 100000 in phase 1" in p for p in ag.errors(over, port=8220)))
        self.assertEqual(ag.errors({**self.ENV, "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "99999"}, port=8220), [])
        later = {**self.ENV, "FACTTHREAD_ALPHA_PHASE": "2", "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "250000"}
        self.assertEqual(ag.errors(later, port=8220), [])

    def test_session_record_carries_the_cap(self) -> None:
        self.assertEqual(ag.session_record(self.ENV)["budget"]["MAX_TOKENS"], "100000")


def _record(budget=None):
    record = {"id": "c1", "claim": "A claim.", "search_status": "ok", "fetch_status": "ok", "judge_status": "rate_limited",
              "limitations": [], "fetches": [], "passages": [], "retry_at": None}
    if budget:
        record["budget_exhausted"] = budget
    return record


class DisplayTests(unittest.TestCase):
    BUDGET = {"kind": "tokens", "detail": "token budget exhausted: 99500 tokens charged + estimate 2500 exceeds the cumulative cap 100000; nothing was sent"}

    def test_run_view_says_budget_exhausted_and_offers_no_retry(self) -> None:
        view = check_server.public_view(_record(self.BUDGET))
        self.assertEqual(view["stages"]["judge"], {"status": "budget_exhausted", "label": "预算已用尽"})
        self.assertEqual(view["verdict_label"], "判断：未完成（预算已用尽）")
        self.assertIn("预算已用尽", view["status_note"])
        self.assertIn("不是限流", view["status_note"])
        self.assertEqual(view["assessment"]["workflow_zh"], "预算已用尽（未发送请求）")
        self.assertIsNone(view["verdict"])
        self.assertFalse(view["can_continue"])
        self.assertIsNone(view["retry_at"])
        self.assertEqual(view["budget_exhausted"]["kind"], "tokens")

    def test_plain_rate_limit_is_unchanged(self) -> None:
        view = check_server.public_view(_record())
        self.assertEqual(view["stages"]["judge"]["label"], "等待重试")
        self.assertEqual(view["verdict_label"], "判断：等待重试")
        self.assertEqual(view["status_note"], "模型服务暂时限流，证据已保存")
        self.assertNotIn("budget_exhausted", view)

    def test_article_report_separates_budget_exhausted_from_pending(self) -> None:
        budget_view = check_server.public_view(_record(self.BUDGET))
        plain_view = check_server.public_view(_record())
        article = {"id": "a", "mode": "deep", "candidates": [{"id": "c1", "normalized_claim": "A", "fact_type": "checkable_fact"},
                                                              {"id": "c2", "normalized_claim": "B", "fact_type": "checkable_fact"}],
                   "claims": [{**budget_view, "candidate_id": "c1"}, {**plain_view, "candidate_id": "c2"}]}
        report = article_report.build(article)
        rows = {r["candidate_id"]: r for r in report["claims"]}
        self.assertEqual(rows["c1"]["state_label"], "预算已用尽")
        self.assertEqual(rows["c1"]["reason"], "budget_exhausted")
        self.assertNotEqual(rows["c2"]["state_label"], "预算已用尽")
        self.assertEqual(report["header"]["budget_exhausted"], 1)
        self.assertEqual(report["header"]["checked"], 0)
        self.assertTrue(any("预算已用尽" in c and "不是限流" in c for c in report["caveats"]))
        self.assertTrue(any("1 条核查还在进行" in c for c in report["caveats"]))

    def test_report_without_budget_exhaustion_has_no_new_key(self) -> None:
        article = {"id": "a", "mode": "deep", "candidates": [{"id": "c1", "normalized_claim": "A", "fact_type": "checkable_fact"}],
                   "claims": [{**check_server.public_view(_record()), "candidate_id": "c1"}]}
        self.assertNotIn("budget_exhausted", article_report.build(article)["header"])


class OfflineBudgetE2ETests(NoNetworkTestCase):
    """Dry-run judge through the scheduler with a cumulative cap that can never admit a request."""

    def test_job_ends_with_a_budget_exhausted_view_and_export(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        env = {"FACTTHREAD_SCHEDULER": "on", "FACTTHREAD_SCHED_DRY_RUN_RPM": "600", "FACTTHREAD_SCHED_DRY_RUN_MAX_TOKENS": "1"}
        ad = offline_adapters.OfflineAdapters(env=env)
        app = check_server.App(**ad.app_kwargs(), jobs_dir=base / "jobs", cache_dir=base / "cache",
                               uploads_dir=base / "uploads", db_path=base / "factthread.db")
        server = check_server.serve(app, 0)
        try:
            client = Env.__new__(Env)
            client.base = f"http://127.0.0.1:{server.server_address[1]}"
            _, run = Env.req(client, "POST", "/api/jobs", {"claim": OFFLINE_CLAIM})
            view = Env.wait(client, run["id"], ("cancelled", "error", "done"), timeout=10)
            self.assertEqual(ad.provider.calls, [])                       # nothing reached the (dry-run) provider
            self.assertEqual(view["stages"]["judge"]["label"], "预算已用尽")
            self.assertIn("预算已用尽", view["status_note"])
            self.assertFalse(view["can_continue"])
            self.assertEqual(view["budget_exhausted"]["kind"], "tokens")
            self.assertNotIn("等待重试", view["verdict_label"])
            status, export = Env.req(client, "GET", f"/api/jobs/{run['id']}/export")
            self.assertEqual(status, 200)
            self.assertEqual(export["run"]["budget_exhausted"]["kind"], "tokens")
        finally:
            server.shutdown()
            server.server_close()
            app.store.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
