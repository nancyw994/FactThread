"""P1 citation hygiene (pipeline/citation_hygiene.py) and its use in adaptive_reading (hygiene=True, D6k only).

Offline: no search, fetch or model call. Fixture strings come from tests/fixtures/citation_quality_cases.json
(hand-written synthetic analogues of the v5 development cases; the rules were written while looking at the originals). Counter-examples check that valid evidence is
never removed: readable infobox facts, sentences with numbers or dates, short pieces, mostly-prose pieces, "↑" notes.
"""

from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import adaptive_reading as ar  # noqa: E402
import citation_hygiene as hyg  # noqa: E402
import evidence_ids  # noqa: E402

FX = json.loads((ROOT / "tests" / "fixtures" / "citation_quality_cases.json").read_text(encoding="utf-8"))["hygiene"]


def kept(text: str) -> str | None:
    b = hyg.trim_bounds(text, 0, len(text))
    return None if b is None else text[b[0]:b[1]]


class V5Fixtures(unittest.TestCase):
    def test_fs13_infobox_code_is_stripped_and_the_synod_sentence_kept(self) -> None:
        # fs13 diagnostic note (AI-assisted ChatGPT review relayed by Nancy, post-unblinding): E2 is mostly infobox code; trimming must keep the event sentence (synthetic analogue: 'A synod was held on 7 and 8 May 2031').
        text = FX["fs13_E2_infobox_wikitext"]
        out = kept(text)
        self.assertIsNotNone(out)
        self.assertNotIn('"wt"', out)
        self.assertNotIn("}}]}'>", out)
        self.assertTrue(out.startswith("Synod of Velmora"), out[:60])
        self.assertIn("A synod was held on 7 and 8 May 2031", out)
        self.assertIn("Dates and location 7–8 May 2031", out)       # rendered infobox facts stay
        self.assertIn("Ballots 4 Elected primate Aldren Voss", out)
        self.assertTrue(out.endswith("who had died on 21 April 2031."), out[-60:])

    def test_fs09_caption_between_two_markup_runs_is_kept(self) -> None:
        text = FX["fs09_E1_infobox_wikitext_caption"]
        out = kept(text)
        self.assertTrue(out.startswith("2031 Velmora earthquake"), out[:60])
        for fact in ("The collapsed Civic Records Office building in Port Edrin", "2031-03-28 06:20:52", "28 \xa0 March \xa0 2031",
                     "Duration 80 seconds"):
            self.assertIn(fact, out)
        self.assertIn("}]]}'>VSS ShakeMap", out)  # markup in the MIDDLE is never touched (edge-only)

    def test_fs39_news_navigation_prefix(self) -> None:
        out = kept(FX["fs39_news_nav_prefix"])
        self.assertTrue(out.startswith("How did Velmorans vote"), out[:60])
        self.assertIn("record-breaking voter turnout of 81.4%", out)
        self.assertIn("since reunification in 1994", out)

    def test_reference_list_and_wikipedia_footer_are_dropped(self) -> None:
        self.assertIsNone(kept(FX["fs03_reference_list"]))
        self.assertIsNone(kept(FX["fs04_wikipedia_footer"]))
        self.assertTrue(hyg.is_boilerplate(FX["fs03_reference_list"]))

    def test_prize_page_navigation_and_consent_edges(self) -> None:
        text = FX["fs01_prize_page_nav_consent"]
        out = kept(text)
        self.assertTrue(out.startswith("Varnholt Prize in Chemistry 2031"), out[:60])
        self.assertNotIn("Manage consent", out)
        self.assertNotIn("Toggle Mobile Menu", out)
        self.assertIn("Jonas Brekke", out)
        self.assertIn("porous lattice crystals", out)

    def test_sports_page_keeps_the_score(self) -> None:
        out = kept(FX["fs04_sports_page_nav_footer"])
        self.assertFalse(out.startswith("Skip to"))
        self.assertNotIn("All rights reserved", out)
        self.assertIn("Rovers ROV 3 FT Port Edrin United PEU PEU 0", out)

    def test_clean_short_and_citation_style_pieces_are_untouched(self) -> None:
        for name in ("fs04_club_short", "fs17_mla_style_line"):
            text = FX[name]
            self.assertEqual(hyg.trim(text, 0, len(text))["action"], "kept", name)


