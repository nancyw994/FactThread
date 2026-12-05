"""Private Alpha preflight E: the alpha configuration guard (no network; no real provider is ever reached)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "scripts"))

import alpha_guard as ag  # noqa: E402

REAL = {
    "FACTTHREAD_ALPHA": "1", "FACTTHREAD_ALPHA_PHASE": "1", "FACTTHREAD_SCHEDULER": "1", "FACTTHREAD_PROVIDER": "cerebras",
    "FACTTHREAD_SCHED_STATE_DIR": "/tmp/alpha-real-ledger", "FACTTHREAD_AUTH": "token",
    "FACTTHREAD_AUTH_TOKENS_FILE": "/tmp/alpha-tokens.json",
    "FACTTHREAD_SCHED_CEREBRAS_RPM": "4", "FACTTHREAD_SCHED_CEREBRAS_TPM": "24000", "FACTTHREAD_SCHED_CEREBRAS_RPD": "40",
    "FACTTHREAD_SCHED_CEREBRAS_TPD": "300000", "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "10",
    "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "100000", "FACTTHREAD_DEFAULT_MAX_COMPLETION_TOKENS": "4096",
    # Phase 1 remediation: real alpha reads only its own, provenance-checked live evidence cache
    "FACTTHREAD_EVIDENCE_MODE": "live", "FACTTHREAD_PAGE_CACHE_DIR": "/tmp/alpha-evidence-cache-live",
}
OFFLINE = {"FACTTHREAD_ALPHA": "1", "FACTTHREAD_OFFLINE": "1", "FACTTHREAD_AUTH": "token",
           "FACTTHREAD_AUTH_TOKENS_FILE": "/tmp/alpha-tokens.json", "FACTTHREAD_SCHED_STATE_DIR": "/tmp/alpha-real-ledger",
           "FACTTHREAD_DRY_RUN_SCHED_STATE_DIR": "/tmp/alpha-dryrun-ledger"}


def without(env, *names):
    return {k: v for k, v in env.items() if k not in names}


class GuardRuleTests(unittest.TestCase):
    def test_explicit_locked_cumulative_authorization(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cerebras__gpt-oss-120b.json"
            path.write_text(json.dumps({"version":"call-scheduler-1", "provider":"cerebras", "model":"gpt-oss-120b", "requests_sent":109, "tokens_charged":531779, "ledger":{str(i): {} for i in range(109)}}))
            env = {**REAL, "FACTTHREAD_SCHED_STATE_DIR": folder, "FACTTHREAD_ALPHA_PHASE": "3", "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "109"}
            self.assertTrue(ag.errors(env))
            env["FACTTHREAD_ALPHA_AUTHORIZED_CUMULATIVE_CAP"] = "109"
            self.assertEqual(ag.errors(env), [])
            self.assertTrue(ag.errors({**env, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "110"}))
            self.assertTrue(ag.errors({**env, "FACTTHREAD_ALPHA_AUTHORIZED_CUMULATIVE_CAP": "121", "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "121"}))
            auth = Path(folder) / "authorization.json"
            auth.write_text(json.dumps({"version": 1, "provider": "cerebras", "model": "gpt-oss-120b", "ledger_path": str(path), "baseline_requests_sent": 109, "authorized_max_requests": 121}))
            auth.chmod(0o600)
            future = {**env, "FACTTHREAD_ALPHA_AUTHORIZATION_FILE": str(auth), "FACTTHREAD_ALPHA_AUTHORIZED_CUMULATIVE_CAP": "121", "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "121"}
            self.assertEqual(ag.errors(future), [])
            self.assertTrue(ag.errors({**future, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "122"}))
            auth.chmod(0o644)
            self.assertTrue(ag.errors(future))
            auth.chmod(0o600)
            auth.write_text("{bad")
            self.assertTrue(ag.errors(future))
            path.unlink()
            self.assertTrue(ag.errors(env))

    def test_inactive_without_the_alpha_flag(self) -> None:
        self.assertEqual(ag.errors({}, port=8000), [])
        self.assertEqual(ag.errors(without(REAL, "FACTTHREAD_ALPHA", "FACTTHREAD_SCHEDULER")), [])

    def test_the_documented_real_config_passes(self) -> None:
        self.assertEqual(ag.errors(REAL, port=8220), [])

    def test_scheduler_off_blocks_real_mode(self) -> None:
        problems = ag.errors(without(REAL, "FACTTHREAD_SCHEDULER"), port=8220)
        self.assertTrue(any("FACTTHREAD_SCHEDULER is off" in p for p in problems))

    def test_each_unsafe_setting_is_refused(self) -> None:
        cases = {
            "provider": {**REAL, "FACTTHREAD_PROVIDER": "groq"},
            "openrouter": {**REAL, "FACTTHREAD_OPENROUTER_FALLBACK": "true"},
            "paid": {**REAL, "FACTTHREAD_ALLOW_PAID": "1"},
            "cap": {**REAL, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "101"},
            "no budget": without(REAL, "FACTTHREAD_SCHED_CEREBRAS_TPD"),
            "no ledger": without(REAL, "FACTTHREAD_SCHED_STATE_DIR"),
            "no phase": without(REAL, "FACTTHREAD_ALPHA_PHASE"),
            "no auth": without(REAL, "FACTTHREAD_AUTH"),
            "adaptive in phase 1": {**REAL, "FACTTHREAD_ADAPTIVE_READING": "1"},
            "adaptive unauthorized": {**REAL, "FACTTHREAD_ALPHA_PHASE": "2", "FACTTHREAD_ADAPTIVE_READING": "1"},
            "CEM": {**REAL, "FACTTHREAD_CLAIM_EVIDENCE_MAP": "1"},
            "provenance": {**REAL, "FACTTHREAD_PROVENANCE_VERDICTS": "1"},
        }
        for name, env in cases.items():
            self.assertNotEqual(ag.errors(env, port=8220), [], name)

    def test_adaptive_only_in_phase_2_with_its_own_authorization(self) -> None:
        env = {**REAL, "FACTTHREAD_ALPHA_PHASE": "2", "FACTTHREAD_ALPHA_SUBPHASE": "2B-authorized",
               "FACTTHREAD_ADAPTIVE_READING": "1", "FACTTHREAD_ALPHA_ADAPTIVE_AUTHORIZED": "1"}
        self.assertEqual(ag.errors(env, port=8220), [])

    def test_port_and_production_root(self) -> None:
        self.assertNotEqual(ag.errors(REAL, port=8000), [])
        self.assertNotEqual(ag.errors(REAL, port=8124), [])
        env = {**REAL, "FACTTHREAD_ALPHA_FORBIDDEN_ROOTS": "/tmp/prod-checkout"}
        self.assertNotEqual(ag.errors(env, port=8220, root=Path("/tmp/prod-checkout")), [])
        self.assertEqual(ag.errors(env, port=8220, root=Path("/tmp/alpha-checkout")), [])

    def test_offline_needs_its_own_dry_run_ledger(self) -> None:
        self.assertEqual(ag.errors(OFFLINE, port=8220), [])
        self.assertNotEqual(ag.errors(without(OFFLINE, "FACTTHREAD_DRY_RUN_SCHED_STATE_DIR"), port=8220), [])
        same = {**OFFLINE, "FACTTHREAD_DRY_RUN_SCHED_STATE_DIR": "/tmp/alpha-real-ledger/"}
        self.assertTrue(any("must not be the real" in p for p in ag.errors(same, port=8220)))

    def test_session_record_has_flags_and_no_secrets(self) -> None:
        rec = ag.session_record({**REAL, "FACTTHREAD_FAKE_API_KEY": "x"}, commit="abc123")
        self.assertEqual((rec["code_version"], rec["provider"], rec["model"], rec["mode"]), ("abc123", "cerebras", "gpt-oss-120b", "real"))
        self.assertEqual(rec["budget"]["MAX_REQUESTS"], "10")
        self.assertNotIn("FACTTHREAD_FAKE_API_KEY", rec["flags"])
        self.assertEqual(rec["flags"]["FACTTHREAD_PROVIDER"], "cerebras")


def _clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACTTHREAD_") and not k.endswith("_API_KEY")}
    env.update(extra)
    return env


PROBE = r"""
import json, sys
sys.path[:0] = [sys.argv[1] + "/scripts", sys.argv[1] + "/pipeline"]
import llm_client as c
sent = []
try:
    c.call_with_fallback(c.GROQ_MODEL, lambda client, target: sent.append(target["provider"]))
    print(json.dumps({"raised": None, "sent": sent}))
