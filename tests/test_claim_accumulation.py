"""Monotonic claim accumulation across the extraction attempt and its single repair (pipeline/extract_claims.py).

A repair is validated on its own and merged: a failed, truncated, unparseable or shorter repair never removes a claim
an earlier attempt already accepted. Synthetic article, scripted replies, no model and no network."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import extract_claims as ex  # noqa: E402

ARTICLE = ("The archive opened in 2001. The reading room seats 120 people. The collection holds 40,000 maps. "
           "The east wing was rebuilt in 2015.")
A, B, C, D = ("The archive opened in 2001.", "The reading room seats 120 people.", "The collection holds 40,000 maps.",
              "The east wing was rebuilt in 2015.")


def claim(quote: str, normalized: str | None = None) -> dict:
    return {"id": "c", "source_quote": quote, "normalized_claim": normalized or quote, "category": "checkable_fact",
            "missing_context": []}


class Scripted:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list = []

    def __call__(self, text, repair):
        self.calls.append(repair)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


INITIAL = {"claims": [claim(A), claim(B), claim(C), claim("The east wing was rebuilt in 2016.")], "finish_reason": "stop"}


class AccumulationTests(unittest.TestCase):
    def quotes(self, result):
        return [c["source_quote"] for c in result["claims"]]

    def test_initial_claims_are_kept_and_the_repair_adds_only_its_new_valid_claims(self) -> None:
        model = Scripted(INITIAL, {"claims": [claim(A), claim(D)], "finish_reason": "stop"})
        result = ex.extract_claims(ARTICLE, model)
        self.assertEqual(self.quotes(result), [A, B, C, D])                       # stable order: initial, then repair
        self.assertEqual([c["extraction_attempt"] for c in result["claims"]], ["initial"] * 3 + ["repair"])
        self.assertEqual([c["id"] for c in result["claims"]], ["c1", "c2", "c3", "c4"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(model.calls), 2)                                     # one repair, no extra request
        self.assertEqual(result["attempts"][1]["merged_new_count"], 1)
        self.assertEqual(result["attempts"][1]["duplicate_count"], 1)
        for c in result["claims"]:
            for start, end in c["source_ranges"]:
                self.assertEqual(ARTICLE[start:end], c["source_quote"])

    def test_a_shorter_repair_never_removes_earlier_claims(self) -> None:
        model = Scripted(INITIAL, {"claims": [claim(B)], "finish_reason": "stop"})
        result = ex.extract_claims(ARTICLE, model)
        self.assertEqual(self.quotes(result), [A, B, C])
        self.assertEqual(result["attempts"][1]["duplicate_count"], 1)

    def test_a_repair_that_restates_a_kept_claim_keeps_the_earlier_wording(self) -> None:
        model = Scripted(INITIAL, {"claims": [claim(B, "Up to 120 people can sit in the reading room."), claim(D)],
                                   "finish_reason": "stop"})
        result = ex.extract_claims(ARTICLE, model)
        self.assertEqual(self.quotes(result), [A, B, C, D])
        self.assertEqual(result["claims"][1]["normalized_claim"], B)
        self.assertEqual(result["claims"][1]["extraction_attempt"], "initial")

    def test_a_failed_truncated_or_unparseable_repair_keeps_earlier_claims(self) -> None:
        failures = {
            "request_failed": RuntimeError("provider down"),
            "parse_failed": {"claims": [], "provider_parse_error": True, "error": "no JSON", "finish_reason": "stop"},
            "output_truncated": {"claims": [], "status": "output_truncated", "error": "finish_reason=length",
                                 "finish_reason": "length"},
            "empty_content": {"claims": [], "status": "empty_content", "error": "empty"},
        }
        for name, reply in failures.items():
            with self.subTest(name):
                model = Scripted(INITIAL, reply)
                result = ex.extract_claims(ARTICLE, model)
                self.assertEqual(self.quotes(result), [A, B, C])
                self.assertEqual(result["status"], "completed_with_rejections")
                self.assertEqual(result["repair_failure"], name)
                self.assertEqual(len(model.calls), 2)
                self.assertEqual(len(result["attempts"]), 2)

    def test_a_truncated_repair_with_claims_still_merges_and_is_marked_incomplete(self) -> None:
        model = Scripted(INITIAL, {"claims": [claim(D)], "finish_reason": "length"})
        result = ex.extract_claims(ARTICLE, model)
        self.assertEqual(self.quotes(result), [A, B, C, D])
        self.assertEqual(result["status"], "incomplete")

    def test_an_empty_repair_keeps_earlier_claims(self) -> None:
        result = ex.extract_claims(ARTICLE, Scripted(INITIAL, {"claims": [], "finish_reason": "stop"}))
        self.assertEqual(self.quotes(result), [A, B, C])

    def test_claims_on_different_spans_are_not_merged_even_with_the_same_wording(self) -> None:
        article = "The bridge opened in 1932. Officials said the bridge opened in 1932."
        first, second = "The bridge opened in 1932.", "the bridge opened in 1932."
        model = Scripted({"claims": [claim(first), claim("Officials said the bridge opened in 1930.")], "finish_reason": "stop"},
                         {"claims": [claim(f"Officials said {second}", "The bridge opened in 1932.")], "finish_reason": "stop"})
        result = ex.extract_claims(article, model)
        self.assertEqual(len(result["claims"]), 2)
        self.assertNotEqual(result["claims"][0]["source_ranges"], result["claims"][1]["source_ranges"])

    def test_claims_of_one_attempt_on_one_span_are_still_kept_apart(self) -> None:
        held = claim(A)
        held["missing_context"] = ["which archive"]
        result = ex.extract_claims(ARTICLE, Scripted({"claims": [claim(A), held], "finish_reason": "stop"}))
        self.assertEqual(len(result["claims"]), 2)

    def test_nothing_accepted_anywhere_is_still_a_failure(self) -> None:
        bad = {"claims": [claim("The archive opened in 1999.")], "finish_reason": "stop"}
        result = ex.extract_claims(ARTICLE, Scripted(bad, RuntimeError("down")))
        self.assertEqual(result["status"], "request_failed")
        self.assertEqual(result["claims"], [])
        result = ex.extract_claims(ARTICLE, Scripted(bad, bad))
        self.assertEqual(result["status"], "filtered_empty")

    def test_the_article_candidate_keeps_its_provenance(self) -> None:
        import articles
        stored = articles._stored_candidate({**claim(A), "source_ranges": [[0, len(A)]], "extraction_attempt": "repair"})
        self.assertEqual(stored["extraction_attempt"], "repair")
        self.assertEqual(articles._candidate_view(stored)["extraction_attempt"], "repair")


if __name__ == "__main__":
    unittest.main()
