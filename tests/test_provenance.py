"""Slice 8: provenance clustering. Offline stand-in pages only; no network or model."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    sys.path.insert(0, str(ROOT / sub))

import check_server  # noqa: E402
import claim_card  # noqa: E402
import provenance  # noqa: E402
import verdicts  # noqa: E402
from schema_lite import validate  # noqa: E402

SCHEMA = json.loads((ROOT / "config" / "schemas" / "claim_card.v1.json").read_text(encoding="utf-8"))

AP_BODY = (
    "EAST RUTHERFORD, N.J. (AP) — Substitute Ferran Torres scored in the 106th minute to beat "
    "defending champion Argentina 1-0 in the World Cup final on Sunday. Spain dominated possession "
    "and shot attempts while Lionel Messi and Argentina battled to force extra time before Torres' "
    "late strike sealed the title. This is how good Spain was at the tournament: not even Messi had answers."
)
PA_BODY = (
    "By PA Staff. Super sub Ferran Torres fired Spain to their second men's World Cup triumph as "
    "what may be Lionel Messi's last dance ended in a meek 1-0 extra-time defeat. Faltering Argentina "
    "failed to muster a shot across 90 minutes and only Emiliano Martinez's heroics kept Spain at bay."
)
# Same event, independently written: shares entities but not long shingles of the AP lead.
INDEPENDENT = (
    "Spain won the 2026 final at MetLife Stadium when a substitute found the net deep in extra time. "
    "The losing side barely created a chance in regulation and needed a string of goalkeeping saves. "
    "After the whistle, celebrations on one bench contrasted with tears on the other."
)


def doc(url, text, title=""):
    return provenance.document(url, title=title, text=text)


class CanonicalTests(unittest.TestCase):
    def test_http_https_www_slash_and_tracking_collapse(self) -> None:
        a = "http://www.Example.com/path/?utm_source=x&fbclid=1"
        b = "https://example.com/path"
        self.assertEqual(provenance.canonical_url(a), provenance.canonical_url(b))

    def test_html_and_txt_paths_on_the_same_publisher_share_a_path_key(self) -> None:
        html = "https://www.rfc-editor.org/rfc/rfc2606.html"
        txt = "https://www.rfc-editor.org/rfc/rfc2606.txt"
        self.assertEqual(provenance.canonical_path(html), provenance.canonical_path(txt))
        self.assertNotEqual(provenance.canonical_url(html), provenance.canonical_url(txt))


class ClusterTests(unittest.TestCase):
    def test_three_wire_reprints_are_one_origin(self) -> None:
        docs = [
            doc("https://news.example/a", "Local paper. " + AP_BODY, title="Spain wins"),
            doc("https://other.example/b?utm_medium=rss", "Mirror. " + AP_BODY, title="Spain wins"),
            doc("https://third.example/c", AP_BODY, title="World Cup"),
        ]
        result = provenance.cluster(docs)
        self.assertEqual(len(result["clusters"]), 1)
        self.assertEqual(result["clusters"][0]["origin"], "associated_press")
        self.assertEqual(result["clusters"][0]["origin_status"], "attributed")
        self.assertEqual(result["clusters"][0]["members"], 3)

    def test_photo_credit_or_passing_mention_does_not_name_an_origin(self) -> None:
        photo = doc("https://local.example/p", "A match report by our desk. The losing side created little. "
                    "Spain's Ferran Torres (7) celebrates after scoring. (AP Photo/Seth Wenig) More local reaction follows "
                    "from fans who packed the square after midnight and spoke with our reporter at length about the match.")
        mention = doc("https://markets.example/m", "The central bank held rates in a 10-2 vote. Futures priced a "
                      "December move at 85 percent, about where they stood on Tuesday (Bloomberg data via Reuters). "
                      "Analysts said the decision was widely expected after last month's inflation print.")
        self.assertIsNone(photo["wire"])
        self.assertIsNone(mention["wire"])

    def test_independent_same_event_coverage_is_not_merged(self) -> None:
        result = provenance.cluster([
            doc("https://ap.example/w", AP_BODY, title="AP"),
            doc("https://column.example/w", INDEPENDENT, title="Column"),
        ])
        self.assertEqual(len(result["clusters"]), 2)
        origins = {c["origin"] for c in result["clusters"]}
        self.assertIn("associated_press", origins)
        self.assertNotIn("associated_press", {c["origin"] for c in result["clusters"] if "column.example" in " ".join(c["urls"])})

    def test_unknown_stays_unknown_for_a_near_duplicate_with_no_byline(self) -> None:
        body = ("The reserved top-level domain names example.com, example.net and example.org are set aside "
                "for use in documentation and examples. They must not be registered in the global DNS. "
                "A short list of additional names is similarly reserved for testing.")
        result = provenance.cluster([
            doc("https://alpha.example/rfc", body),
            doc("https://beta.example/rfc", "Document copy. " + body),
        ])
        self.assertEqual(len(result["clusters"]), 1)
        self.assertIsNone(result["clusters"][0]["origin"])
        self.assertEqual(result["clusters"][0]["origin_status"], "unknown")

    def test_according_to_merges_only_with_the_named_publisher_when_text_overlaps(self) -> None:
        official = ("The Federal Open Market Committee voted 10-2 to keep the target range at 3-3/4 to 4 percent. "
                    "Governor Lisa Cook and President Beth Hammack preferred a quarter-point increase.")
        reprint = ("According to the Federal Reserve, the Federal Open Market Committee voted 10-2 to keep the "
                   "target range at 3-3/4 to 4 percent. Governor Lisa Cook and President Beth Hammack preferred "
                   "a quarter-point increase.")
        other = INDEPENDENT
        result = provenance.cluster([
            doc("https://www.federalreserve.gov/press.htm", official, title="FOMC statement"),
            doc("https://local.example/fed", reprint, title="Local recap"),
            doc("https://sports.example/x", other, title="Unrelated"),
        ])
        assigned = result["assignment"]
        self.assertEqual(assigned["https://www.federalreserve.gov/press.htm"], assigned["https://local.example/fed"])
        self.assertNotEqual(assigned["https://www.federalreserve.gov/press.htm"], assigned["https://sports.example/x"])

    def test_press_release_wire_is_one_origin(self) -> None:
        body = ("NEW YORK--(BUSINESS WIRE)--Acme Corporation today announced that its widget shipped to "
                "customers in 12 countries after a two-year development cycle, the company said in a statement "
                "released this morning along with quarterly results.")
        result = provenance.cluster([
            doc("https://acme.example/news", body),
            doc("https://wirepick.example/acme", "Picked up from the wire. " + body),
        ])
        self.assertEqual(len(result["clusters"]), 1)
        self.assertEqual(result["clusters"][0]["origin"], "business_wire")

    def test_short_unrelated_pages_are_not_merged_and_stay_untrusted(self) -> None:
        result = provenance.cluster([
            doc("https://a.example/p", "Short note."),
            doc("https://b.example/q", "Another stub."),
        ])
        self.assertEqual(len(result["clusters"]), 2)
        self.assertTrue(all(c["origin_status"] == "publisher" or c["origin_status"] == "unknown" for c in result["clusters"]))
        self.assertTrue(all(c["trusted"] is False for c in result["clusters"]))

    def test_same_publisher_chrome_does_not_merge_different_articles(self) -> None:
        nav = "Skip to content Sign In Subscribe Share this Newsletter Privacy Policy Terms of use. "
        a = nav + "Hurricane Melissa made landfall in Jamaica as a Category 5 storm with extreme rainfall " * 8
        b = nav + "Francis Halzen received the Nobel Prize in Physics for the detection of cosmic neutrinos " * 8
        result = provenance.cluster([
            doc("https://en.wikipedia.org/wiki/Hurricane_Melissa", a, title="Hurricane Melissa - Wikipedia"),
            doc("https://en.wikipedia.org/wiki/Francis_Halzen", b, title="Francis Halzen - Wikipedia"),
        ])
        self.assertEqual(len(result["clusters"]), 2)


def _record(urls_texts: list[tuple[str, str]], verdict="supported") -> dict:
    fetches, refs = [], []
    for i, (url, text) in enumerate(urls_texts, start=1):
        quote = text[text.find("— ") + 2: text.find("— ") + 80] if "— " in text else text[:80]
        quote = quote.strip() or text[:80]
        fetches.append({"url": url, "final_url": url, "fetch_status": "ok", "title": "t", "body": text,
                        "passage": {"source_id": f"src_{i}", "url": url, "quote": quote, "start": 0, "end": len(quote)}})
        refs.append({"source_id": f"src_{i}", "url": url, "quote": quote, "start": 0, "end": len(quote)})
    return {
        "id": "c1", "claim": "Spain beat Argentina 1-0 in the 2026 final.",
        "search_status": "ok", "fetch_status": "ok", "judge_status": "completed",
        "verdict": verdict, "citation_passed": True, "evidence_found": True,
        "created_at": "2026-11-27T12:00:00+00:00",
        "fetches": fetches, "sources": [{"source_id": r["source_id"], "url": r["url"], "title": "t"} for r in refs],
        "passages": [{"source_id": r["source_id"], "url": r["url"], "quote": r["quote"]} for r in refs],
        "evidence_refs": refs, "explanation": "The cited passages describe the final.", "limitations": [],
    }


class CardTests(unittest.TestCase):
    def test_three_reprints_are_low_independence_and_the_card_validates(self) -> None:
        rec = _record([
            ("https://news.example/a", AP_BODY),
            ("https://other.example/b", AP_BODY),
            ("https://third.example/c", AP_BODY),
        ])
        provenance.apply(rec, affect_verdicts=False)
        card = check_server.public_view(rec)["card"]
        self.assertEqual(validate(card, SCHEMA), [])
        self.assertEqual(card["q3_reliability"]["dimensions"]["independence"]["level"], "low")
        self.assertEqual(card["provenance"]["independent_origins"], 1)
        self.assertEqual(len(card["provenance"]["clusters"]), 1)
        self.assertEqual(card["provenance"]["clusters"][0]["origin"], "associated_press")
        self.assertTrue(any("一个独立来源" in i["text"] for i in card["q5_uncertain"]))

    def test_two_true_origins_are_medium_independence(self) -> None:
        rec = _record([
            ("https://ap.example/w", AP_BODY),
            ("https://pa.example/w", "By PA. " + PA_BODY),
        ])
        provenance.apply(rec, affect_verdicts=False)
        card = claim_card.build_card(
            rec, citations=[{"quote": AP_BODY[:80], "url": "https://ap.example/w", "title": "a", "role": "auxiliary", "cited": True},
                            {"quote": PA_BODY[:80], "url": "https://pa.example/w", "title": "b", "role": "auxiliary", "cited": True}],
            reads=[], limitations=[], assessment=verdicts.assess(rec),
        )
        self.assertEqual(card["q3_reliability"]["dimensions"]["independence"]["level"], "medium")
        self.assertEqual(card["provenance"]["independent_origins"], 2)

    def test_missing_text_does_not_claim_independent_origins(self) -> None:
        rec = _record([("https://a.example/p", AP_BODY), ("https://b.example/q", INDEPENDENT)])
        rec["fetches"][1].pop("body", None)
        rec["fetches"][1]["passage"]["quote"] = "Short."
        rec["evidence_refs"][1]["quote"] = "Short."
        provenance.apply(rec, affect_verdicts=False)
        cited = rec["provenance"]["cited"]
        self.assertEqual(cited["level"], "unknown")
        self.assertIsNone(cited["independent_origins"])


class VerdictFlagTests(unittest.TestCase):
    def test_flag_is_off_by_default_and_does_not_change_the_label(self) -> None:
        self.assertFalse(provenance.verdicts_enabled({}))
        rec = _record([("https://news.example/a", AP_BODY), ("https://other.example/b", AP_BODY)])
        rec["adjudication"] = {"rule": "S1", "state": "corroborated", "final_verdict": "supported"}
        rec["primary_outcome"] = {"verdict": "supported", "evidence_refs": [rec["evidence_refs"][0]]}
        rec["counter_search"] = {"status": "ran", "verdict": "supported", "citation_passed": True,
                                 "evidence_refs": [rec["evidence_refs"][1]]}
        before = rec["verdict"]
        provenance.apply(rec, affect_verdicts=False)
        self.assertEqual(rec["verdict"], before)
        self.assertEqual(rec["adjudication"]["rule"], "S1")
        provenance.apply(rec, affect_verdicts=True)
        self.assertEqual(rec["verdict"], before, "the published label does not change")
        self.assertEqual(rec["adjudication"]["rule"], "S2")
        self.assertEqual(rec["adjudication"]["state"], "counter_same_origin")


class LabelsFileTests(unittest.TestCase):
    def test_committed_labels_do_not_vendor_page_bodies(self) -> None:
        path = ROOT / "data" / "dev" / "eval" / "provenance_labels.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = path.read_text(encoding="utf-8")
        self.assertTrue(data["items"])
        self.assertTrue(any(len(c["members"]) > 1 for c in data["clusters"]))
        for item in data["items"]:
            self.assertIn("content_sha256", item)
            self.assertNotIn("body", item)
            self.assertLess(item.get("chars", 0), 10_000_000)
        # no fetched article prose in the committed file
        self.assertNotIn("EAST RUTHERFORD", raw)
        self.assertNotIn("Substitute Ferran Torres struck in extra time", raw)


if __name__ == "__main__":
    unittest.main()
