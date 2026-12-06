"""FACTTHREAD_ARTICLE_REASONING_EFFORT (Article/PDF extraction only) and the local budget-exhaustion wording.

Fake OpenAI client, temporary ledger, no network (see test_extraction_observability).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import articles  # noqa: E402
import llm_client  # noqa: E402
from test_extraction_observability import ARTICLE, GOOD, ExtractionCase, reply  # noqa: E402


class ReasoningEffortConfigTests(unittest.TestCase):
    def effort(self, value: str | None):
        env = {k: v for k, v in os.environ.items() if k != "FACTTHREAD_ARTICLE_REASONING_EFFORT"}
        if value is not None:
            env["FACTTHREAD_ARTICLE_REASONING_EFFORT"] = value
        with mock.patch.dict(os.environ, env, clear=True):
            return articles._configured_reasoning_effort()

    def test_unset_or_empty_sends_nothing(self) -> None:
        self.assertIsNone(self.effort(None))
        self.assertIsNone(self.effort(""))
        self.assertIsNone(self.effort("  "))

    def test_low_medium_high_are_accepted(self) -> None:
        self.assertEqual([self.effort(v) for v in ("low", "medium", "high", " LOW ")], ["low", "medium", "high", "low"])

    def test_any_other_value_is_refused(self) -> None:
        for value in ("none", "minimal", "lowest", "0", "off"):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                self.effort(value)

    def test_unset_keeps_the_earlier_fingerprint(self) -> None:
        earlier = {
            "prompt_sha256": hashlib.sha256(articles.PROMPT.read_bytes()).hexdigest(),
            "prompt_version": articles.PROMPT_VERSION, "model": articles.ARTICLE_MODEL,
            "max_completion_tokens": articles.EXTRACTION_MAX_COMPLETION_TOKENS,
            "response_format": articles.EXTRACTION_RESPONSE_FORMAT, "code_version": articles.EXTRACTION_CODE_VERSION,
        }
        expected = hashlib.sha256(json.dumps(earlier, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with mock.patch.object(articles, "EXTRACTION_REASONING_EFFORT", None):
            self.assertEqual(articles._extraction_fingerprint(), expected)

    def test_each_setting_has_its_own_fingerprint(self) -> None:
        prints = {}
        for value in (None, "low", "medium", "high"):
            with mock.patch.object(articles, "EXTRACTION_REASONING_EFFORT", value):
                prints[value] = articles._extraction_fingerprint()
        self.assertEqual(len(set(prints.values())), 4)


class ReasoningEffortRequestTests(ExtractionCase):
    def extract_with(self, value: str | None) -> tuple[dict, dict, dict]:
        client = self.fake(reply(GOOD))
        with mock.patch.object(articles, "EXTRACTION_REASONING_EFFORT", value):
            snap, saved = self.run_book()
        self.assertEqual(len(client.sent), 1)
        return snap, saved, client.sent[0]

    def test_unset_omits_the_parameter(self) -> None:
        snap, saved, sent = self.extract_with(None)
        self.assertNotIn("reasoning_effort", sent)
        self.assertIsNone(saved["extraction_calls"][0]["reasoning_effort_sent"])
        self.assertEqual(snap["extraction_status"], "completed")

    def test_each_setting_is_sent_with_the_unchanged_request(self) -> None:
        for value in ("low", "medium", "high"):
            with self.subTest(value=value):
                _, saved, sent = self.extract_with(value)
                self.assertEqual(sent["reasoning_effort"], value)
                self.assertEqual(saved["extraction_calls"][0]["reasoning_effort_sent"], value)
                self.assertEqual((sent["model"], sent["temperature"], sent["max_completion_tokens"], sent["response_format"]),
                                 ("gpt-oss-120b", 0.0, 4096, {"type": "json_object"}))
                self.assertNotIn("extra_body", sent)

    def test_prompt_and_input_do_not_change_with_the_setting(self) -> None:
        sizes = {value: self.extract_with(value)[2]["message_chars"] for value in (None, "low")}
        self.assertEqual(sizes[None], sizes["low"])

    def test_an_extraction_made_with_another_setting_is_not_reused(self) -> None:
        client = self.fake(reply(GOOD), reply(GOOD))
        import time
        book = articles.ArticleBook(view=lambda *a, **k: {}, articles_dir=Path(self.tmp.name) / "reuse")

        def extract() -> dict:
            snap = book.start_extract(ARTICLE)
            for _ in range(500):
                snap = book.snapshot(snap["id"])
                if snap["status"] != "running":
                    break
                time.sleep(0.01)
            return snap
        with mock.patch.object(articles, "EXTRACTION_REASONING_EFFORT", None):
            first = extract()
            same = book.start_extract(ARTICLE)
        with mock.patch.object(articles, "EXTRACTION_REASONING_EFFORT", "low"):
            other = extract()
        self.assertEqual(same["id"], first["id"])        # same setting: reused, no request
        self.assertNotEqual(other["id"], first["id"])    # another setting: a new extraction
        self.assertEqual(len(client.sent), 2)
        self.assertNotIn("reasoning_effort", client.sent[0])
        self.assertEqual(client.sent[1]["reasoning_effort"], "low")

    def test_other_callers_never_send_a_reasoning_effort(self) -> None:
        client = self.fake(reply('{"verdict": "supported"}'))
        with mock.patch.object(articles, "EXTRACTION_REASONING_EFFORT", "low"):
            result = llm_client.ask_llm_usage({"instructions": "judge"}, "claim", model=articles.ARTICLE_MODEL)
        self.assertNotIn("reasoning_effort", client.sent[0])
        self.assertIsNone(result["reasoning_effort"])


class BudgetWordingTests(ExtractionCase):
    max_tokens = "3000"   # smaller than one extraction reservation

    def test_local_budget_exhaustion_is_not_shown_as_a_provider_rate_limit(self) -> None:
        client = self.fake(reply(GOOD))
        snap, _ = self.run_book()
        self.assertEqual(client.sent, [])
        self.assertEqual(snap["extraction_status"], "request_failed")
        self.assertIn("本地累计预算已用尽", snap["error"])
        self.assertIn("budget_exhausted", snap["error"])
        self.assertIn("不是提供方的速率限制", snap["error"])
        self.assertNotIn("RateLimited", snap["error"])
        self.assertEqual(self.ledger()["entries"][0]["status"], "budget_exhausted")

    def test_other_request_errors_keep_their_existing_handling(self) -> None:
        error = llm_client.RateLimited("provider 429")
        with mock.patch.object(llm_client, "ask_llm_usage", side_effect=error):
            with self.assertRaises(llm_client.RateLimited):
                articles.provider_extract(ARTICLE, None)


if __name__ == "__main__":
    unittest.main()
