"""Offline E1 scorer (pipeline/eval_e1_arms.py). Invented pages and replies only; no model, search or network call.

The baseline record is produced by the shipped judge post-processing with scripted replies (sub-span flag off), so
the scorer replays exactly what a live run would have stored.
"""

from __future__ import annotations

import copy
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "tests"))

import acquire_url  # noqa: E402
import eval_e1_arms as e1  # noqa: E402
import recovery  # noqa: E402
import search_evidence as se  # noqa: E402

URL = "https://example.org/pier"
HTML = (
    "<html><head><title>Pier</title></head><body>"
    "<p>Intro line that the judge never saw, about the harbour and its many boats.</p>"
    "<p>The Harbor Board met on Tuesday. The new pier opened on March 3, 2031, at a cost of $12.5 million. "
    "Officials said traffic rose afterwards.</p>"
    "<p>A second paragraph says the pier is 400 metres long and was built by a local firm.</p>"
    "</body></html>"
)
CLAIM = "The new pier opened on March 3, 2031, at a cost of $12.5 million."
SUB = "The new pier opened on March 3, 2031, at a cost of $12.5 million."


def _getter(url: str) -> dict:
    return {"http_status": 200, "final_url": url, "raw": HTML}


def _reply(refs: list[dict], verdict: str = "supported") -> str:
    return json.dumps({"verdict": verdict, "attribution_check": "not_applicable", "content_check": verdict,
                       "explanation": "test", "evidence_refs": refs, "limitations": []})


class Fixture:
    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="e1test_")
        self.cache = Path(self.tmp.name) / "cache"

    def close(self) -> None:
        self.tmp.cleanup()

    def fetched(self, cid: str = "t1", label: str = "supported") -> dict:
        rec = se._blank({"id": cid, "claim": CLAIM, "human_label": label}, 0)
        rec["search_status"] = "ok"
        rec["selected"] = [{"url": URL, "title": "Pier", "query": "q"}]
        with e1.offline():
            se._continue_fetch(rec, getter=_getter, cache_dir=self.cache)
        assert rec["passages"], "fixture page must yield a passage"
        return rec

    def span(self, rec: dict) -> dict:
        return dict(rec["passages"][0])

    def judged(self, make_replies, cid: str = "t1", label: str = "supported") -> dict:
        rec = self.fetched(cid, label)
        replies = make_replies(self.span(rec))
        queue = list(replies)
        with mock.patch.dict(os.environ, {recovery.SUBSPAN_ENV: "off"}), e1.offline():
            se._judge_record(rec, getter=e1._no_network, judge="llm", model="gpt-oss-120b", allow_openrouter_fallback=False,
                             allow_paid=False, cache_dir=self.cache, complete=lambda s, u: queue.pop(0),
                             sleeper=lambda _s: None, rng=lambda: 0.5)
        rec["retrieval_rounds"] = {"status": "not_triggered", "rounds_run": 1}
        return rec

    def body(self) -> str:
        page = json.loads(acquire_url._page_cache_path(self.cache, URL).read_text(encoding="utf-8"))
        return page["body"]


def ref(span: dict, quote: str, start=None, end=None) -> dict:
    return {"source_id": span["source_id"], "quote": quote,
            "start": span["start"] if start is None else start, "end": span["end"] if end is None else end}


class ScorerCTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fx = Fixture()

    def tearDown(self) -> None:
        self.fx.close()

    def score(self, claims: list[dict]) -> dict:
        return e1.score({"claims": claims}, cache_source=self.fx.cache, opts={"n_boot": 50})

    def test_verbatim_subquote_with_span_offsets_is_reanchored_to_an_exact_slice(self) -> None:
        rec = self.fx.judged(lambda s: [_reply([ref(s, SUB)])] * 2)
        self.assertEqual(rec["judge_status"], "validation_failed")
        out = self.score([rec])
        row = out["arm_c"]["replayed"][0]
        self.assertEqual((row["judge_status"], row["verdict"]), ("completed", "supported"))
        self.assertEqual(len(row["reanchored"]), 1)
        moved = row["reanchored"][0]
        self.assertTrue(moved["exact_slice"])
        self.assertEqual(self.fx.body()[moved["start"]:moved["end"]], SUB)
        self.assertEqual(out["per_claim"][0]["baseline"], None)
        self.assertEqual(out["per_claim"][0]["arm_c"], "supported")
        self.assertEqual(out["acceptance"]["C"]["status"], "passes")
        self.assertEqual(out["calls"], {"model": 0, "search": 0, "fetch": 0})

    def test_mixed_reply_exact_ref_kept_bad_offset_ref_moved(self) -> None:
        def replies(s):
            exact = ref(s, s["quote"])
            return [_reply([exact, ref(s, SUB)])] * 2
        out = self.score([self.fx.judged(replies)])
        row = out["arm_c"]["replayed"][0]
        self.assertEqual(row["judge_status"], "completed")
        self.assertEqual((row["refs"], len(row["reanchored"])), (2, 1))

    def test_altered_ellipsis_cross_passage_and_out_of_packet_quotes_are_never_accepted(self) -> None:
        body_quotes = {
            "altered": SUB.replace("opened", "launched"),
            "ellipsis": "The new pier opened on March 3, 2031 ... Officials said traffic rose afterwards.",
            "cross_passage": "Officials said traffic rose afterwards.\n\nA second paragraph says the pier is 400 metres long",
            "out_of_packet": "Intro line that the judge never saw, about the harbour and its many boats.",
            "whitespace": SUB.replace(" ", "  ", 1),
        }
        for name, quote in body_quotes.items():
            rec = self.fx.judged(lambda s, q=quote: [_reply([ref(s, q)])] * 2, cid=f"x_{name}")
            out = self.score([rec])
            row = out["arm_c"]["replayed"][0]
            self.assertEqual(row["judge_status"], "validation_failed", name)
            self.assertEqual(row["reanchored"], [], name)
            self.assertIsNone(out["per_claim"][0]["arm_c"], name)
            self.assertEqual(out["acceptance"]["C"]["status"], "inconclusive (no eligible claim)", name)

    def test_completed_records_are_never_replayed_or_changed(self) -> None:
        rec = self.fx.judged(lambda s: [_reply([ref(s, s["quote"])])])
        self.assertEqual(rec["judge_status"], "completed")
        out = self.score([rec])
        self.assertEqual(out["arm_c"]["replayed"], [])
        self.assertEqual(out["per_claim"][0]["arm_c"], out["per_claim"][0]["baseline"])

    def test_missing_stored_replies_fail_closed(self) -> None:
        rec = self.fx.judged(lambda s: [_reply([ref(s, SUB)])] * 2)
        for request in rec["judge_requests"]:
            request.pop("raw_reply", None)
        with self.assertRaises(e1.ReplayError):
            self.score([rec])

    def test_fewer_stored_replies_than_the_replay_needs_fail_closed(self) -> None:
        rec = self.fx.judged(lambda s: [_reply([ref(s, SUB)])] * 2)
        rec["judge_requests"] = rec["judge_requests"][:1]
        with self.assertRaises(e1.ReplayError):
            self.score([rec])

    def test_page_missing_from_the_cache_fails_closed_without_fetching(self) -> None:
        rec = self.fx.judged(lambda s: [_reply([ref(s, SUB)])] * 2)
        empty = Path(self.fx.tmp.name) / "empty"
        with self.assertRaises(e1.ReplayError):
            e1.score({"claims": [rec]}, cache_source=empty, opts={"n_boot": 10})

    def test_offline_guard_blocks_sockets_urllib_and_page_fetches(self) -> None:
        import urllib.request
        with e1.offline():
            with self.assertRaises(e1.ReplayError):
                socket.create_connection(("example.org", 80))
            with self.assertRaises(e1.ReplayError):
                urllib.request.urlopen("https://example.org")
            with self.assertRaises(e1.ReplayError):
                acquire_url._http_get("https://example.org")
            with self.assertRaises(e1.ReplayError):
                e1._no_network("https://example.org")

    def test_real_page_cache_is_not_written(self) -> None:
        rec = self.fx.judged(lambda s: [_reply([ref(s, SUB)])] * 2)
        before = sorted(p.name for p in (self.fx.cache / "pages").iterdir())
        stamps = {p.name: p.stat().st_mtime_ns for p in (self.fx.cache / "pages").iterdir()}
        self.score([rec])
        self.assertEqual(sorted(p.name for p in (self.fx.cache / "pages").iterdir()), before)
        self.assertEqual({p.name: p.stat().st_mtime_ns for p in (self.fx.cache / "pages").iterdir()}, stamps)

    def test_exact_slice_helper(self) -> None:
        body = "abc def ghi"
        self.assertTrue(e1.exact_slice(body, {"quote": "def", "start": 4, "end": 7}))
        for bad in ({"quote": "def", "start": 3, "end": 6}, {"quote": "", "start": 0, "end": 0},
                    {"quote": "def", "start": None, "end": 7}, {"quote": "ghi!", "start": 8, "end": 12}):
            self.assertFalse(e1.exact_slice(body, bad), bad)
        self.assertFalse(e1.exact_slice(None, {"quote": "def", "start": 4, "end": 7}))


