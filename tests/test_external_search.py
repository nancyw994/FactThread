"""Tavily search adapter (pipeline/external_search.py): MOCKED HTTP ONLY. No test here (or anywhere in the suite) calls Tavily or a
model: every request goes to a fake ``http_post`` and the suite runs under ``NoNetworkTestCase``."""

from __future__ import annotations

import inspect
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "tests")]

import acquire_url  # noqa: E402
import external_search as xs  # noqa: E402
import injection  # noqa: E402
import integrated_verification as iv  # noqa: E402
import judge_evidence  # noqa: E402
import search_evidence  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402

KEY = "tvly-TESTKEY-not-a-real-key-123456"
CLAIM = "The recorded count was 12 lanes in 1998."
BODY = f"<html><title>Example</title><body><p>{CLAIM}</p></body></html>"


def ok_body(*urls, request_id="req-1", credits=1):
    return json.dumps({"query": "q", "results": [{"title": f"T{i}", "url": u, "content": f"content {i} " + "x" * 600, "score": 0.9}
                                                 for i, u in enumerate(urls)],
                       "response_time": 0.5, "request_id": request_id, "usage": {"credits": credits}})


class Http:
    """Fake ``http_post``: pops one scripted response per call (the last one repeats); an exception instance is raised."""

    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, url, headers, body, timeout):
        self.requests.append({"url": url, "headers": dict(headers), "body": json.loads(body), "timeout": timeout})
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, BaseException):
            raise r
        return r