class NeverDeletesValidEvidence(unittest.TestCase):
    def assertUntouched(self, text: str) -> None:
        self.assertEqual(hyg.trim(text, 0, len(text)), {"start": 0, "end": len(text), "action": "kept", "reasons": [],
                                                         "chars_removed": 0})

    def test_readable_infobox_facts(self) -> None:
        self.assertUntouched("UEFA Women's Euro 2025 final\n Date 27 July 2025\n Venue St. Jakob-Park, Basel\n"
                             " Player of the Match Hannah Hampton (England)\n Referee Ivana Martinčić (Croatia)\n Attendance 34,203")

    def test_sentences_with_numbers_and_dates(self) -> None:
        self.assertUntouched("On 8 May, after four ballots over two days, they elected Cardinal Robert Francis Prevost.")
        self.assertUntouched("2025\n\nTurnout was 82.5%, the highest since 1990.\n\n17 May 2006")

    def test_short_pieces(self) -> None:
        for text in ("Chelsea won 3-0.", "Liberal 169", "Ballots 4"):
            self.assertUntouched(text)

    def test_mostly_prose_with_reference_like_words(self) -> None:
        self.assertUntouched("The documents were retrieved from the archive in 2019 and archived again later.\n"
                             "Rescue teams pulled 44 survivors from the wreckage on 29 March.")
        self.assertUntouched("Search teams found 44 survivors on 29 March.\nMenu prices rose 3% in Mandalay.")

    def test_footnote_notes_written_as_prose_are_kept(self) -> None:
        self.assertUntouched("Liverpool finished first with 84 points.\n ↑ The Premier League gained an additional "
                             "Champions League place as a result of England gaining one of the two European Performance Spots.")

    def test_trim_only_at_edges_and_prose_after_navigation_kept(self) -> None:
        text = "Skip to content\n\nMenu\n\nThe bridge reopened on 4 March 2025.\n\nAdvertisement\n\nTraffic resumed at 06:00."
        out = kept(text)
        self.assertEqual(out, "The bridge reopened on 4 March 2025.\n\nAdvertisement\n\nTraffic resumed at 06:00.")

    def test_short_sentence_after_navigation_survives(self) -> None:
        self.assertEqual(kept("Skip to content\nBiden won Ohio 2024."), "Biden won Ohio 2024.")

    def test_menu_words_are_removed_only_after_an_explicit_navigation_line(self) -> None:
        self.assertUntouched("Papal conclave\nMay 2025\n Dates and location 7–8 May 2025")


class ExactSliceProperty(unittest.TestCase):
    def test_every_result_is_an_inner_exact_slice_of_the_body(self) -> None:
        for name, text in FX.items():
            body = "PREFIX paragraph about something else.\n\n" + text + "\n\nSUFFIX paragraph."
            start = body.index(text)
            out = hyg.trim(body, start, start + len(text))
            if out["action"] == "dropped":
                self.assertIsNone(out["start"])
                continue
            self.assertTrue(start <= out["start"] < out["end"] <= start + len(text), name)
            self.assertEqual(body[out["start"]:out["end"]], text[out["start"] - start:out["end"] - start], name)
            self.assertEqual(out["chars_removed"], len(text) - (out["end"] - out["start"]), name)
            self.assertEqual(body[out["start"]:out["end"]], body[out["start"]:out["end"]].strip(), name)

    def test_bad_bounds_raise(self) -> None:
        with self.assertRaises(ValueError):
            hyg.trim("abc", 2, 1)
        with self.assertRaises(ValueError):
            hyg.trim("abc", 0, 9)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _page(body: str, sid: str, url: str) -> dict:
    return {"source_id": sid, "original_url": url, "final_url": url, "body": body, "content_sha256": _sha(body),
            "fetch_status": "ok", "truncated": False, "is_complete": False, "completeness": "unconfirmed"}