class ScorerBTests(unittest.TestCase):
    def test_b_converts_only_finished_no_passage_claims_and_reports_the_split(self) -> None:
        base = {"search_status": "ok", "fetch_status": "passage_not_found", "judge_status": "not_run", "verdict": None,
                "passages": [], "evidence_refs": [], "claim": CLAIM,
                "fetches": [{"url": URL, "final_url": URL, "fetch_status": "ok", "http_status": 200, "passage": None}],
                "retrieval_rounds": {"status": "no_relevant_new_passage", "rounds_run": 2,
                                     "round2": {"new_passages": 0, "judge_calls": 0, "new_urls": []}}}
        claims = [
            {**copy.deepcopy(base), "id": "ie", "human_label": "insufficient_evidence"},
            {**copy.deepcopy(base), "id": "dec", "human_label": "refuted"},
            {**copy.deepcopy(base), "id": "pend", "human_label": "supported", "retrieval_rounds": {"status": "pending"}},
            {**copy.deepcopy(base), "id": "nosrc", "human_label": "insufficient_evidence", "search_status": "source_not_found",
             "fetch_status": "not_run", "fetches": []},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out = e1.score({"claims": claims}, cache_source=Path(tmp), opts={"n_boot": 50})
        b = out["arm_b"]
        self.assertEqual([x["id"] for x in b["converted"]], ["ie", "dec"])
        self.assertEqual((b["converted_gold_ie"], b["converted_gold_decisive"]), (["ie"], ["dec"]))
        preds = {r["id"]: (r["baseline"], r["arm_b"]) for r in out["per_claim"]}
        self.assertEqual(preds["ie"], (None, "insufficient_evidence"))
        self.assertEqual(preds["pend"], (None, None))
        self.assertEqual(preds["nosrc"], ("insufficient_evidence", "insufficient_evidence"))  # R8, harness rule
        self.assertEqual(b["accuracy_excluding_converted"]["arm"]["n"], 2)
        self.assertTrue(all(x["pages"] and x["reason_code"] == "no_relevant_passage" for x in b["converted"]))
        self.assertTrue(out["acceptance"]["B"]["passes_automatic"])
        self.assertIsNone(out["acceptance"]["B"]["checks"]["B5_card_wording_approved_by_nancy"])

    def test_labels_file_must_agree_with_record_labels(self) -> None:
        claim = {"id": "a", "human_label": "supported", "claim": CLAIM, "judge_status": "not_run", "search_status": "not_run"}
        with self.assertRaises(e1.ReplayError):
            e1.score({"claims": [claim]}, labels={"a": "refuted"}, opts={"n_boot": 10})

    def test_output_inside_historical_eval_dirs_is_refused(self) -> None:
        baseline = ROOT / "data" / "dev" / "eval" / "20990101T000000Z" / "pipeline_iterative.json"
        with self.assertRaises(SystemExit):
            e1._safe_out(ROOT / "data" / "dev" / "eval" / "anything", baseline)
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp) / "run" / "pipeline_iterative.json"
            with self.assertRaises(SystemExit):
                e1._safe_out(other.parent / "out", other)
            self.assertEqual(e1._safe_out(Path(tmp) / "out", other), (Path(tmp) / "out").resolve())


if __name__ == "__main__":
    unittest.main()
