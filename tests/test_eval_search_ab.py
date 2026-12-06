"""A vs I harness (pipeline/eval_search_ab.py): mocks only. Nothing here calls Tavily or a model; the suite runs offline."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "tests")]

import eval_search_ab as ev  # noqa: E402
import external_search as xs  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402

CLAIMS = [("s1", "standalone", "The recorded count was 12 lanes in 1998.", "supported", ""),
          ("d1", "official_primary_source_document", "The recorded count was 14 lanes in 2001.", "refuted", "https://docs.example.gov/report.html"),
          ("n1", "news_or_republication", "The recorded count was 9 lanes in 2005.", "insufficient_evidence", "https://news.example.com/story")]
HTML = "<html><title>Report</title><body><p>The recorded count was 14 lanes in 2001.</p></body></html>"


def write_fixture(root: Path) -> tuple[Path, Path]:
    docs = root / "documents"
    docs.mkdir()
    (docs / "d1.html").write_text(HTML, encoding="utf-8")
    sha = hashlib.sha256(HTML.encode()).hexdigest()
    (docs / "N_n1_example_webfetch.md").write_text("# Story\n\nThe recorded count was 9 lanes in 2005.\n", encoding="utf-8")
    with open(docs / "urls.tsv", "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["slot_id", "url", "http_status", "bytes", "sha256", "content_type", "local_file", "note"])
        w.writerow(["d1", CLAIMS[1][4], 200, len(HTML), sha, "text/html", "d1.html", "ok"])
        w.writerow(["n1", CLAIMS[2][4], 403, 9, "-", "text/plain", "-", "FAILED"])
    labels = root / "labels.csv"
    with open(labels, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["slot_id", "input_type", "claim", "input_document_url", "reviewer_label"])
        for slot, typ, claim, gold, url in CLAIMS:
            w.writerow([slot, typ, claim, url, gold])
    return labels, docs


class Base(NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.labels, self.docs = write_fixture(self.root)


class ClassificationTests(unittest.TestCase):
    def test_baseline_categories_stay_separate(self):
        self.assertEqual(ev.classify_baseline({"judge_status": "completed", "verdict": "refuted", "evidence_found": True})["label"], "refuted")
        self.assertEqual(ev.classify_baseline({"judge_status": "completed", "verdict": "insufficient_evidence", "evidence_found": True})["category"], "completed")
        none = ev.classify_baseline({"judge_status": "not_run", "verdict": None, "evidence_found": False, "search_status": "search_unavailable",
                                     "fetch_status": "not_run"})
        self.assertEqual((none["category"], none["label"]), ("no_evidence_acquired", None))
        self.assertIn("search_status=search_unavailable", none["causes"])
        for judge in ("failed", "validation_failed", "rate_limited", "not_run"):
            row = ev.classify_baseline({"judge_status": judge, "verdict": None, "evidence_found": True})
            self.assertEqual((row["category"], row["label"]), ("execution_failure", None), judge)
        self.assertEqual(ev.classify_baseline({"judge_status": "completed", "verdict": "supported", "evidence_found": True})["category"], "completed")

    def test_integrated_categories_pass_through(self):
        for status in ("completed", "no_evidence_acquired", "execution_failure", "clarification_required"):
            row = ev.classify_integrated({"outcome": {"status": status, "label": "supported", "causes": ["c"]}})
            self.assertEqual(row["category"], status)
            self.assertEqual(row["label"], "supported" if status == "completed" else None)
        self.assertEqual(ev.classify_integrated({"outcome": {"status": "weird"}})["category"], "execution_failure")

    def test_only_completed_rows_are_scored_and_failures_are_never_folded_into_a_label(self):
        def row(slot, arm, cat, label, gold, typ="standalone"):
            return {"slot_id": slot, "arm": arm, "category": cat, "label": label, "gold": gold, "input_type": typ}

        rows = [row("a", "A", "completed", "supported", "supported"), row("b", "A", "completed", "supported", "refuted"),
                row("c", "A", "completed", "insufficient_evidence", "supported"), row("d", "A", "no_evidence_acquired", None, "supported"),
                row("a", "I", "completed", "supported", "supported"), row("b", "I", "execution_failure", None, "refuted"),
                row("c", "I", "clarification_required", None, "supported"), row("d", "I", "not_run", None, "supported")]
        s = ev.score(rows)
        self.assertEqual((s["A"]["completed"], s["A"]["correct"], s["A"]["wrong"], s["A"]["supported_vs_refuted_flips"]), (3, 1, 2, 1))
        self.assertEqual(s["A"]["accuracy_over_all"], 0.25)
        self.assertEqual(s["A"]["accuracy_over_completed"], 0.333)
        self.assertEqual(s["A"]["categories"]["no_evidence_acquired"], 1)
        self.assertEqual((s["I"]["completed"], s["I"]["correct"], s["I"]["wrong"]), (1, 1, 0))
        self.assertEqual({k: v for k, v in s["I"]["categories"].items() if v}, {"completed": 1, "execution_failure": 1, "clarification_required": 1, "not_run": 1})
        self.assertEqual(s["A"]["confusion_gold_to_label"]["refuted"], {"supported": 1})


class InputTests(Base):
    def test_load_claims_maps_local_copies_and_checks_hashes(self):
        claims = ev.load_claims(self.labels, self.docs, expected=3)
        by = {c["slot_id"]: c for c in claims}
        self.assertEqual((by["s1"]["local_copy"], by["s1"]["gold"]), (None, "supported"))
        self.assertEqual(by["d1"]["local_copy_source"], "urls.tsv")
        self.assertEqual(by["n1"]["local_copy_source"], "webfetch_copy")                 # the 403 page replaced by the saved text copy
        self.assertTrue(by["n1"]["local_copy"].endswith("N_n1_example_webfetch.md"))
        with self.assertRaises(ev.EvalConfigError):
            ev.load_claims(self.labels, self.docs, expected=12)
        (self.docs / "d1.html").write_text(HTML + " ", encoding="utf-8")
        with self.assertRaises(ev.EvalConfigError):
            ev.load_claims(self.labels, self.docs, expected=3)

    def test_unknown_label_is_refused(self):
        text = self.labels.read_text().replace(",supported", ",maybe", 1)
        self.labels.write_text(text)
        with self.assertRaises(ev.EvalConfigError):
            ev.load_claims(self.labels, self.docs, expected=3)

    def test_getter_serves_local_copies_falls_back_and_answers_a_repeat_from_memory(self):
        claims = ev.load_claims(self.labels, self.docs, expected=3)
        calls = []

        def fallback(url):
            calls.append(url)
            return {"http_status": 200, "final_url": url, "raw": "x", "raw_bytes": b"x", "error": None}

        g = ev.EvalGetter(claims, fallback, "mock")
        got = g("https://docs.example.gov/report.html")
        self.assertEqual((got["http_status"], got["raw"], got["raw_bytes"]), (200, HTML, HTML.encode()))
        self.assertIn("The recorded count was 9", g("https://news.example.com/story/")["raw"])      # url-key match
        g("https://other.example/x")
        g("https://www.other.example/x/")
        self.assertEqual(calls, ["https://other.example/x"])
        self.assertEqual([e["source"] for e in g.log], ["local_copy", "local_copy", "mock"])


class CapTests(unittest.TestCase):
    def test_model_request_cap_is_enforced_before_sending(self):
        sent = []
        c = ev.CountedComplete(lambda s, u: sent.append(u) or "ok", 3)
        a, i = c.bind("A", "x"), c.bind("I", "x")
        self.assertEqual([a("s", "1"), i("s", "2"), a("s", "3")], ["ok"] * 3)
        with self.assertRaises(ev.EvalBudgetExceeded):
            i("s", "4")
        self.assertEqual((sent, c.total, c.used("A", "x"), c.used("I", "x")), (["1", "2", "3"], 3, 2, 1))

    def test_cap_over_the_approved_100_is_refused_by_the_cli(self):
        self.assertEqual(ev.main(["--max-model-requests", "101"]), 2)

    def test_real_mode_needs_the_explicit_go(self):
        self.assertEqual(ev.main(["--real"]), 2)

    def test_scheduler_caps_are_raised_by_configuration_only(self):
        state = {"requests_sent": 61, "tokens_charged": 296_539}
        env = ev.scheduler_env(state, model_cap=100, max_new_tokens=500_000, state_dir=Path("/x/real_ledger"))
        self.assertEqual((env["FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS"], env["FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS"]), ("161", "796539"))
        self.assertEqual((env["FACTTHREAD_PROVIDER"], env["FACTTHREAD_OPENROUTER_FALLBACK"], env["FACTTHREAD_SCHED_ON_RATE_LIMIT"]),
                         ("cerebras", "0", "stop"))
        self.assertNotIn("FACTTHREAD_ALLOW_PAID", env)

    def test_reading_the_cerebras_ledger_does_not_change_it(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "cerebras__gpt-oss-120b.json"
            f.write_text(json.dumps({"provider": "cerebras", "model": "gpt-oss-120b", "requests_sent": 61, "tokens_charged": 296539,
                                     "stopped": None, "ledger": {"a": {"status": "ok"}, "b": {"status": "cancelled"}}, "limits": {"max_requests": 68}}))
            (Path(d) / "pool__cerebras__K.json").write_text("{}")
            before = (f.read_bytes(), f.stat().st_mtime_ns)
            st = ev.read_cerebras_state(Path(d))
            self.assertEqual((st["requests_sent"], st["tokens_charged"], st["needs_resolution"], st["stopped"]), (61, 296539, 0, None))
            self.assertEqual(before, (f.read_bytes(), f.stat().st_mtime_ns))


class RunTests(Base):
    def setUp(self):
        super().setUp()
        self.claims = ev.load_claims(self.labels, self.docs, expected=3)

    def run_mock(self, cap=100):
        http = ev.MockTavilyHttp()
        ledger = xs.TavilyLedger(self.root / "tavily.json", 200, "t")
        shared = xs.ExternalSearch("tavily", http_post=http, api_key="mock-key-123", ledger=ledger)
        getter = ev.EvalGetter(self.claims, ev.mock_fallback(self.claims), "mock")
        counted = ev.CountedComplete(ev.MockComplete(), cap)
        res = ev.run_eval(self.claims, shared=shared, getter=getter, counted=counted, work=self.root, sleeper=lambda s: None,
                          progress=lambda m: None)
        return res, http, ledger, counted, getter

    def test_both_arms_run_on_one_backend_within_the_planned_bounds(self):
        res, http, ledger, counted, getter = self.run_mock()
        plan = ev.planned_counts(self.claims, 100, 200)
        self.assertEqual(len(res["rows"]), 6)
        self.assertEqual({r["category"] for r in res["rows"]}, {"completed"})
        self.assertLessEqual(counted.total, plan["model_requests_max_total"])
        self.assertTrue(plan["tavily_http_calls_min"] <= len(http.requests) <= plan["tavily_http_calls_max"])
        self.assertEqual(len(http.requests), ledger.calls_sent)
        a_http = sum(r["tavily_http_calls"] for r in res["rows"] if r["arm"] == "A")
        i_http, i_cached = (sum(r[k] for r in res["rows"] if r["arm"] == "I") for k in ("tavily_http_calls", "tavily_cached"))
        self.assertEqual((a_http, i_http), (plan["tavily_round1_queries_shared"], 0))      # arm I reused arm A's answers
        self.assertEqual(i_cached, plan["tavily_round1_queries_shared"])
        self.assertTrue(all(q["query"] for q in http.requests))
        self.assertEqual({r["model_requests"] for r in res["rows"]}, {1})
        self.assertEqual(res["scores"]["A"]["n"], 3)
        self.assertEqual([e["source"] for e in getter.log if e["source"] == "local_copy"], ["local_copy", "local_copy"])

    def test_the_model_cap_stops_the_run_and_marks_the_rest_not_run(self):
        res, http, ledger, counted, _ = self.run_mock(cap=3)
        self.assertEqual(counted.total, 3)
        self.assertIsNotNone(res["halted"])
        cats = [r["category"] for r in res["rows"]]
        self.assertEqual(cats.count("not_run"), 3)
        self.assertEqual(cats[:3], ["completed"] * 3)
        self.assertTrue(all(r["model_requests"] == 0 for r in res["rows"] if r["category"] == "not_run"))
        self.assertEqual(res["scores"]["A"]["categories"]["not_run"] + res["scores"]["I"]["categories"]["not_run"], 3)

    def test_a_crash_in_one_arm_is_an_execution_failure_not_a_label(self):
        http = ev.MockTavilyHttp()
        shared = xs.ExternalSearch("tavily", http_post=http, api_key="mock-key-123", ledger=xs.TavilyLedger(self.root / "t2.json", 200, "t"))
        getter = ev.EvalGetter(self.claims, ev.mock_fallback(self.claims), "mock")

        def boom(system, user):
            raise ValueError("provider exploded")

        res = ev.run_eval(self.claims[:1], shared=shared, getter=getter, counted=ev.CountedComplete(boom, 10), work=self.root,
                          sleeper=lambda s: None, progress=lambda m: None)
        for r in res["rows"]:
            self.assertIn(r["category"], ("execution_failure", "no_evidence_acquired"))
            self.assertIsNone(r["label"])

    def test_a_benched_search_backend_stops_the_run_before_more_model_requests(self):
        import urllib.error

        def offline(url, headers, body, timeout):
            raise urllib.error.URLError(OSError(8, "nodename nor servname provided, or not known"))

        shared = xs.ExternalSearch("tavily", http_post=offline, api_key="mock-key-123",
                                   ledger=xs.TavilyLedger(self.root / "t3.json", 200, "t"))
        getter = ev.EvalGetter(self.claims, ev.mock_fallback(self.claims), "mock")
        counted = ev.CountedComplete(ev.MockComplete(), 50)
        res = ev.run_eval(self.claims, shared=shared, getter=getter, counted=counted, work=self.root,
                          sleeper=lambda s: None, progress=lambda m: None)
        self.assertIn("benched", res["halted"])
        cats = [r["category"] for r in res["rows"]]
        self.assertGreater(cats.count("not_run"), 0)
        self.assertEqual(cats.count("not_run"), len(cats) - cats.index("not_run"))      # everything after the bench is not_run

    def test_two_execution_failures_in_a_row_stop_the_run(self):
        http = ev.MockTavilyHttp()
        shared = xs.ExternalSearch("tavily", http_post=http, api_key="mock-key-123",
                                   ledger=xs.TavilyLedger(self.root / "t4.json", 200, "t"))
        getter = ev.EvalGetter(self.claims, ev.mock_fallback(self.claims), "mock")

        def boom(system, user):
            raise ValueError("provider exploded")

        res = ev.run_eval(self.claims, shared=shared, getter=getter, counted=ev.CountedComplete(boom, 50), work=self.root,
                          sleeper=lambda s: None, progress=lambda m: None)
        cats = [r["category"] for r in res["rows"]]
        self.assertIn("execution failures in a row", res["halted"])
        self.assertEqual(cats.count("not_run"), len(cats) - 2)

    def test_cause_chain_names_the_root_exception(self):
        try:
            try:
                raise OSError("dns")
            except OSError as inner:
                raise RuntimeError("wrapped") from inner
        except RuntimeError as exc:
            self.assertEqual(ev.cause_chain(exc), "RuntimeError <- OSError")


class MainTests(Base):
    def test_dry_run_prints_the_plan_uses_mocks_and_writes_outside_the_real_ledgers(self):
        out = self.root / "out"
        real_dir = xs.default_ledger_dir()
        existed = real_dir.exists()
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ev.main(["--dry-run", "--labels", str(self.labels), "--documents-dir", str(self.docs), "--out-dir", str(out),
                            "--expected-claims", "3", "--cerebras-state-dir", str(self.root / "no_ledger")])
        self.assertEqual(code, 0)
        text = buf.getvalue()
        self.assertIn("planned model requests", text)
        self.assertIn("planned Tavily HTTP calls", text)
        res = json.loads((out / "results.json").read_text())
        self.assertEqual(res["header"]["mode"], "dry-run")
        self.assertEqual(res["model_usage"], {"mock_calls": 6})
        self.assertFalse(res["search"]["ledger"]["path"].startswith(str(real_dir)))
        self.assertEqual(real_dir.exists(), existed)                                   # the real Tavily ledger folder was not created
        self.assertIn("MOCK RUN", (out / "report.md").read_text())
        self.assertEqual(len(list((out / "records").glob("*.json"))), 6)

    def test_real_mode_refuses_experimental_flags(self):
        state = self.root / "led2"
        state.mkdir()
        (state / "cerebras__gpt-oss-120b.json").write_text(json.dumps({"provider": "cerebras", "model": "gpt-oss-120b", "requests_sent": 1,
                                                                       "tokens_charged": 1, "stopped": None, "ledger": {}, "limits": {}}))
        import io
        from contextlib import redirect_stdout

        with mock.patch.dict(os.environ, {"FACTTHREAD_ADAPTIVE_READING": "on"}), redirect_stdout(io.StringIO()):
            code = ev.main(["--real", "--i-have-go", "--labels", str(self.labels), "--documents-dir", str(self.docs), "--expected-claims", "3",
                            "--cerebras-state-dir", str(state), "--out-dir", str(self.root / "o2")])
        self.assertEqual(code, 2)
        self.assertFalse((self.root / "o2").exists())

    def test_real_mode_without_a_tavily_key_stops_before_the_model_key_or_any_request(self):
        state = self.root / "led"
        state.mkdir()
        (state / "cerebras__gpt-oss-120b.json").write_text(json.dumps({"provider": "cerebras", "model": "gpt-oss-120b", "requests_sent": 61,
                                                                       "tokens_charged": 1, "stopped": None, "ledger": {}, "limits": {}}))
        boom = mock.Mock(side_effect=AssertionError("must not be reached"))
        env = {k: v for k, v in os.environ.items() if k != "TAVILY_API_KEY" and not k.startswith("FACTTHREAD_")}
        import io
        from contextlib import redirect_stdout

        with mock.patch.dict(os.environ, env, clear=True), mock.patch.dict(sys.modules, {"lib": types.ModuleType("lib")}), \
                mock.patch.object(ev, "load_cerebras_key", boom), mock.patch.object(ev, "build_live_complete", boom), \
                redirect_stdout(io.StringIO()):
            code = ev.main(["--real", "--i-have-go", "--labels", str(self.labels), "--documents-dir", str(self.docs), "--out-dir", str(self.root / "o"),
                            "--expected-claims", "3", "--cerebras-state-dir", str(state), "--tavily-ledger-dir", str(self.root / "tl")])
        self.assertEqual(code, 2)
        boom.assert_not_called()
        self.assertFalse((self.root / "tl").exists())
        self.assertFalse((self.root / "o").exists())


if __name__ == "__main__":
    unittest.main()