class Base(NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def make(self, *responses, max_calls=200, **kw):
        self.http = Http(*responses)
        self.ledger = xs.TavilyLedger(self.dir / "ledger.json", max_calls, "t")
        return xs.ExternalSearch("tavily", http_post=self.http, api_key=KEY, ledger=self.ledger, **kw)


class OutcomeTests(Base):
    def test_acceptance_stops_after_first_provider_failure(self):
        for response in ((500, "{}"), (429, "{}"), TimeoutError("synthetic timeout")):
            with self.subTest(response=response), tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"FACTTHREAD_ACCEPTANCE_FAIL_CLOSED": "1"}):
                self.http = Http(response)
                self.ledger = xs.TavilyLedger(Path(folder) / "ledger.json", 12, "synthetic")
                s = xs.ExternalSearch("tavily", http_post=self.http, api_key=KEY, ledger=self.ledger)
                with self.assertRaises(xs.AcceptanceSearchStopped):
                    s("synthetic first", 5)
                with self.assertRaises(xs.AcceptanceSearchStopped):
                    s("synthetic second", 5)
                self.assertEqual(len(self.http.requests), 1)
                self.assertEqual(self.ledger.calls_sent, 1)

    def test_acceptance_failure_never_reads_input_document_or_calls_judge(self):
        import integrated_verification_candidate as candidate
        s = self.make((503, "{}"))
        touched = []
        with mock.patch.dict(os.environ, {"FACTTHREAD_ACCEPTANCE_FAIL_CLOSED": "1"}):
            with self.assertRaises(xs.AcceptanceSearchStopped):
                candidate.verify({"claim_id": "synthetic", "claim": CLAIM}, None, search=s,
                    fetch=lambda url: touched.append("fetch"), complete=lambda a, b: touched.append("model"),
                    input_source_url="https://example.test/source", env={candidate.ENV: "on"})
        self.assertEqual(touched, [])

    def test_ok_request_shape_hits_and_ledger(self):
        s = self.make((200, ok_body("https://a.example/1", "https://www.a.example/1/", "https://b.example/2", credits=1)))
        hits, err = s("  the   claim\ntext ", 5)
        self.assertIsNone(err)
        self.assertEqual([h["url"] for h in hits], ["https://a.example/1", "https://b.example/2"])   # url-key de-duplication
        self.assertEqual(set(hits[0]), {"title", "url", "quote", "snippet", "engine"})                  # IntegratedSearch hit shape
        self.assertEqual(hits[0]["engine"], "tavily")
        self.assertLessEqual(len(hits[0]["quote"]), 400)
        req = self.http.requests[0]
        self.assertEqual(req["url"], "https://api.tavily.com/search")
        self.assertEqual(req["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(req["body"], {"query": "the claim text", "search_depth": "basic", "max_results": 5, "include_usage": True})
        c = s.calls[0]
        self.assertEqual((c["outcome"], c["hits"], c["engines"][0]["outcome"], c["engines"][0]["status_codes"]), ("ok", 2, "ok", [200]))
        self.assertEqual((s.attempts, s.transport_kind, s.benched), (1, "external_tavily", {}))
        self.assertEqual((self.ledger.calls_sent, self.ledger.credits), (1, 1))
        rec = iv.search_record(s)                         # the retrieval record the frozen verify() persists
        self.assertEqual((rec["transport"], rec["attempts"], rec["queries"][0]["outcome"]), ("external_tavily", 1, "ok"))

    def test_query_is_cut_and_max_results_is_bounded(self):
        s = self.make((200, ok_body("https://a.example/1")), max_results=99)
        s("w" * 1000, 5)
        self.assertEqual(len(self.http.requests[0]["body"]["query"]), xs.MAX_QUERY_CHARS)
        self.assertEqual(self.http.requests[0]["body"]["max_results"], 20)

    def test_genuine_zero_is_not_a_failure(self):
        s = self.make((200, json.dumps({"query": "q", "results": [], "request_id": "r"})))
        hits, err = s("q", 5)
        self.assertEqual(hits, [])
        self.assertIn("[genuine_zero]", err)
        self.assertEqual((s.calls[0]["outcome"], s.benched), ("genuine_zero", {}))
        self.assertEqual(s.calls[0]["engines"][0]["status"], "no_results")
        hits2, err2 = s("q", 5)                          # a trustworthy zero is also shared, no second call
        self.assertEqual((hits2, s.attempts), ([], 1))
        self.assertTrue(s.calls[1]["engines"][0]["cached"])
        acq = iv.acquisition(s, [], {"spans": []})
        self.assertEqual(acq["search_outcomes"], {"genuine_zero": 2})

    def test_parse_failures(self):
        for text, why in (("<html>not json</html>", "not valid JSON"), (json.dumps({"hello": 1}), "no 'results' list"),
                          (json.dumps([1, 2]), "no 'results' list"),
                          (json.dumps({"results": [{"title": "x"}, {"url": ""}]}), "none with a url")):
            with self.subTest(why):
                s = self.make((200, text))
                hits, err = s("q", 5)
                self.assertEqual(hits, [])
                self.assertIn("[parse_failure]", err)
                self.assertIn(why, err)
                self.assertEqual((s.calls[0]["outcome"], s.benched), ("parse_failure", {}))   # not benched, not cached
                s("q", 5)
                self.assertEqual(s.attempts, 2)

    def test_429_is_a_rate_limited_backend_failure_and_benches_the_run(self):
        s = self.make((429, json.dumps({"detail": {"error": "Your request has been blocked due to excessive requests."}})),
                      (200, ok_body("https://a.example/1")))
        with self.assertRaises(iv.SearchRateLimited) as ctx:
            s("q1", 5)
        self.assertNotIn(KEY, str(ctx.exception))
        self.assertIn("rate_limited: HTTP 429", s.benched["tavily"])
        self.assertEqual(s.calls[0]["outcome"], "backend_failure")
        with self.assertRaises(iv.SearchRateLimited):
            s("q2", 5)                                   # benched: no retry, nothing sent
        self.assertEqual((len(self.http.requests), self.ledger.calls_sent), (1, 1))
        self.assertEqual([c["outcome"] for c in s.calls], ["backend_failure", "backend_failure"])
        self.assertIn("not sent", s.calls[1]["engines"][0]["detail"])
        self.assertEqual(self.ledger.summary()["outcomes"], {"backend_failure": 1})

    def test_other_statuses(self):
        for status, expect, benched in ((401, "auth: HTTP 401", True), (432, "quota: HTTP 432", True), (433, "quota: HTTP 433", True),
                                        (400, "bad_request: HTTP 400", False), (422, "bad_request: HTTP 422", False),
                                        (500, "server_error: HTTP 500", False), (503, "server_error: HTTP 503", False),
                                        (434, "capacity: HTTP 434", False)):
            with self.subTest(status):
                s = self.make((status, json.dumps({"detail": {"error": "boom"}})))
                try:
                    hits, err = s("q", 5)
                    self.assertFalse(benched)
                    self.assertIn(expect, err)
                except iv.SearchRateLimited:
                    self.assertTrue(benched)
                self.assertIn(expect, s.calls[0]["engines"][0]["detail"])
                self.assertEqual(bool(s.benched), benched)
                self.assertEqual(s.calls[0]["outcome"], "backend_failure")

    def test_timeout_and_connection_errors_are_backend_failures_without_retry(self):
        s = self.make(TimeoutError("timed out"), OSError("connection refused"), (200, ok_body("https://a.example/1")))
        hits, err = s("q1", 5)
        self.assertEqual(hits, [])
        self.assertIn("[backend_failure]", err)
        self.assertIn("timeout: TimeoutError", s.calls[0]["engines"][0]["detail"])
        hits, err = s("q2", 5)
        self.assertIn("exception: OSError", s.calls[1]["engines"][0]["detail"])
        self.assertEqual((s.attempts, s.benched), (2, {}))
        hits, err = s("q3", 5)                           # success resets the failure streak
        self.assertEqual((len(hits), s._failures), (1, 0))

    def test_three_failures_in_a_row_bench_the_run(self):
        s = self.make(TimeoutError("timed out"))
        s("q1", 5)
        s("q2", 5)
        with self.assertRaises(iv.SearchRateLimited):
            s("q3", 5)
        self.assertIn("consecutive_failures", s.benched["tavily"])
        self.assertEqual(s.attempts, 3)

    def test_the_key_never_reaches_a_record_error_or_ledger_file(self):
        s = self.make(RuntimeError(f"proxy said Bearer {KEY} was rejected"))
        _hits, err = s("q", 5)
        self.assertNotIn(KEY, err)
        self.assertNotIn(KEY, json.dumps(s.calls))
        self.assertNotIn(KEY, repr(s))
        self.assertNotIn(KEY, json.dumps(s.summary()))
        raw = self.ledger.path.read_text(encoding="utf-8")
        self.assertNotIn(KEY, raw)
        self.assertNotIn("Authorization", raw)
        self.assertEqual(stat.S_IMODE(os.stat(self.ledger.path).st_mode), 0o600)

    def test_the_default_tls_context_verifies_certificates(self):
        import ssl

        ctx = xs.ssl_context()
        self.assertEqual((ctx.verify_mode, ctx.check_hostname), (ssl.CERT_REQUIRED, True))
        self.assertGreater(len(ctx.get_ca_certs()) + (1 if xs.os.path.isfile("/etc/ssl/cert.pem") else 0), 0)

    def test_default_transport_is_blocked_offline_and_classified(self):
        s = xs.ExternalSearch("tavily", api_key=KEY, ledger=xs.TavilyLedger(self.dir / "l2.json", 5))
        try:
            s("q", 5)   # the real urllib transport under the no-network guard: blocked, never sent
        except iv.SearchRateLimited:
            pass
        self.assertEqual(s.calls[0]["outcome"], "backend_failure")


class ConfigAndCapTests(Base):
    def test_missing_key_is_a_clear_error_and_nothing_is_sent(self):
        http = Http((200, ok_body("https://a.example/1")))
        led = xs.TavilyLedger(self.dir / "l.json", 5)
        for env in ({}, {xs.KEY_ENV: "   "}):
            with self.assertRaises(iv.SearchConfigurationError) as ctx:
                xs.ExternalSearch("tavily", http_post=http, env=env, ledger=led)
            self.assertIn("TAVILY_API_KEY is not set", str(ctx.exception))
        with self.assertRaises(iv.SearchConfigurationError):
            xs.search_from_env({xs.PROVIDER_ENV: "tavily"}, http_post=http, ledger=led)
        self.assertEqual((http.requests, led.calls_sent, led.path.exists()), ([], 0, False))

    def test_key_from_environment_mapping(self):
        http = Http((200, ok_body("https://a.example/1")))
        s = xs.search_from_env({xs.PROVIDER_ENV: " Tavily ", xs.KEY_ENV: KEY}, http_post=http, ledger=xs.TavilyLedger(self.dir / "l.json", 5))
        self.assertEqual(len(s("q", 5)[0]), 1)
        self.assertEqual(http.requests[0]["headers"]["Authorization"], f"Bearer {KEY}")

    def test_unknown_provider_is_a_configuration_error(self):
        with self.assertRaises(iv.SearchConfigurationError):
            xs.search_from_env({xs.PROVIDER_ENV: "bing", xs.KEY_ENV: KEY})
        with self.assertRaises(iv.SearchConfigurationError):
            xs.ExternalSearch("exa", api_key=KEY, ledger=xs.TavilyLedger(self.dir / "l.json", 5))

    def test_cap_reached_sends_nothing_and_benches(self):
        s = self.make((200, ok_body("https://a.example/1")), max_calls=2)
        s("q1", 5)
        s("q2", 5)
        with self.assertRaises(iv.SearchRateLimited) as ctx:
            s("q3", 5)
        self.assertIn("cap_reached", s.benched["tavily"])
        self.assertIn("2 of 2", str(ctx.exception) + s.benched["tavily"])
        self.assertEqual((len(self.http.requests), self.ledger.calls_sent, s.attempts), (2, 2, 2))
        self.assertEqual(s.calls[-1]["outcome"], "backend_failure")
        s("q1", 5)                                       # an answer already received is still shared: no call, no raise
        self.assertEqual(len(self.http.requests), 2)

    def test_ledger_survives_a_restart_and_raising_the_cap_never_resets_the_count(self):
        s = self.make((200, ok_body("https://a.example/1")), max_calls=2)
        s("q1", 5)
        s("q2", 5)
        again = xs.TavilyLedger(self.dir / "ledger.json", 3, "t")      # same file, cap raised by configuration
        self.assertEqual(again.calls_sent, 2)
        n = again.reserve("q3")
        self.assertEqual(n, 3)
        with self.assertRaises(xs.TavilyCapReached):
            again.reserve("q4")
        data = json.loads(again.path.read_text(encoding="utf-8"))
        self.assertEqual((data["calls_sent"], len(data["entries"]), data["max_calls"]), (3, 3, 3))
        self.assertEqual(data["entries"][2]["status"], "in_flight")    # reserved before sent: a crash still counts it
        self.assertTrue(all("query" not in e for e in data["entries"]))

    def test_ledger_from_env_defaults_and_overrides(self):
        led = xs.TavilyLedger.from_env({xs.LEDGER_DIR_ENV: str(self.dir), xs.RUN_ID_ENV: "run/1", xs.MAX_CALLS_ENV: "7"})
        self.assertEqual((led.max_calls, led.path), (7, self.dir / "tavily__run_1.json"))
        d = xs.TavilyLedger.from_env({})
        self.assertEqual((d.max_calls, d.run_id), (200, "default"))
        self.assertEqual(xs.DEFAULT_MAX_CALLS, 200)
        self.assertEqual(d.path.parent, Path.home() / "FactThread-alpha-data" / "tavily_ledger")
        self.assertFalse(str(d.path).startswith(str(ROOT)))                 # never inside the repository
        self.assertFalse(d.path.exists())                                   # constructing it writes nothing
        with self.assertRaises(ValueError):
            xs.TavilyLedger.from_env({xs.MAX_CALLS_ENV: "many"})

    def test_explicit_unlimited_preserves_ledger_and_can_be_relocked(self):
        env = {xs.LEDGER_DIR_ENV: str(self.dir), xs.RUN_ID_ENV: "unlimited-test", xs.MAX_CALLS_ENV: "1"}
        ledger = xs.TavilyLedger.from_env(env)
        ledger.reserve("one")
        env[xs.MAX_CALLS_ENV] = "unlimited"
        unlimited = xs.TavilyLedger.from_env(env)
        self.assertIsNone(unlimited.max_calls)
        self.assertEqual(unlimited.reserve("two"), 2)
        env[xs.MAX_CALLS_ENV] = "2"
        locked = xs.TavilyLedger.from_env(env)
        self.assertEqual(locked.calls_sent, 2)
        with self.assertRaises(xs.TavilyCapReached):
            locked.reserve("three")


class SharedBackendTests(Base):
    """One search object for both arms: the 1.1 ``verify`` and the shipped baseline ``investigate`` (MAX_REPAIRS = 1 untouched)."""

    def pages(self):
        return {"https://example.com/p1": BODY, "https://example.org/p2": BODY}

    def getter(self, url):
        self.fetched.append(url)
        return {"http_status": 200, "final_url": url, "raw": self.pages().get(url, ""), "truncated": False, "error": None,
                "raw_bytes": self.pages().get(url, "").encode()}

    def judge(self, system, user):
        self.judged += 1
        spans = injection.packet_from_user(user)["supplied_spans"]
        return json.dumps({"verdict": "supported", "explanation": "stated.", "evidence_refs": spans, "limitations": []})

    def test_baseline_arm_runs_on_the_shared_tavily_backend_and_both_arms_share_answers(self):
        self.fetched, self.judged = [], 0
        shared = self.make((200, ok_body("https://example.com/p1", "https://example.org/p2")))
        self.assertEqual(judge_evidence.MAX_REPAIRS, 1)
        with tempfile.TemporaryDirectory() as cache:
            result = search_evidence.investigate([{"id": "c1", "claim": CLAIM}], search=xs.baseline_search(shared), getter=self.getter,
                                                 judge="llm", model="stub", complete=self.judge, cache_dir=Path(cache),
                                                 allow_paid=False, allow_openrouter_fallback=False)
        rec = result["claims"][0]
        self.assertEqual((rec["search_status"], rec["judge_status"], rec["verdict"]), ("ok", "completed", "supported"))
        queries = search_evidence.build_queries(CLAIM)
        self.assertEqual([c["query"] for c in shared.calls], [" ".join(q.split())[:400] for q in queries])
        self.assertEqual(shared.attempts, len(queries))
        before = shared.attempts
        out = iv.verify({"claim_id": "c1", "claim": CLAIM}, None, search=shared.scoped(), fetch=iv.IntegratedFetch(getter=self.getter),
                        complete=None, env={iv.ENV: "on"})
        self.assertEqual(shared.attempts, before)         # identical round-1 queries: answered from the shared answers, no credit
        self.assertEqual((out["search"]["transport"], out["search"]["attempts"]), ("external_tavily", 0))
        self.assertEqual(out["acquisition"]["search_outcomes"], {"ok": len(queries)})
        self.assertEqual(out["outcome"]["status"], "execution_failure")   # no model adapter in this synthetic run: a failure, not a verdict
        self.assertEqual(shared.summary()["cached_answers"], len(queries))

    def test_scoped_views_keep_a_per_claim_record_on_one_backend(self):
        shared = self.make((200, ok_body("https://a.example/1")))
        a, b = shared.scoped(), shared.scoped()
        a("q1", 5)
        b("q1", 5)                                        # same answer, no second call
        b("q2", 5)
        self.assertEqual((len(a.calls), a.attempts, len(b.calls), b.attempts), (1, 1, 2, 1))
        self.assertEqual((shared.attempts, len(shared.calls), len(self.http.requests), self.ledger.calls_sent), (2, 3, 2, 2))
        self.assertEqual(iv.search_record(b)["transport"], "external_tavily")
        self.assertTrue(b.calls[0]["engines"][0]["cached"])

    def test_verify_continues_with_the_input_document_when_the_backend_is_benched(self):
        self.fetched = []
        shared = self.make((429, "{}"))
        out = iv.verify({"claim_id": "c1", "claim": CLAIM}, None, search=shared, fetch=iv.IntegratedFetch(getter=self.getter),
                        complete=None, input_source_url="https://example.com/p1", env={iv.ENV: "on"})
        self.assertEqual(self.fetched, ["https://example.com/p1"])
        self.assertTrue(any("rate-limited" in e for e in out["round1"]["search_errors"]))
        self.assertEqual(len(self.http.requests), 1)

    def test_baseline_wrapper_turns_a_benched_backend_into_an_error_string(self):
        shared = self.make((429, "{}"))
        fn = xs.baseline_search(shared)
        hits, err = fn("q", 5)
        self.assertEqual(hits, [])
        self.assertIn("rate limit", err)
        self.assertNotIn(KEY, err)
        self.assertEqual(fn.attempts, 1)                  # attributes are those of the shared object
        self.assertEqual(fn("q", 5)[0], [])
        self.assertEqual(len(self.http.requests), 1)


class DefaultsUnchangedTests(NoNetworkTestCase):
    FROZEN = {"pipeline/integrated_verification.py": "a08301e6a9cee356a80ab748d13190afe2a0afb1",
              "pipeline/search_evidence.py": "f4b18b2bb1ff0842a3d4c50b669d5247d5622ba7",
              "pipeline/judge_evidence.py": "fca71fe7f805e6b1319e3e0bc80ef748e928647f",
              "pipeline/lib.py": "86a38ca64a0750562d8f43b59d18377f20a27edb",
              # scheduler.py: the freeze blob 4eb0d977... plus one reviewed fix (Outcome.public() no longer deep-copies the
              # provider's exception, which raised a TypeError on a connection error and left the ledger entry in_flight)
              "pipeline/scheduler.py": "1bd421c02f4fe00a47aed8524c9ba215283f2c75",
              "scripts/llm_client.py": "bdd05e1658c4e78241866b3ff06221ec1f8339fd"}

    def test_nothing_uses_tavily_unless_the_provider_flag_is_set(self):
        for value in (None, "", "off", "0", "false", "ddgs", "default"):
            env = {} if value is None else {xs.PROVIDER_ENV: value}
            self.assertIsNone(xs.search_from_env(env), value)
        self.assertEqual(xs.PROVIDER_ENV, "FACTTHREAD_SEARCH_PROVIDER")

    def test_shipped_defaults_are_unchanged(self):
        self.assertIs(inspect.signature(search_evidence.investigate).parameters["search"].default, None)
        self.assertIn("search or configured_search", inspect.getsource(search_evidence.investigate))
        self.assertEqual(judge_evidence.MAX_REPAIRS, 1)                       # shipped citation repair
        self.assertEqual(iv.DEFAULT_MAX_REPAIRS, 0)
        self.assertEqual(iv.SEARCH_BACKENDS, ("duckduckgo", "brave", "mojeek", "yahoo", "startpage"))
        self.assertEqual((iv.MAX_ROUND1_QUERIES, iv.MAX_QUERIES_PER_ROUND, iv.MAX_CANDIDATES_PER_ROUND), (2, 2, 5))
        self.assertEqual((xs.DEFAULT_MAX_CALLS, xs.SEARCH_DEPTH), (200, "basic"))

    def test_only_the_evaluation_harness_and_the_product_provider_name_the_adapter(self):
        allowed = {"external_search.py", "eval_search_ab.py"}
        for f in [*(ROOT / "pipeline").glob("*.py"), *(ROOT / "web").glob("*.py"), *(ROOT / "scripts").glob("*.py")]:
            if f.name in allowed and f.parent.name == "pipeline":
                continue
            if f.name == "product_search.py" and f.parent.name == "web":   # t244u: the one product wiring (flag-gated, default off)
                self.assertNotRegex(f.read_text(encoding="utf-8"), r"api\.tavily\.com|TAVILY_API_KEY", f.name)
                continue
            self.assertNotRegex(f.read_text(encoding="utf-8"), r"\bexternal_search\b", f.name)
        for f in (ROOT / "pipeline").glob("*.py"):
            if f.name != "external_search.py":
                self.assertNotRegex(f.read_text(encoding="utf-8"), r"api\.tavily\.com", f.name)      # the endpoint lives in one module
                if f.name != "eval_search_ab.py":                                                     # (whose docstring names the variable)
                    self.assertNotRegex(f.read_text(encoding="utf-8"), r"TAVILY_API_KEY", f.name)

    def test_the_frozen_modules_are_byte_identical_to_the_freeze(self):
        try:
            subprocess.run(["git", "--version"], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git is not available")
        if not (ROOT / ".git").exists():
            self.skipTest("not a git checkout")
        for rel, blob in self.FROZEN.items():
            got = subprocess.run(["git", "hash-object", rel], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(got, blob, rel)

    def test_the_module_never_opens_an_env_file_and_cites_the_docs(self):
        src = (ROOT / "pipeline" / "external_search.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"""/\s*["']\.env["']|Path\(["']\.env|open\([^)]*env""")   # the key comes from os.environ only
        self.assertIn("https://docs.tavily.com/documentation/api-reference/endpoint/search", src)


if __name__ == "__main__":
    unittest.main()
