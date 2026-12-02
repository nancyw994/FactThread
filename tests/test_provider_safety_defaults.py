"""Private Alpha preflight A: provider safety defaults (intentional behaviour change).

Every fallback is explicit opt-in. ``FACTTHREAD_OPENROUTER_FALLBACK`` now defaults to OFF (it used to default on);
``FACTTHREAD_ALLOW_PAID`` stays off. Each check runs in a fresh interpreter so the module-level defaults are read
from a controlled environment. No network: only routing decisions are inspected.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PROBE = r"""
import json, sys
sys.path[:0] = [sys.argv[1] + "/scripts", sys.argv[1] + "/pipeline"]
import llm_client as c
free = c.FREE_MODEL
print(json.dumps({
    "openrouter": c.ALLOW_OPENROUTER_FALLBACK, "paid": c.ALLOW_PAID,
    "chain_free_model": [x["provider"] for x in c.provider_chain(free)],
    "chain_gpt_oss": [x["provider"] for x in c.provider_chain(c.GROQ_MODEL)],
}))
"""


def probe(**env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("FACTTHREAD_") and not k.endswith("_API_KEY")}
    clean.update(env)
    out = subprocess.run([sys.executable, "-c", PROBE, str(ROOT)], capture_output=True, text=True, env=clean, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


class ProviderSafetyDefaultTests(unittest.TestCase):
    def test_defaults_have_no_fallback_and_no_paid(self) -> None:
        got = probe()
        self.assertFalse(got["openrouter"])
        self.assertFalse(got["paid"])
        self.assertEqual(got["chain_free_model"], [])          # nothing routes to OpenRouter by default
        self.assertNotIn("openrouter", got["chain_gpt_oss"])

    def test_cerebras_alpha_chain_is_cerebras_only(self) -> None:
        got = probe(FACTTHREAD_PROVIDER="cerebras")
        self.assertEqual(got["chain_gpt_oss"], ["cerebras"])

    def test_openrouter_fallback_is_explicit_opt_in(self) -> None:
        got = probe(FACTTHREAD_OPENROUTER_FALLBACK="true")
        self.assertTrue(got["openrouter"])
        self.assertEqual(got["chain_free_model"], ["openrouter"])
        self.assertFalse(got["paid"])                           # opting into OpenRouter does not allow paid models
        self.assertNotIn("openrouter", got["chain_gpt_oss"])    # gpt-oss-120b is billed on OpenRouter

    def test_explicit_false_and_garbage_values_stay_off(self) -> None:
        for value in ("false", "0", "no", "maybe", ""):
            self.assertFalse(probe(FACTTHREAD_OPENROUTER_FALLBACK=value)["openrouter"], value)

    def test_library_and_cli_defaults_are_off(self) -> None:
        sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "scripts")]
        import inspect

        import acquire_url

        for fn in (acquire_url.judge_acquired,):
            self.assertIs(inspect.signature(fn).parameters["allow_openrouter_fallback"].default, False)
        for name in ("acquire_url.py", "judge_evidence.py", "search_evidence.py"):
            text = (ROOT / "pipeline" / name).read_text(encoding="utf-8")
            self.assertIn('"--openrouter-fallback", action="store_true"', text, name)
            self.assertIn("allow_openrouter_fallback=args.openrouter_fallback and not args.no_openrouter_fallback", text, name)


if __name__ == "__main__":
    unittest.main()
