"""Minimal chat page and the six-question card through the real HTTP handler.

OFFLINE FIXTURES: search, page fetch and the judge model are stubbed, exactly
as in test_check_server.py / test_articles.py. Nothing here touches the network
or a model, so a passing run proves wiring and rules, not live answer quality.
"""

from __future__ import annotations

import json
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import test_check_server as base_tests  # noqa: E402
import injection  # noqa: E402
from schema_lite import validate  # noqa: E402

SCHEMA = json.loads((ROOT / "config" / "schemas" / "claim_card.v1.json").read_text(encoding="utf-8"))
SENTENCE = base_tests.SENTENCE
ARTICLE = "Apollo 11 landed the first humans on the Moon on July 20, 1969. I think it was the greatest achievement ever."


def judge_supported(system: str, user: str) -> str:
    packet = injection.packet_from_user(user)
    return json.dumps(
        {
            "verdict": "supported",
            "explanation": "The fetched sentence states it.",
            "evidence_refs": [packet["supplied_spans"][0]],
            "limitations": [],
        }
    )


def call(base: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def wait(base: str, path: str) -> dict:
    deadline = time.time() + 5
    while time.time() < deadline:
        _, view = call(base, path)
        if view["status"] != "running":
            return view
        time.sleep(0.02)
    raise AssertionError("still running")


class ChatPageTests(unittest.TestCase):
    def test_chat_page_is_served_with_history_conversation_and_composer(self) -> None:
        with base_tests._Running(None, None, None) as base:
            with urllib.request.urlopen(base + "/chat") as response:
                page = response.read().decode("utf-8")
                self.assertEqual(response.status, 200)
                self.assertIn("text/html", response.headers["Content-Type"])
        for needle in ('id="history"', 'id="thread"', 'id="form"', 'id="input"', 'id="find"', 'id="new"', 'aria-live="polite"', 'id="theme"'):
            self.assertIn(needle, page)
        # Untrusted text (claims, quotes, page titles) must only reach the DOM through textContent.
        self.assertNotIn("innerHTML", page)
        self.assertNotIn("insertAdjacentHTML", page)
        self.assertNotIn("document.write", page)
        for secret in ("api_key", "GROQ", "OPENROUTER"):
            self.assertNotIn(secret, page)

    def test_existing_pages_still_load(self) -> None:
        with base_tests._Running(None, None, None) as base:
            for path in ("/", "/check", "/article"):
                with urllib.request.urlopen(base + path) as response:
                    self.assertEqual(response.status, 200, path)
            with urllib.request.urlopen(base + "/") as response:
                self.assertIn('id="composer"', response.read().decode("utf-8"))
            with urllib.request.urlopen(base + "/check") as response:
                self.assertNotIn('id="composer"', response.read().decode("utf-8"))

    def test_single_claim_job_returns_a_schema_valid_six_question_card(self) -> None:
        with base_tests._Running(lambda q, n: base_tests._hits(), judge_supported, None) as base:
            status, job = call(base, "/api/jobs", {"claim": SENTENCE})
            self.assertEqual(status, 202)
            view = wait(base, f"/api/jobs/{job['id']}")
        card = view["card"]
        self.assertEqual(validate(card, SCHEMA), [])
        self.assertEqual(view["verdict"], "supported")
        self.assertEqual(view["assessment"]["label"], "supported")
        self.assertEqual(card["q2_evidence"]["status"], "cited")
        quote = card["q2_evidence"]["items"][0]["quote"]
        self.assertIn(SENTENCE, quote)
        self.assertTrue(card["q2_evidence"]["items"][0]["url"].startswith("https://"))
        self.assertEqual(card["q4_contradiction"]["independent_counter_search"], False)
        self.assertNotIn("confidence", json.dumps(card))

    def test_a_rate_limited_job_has_a_pending_card_not_a_verdict(self) -> None:
        def limited(system: str, user: str) -> str:
            raise base_tests._Limited()

        with base_tests._Running(lambda q, n: base_tests._hits(), limited, None) as base:
            _, job = call(base, "/api/jobs", {"claim": SENTENCE})
            view = wait(base, f"/api/jobs/{job['id']}")
        self.assertIsNone(view["verdict"])
        self.assertEqual(validate(view["card"], SCHEMA), [])
        self.assertIsNone(view["assessment"]["label"])
        self.assertEqual(view["assessment"]["workflow_state"], "pending")
        self.assertEqual(view["card"]["q2_evidence"]["status"], "retrieved_not_cited")

    def test_article_cards_carry_the_original_span_and_unchecked_claims_stay_unchecked(self) -> None:
        first, second = ARTICLE.split(" I think")[0], "I think" + ARTICLE.split(" I think")[1]

        def extract(text: str, repair) -> dict:
            return {"claims": [
                {"source_quote": first, "normalized_claim": first, "category": "checkable_fact", "missing_context": []},
                {"source_quote": second, "normalized_claim": second, "category": "opinion", "missing_context": []},
            ]}

        def page(url: str) -> dict:
            body = "Apollo 11 landed the first humans on the Moon on July 20, 1969."
            return {"http_status": 200, "final_url": url, "raw": f"<html><title>NASA</title><body><p>{body}</p></body></html>", "truncated": False, "error": None}

        running = base_tests._Running(lambda q, n: base_tests._hits(), judge_supported, page)
        running.app.articles.extract_complete = extract
        with running as base:
            _, started = call(base, "/api/articles", {"text": ARTICLE})
            extracted = wait(base, f"/api/articles/{started['id']}")
            ids = [row["id"] for row in extracted["candidates"]]
            self.assertEqual(len(ids), 2)
            _, checking = call(base, f"/api/articles/{started['id']}/check", {"ids": ids[:1]})
            done = wait(base, f"/api/articles/{started['id']}")
        self.assertEqual(len(done["claims"]), 1, "the opinion was not selected and must stay unchecked")
        card = done["claims"][0]["card"]
        self.assertEqual(validate(card, SCHEMA), [])
        span = card["q1_claimed"]["original_span"]
        self.assertEqual(span["text"], first)
        start, end = span["ranges"][0]
        self.assertEqual(ARTICLE[start:end], first)
        self.assertEqual(card["q1_claimed"]["fact_type"], "checkable_fact")
        self.assertEqual(card["assessment"]["label"], "supported")

    def test_fetch_endpoint_refuses_internal_addresses_without_touching_the_network(self) -> None:
        with base_tests._Running(None, None, None) as base:
            for url in ("http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data", "file:///etc/passwd", "http://10.0.0.5/"):
                status, body = call(base, "/api/fetch-article", {"url": url})
                self.assertEqual(status, 422, url)
                self.assertFalse(body["ok"], url)
                self.assertNotIn("root:", json.dumps(body))


if __name__ == "__main__":
    unittest.main()