except Exception as exc:
    print(json.dumps({"raised": type(exc).__name__, "message": str(exc), "sent": sent}))
"""


class RuntimeGuardTests(unittest.TestCase):
    """call_with_fallback refuses before any provider attempt (the send function is never invoked)."""

    def probe(self, env):
        out = subprocess.run([sys.executable, "-c", PROBE, str(ROOT)], capture_output=True, text=True,
                             env=_clean_env(**env), timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_scheduler_off_makes_a_real_call_impossible(self) -> None:
        got = self.probe(without(REAL, "FACTTHREAD_SCHEDULER"))
        self.assertEqual(got["raised"], "AlphaGuardError")
        self.assertIn("FACTTHREAD_SCHEDULER is off", got["message"])
        self.assertEqual(got["sent"], [])

    def test_other_providers_are_refused(self) -> None:
        got = self.probe({**REAL, "FACTTHREAD_PROVIDER": "groq"})
        self.assertEqual(got["raised"], "AlphaGuardError")
        self.assertEqual(got["sent"], [])

    def test_offline_alpha_never_reaches_a_provider(self) -> None:
        got = self.probe(OFFLINE)
        self.assertEqual(got["sent"], [])
        self.assertIsNotNone(got["raised"])


class StartupGuardTests(unittest.TestCase):
    def test_server_refuses_to_start_with_the_scheduler_disabled(self) -> None:
        env = _clean_env(**without(REAL, "FACTTHREAD_SCHEDULER"))
        out = subprocess.run([sys.executable, str(ROOT / "web" / "check_server.py"), "--port", "8220"],
                             capture_output=True, text=True, env=env, timeout=60)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("alpha guard refused to start", out.stderr)
        self.assertIn("FACTTHREAD_SCHEDULER is off", out.stderr)

    def test_server_refuses_production_ports(self) -> None:
        env = _clean_env(**OFFLINE)
        out = subprocess.run([sys.executable, str(ROOT / "web" / "check_server.py"), "--port", "8000"],
                             capture_output=True, text=True, env=env, timeout=60)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("8000/8124 are production", out.stderr)


class DryRunLedgerTests(unittest.TestCase):
    def test_dry_run_requests_go_to_the_dry_run_ledger_only(self) -> None:
        import offline_adapters

        with tempfile.TemporaryDirectory() as tmp:
            real, dry = Path(tmp) / "real", Path(tmp) / "dry"
            real.mkdir()
            env = {"FACTTHREAD_SCHEDULER": "on", "FACTTHREAD_SCHED_DRY_RUN_RPM": "600",
                   "FACTTHREAD_SCHED_STATE_DIR": str(real), "FACTTHREAD_DRY_RUN_SCHED_STATE_DIR": str(dry)}
            ad = offline_adapters.OfflineAdapters(scenario="ok", env=env)
            ad.complete("system", "user")
            ad.complete("system", "user")
            state = json.loads((dry / "dry_run__dry-run.json").read_text(encoding="utf-8"))
            self.assertEqual(state["requests_sent"], 2)
            self.assertEqual(list(real.iterdir()), [])          # the real alpha ledger is untouched
            again = offline_adapters.OfflineAdapters(scenario="ok", env=env)   # restart keeps the dry-run count
            self.assertEqual(again._scheduler.requests_sent, 2)


if __name__ == "__main__":
    unittest.main()
