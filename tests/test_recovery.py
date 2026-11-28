"""No-verdict recovery flags (recovery.py): citation sub-span re-anchoring and passage fallback.
Invented text only; no model calls."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import acquire_url  # noqa: E402
import judge_evidence as judge  # noqa: E402
import recovery  # noqa: E402

BODY = (
    "Intro line that the judge never saw.\n\n"
    "The Harbor Board met on Tuesday. The new pier opened on March 3, 2031, at a cost of $12.5 million. "
    "Officials said traffic rose afterwards.\n\n"
    "A second paragraph says the pier is 400 metres long."
)
P1_START = BODY.index("The Harbor Board")
P1_END = BODY.index("afterwards.") + len("afterwards.")
P2_START = BODY.index("A second")
SPANS = [
    {"source_id": "src_a", "quote": BODY[P1_START:P1_END], "start": P1_START, "end": P1_END},
    {"source_id": "src_a", "quote": BODY[P2_START:], "start": P2_START, "end": len(BODY)},
]
BODIES = {"src_a": BODY}
SUB = "The new pier opened on March 3, 2031, at a cost of $12.5 million."


def ref(quote: str, start: int = P1_START, end: int = P1_END, source_id: str = "src_a") -> dict:
    return {"source_id": source_id, "quote": quote, "start": start, "end": end}


class ReanchorTests(unittest.TestCase):
    def test_verbatim_subquote_gets_exact_offsets_quote_unchanged(self) -> None:
        moved = recovery.reanchor_ref(ref(SUB), SPANS, BODIES)
        self.assertEqual(moved["quote"], SUB)
        self.assertEqual(BODY[moved["start"]:moved["end"]], SUB)
        self.assertEqual(moved["anchor_repair"]["cited"], [P1_START, P1_END])

    def test_exact_ref_is_untouched(self) -> None:
        exact = ref(SPANS[0]["quote"])
        self.assertIs(recovery.reanchor_ref(exact, SPANS, BODIES), exact)

    def test_altered_word_is_not_repaired(self) -> None:
        altered = SUB.replace("opened", "launched")
        self.assertNotIn("anchor_repair", recovery.reanchor_ref(ref(altered), SPANS, BODIES))

    def test_whitespace_or_case_variant_is_not_accepted(self) -> None:
        for variant in (SUB.replace(" ", "  ", 1), SUB.lower(), SUB.replace("$12.5", "$12.50")):
            self.assertNotIn("anchor_repair", recovery.reanchor_ref(ref(variant), SPANS, BODIES))

    def test_quote_from_outside_the_packet_is_rejected(self) -> None:
        outside = "Intro line that the judge never saw."
        self.assertNotIn("anchor_repair", recovery.reanchor_ref(ref(outside, 0, len(BODY)), SPANS, BODIES))
        self.assertNotIn("anchor_repair", recovery.reanchor_ref(ref(outside), SPANS, BODIES))

    def test_quote_spanning_two_passages_is_rejected(self) -> None:
        spanning = BODY[P1_END - 30:P2_START + 20]
        self.assertNotIn("anchor_repair", recovery.reanchor_ref(ref(spanning), SPANS, BODIES))

    def test_quote_from_another_source_is_rejected(self) -> None:
        self.assertNotIn("anchor_repair", recovery.reanchor_ref(ref(SUB, source_id="src_b"), SPANS, {**BODIES, "src_b": "other text " * 10}))

    def test_tiny_fragment_is_not_reanchored(self) -> None:
        self.assertNotIn("anchor_repair", recovery.reanchor_ref(ref("the pier"), SPANS, BODIES))

    def test_offsets_not_copied_from_a_span_are_not_moved(self) -> None:
        for start, end in ((5, 9), (P2_START, P2_START), (P1_START, P1_END - 1)):
            self.assertNotIn("anchor_repair", recovery.reanchor_ref(ref("the pier is 400 metres long.", start, end), SPANS, BODIES))


def _row() -> dict:
    return {
        "claim_id": "c1",
        "normalized_claim": "The pier opened on March 3, 2031.",
        "fact_type": "checkable_fact",
        "verification_scope": "external_fact",
        "status": "ready",
        "source": {"source_id": "src_a", "document_type": "webpage", "is_complete": False},
        "passages": [dict(span) for span in SPANS],
        "document": None,
    }


def _reply(quote: str, start: int = P1_START, end: int = P1_END, verdict: str = "supported") -> str:
    return json.dumps({
        "verdict": verdict, "attribution_check": "not_applicable", "content_check": verdict,
        "explanation": "test", "evidence_refs": [ref(quote, start, end)], "limitations": [],
    })


class JudgeLastResortTests(unittest.TestCase):
    def _judge(self, replies: list[str], flag: str) -> dict:
        queue = list(replies)
        with mock.patch.dict(os.environ, {recovery.SUBSPAN_ENV: flag}):
            return judge._judge_llm(_row(), BODIES, lambda s, u: queue.pop(0), 12000, None)

    def test_flag_off_subquote_fails_closed(self) -> None:
        out = self._judge([_reply(SUB), _reply(SUB)], "off")
        self.assertEqual(out["validation_status"], "validation_failed")

    def test_flag_on_subquote_published_after_repair_budget(self) -> None:
        out = self._judge([_reply(SUB), _reply(SUB)], "on")
        self.assertEqual(out["validation_status"], "passed")
        refs = out["evidence_refs"]
        self.assertEqual(refs[0]["quote"], SUB)
        self.assertEqual(BODY[refs[0]["start"]:refs[0]["end"]], SUB)
        self.assertEqual(out["judge_requests"][-1].get("accepted_by"), recovery.SUBSPAN_VERSION)

    def test_flag_on_never_replaces_a_repair_that_passes(self) -> None:
        out = self._judge([_reply(SUB, verdict="insufficient_evidence"), _reply(SPANS[0]["quote"])], "on")
        self.assertEqual(out["validation_status"], "passed")
        self.assertEqual(out["verdict"], "supported")
        self.assertFalse(any(r.get("accepted_by") for r in out["judge_requests"]))

    def test_flag_on_altered_quote_still_fails(self) -> None:
        bad = SUB.replace("opened", "launched")
        out = self._judge([_reply(bad), _reply(bad)], "on")
        self.assertEqual(out["validation_status"], "validation_failed")


class FallbackTests(unittest.TestCase):
    PAGE_BODY = (
        "Menu Home News Sport Weather Contact About Careers Shop Help Login Register More Links Here Today Now\n\n"
        "The interstellar visitor reached its closest point to the Sun around Oct. 30, 2041, at about 1.4 au.\n\n"
        "Observers first reported the comet to the clearing house in early summer."
    )
    CLAIM = "The comet was reported on July 1, 2041 and reached its closest approach to the Sun on October 30, 2041, at about 0.4 au."

    def _page(self) -> dict:
        return {"fetch_status": "ok", "body": self.PAGE_BODY, "source_id": "src_p", "final_url": "https://example.org/p", "title": "t"}

    def test_off_keeps_shipped_behaviour(self) -> None:
        with mock.patch.dict(os.environ, {recovery.FALLBACK_ENV: "off"}):
            row = acquire_url.evidence_for_claim(self.CLAIM, self._page(), claim_id="c")
        self.assertEqual(row["status"], "passage_not_found")

    def test_on_finds_split_anchor_passage_as_exact_slice(self) -> None:
        with mock.patch.dict(os.environ, {recovery.FALLBACK_ENV: "on"}):
            row = acquire_url.evidence_for_claim(self.CLAIM, self._page(), claim_id="c")
        self.assertEqual(row["status"], "ready")
        passage = row["passages"][0]
        self.assertIn("Oct. 30, 2041", passage["quote"])
        self.assertEqual(self.PAGE_BODY[passage["start"]:passage["end"]], passage["quote"])

    def test_unrelated_page_still_has_no_passage(self) -> None:
        page = {**self._page(), "body": "A recipe for bread with flour, water and salt.\n\nBake for forty minutes until golden."}
        with mock.patch.dict(os.environ, {recovery.FALLBACK_ENV: "on"}):
            row = acquire_url.evidence_for_claim(self.CLAIM, page, claim_id="c")
        self.assertEqual(row["status"], "passage_not_found")

    def test_month_folding_only_builds_tokens(self) -> None:
        self.assertEqual(recovery.fold_months("Oct. 30 and Sept 4"), "october 30 and september 4")
        self.assertEqual(recovery.fold_months("Mar is short"), "Mar is short")

    def test_flags_default_off(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(recovery.subspan_enabled())
            self.assertFalse(recovery.fallback_enabled())


if __name__ == "__main__":
    unittest.main()
