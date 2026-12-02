"""P4 citation-prompt experiment (FACTTHREAD_CITATION_PROMPT_EXPERIMENT, default off) and its pre-registered
regression list (tests/fixtures/p4_regression_cases.json). Offline: no search, fetch or model call.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import citation_quality as cq  # noqa: E402
import evidence_ids  # noqa: E402
import judge_evidence  # noqa: E402

CASES = json.loads((ROOT / "tests" / "fixtures" / "p4_regression_cases.json").read_text(encoding="utf-8"))


def ref(quote: str, sid: str = "src_aaaaaaaaaaaa") -> dict:
    return {"source_id": sid, "quote": quote, "start": 0, "end": len(quote)}


class Fs37AndRegressionList(unittest.TestCase):
    def test_p4_prompt_states_the_absence_rule(self) -> None:
        prompt = evidence_ids.system_prompt(env={evidence_ids.P4_ENV: "on"})
        self.assertIn("Missing supporting evidence does not constitute contradictory evidence.", prompt)
        self.assertIn("does not show that it did not also happen at another time", prompt)

    def test_regression_list_covers_fs37_fs39_fs14_and_controls(self) -> None:
        by_id = {c["id"]: c for c in CASES["cases"]}
        self.assertIn("NOT RUN", CASES["status"])
        self.assertEqual(by_id["R1"]["type"], "absence_as_contradiction")
        self.assertIn("fs37", by_id["R1"]["source"])
        self.assertIn("fs39", by_id["R2"]["source"])
        self.assertIn("fs14", by_id["R4"]["source"])
        self.assertEqual(by_id["R4"]["type"], "citation_selection_incomplete")
        self.assertEqual(by_id["S2"]["gold"], "refuted")      # control: P4 must not stop explicit refutations
        self.assertEqual(by_id["S4"]["gold"], "supported")    # control: all-time "since records began"
        for case in CASES["cases"]:
            self.assertTrue({"id", "source", "type", "expected_with_p4", "pass_if"} <= set(case), case["id"])

    def test_public_v5_cases_are_marked_not_for_future_blind_tests(self) -> None:
        for case in CASES["cases"]:
            with self.subTest(case=case["id"]):
                if case["source"].startswith("v5 "):
                    self.assertIs(case["public_development_case"], True)
                    self.assertIs(case["eligible_for_future_blind_tests"], False)
                else:
                    self.assertNotIn("public_development_case", case)
        self.assertEqual(sum(1 for c in CASES["cases"] if c.get("public_development_case")), 8)
        self.assertIn("NEVER as items of a future independent blind test", CASES["public_development_cases"])

    def test_invented_scope_cases_match_the_deterministic_check(self) -> None:
        by_id = {c["id"]: c for c in CASES["cases"]}
        for cid, fires in (("S3", True), ("S4", False)):
            refs = [ref(e) for e in by_id[cid]["evidence"]]
            self.assertEqual(bool(cq.scope_warnings(by_id[cid]["claim"], "supported", refs)), fires, cid)



class PromptExperimentP4(unittest.TestCase):
    REQUIRED = (
        "Supported requires sufficient evidence for all material subclaims.",
        "Refuted requires explicit contradictory evidence against at least one material subclaim.",
        "Missing supporting evidence does not constitute contradictory evidence.",
        "Respect entity, temporal, numerical, attribution and comparison scope.",
        "Do not claim that evidence establishes information absent from the cited material.",
        "Select relevant, concise evidence without unnecessary boilerplate.",
        "Distinguish verified, contradicted and unverified subclaims",
    )

    def _shipped_plus_delta(self) -> str:
        text = judge_evidence.JUDGE_PROMPT.read_text(encoding="utf-8")
        for old, new in evidence_ids.PROMPT_DELTA:
            text = text.replace(old, new)
        return text

    def test_flag_is_off_by_default_and_for_off_values(self) -> None:
        clean = {k: v for k, v in os.environ.items() if k != evidence_ids.P4_ENV}
        with patch.dict(os.environ, clean, clear=True):
            self.assertFalse(evidence_ids.p4_enabled())
            self.assertEqual(evidence_ids.system_prompt(), self._shipped_plus_delta())
        for value in ("", "off", "0", "false", "no", "maybe"):
            self.assertFalse(evidence_ids.p4_enabled({evidence_ids.P4_ENV: value}), value)
            self.assertEqual(evidence_ids.system_prompt(env={evidence_ids.P4_ENV: value}), self._shipped_plus_delta())

    def test_flag_on_includes_every_required_statement_once(self) -> None:
        for value in ("on", "1", "true", "yes"):
            prompt = evidence_ids.system_prompt(env={evidence_ids.P4_ENV: value})
            for line in self.REQUIRED:
                self.assertEqual(prompt.count(line), 1, line)
            self.assertIn(evidence_ids.P4_VERSION, prompt.splitlines()[0])
            self.assertEqual(prompt.count("Return only JSON:"), 1)
            self.assertIn('"evidence_ids":["ev_..."]', prompt)     # reply format unchanged
            self.assertLess(prompt.index(evidence_ids.P4_RULES), prompt.index("Return only JSON:"))

    def test_flag_on_only_adds_text(self) -> None:
        off = self._shipped_plus_delta()
        on = evidence_ids.system_prompt(env={evidence_ids.P4_ENV: "on"})
        self.assertEqual(on.replace(evidence_ids.P4_RULES + "\n\n", "").replace(" + " + evidence_ids.P4_VERSION, ""), off)

    def test_shipped_prompt_file_is_unchanged(self) -> None:
        try:
            head = subprocess.run(["git", "-C", str(ROOT), "show", "HEAD:config/prompts/judge_evidence.md"],
                                  capture_output=True, text=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git not available")
        self.assertEqual(judge_evidence.JUDGE_PROMPT.read_text(encoding="utf-8"), head)

    def test_flag_is_read_only_by_evidence_ids(self) -> None:
        users = []
        for folder in ("pipeline", "web"):
            for path in sorted((ROOT / folder).glob("*.py")):
                if evidence_ids.P4_ENV in path.read_text(encoding="utf-8"):
                    users.append(path.name)
        self.assertEqual(users, ["evidence_ids.py"])
        self.assertTrue(re.fullmatch(r"FACTTHREAD_[A-Z_]+", evidence_ids.P4_ENV))
        self.assertNotIn("ADAPTIVE", evidence_ids.P4_ENV)
        self.assertNotIn("EVIDENCE_ID", evidence_ids.P4_ENV)


if __name__ == "__main__":
    unittest.main()
