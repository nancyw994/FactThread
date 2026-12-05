"""Adaptive evidence reading (pipeline/adaptive_reading.py, ``adaptive-reading-1``). EXPERIMENTAL, isolated, flag off.

OFFLINE FIXTURES with invented names: no search, fetch or model call. The isolation test replays ``verdicts.assess``
on the saved v1-v4 records (read-only) when they are present on this machine.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import acquire_url  # noqa: E402
import adaptive_reading as ar  # noqa: E402
import document_reading as dr  # noqa: E402
import evidence_ids  # noqa: E402
import judge_evidence  # noqa: E402
__import__("sys").path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))  # tests/ helpers
import private_data  # noqa: E402  (tests/: private-only data rule)

CLAIM = "The Varnholt Prize in Geology, worth 48,000 kronor, was awarded to Mira Selt in 2031 for mapping the Ostrava Rift."
P_GOOD = "In 2031 Mira Selt received the Varnholt Prize in Geology for her mapping of the Ostrava Rift."
P_PRIZE = "The Varnholt Prize in Geology now carries 52,000 kronor; Mira Selt accepted it in Brno on 14 March 2031."
P_DUP = "In 2031 Mira Selt received the Varnholt Prize in Geology for her mapping of the Ostrava Rift region."
P_OTHER = "The city council approved a new bus timetable for the winter season."
FILLER = "Survey notes describe faults, basins and sediment cores in the eastern hills in plain detail for visitors."


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def page(body: str, sid: str = "src_aaaaaaaaaaaa", url: str = "https://example.org/a", **extra) -> dict:
    return {"source_id": sid, "original_url": url, "final_url": url, "body": body, "content_sha256": sha(body),
            "fetch_status": "ok", "truncated": False, "is_complete": False, "completeness": "unconfirmed", **extra}


SHORT = "Varnholt Foundation news.\n\n" + P_GOOD + "\n\n" + P_OTHER + "\n\n" + P_PRIZE + "\n"


def long_body(n: int = 120) -> str:
    parts = [f"Part {i}. {FILLER}" for i in range(n)]
    parts[5], parts[60], parts[61], parts[100] = P_GOOD, P_DUP, P_OTHER, P_PRIZE
    return "\n\n".join(parts) + "\n"


LONG = long_body()


def short_page(i: int, size: int = 5000) -> dict:
    body = (P_GOOD + "\n\n" + (FILLER + "\n\n") * 60)[:size]
    return page(body, sid=f"src_short{i:07d}", url=f"https://example.org/s{i}")


class FlagTests(unittest.TestCase):
    def test_flag_defaults_off_and_follows_recovery_convention(self) -> None:
        self.assertFalse(ar.enabled({}))
        for value in ("", "off", "0", "false", "no", "maybe", "enabled"):
            self.assertFalse(ar.enabled({ar.ENV: value}), value)
        for value in ("on", "1", "true", "yes", " ON ", "True"):
            self.assertTrue(ar.enabled({ar.ENV: value}), value)
        self.assertEqual(ar.ENV, "FACTTHREAD_ADAPTIVE_READING")

    def test_flag_off_returns_nothing(self) -> None:
        self.assertIsNone(ar.packet_if_enabled(CLAIM, [page(SHORT)], env={}))
        self.assertIsNone(ar.packet_if_enabled(CLAIM, [page(SHORT)], env={ar.ENV: "off"}))
        self.assertIsNotNone(ar.packet_if_enabled(CLAIM, [page(SHORT)], env={ar.ENV: "on"}))

    def test_flag_is_not_set_in_env_example_or_process(self) -> None:
        self.assertNotIn("ADAPTIVE_READING", (ROOT / ".env.example").read_text(encoding="utf-8"))
        self.assertNotIn(ar.ENV, os.environ)


class ShortPageTests(unittest.TestCase):
    def test_short_page_is_sent_whole(self) -> None:
        out = ar.build_packet(CLAIM, [page(SHORT)])
        seg = out["readings"][0]["segments"]
        self.assertEqual([(s["start"], s["end"], s["role"]) for s in seg], [(0, len(SHORT), "full_document")])
        self.assertEqual(out["readings"][0]["coverage"]["unread"], [])
        self.assertEqual(out["judge_calls"], 1)

    def test_threshold_is_configurable(self) -> None:
        small = ar.build_packet(CLAIM, [page(SHORT)], short_page_chars=100)
        self.assertEqual(small["readings"][0]["page_kind"], "long")
        self.assertNotIn("full_document", [s["role"] for s in small["readings"][0]["segments"]])
        self.assertEqual(ar.build_packet(CLAIM, [page(SHORT)], short_page_chars=len(SHORT))["readings"][0]["page_kind"], "short")
        with self.assertRaises(ValueError):
            ar.build_packet(CLAIM, [page(SHORT)], short_page_chars=0)

    def test_arms_a_and_b_never_send_full_pages(self) -> None:
        for arm in ("A_single", "B_top3"):
            out = ar.build_packet(CLAIM, [page(SHORT)], **ar.ARMS[arm])
            self.assertNotIn("full_document", [s["role"] for r in out["readings"] for s in r["segments"]])


class LongPageTests(unittest.TestCase):
    def test_single_is_the_shipped_selector(self) -> None:
        out = ar.build_packet(CLAIM, [page(LONG)], **ar.ARMS["A_single"])
        shipped = acquire_url.evidence_for_claim(CLAIM, page(LONG), claim_id="x")
        self.assertEqual([(s["start"], s["end"]) for s in out["readings"][0]["segments"]],
                         [(p["start"], p["end"]) for p in shipped["passages"]])

    def test_top3_reuses_the_shipped_multi_passage_ranking(self) -> None:
        pg = page(LONG)
        got = ar.page_passages(CLAIM, pg, "top_k", 3)
        primary = acquire_url._best_paragraph(CLAIM, pg["source_id"], LONG)
        first, extras = acquire_url._ranked_passages(CLAIM, pg["source_id"], LONG, primary, 3)
        self.assertEqual([(p["start"], p["end"]) for p in got], [(p["start"], p["end"]) for p in [first, *extras]])
        self.assertGreater(len(got), 1)
        for a in got:
            for b in got:
                if a is not b:
                    self.assertFalse(a["start"] < b["end"] and b["start"] < a["end"])

    def test_complementary_keeps_a_passage_whose_number_disagrees(self) -> None:
        got = ar.page_passages(CLAIM, page(LONG), "complementary", 3)
        quotes = [p["quote"] for p in got]
        self.assertEqual(got[0]["selector"], "shipped")
        self.assertIn(P_PRIZE, quotes)  # 52,000 vs the claim's 48,000: possible refuting evidence, kept

    def test_complementary_skips_near_duplicates(self) -> None:
        got = ar.page_passages(CLAIM, page(LONG), "complementary", 3)
        texts = [p["quote"] for p in got]
        self.assertFalse(P_GOOD in texts and P_DUP in texts)

    def test_deterministic(self) -> None:
        pages = [page(LONG), page(SHORT, sid="src_bbbbbbbbbbbb", url="https://example.org/b")]
        one = ar.build_packet(CLAIM, pages)
        two = ar.build_packet(CLAIM, [dict(p) for p in pages])
        self.assertEqual(json.dumps(one, sort_keys=True), json.dumps(two, sort_keys=True))


class GlobalBudgetTests(unittest.TestCase):
    def test_budget_is_global_across_pages_and_pieces_are_never_trimmed(self) -> None:
        pages = [short_page(i) for i in range(4)]  # 4 x 5,000 chars, each short, together over 12,000
        out = ar.build_packet(CLAIM, pages)
        self.assertLessEqual(out["evidence_chars"], ar.GLOBAL_CHARS)
        self.assertLessEqual(out["estimated_tokens"], ar.TOKEN_BUDGET)
        self.assertTrue(out["omitted"])
        self.assertTrue(all(o["reason"] == "global_budget" for o in out["omitted"]))
        for reading, pg in zip(out["readings"], pages):
            dr.verify_reading(reading, pg["body"])
            for s in reading["segments"]:
                self.assertEqual(pg["body"][s["start"]:s["end"]], s["quote"])
        whole = [r for r in out["readings"] if r["segments"] and r["segments"][0]["role"] == "full_document"]
        self.assertEqual(len(whole), 2)  # page order: pages 0 and 1 upgraded, 2 and 3 keep their passage
        unread = [r for r in out["readings"] if r["coverage"]["unread_chars"]]
        self.assertTrue(unread)
        self.assertEqual(out["judge_calls"], 1)

    def test_token_budget_binds_too(self) -> None:
        out = ar.build_packet(CLAIM, [page(SHORT)], token_budget=1600)
        self.assertEqual(out["judge_calls"], 0)
        self.assertEqual(out["readings"][0]["status"], "omitted_global_budget")
        self.assertEqual(out["readings"][0]["coverage"]["unread"], [[0, len(SHORT)]])

    def test_estimator_is_the_iterative_rule(self) -> None:
        out = ar.build_packet(CLAIM, [page(LONG)], **ar.ARMS["B_top3"])
        self.assertEqual(out["estimated_tokens"], dr.estimate_tokens(CLAIM, out["plan"]["packets"][0]))
        self.assertIn("chars // 4 + 1500", out["estimator"])

    def test_never_more_than_one_judge_call(self) -> None:
        pages = [page(LONG, sid=f"src_long{i:08d}", url=f"https://example.org/l{i}") for i in range(6)] + \
                [short_page(i) for i in range(6)]
        for arm, cfg in ar.ARMS.items():
            out = ar.build_packet(CLAIM, pages, **cfg)
            self.assertLessEqual(out["judge_calls"], 1, arm)
            self.assertLessEqual(out["evidence_chars"], ar.GLOBAL_CHARS, arm)


class StatusAndCitationTests(unittest.TestCase):
    def test_operational_failure_vs_no_passage(self) -> None:
        failed = {**page(""), "fetch_status": "fetch_failed"}
        nothing = page("A note about tram schedules and parking fees in the old town for the winter season.\n" * 3)
        out = ar.build_packet(CLAIM, [failed, nothing], **ar.ARMS["A_single"])
        self.assertEqual(out["readings"][0]["status"], "operational_failure")
        self.assertEqual(out["readings"][1]["status"], "no_passage")
        self.assertEqual(out["judge_calls"], 0)

    def test_fetch_truncated_page_is_not_read(self) -> None:
        out = ar.build_packet(CLAIM, [page(SHORT, truncated=True)])
        self.assertEqual(out["readings"][0]["status"], "not_read_fetch_truncated")
        self.assertTrue(out["readings"][0]["coverage"]["fetch_truncated"])

    def test_pieces_keep_provenance_and_pass_shipped_and_evidence_id_checks(self) -> None:
        pages = [page(LONG), page(SHORT, sid="src_bbbbbbbbbbbb", url="https://example.org/b")]
        bodies = {p["source_id"]: p["body"] for p in pages}
        for arm, cfg in ar.ARMS.items():
            out = ar.build_packet(CLAIM, pages, **cfg)
            refs = ar.judge_passages(out)
            self.assertTrue(refs, arm)
            self.assertEqual(judge_evidence.validate_refs(refs, bodies), [], arm)
            accepted, rejected = evidence_ids.build_spans(refs, bodies, pages=[{"source_id": p["source_id"], "content_sha256": p["content_sha256"]} for p in pages])
            self.assertEqual((rejected, len(accepted)), ([], len(refs)), arm)
            for s in out["plan"]["packets"][0]:
                self.assertEqual(set(s) >= {"segment_id", "source_id", "url", "content_sha256", "start", "end", "quote"}, True)

    def test_tampered_reading_fails_closed(self) -> None:
        out = ar.build_packet(CLAIM, [page(LONG)], **ar.ARMS["B_top3"])
        bad = json.loads(json.dumps(out["readings"][0]))
        bad["segments"][0]["quote"] += " "
        with self.assertRaises(dr.DocumentReadingError):
            dr.verify_reading(bad, LONG)


class IsolationTests(unittest.TestCase):
    def test_no_shipped_module_imports_the_experiment(self) -> None:
        # Production integration (2026-11-30): exactly one lazy import, inside search_evidence._adaptive_packet, which
        # runs only when FACTTHREAD_ADAPTIVE_READING is on (see tests/test_adaptive_integration.py). Nothing else.
        hits = []
        for folder in ("pipeline", "web"):
            for path in sorted((ROOT / folder).glob("*.py")):
                if path.name in ("adaptive_reading.py", "eval_adaptive_reading.py", "evidence_reasoning.py", "integrated_verification.py", "integrated_verification_candidate.py"):  # evidence_reasoning: experimental, flag off, imported by no shipped module (tests/test_evidence_reasoning.py)
                    # integrated_verification: experimental (FACTTHREAD_INTEGRATED_VERIFICATION, default off), imported by no shipped module (tests/test_integrated_verification.py)
                    continue
                tree = ast.parse(path.read_text(encoding="utf-8"))
                owner = {id(inner): fn.name for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                         for inner in ast.walk(fn)}
                for node in ast.walk(tree):
                    names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                        [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                    if any(n.split(".")[-1] == "adaptive_reading" or n.startswith("adaptive_reading") for n in names):
                        hits.append((path.name, owner.get(id(node))))
                    if isinstance(node, ast.Constant) and node.value == "adaptive_reading":
                        hits.append((path.name, "importlib"))  # importlib-style
        self.assertEqual(hits, [("search_evidence.py", "_adaptive_packet")])

    def test_document_reading_and_evidence_id_isolation_hold(self) -> None:
        source = (ROOT / "pipeline" / "adaptive_reading.py").read_text(encoding="utf-8")
        self.assertNotIn("import evidence_ids", source)
        self.assertNotIn("os.environ", source)
        self.assertNotIn("getenv", source)

    def test_diagnostic_refuses_repo_data(self) -> None:
        import eval_adaptive_reading as ear

        for bad in (ROOT / "data", ROOT / "data" / "dev" / "eval" / "x", ROOT / "data" / "dev" / "url" / "cache"):
            with self.assertRaises(SystemExit):
                ear.guard_out(bad)
        ear.guard_out(Path(tempfile.gettempdir()) / "ar_diag")

    @private_data.skip_unless_data(all((ROOT / rel).exists() for rel in (
        "data/dev/eval/20261128T062855Z/fresh_set_v1/pipeline_iterative.json",
        "data/dev/eval/20261128T090235Z/fresh_set_v2/pipeline_iterative.json",
        "data/dev/eval/20261128T224608Z/pipeline_iterative.json",
        "data/dev/eval/20261129T054246Z/pipeline_iterative.json")), "saved v1-v4 records not on this machine")
    def test_assess_is_byte_identical_with_the_module_imported_and_flag_off(self) -> None:
        import eval_document_reading as edr

        script = (
            "import sys, json, hashlib; sys.path.insert(0, %r)\n"
            "if sys.argv[1] != 'without': import adaptive_reading, eval_adaptive_reading\n"
            "import verdicts\n"
            "runs = %r; skip = {('v4', 'fs17'), ('v4', 'fs38')}\n"
            "h = hashlib.sha256(); n = 0\n"
            "for name, rel in runs.items():\n"
            "    for r in json.load(open(%r + '/' + rel))['claims']:\n"
            "        if (name, r['id']) in skip: continue\n"
            "        h.update(json.dumps(verdicts.assess(r), sort_keys=True, default=str).encode()); n += 1\n"
            "print(n, h.hexdigest())\n"
        ) % (str(ROOT / "pipeline"), edr.RUNS, str(ROOT))
        base = {k: v for k, v in os.environ.items() if not k.startswith("FACTTHREAD_")}
        outs = []
        for arm, extra in (("without", {}), ("with", {}), ("with_off", {ar.ENV: "off"}), ("with_junk", {ar.ENV: "maybe"})):
            outs.append(subprocess.run([sys.executable, "-c", script, arm], capture_output=True, text=True,
                                       env={**base, **extra}, cwd=ROOT, check=True).stdout)
        self.assertEqual(len(set(outs)), 1, outs)
        self.assertTrue(outs[0].startswith("158 "), outs[0])


if __name__ == "__main__":
    unittest.main()