CLAIM = "The Harbor Bridge in Velmora reopened to traffic on 4 March 2031 after repairs costing 12 million."
FACT = "The Harbor Bridge in Velmora reopened to traffic on 4 March 2031 after repairs costing 12 million."
REFS = ("↑ \"Harbor Bridge reopens\" . Velmora Daily . 4 March 2031 . Retrieved 5 March 2031 .\n"
        "↑ \"Repairs to cost 12 million\" . Velmora Post . 1 May 2030 . Retrieved 2 May 2030 .")
FILLER = "Survey notes describe the river, its banks and the old ferry routes in plain detail for visitors."


def _long_body() -> str:
    parts = [f"Part {i}. {FILLER}" for i in range(90)]
    parts[10], parts[70] = FACT, REFS
    return "\n\n".join(parts) + "\n"


class AdaptiveReadingIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.short = _page("Skip to content\n\nMenu\n\nSearch\n\n" + FACT + "\n\nAccept\nDeny\nManage consent",
                           "src_short0000001", "https://news.example/a")
        self.long = _page(_long_body(), "src_long00000001", "https://wiki.example/b")
        self.cfg = {k: v for k, v in ar.PRODUCT.items() if k != "hygiene"}

    def test_hygiene_false_is_the_default_and_unchanged(self) -> None:
        self.assertEqual(ar.build_packet(CLAIM, [self.short, self.long], **self.cfg),
                         ar.build_packet(CLAIM, [self.short, self.long], **self.cfg, hygiene=False))
        self.assertNotIn("hygiene", ar.build_packet(CLAIM, [self.short], **self.cfg))

    def test_full_short_page_edges_are_trimmed(self) -> None:
        packet = ar.build_packet(CLAIM, [self.short], **self.cfg, hygiene=True)
        pieces = ar.judge_passages(packet)
        self.assertEqual([p["quote"] for p in pieces], [FACT])
        body = self.short["body"]
        self.assertEqual(body[pieces[0]["start"]:pieces[0]["end"]], FACT)
        self.assertEqual(packet["hygiene"], hyg.VERSION)
        self.assertTrue(any(e["piece"] == "full_short_page" and e["action"] == "trimmed" for e in packet["hygiene_log"]))

    def test_reference_list_never_reaches_the_packet_and_ids_follow_new_offsets(self) -> None:
        packet = ar.build_packet(CLAIM, [self.short, self.long], **self.cfg, hygiene=True)
        pieces = ar.judge_passages(packet)
        self.assertTrue(pieces)
        self.assertFalse(any("Retrieved" in p["quote"] for p in pieces), [p["quote"][:60] for p in pieces])
        bodies = {self.short["source_id"]: self.short["body"], self.long["source_id"]: self.long["body"]}
        for p in pieces:
            self.assertEqual(bodies[p["source_id"]][p["start"]:p["end"]], p["quote"])
        spans, rejected = evidence_ids.build_spans(pieces, bodies, pages=[self.short, self.long])
        self.assertEqual(rejected, [])
        self.assertEqual(len(spans), len(pieces))
        for span, p in zip(spans, pieces):
            sha = _sha(bodies[p["source_id"]])
            self.assertEqual(span["evidence_id"], evidence_ids.span_id(p["source_id"], sha, p["start"], p["end"]))
        self.assertLessEqual(packet["evidence_chars"], self.cfg["global_chars"])
        self.assertLessEqual(packet["estimated_tokens"], self.cfg["token_budget"])

    def test_without_hygiene_the_reference_list_is_selected(self) -> None:
        # Shows the fixture exercises the rule: the unhygienic packet does carry the reference list.
        pieces = ar.judge_passages(ar.build_packet(CLAIM, [self.long], **self.cfg))
        self.assertTrue(any("Retrieved" in p["quote"] for p in pieces))

    def test_hygiene_only_for_complementary_mode(self) -> None:
        with self.assertRaises(ValueError):
            ar.build_packet(CLAIM, [self.short], mode="top_k", hygiene=True)

    def test_product_turns_hygiene_on(self) -> None:
        self.assertIs(ar.PRODUCT["hygiene"], True)
        packet = ar.packet_if_enabled(CLAIM, [self.short], env={ar.ENV: "on"})
        self.assertEqual(packet["hygiene"], hyg.VERSION)
        self.assertIsNone(ar.packet_if_enabled(CLAIM, [self.short], env={}))


if __name__ == "__main__":
    unittest.main()
