"""Document reading strategies (pipeline/document_reading.py, ``document-reading-1``). EXPERIMENTAL, isolated.

OFFLINE FIXTURES with invented names: no search, fetch or model call. The isolation test replays ``verdicts.assess``
on the saved v1-v4 records (read-only) when they are present on this machine.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import acquire_url  # noqa: E402
import document_reading as dr  # noqa: E402
import eval_document_reading as edr  # noqa: E402
import evidence_ids  # noqa: E402
import iterative  # noqa: E402
__import__("sys").path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))  # tests/ helpers
import private_data  # noqa: E402  (tests/: private-only data rule)

CLAIM = "The Varnholt Prize in Geology was awarded to Mira Selt in 2031 for mapping the Ostrava Rift."
P_GOOD = "In 2031 Mira Selt received the Varnholt Prize in Geology for her mapping of the Ostrava Rift."
P_FIG = "The Varnholt Prize in Geology carries 48,000 kronor and Mira Selt is its 17th laureate since the prize began."
P_OTHER = "The city council approved a new bus timetable for the winter season."
BODY = "Varnholt Foundation news.\n\n" + P_GOOD + "\n\n" + P_OTHER + "\n\n" + P_FIG + "\n"
SID = "src_aaaaaaaaaaaa"
URL = "https://example.org/varnholt"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def page(body: str = BODY, **extra) -> dict:
    return {"source_id": SID, "original_url": URL, "final_url": URL, "body": body, "content_sha256": sha(body),
            "fetch_status": "ok", "truncated": False, "is_complete": False, "completeness": "unconfirmed", **extra}


def long_body(paragraphs: int = 40) -> str:
    filler = "Ostrava Rift survey notes describe faults, basins and sediment cores in plain detail. " * 3
    parts = [f"Section {i}. " + filler.strip() for i in range(paragraphs)]
    parts[paragraphs - 3] = P_FIG
    return "\n\n".join(parts) + "\n"


class PassageStrategyTests(unittest.TestCase):
    def test_wraps_the_shipped_selector_unchanged(self) -> None:
        reading = dr.read_passages(CLAIM, page())
        shipped = acquire_url.evidence_for_claim(CLAIM, page(), claim_id="x")
        self.assertEqual(reading["status"], "ready")
        self.assertEqual([(s["start"], s["end"]) for s in reading["segments"]],
                         [(p["start"], p["end"]) for p in shipped["passages"]])
        self.assertFalse(reading["passage_fallback"])
        dr.verify_reading(reading, BODY)

    def test_everything_not_selected_is_recorded_unread(self) -> None:
        reading = dr.read_passages(CLAIM, page())
        cov = reading["coverage"]
        self.assertGreater(cov["unread_chars"], 0)
        self.assertEqual(cov["included_chars"] + cov["unread_chars"], len(BODY))
        unread_text = "".join(BODY[s:e] for s, e in cov["unread"])
        self.assertIn("48,000", unread_text)  # the figure the passage did not carry is visible as unread
        self.assertFalse(cov["read_whole_stored_body"])

    def test_no_passage_is_a_selection_outcome_with_whole_body_unread(self) -> None:
        reading = dr.read_passages("Quillon Barge sank near Tessaly Harbour in 1904 with 212 aboard.", page())
        self.assertEqual(reading["status"], "no_passage")
        self.assertEqual(reading["coverage"]["unread"], [[0, len(BODY)]])
        dr.verify_reading(reading, BODY)

    def test_fetch_truncated_page_is_not_read_and_says_so(self) -> None:
        reading = dr.read_passages(CLAIM, page(truncated=True))
        self.assertEqual(reading["status"], "not_read_fetch_truncated")
        self.assertTrue(reading["coverage"]["fetch_truncated"])

    def test_stored_passages_must_be_exact_slices(self) -> None:
        start = BODY.index(P_GOOD)
        good = {"source_id": SID, "quote": P_GOOD, "start": start, "end": start + len(P_GOOD)}
        reading = dr.read_stored_passages(page(), [good])
        self.assertEqual(reading["segments"][0]["quote"], P_GOOD)
        with self.assertRaises(dr.DocumentReadingError):
            dr.read_stored_passages(page(), [{**good, "start": start + 1}])
        with self.assertRaises(dr.DocumentReadingError):
            dr.read_stored_passages(page(), [{**good, "quote": P_GOOD.replace("2031", "2032")}])


class FullDocumentTests(unittest.TestCase):
    def test_whole_body_is_one_exact_span(self) -> None:
        reading = dr.read_full_document(page())
        self.assertEqual(reading["status"], "ready")
        self.assertEqual(len(reading["segments"]), 1)
        seg = reading["segments"][0]
        self.assertEqual((seg["start"], seg["end"], seg["quote"]), (0, len(BODY), BODY))
        self.assertEqual(reading["coverage"]["unread"], [])
        self.assertTrue(reading["coverage"]["read_whole_stored_body"])
        self.assertFalse(reading["coverage"]["document_coverage_complete"])  # web fetch completeness is unconfirmed
        self.assertTrue(any("completeness_unconfirmed" in n for n in reading["coverage"]["notes"]))

    def test_over_budget_escalates_to_complete_chunking_not_trim(self) -> None:
        body = long_body()
        reading = dr.read_full_document(page(body), budget_chars=1000)
        self.assertEqual(reading["strategy"], "chunked")
        self.assertEqual(reading["escalated_from"], "full_document")
        self.assertGreater(reading["chunks"], 1)
        self.assertEqual("".join(s["quote"] for s in reading["segments"]), body)
        self.assertEqual(reading["coverage"]["unread_text_chars"], 0)
        self.assertTrue(any("escalated" in n for n in reading["coverage"]["notes"]))
        dr.verify_reading(reading, body)

    def test_over_budget_refusal_is_explicit_and_reads_nothing(self) -> None:
        body = long_body()
        reading = dr.read_full_document(page(body), budget_chars=1000, on_overflow="refuse")
        self.assertEqual(reading["status"], "over_budget")
        self.assertEqual(reading["segments"], [])
        self.assertEqual(reading["coverage"]["unread"], [[0, len(body)]])
        self.assertTrue(any("over_budget" in n for n in reading["coverage"]["notes"]))
        with self.assertRaises(ValueError):
            dr.read_full_document(page(body), on_overflow="trim")

    def test_fetch_truncation_is_recorded(self) -> None:
        reading = dr.read_full_document(page(truncated=True))
        self.assertTrue(reading["coverage"]["fetch_truncated"])
        self.assertFalse(reading["coverage"]["document_coverage_complete"])
        self.assertTrue(any("fetch_truncated" in n for n in reading["coverage"]["notes"]))


class ChunkedTests(unittest.TestCase):
    def test_chunks_tile_the_body_with_no_gap_or_overlap(self) -> None:
        body = long_body()
        for size in (300, 700, 1000, 5000):
            bounds = dr.chunk_bounds(body, size)
            self.assertEqual(bounds[0][0], 0)
            self.assertEqual(bounds[-1][1], len(body))
            for (s1, e1, _), (s2, _e2, _) in zip(bounds, bounds[1:]):
                self.assertEqual(e1, s2)
            self.assertTrue(all(0 < e - s <= size for s, e, _ in bounds))

    def test_cuts_prefer_paragraph_breaks(self) -> None:
        body = long_body()
        reading = dr.read_chunked(page(body), chunk_chars=1000)
        self.assertEqual(reading["hard_cuts"], 0)
        for seg in reading["segments"][:-1]:
            self.assertTrue(seg["quote"].endswith("\n\n"), seg["quote"][-20:])
        self.assertEqual([s["chunk_index"] for s in reading["segments"]], list(range(reading["chunks"])))

    def test_forced_mid_word_cut_is_recorded(self) -> None:
        body = "x" * 2500
        reading = dr.read_chunked(page(body), chunk_chars=1000)
        self.assertEqual(reading["chunks"], 3)
        self.assertEqual(reading["hard_cuts"], 2)
        self.assertEqual("".join(s["quote"] for s in reading["segments"]), body)

    def test_whitespace_only_tail_is_recorded_as_blank_unread(self) -> None:
        body = ("Ostrava Rift notes. " * 30) + " " * 400
        reading = dr.read_chunked(page(body), chunk_chars=600)
        dr.verify_reading(reading, body)
        self.assertEqual(reading["coverage"]["unread_text_chars"], 0)
        self.assertEqual(reading["coverage"]["included_chars"] + reading["coverage"]["unread_chars"], len(body))

    def test_figure_far_into_a_long_document_is_read(self) -> None:
        body = long_body()
        reading = dr.read_chunked(page(body), chunk_chars=1000)
        self.assertTrue(any("48,000" in s["quote"] for s in reading["segments"]))


class ProvenanceTests(unittest.TestCase):
    def test_segments_keep_url_hash_offsets_and_evidence_id(self) -> None:
        reading = dr.read_chunked(page(long_body()), chunk_chars=1000)
        doc = reading["document"]
        self.assertEqual((doc["source_id"], doc["url"]), (SID, URL))
        for seg in reading["segments"]:
            self.assertEqual(seg["segment_id"], dr.segment_id(SID, doc["content_sha256"], seg["start"], seg["end"]))
            self.assertRegex(seg["segment_id"], dr.SEGMENT_ID)
        self.assertEqual(reading["version"], dr.VERSION)
        self.assertEqual(len({s["segment_id"] for s in reading["segments"]}), len(reading["segments"]))

    def test_segments_are_accepted_by_the_evidence_id_protocol(self) -> None:
        body = long_body()
        for reading in (dr.read_chunked(page(body), chunk_chars=1000), dr.read_full_document(page()), dr.read_passages(CLAIM, page())):
            src = reading["document"]
            text = body if reading["strategy"] == "chunked" else BODY
            spans = [{"source_id": src["source_id"], "quote": s["quote"], "start": s["start"], "end": s["end"]}
                     for s in reading["segments"]]
            accepted, rejected = evidence_ids.build_spans(spans, {SID: text}, pages=[{"source_id": SID, "content_sha256": sha(text)}])
            self.assertEqual(rejected, [])
            self.assertEqual(len(accepted), len(spans))

    def test_verify_fails_closed(self) -> None:
        body = long_body()
        reading = dr.read_chunked(page(body), chunk_chars=1000)
        with self.assertRaises(dr.DocumentReadingError):
            dr.verify_reading(reading, body.replace("48,000", "49,000"))  # body changed after reading
        bad = json.loads(json.dumps(reading))
        bad["segments"][1]["quote"] = bad["segments"][1]["quote"].replace("Ostrava", "Ostrova", 1)
        with self.assertRaises(dr.DocumentReadingError):
            dr.verify_reading(bad, body)
        gap = json.loads(json.dumps(reading))
        gap["coverage"]["included"][0][1] -= 5
        with self.assertRaises(dr.DocumentReadingError):
            dr.verify_reading(gap, body)
        wrong_id = json.loads(json.dumps(reading))
        wrong_id["segments"][0]["segment_id"] = "dr_0000000000000000"
        with self.assertRaises(dr.DocumentReadingError):
            dr.verify_reading(wrong_id, body)

    def test_hash_mismatch_is_an_operational_failure(self) -> None:
        stale = page(content_sha256=sha("another body"))
        for strategy in dr.STRATEGIES:
            reading = dr.read(strategy, CLAIM, stale)
            self.assertEqual((reading["status"], reading["failure"]), ("operational_failure", "hash_mismatch"))
            self.assertEqual(reading["segments"], [])


class OperationalFailureTests(unittest.TestCase):
    def test_failures_are_not_evidence_insufficiency(self) -> None:
        cases = {"fetch_failed": page(body="", fetch_status="fetch_failed"), "empty_body": page(body="  ")}
        for code, pg in cases.items():
            for strategy in dr.STRATEGIES:
                reading = dr.read(strategy, CLAIM, pg)
                self.assertEqual(reading["status"], "operational_failure")
                self.assertEqual(reading["failure"], code)
                self.assertNotIn("verdict", reading)
                dr.verify_reading(reading, pg["body"])

    def test_unknown_strategy(self) -> None:
        with self.assertRaises(ValueError):
            dr.read("summary", CLAIM, page())


class PacketTests(unittest.TestCase):
    def test_packets_respect_budget_and_keep_every_segment(self) -> None:
        body = long_body()
        reading = dr.read_chunked(page(body), chunk_chars=1000)
        plan = dr.plan_packets(CLAIM, [reading], budget_chars=2500)
        self.assertTrue(all(c <= 2500 for c in plan["evidence_chars"]))
        self.assertEqual(sum(len(p) for p in plan["packets"]), len(reading["segments"]))
        self.assertEqual(dr.packet_text(plan).replace("\n", ""), body.replace("\n", ""))
        self.assertEqual(plan["judge_calls"], len(plan["packets"]))

    def test_oversized_segment_raises_instead_of_trimming(self) -> None:
        reading = dr.read_full_document(page(long_body()), budget_chars=10**6)
        with self.assertRaises(dr.DocumentReadingError):
            dr.plan_packets(CLAIM, [reading], budget_chars=1000)

    def test_token_estimate_matches_the_iterative_convention(self) -> None:
        reading = dr.read_passages(CLAIM, page())
        spans = [{"quote": s["quote"]} for s in reading["segments"]]
        self.assertEqual(dr.estimate_tokens(CLAIM, spans), iterative.estimate_tokens([{"passage": s} for s in spans], CLAIM))

    def test_no_segments_no_call(self) -> None:
        plan = dr.plan_packets(CLAIM, [dr.read_passages("Quillon Barge sank in 1904 with 212 aboard.", page())])
        self.assertEqual((plan["judge_calls"], plan["estimated_tokens_total"]), (0, 0))


class DiagnosticTests(unittest.TestCase):
    def test_output_is_refused_inside_repo_data(self) -> None:
        for bad in (ROOT / "data" / "dev" / "eval" / "x", ROOT / "data" / "dev" / "url" / "cache", ROOT / "data"):
            with self.assertRaises(SystemExit):
                edr.guard_out(bad)
        edr.guard_out(Path(tempfile.gettempdir()) / "dr_diag")

    def test_analyse_claim_on_a_fixture_cache(self) -> None:
        body = long_body()
        with tempfile.TemporaryDirectory() as tmp:
            pages = Path(tmp) / "pages"
            pages.mkdir()
            (pages / f"{sha(URL)}.json").write_text(json.dumps(page(body)), encoding="utf-8")
            start = body.index(P_FIG)
            record = {"id": "fx1", "claim": CLAIM, "human_label": "supported", "verdict": None,
                      "fetches": [{"url": URL, "final_url": URL, "fetch_status": "ok", "content_sha256": sha(body)},
                                  {"url": "https://example.net/x", "fetch_status": "fetch_failed", "content_sha256": sha("")}],
                      "passages": [{"source_id": SID, "quote": P_FIG, "start": start, "end": start + len(P_FIG)}]}
            row = edr.analyse_claim("fx", record, Path(tmp))
        self.assertEqual(row["operational"], {"fetch_failed": 1})
        self.assertEqual(row["arms"]["full_document"]["unread_text_chars"], 0)
        self.assertGreater(row["arms"]["passage_stored"]["unread_text_chars"], 0)
        self.assertNotIn(body, json.dumps(row))  # no page text in diagnostic output


class IsolationTests(unittest.TestCase):
    def test_no_shipped_module_imports_the_experiment(self) -> None:
        hits = []
        for folder in ("pipeline", "web"):
            for path in sorted((ROOT / folder).glob("*.py")):
                # modules built on this one: the offline diagnostics, and adaptive_reading, which shipped code imports
                # only lazily behind FACTTHREAD_ADAPTIVE_READING (see tests/test_adaptive_reading.py and
                # tests/test_adaptive_integration.py)
                if path.name in ("eval_document_reading.py", "adaptive_reading.py", "eval_adaptive_reading.py"):
                    continue
                if re.search(r"\bimport\s+document_reading\b|from\s+document_reading\b", path.read_text(encoding="utf-8")):
                    hits.append(path.name)
        self.assertEqual(hits, [])

    def test_no_environment_flag(self) -> None:
        for name in ("document_reading.py", "eval_document_reading.py"):
            source = (ROOT / "pipeline" / name).read_text(encoding="utf-8")
            self.assertNotIn("getenv", source)
            self.assertNotIn("os.environ", source)
        self.assertNotIn("DOCUMENT_READING", (ROOT / ".env.example").read_text(encoding="utf-8"))

    @private_data.skip_unless_data(all((ROOT / rel).exists() for rel in edr.RUNS.values()), "saved v1-v4 records not on this machine")
    def test_assess_is_byte_identical_with_the_module_imported(self) -> None:
        script = (
            "import sys, json, hashlib; sys.path.insert(0, %r)\n"
            "if sys.argv[1] == 'with': import document_reading, eval_document_reading\n"
            "import verdicts\n"
            "runs = %r; skip = {('v4', 'fs17'), ('v4', 'fs38')}\n"
            "h = hashlib.sha256(); n = 0\n"
            "for name, rel in runs.items():\n"
            "    for r in json.load(open(%r + '/' + rel))['claims']:\n"
            "        if (name, r['id']) in skip: continue\n"
            "        h.update(json.dumps(verdicts.assess(r), sort_keys=True, default=str).encode()); n += 1\n"
            "print(n, h.hexdigest())\n"
        ) % (str(ROOT / "pipeline"), edr.RUNS, str(ROOT))
        env = {k: v for k, v in os.environ.items() if not k.startswith("FACTTHREAD_")}
        out = [subprocess.run([sys.executable, "-c", script, arm], capture_output=True, text=True, env=env, cwd=ROOT, check=True).stdout
               for arm in ("without", "with")]
        self.assertEqual(out[0], out[1])
        self.assertTrue(out[0].startswith("158 "), out[0])


if __name__ == "__main__":
    unittest.main()
