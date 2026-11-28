"""Slice 4b: more than one ranked passage per page, primary first, off by default. Offline."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import acquire_url  # noqa: E402
import injection  # noqa: E402
import search_evidence  # noqa: E402

CLAIM = "The Harbor Bridge reopened to traffic on 4 March 2025 after repairs costing 18 million dollars."
PARAS = [
    "Harbor Bridge history. The bridge opened in 1931 and carries four lanes across the estuary.",
    "The Harbor Bridge reopened to traffic on 4 March 2025, the city said, after months of repairs on the main span.",
    "Local cafes reported brisk trade over the weekend as visitors returned to the waterfront promenade.",
    "Subscribe to our newsletter for daily updates, weather and traffic alerts across the region today.",
    "Harbor Bridge repairs cost 18 million dollars, the engineers said, paid mostly from a state grant to replace 40 cable stays.",
]
HTML = "<html><title>Bridge</title><body>" + "".join(f"<p>{p}</p>" for p in PARAS) + "</body></html>"


def _page(url: str) -> dict:
    return {"http_status": 200, "final_url": url, "raw": HTML, "truncated": False, "error": None}


def _row(k: int, claim: str = CLAIM) -> dict:
    old = acquire_url.PASSAGES_PER_PAGE
    acquire_url.PASSAGES_PER_PAGE = k
    try:
        page = acquire_url.fetch_page("https://news.example/bridge", getter=_page)
        page["source_id"] = acquire_url._source_id(page)
        return page, acquire_url.evidence_for_claim(claim, page, claim_id="c1")
    finally:
        acquire_url.PASSAGES_PER_PAGE = old


class RankedPassageTests(unittest.TestCase):
    def test_default_is_one_passage_and_unchanged(self) -> None:
        self.assertEqual(acquire_url.PASSAGES_PER_PAGE, 1)
        page, row = _row(1)
        self.assertEqual(len(row["passages"]), 1)
        legacy = acquire_url._best_paragraph_legacy(CLAIM, page["source_id"], page["body"])
        self.assertEqual(row["passages"][0], legacy)

    def test_extras_follow_the_primary_and_are_exact_non_overlapping_slices(self) -> None:
        page, row = _row(3)
        passages = row["passages"]
        self.assertGreaterEqual(len(passages), 2)
        self.assertLessEqual(len(passages), 3)
        legacy = acquire_url._best_paragraph_legacy(CLAIM, page["source_id"], page["body"])
        self.assertEqual(passages[0], legacy, "the shipped selector's passage stays first")
        for item in passages:
            self.assertEqual(page["body"][item["start"]:item["end"]], item["quote"])
        spans = sorted((p["start"], p["end"]) for p in passages)
        for (_, end), (start, _) in zip(spans, spans[1:]):
            self.assertLessEqual(end, start)
        text = " ".join(p["quote"] for p in passages)
        self.assertIn("4 March 2025", text)
        self.assertIn("18 million", text)
        self.assertNotIn("newsletter", text)

    def test_unrelated_claim_yields_nothing_even_with_ranking_on(self) -> None:
        _, row = _row(3, claim="The Moon orbits Jupiter every nine days according to the observatory staff.")
        self.assertEqual(row["status"], "passage_not_found")

    def test_fallback_primary_is_marked_when_the_shipped_selector_finds_nothing(self) -> None:
        # The shipped selector needs the claim's numeric/name anchors verbatim; the ranking does not.
        claim = "The Harbor Bridge reopened to traffic in March 2025 following repairs on the main span."
        page, shipped = _row(1, claim)
        _, ranked = _row(3, claim)
        if shipped["status"] == "ready":
            self.assertEqual(ranked["passages"][0]["quote"], shipped["passages"][0]["quote"])
        else:
            self.assertEqual(ranked["status"], "ready")
            self.assertEqual(ranked["passages"][0].get("selector"), "rrf_fallback")
            self.assertEqual(page["body"][ranked["passages"][0]["start"]:ranked["passages"][0]["end"]], ranked["passages"][0]["quote"])


class JudgePacketTests(unittest.TestCase):
    def _run(self, k: int):
        seen: dict = {}

        def complete(system: str, user: str) -> str:
            packet = injection.packet_from_user(user)
            seen["spans"] = packet["supplied_spans"]
            seen["sources"] = packet["sources"]
            return json.dumps({"verdict": "supported", "explanation": "stated", "evidence_refs": packet["supplied_spans"][:2], "limitations": []})

        old = acquire_url.PASSAGES_PER_PAGE
        acquire_url.PASSAGES_PER_PAGE = k
        try:
            with tempfile.TemporaryDirectory() as tmp:
                result = search_evidence.investigate(
                    [{"id": "b1", "claim": CLAIM, "human_label": "supported"}],
                    search=lambda q, n: ([{"url": "https://news.example/bridge", "title": "t", "quote": "q"}], None),
                    getter=_page, judge="llm", model="stub-model", complete=complete, cache_dir=Path(tmp),
                    allow_openrouter_fallback=False, allow_paid=False)
        finally:
            acquire_url.PASSAGES_PER_PAGE = old
        return result["claims"][0], seen

    def test_judge_sees_primary_first_then_extras_and_citations_still_verify(self) -> None:
        one, seen_one = self._run(1)
        many, seen_many = self._run(3)
        self.assertEqual(len(seen_one["spans"]), 1)
        self.assertGreaterEqual(len(seen_many["spans"]), 2)
        self.assertEqual(seen_many["spans"][0]["quote"], seen_one["spans"][0]["quote"])
        self.assertEqual(len(seen_many["sources"]), 1, "extra passages share their page's source entry")
        self.assertEqual(many["passages"][0]["quote"], one["passages"][0]["quote"])
        self.assertEqual(many["passages_per_page"], 3)
        self.assertNotIn("passages_per_page", one)
        self.assertEqual(many["verdict"], "supported")
        self.assertTrue(many["citation_passed"], "multiple spans of one source bind by offsets")
        self.assertEqual(many["fetches"][0]["passage"]["quote"], one["fetches"][0]["passage"]["quote"])
        self.assertTrue(many["fetches"][0]["extra_passages"])

    def test_extras_are_dropped_before_the_primary_when_context_is_tight(self) -> None:
        old = search_evidence.EXTRA_MARGIN
        search_evidence.EXTRA_MARGIN = acquire_url.CONTEXT_LIMIT  # no room at all for extras
        try:
            claim, seen = self._run(3)
        finally:
            search_evidence.EXTRA_MARGIN = old
        self.assertEqual(len(seen["spans"]), 1)
        self.assertEqual(claim["verdict"], "supported")


if __name__ == "__main__":
    unittest.main()
