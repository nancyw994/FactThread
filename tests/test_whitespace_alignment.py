"""Whitespace-only quote alignment (pipeline/extract_claims.py).

PDF text layers break lines and pad spaces; a model quote that differs from the text only in whitespace is
mapped back to the real passage and offsets. Anything else (words, order, punctuation, fuzziness) still fails,
and an ambiguous position is never picked. Synthetic text, scripted replies, no model and no network."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import articles  # noqa: E402
import extract_claims as ex  # noqa: E402
from network_guard import no_network  # noqa: E402

PAGE_ONE = "The ferry service began in\n1998 and runs\tdaily. The harbour  holds 40\nboats.\n\n"
PAGE_TWO = "The pier was\nextended in 2012. Tickets cost 4 euros."
TEXT = PAGE_ONE + PAGE_TWO


def claim(quote: str) -> dict:
    return {"id": "c", "source_quote": quote, "normalized_claim": quote, "category": "checkable_fact",
            "missing_context": []}


def single(quote: str, text: str = TEXT) -> list[int]:
    located = ex.locate_quote(text, quote)
    assert isinstance(located, tuple), located
    return list(located)


class WhitespaceMatchTests(unittest.TestCase):
    def assert_slice(self, quote: str, expected: str, text: str = TEXT) -> None:
        start, end = single(quote, text)
        self.assertEqual(text[start:end], expected)
        self.assertEqual(text[start:end].split(), quote.split())

    def test_line_break_inside_the_quote(self) -> None:
        self.assert_slice("The ferry service began in 1998 and runs daily.",
                          "The ferry service began in\n1998 and runs\tdaily.")

    def test_consecutive_spaces_in_the_source(self) -> None:
        self.assert_slice("The harbour holds 40 boats.", "The harbour  holds 40\nboats.")

    def test_tab_in_the_source(self) -> None:
        self.assert_slice("and runs daily", "and runs\tdaily")

    def test_extra_whitespace_in_the_quote(self) -> None:
        self.assert_slice("Tickets  cost\n4 euros.", "Tickets cost 4 euros.")

    def test_exact_match_still_wins_and_is_unchanged(self) -> None:
        self.assertEqual(ex.find_quote_ranges(TEXT, "Tickets cost 4 euros."), [[TEXT.index("Tickets"), len(TEXT)]])

    def test_repeated_text_is_ambiguous_and_no_position_is_chosen(self) -> None:
        text = "The gate opens at\n9 am. Later the gate opens at  9 am."
        self.assertEqual(len(ex.find_quote_ranges(text, "gate opens at 9 am.")), 2)
        self.assertEqual(ex.locate_quote(text, "gate opens at 9 am."), "source_quote is ambiguous in the article")
        self.assertIn("source_quote is ambiguous in the article", ex.check_claim(text, claim("gate opens at 9 am.")))

    def test_rewritten_quotes_are_still_rejected(self) -> None:
        for quote in ("The ferry service began in 1998 and runs every day.",      # word changed
                      "The ferry service began 1998 and runs daily.",            # word deleted
                      "The ferry service began in 1998 and it runs daily.",      # word inserted
                      "In 1998 the ferry service began and runs daily.",         # reordered
                      "The ferry service began in 1998, and runs daily.",        # punctuation added
                      "The harbour holds 40 boats!",                             # punctuation changed
                      "The fery service began in 1998 and runs daily."):         # near miss, no fuzzy match
            self.assertEqual(ex.find_quote_ranges(TEXT, quote), [], quote)
            self.assertIn("source_quote is not in the article", ex.check_claim(TEXT, claim(quote)), quote)

    def test_case_and_whitespace_differences_are_not_combined(self) -> None:
        self.assertEqual(ex.find_quote_ranges("Report: The gate opens at\n9 am.", "the gate opens at 9 am."), [])

    def test_whitespace_cannot_split_or_join_words(self) -> None:
        self.assertEqual(ex.find_quote_ranges("The harbour holds forty boats.", "har bour holds"), [])
        self.assertEqual(ex.find_quote_ranges("The har bour holds forty.", "The harbour holds"), [])
        self.assertEqual(ex.find_quote_ranges("Seats 140\npeople.", "40 people."), [])            # word boundary

    def test_extraction_publishes_the_real_passage_with_a_note(self) -> None:
        quote = "The harbour holds 40 boats."
        result = ex.extract_claims(TEXT, lambda text, repair: {"claims": [claim(quote)], "finish_reason": "stop"})
        [published] = result["claims"]
        start, end = published["source_ranges"][0]
        self.assertEqual(TEXT[start:end], published["source_quote"])
        self.assertEqual(published["source_quote"], "The harbour  holds 40\nboats.")
        self.assertIn(ex._QUOTE_WHITESPACE_NOTE, published["extraction_notes"])
        self.assertNotIn(ex._QUOTE_TYPOGRAPHY_NOTE, published["extraction_notes"])


class PdfPageTests(unittest.TestCase):
    def test_pdf_pages_follow_the_restored_offsets_including_across_a_page_break(self) -> None:
        document = {"ok": True, "kind": "pdf", "filename": "ferry.pdf", "text": TEXT, "pages": [
            {"page": 1, "method": "text_layer", "char_start": 0, "char_end": len(PAGE_ONE) - 2},
            {"page": 2, "method": "text_layer", "char_start": len(PAGE_ONE), "char_end": len(TEXT)}]}
        quotes = ["The harbour holds 40 boats.", "The pier was extended in 2012.",
                  "holds 40 boats. The pier was extended"]                            # crosses the page break
        reply = {"claims": [claim(q) for q in quotes], "finish_reason": "stop"}
        with tempfile.TemporaryDirectory() as tmp, no_network() as guard:
            book = articles.ArticleBook(view=lambda *a, **k: {}, extract=lambda text, repair: reply,
                                        articles_dir=Path(tmp), documents=lambda uid: document)
            snap = book.start_extract(TEXT, upload_id="0123456789abcdef")
            for _ in range(500):
                snap = book.snapshot(snap["id"])
                if snap["status"] != "running":
                    break
                time.sleep(0.01)
            saved = Path(tmp) / f"{snap['id']}.json"
            for _ in range(500):   # the status flips under the lock just before the file is written
                if saved.exists() and '"extracted"' in saved.read_text(encoding="utf-8"):
                    break
                time.sleep(0.01)
            self.assertEqual(guard.attempts, [])
        pages = [[p["page"] for p in c["source_locator"]["pages"]] for c in snap["candidates"]]
        self.assertEqual(pages, [[1], [2], [1, 2]])
        for candidate in snap["candidates"]:
            [(start, end)] = candidate["source_ranges"]
            self.assertEqual(TEXT[start:end], candidate["source_quote"])
            self.assertEqual(candidate["source_quote"].split(), quotes[snap["candidates"].index(candidate)].split())


if __name__ == "__main__":
    unittest.main()
