"""Conversational MVP integration (t244u): the Tavily adapter as the product's search provider, and one display state per run.

OFFLINE ONLY. The Tavily transport is a fake ``http_post`` (no socket, a fake key from the test environment, a ledger in a
temp folder); pages, search hits and judge replies are synthetic fixtures from tests/test_integrated_verification.py, run
through the real HTTP handler, the real job runner, the shipped baseline and the frozen 1.1 ``verify()``. The @private
class replays the real 12-claim run's saved 1.1 outputs (t240u real_run2, read-only, not in the repository) through the
record mapping and the view; it sends nothing.

Flags: FACTTHREAD_SEARCH_PROVIDER (search provider; default = shipped search), FACTTHREAD_UI_INTEGRATED_VERIFICATION and
FACTTHREAD_INTEGRATED_VERIFICATION (verifier)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "web"), str(ROOT / "tests")]

import check_server  # noqa: E402
import external_search as xs  # noqa: E402
import integrated_product  # noqa: E402
import product_search  # noqa: E402
import test_integrated_product as P  # noqa: E402
import test_integrated_verification as T  # noqa: E402
from private_data import private  # noqa: E402

UI, ALG, PROV = integrated_product.FLAG, "FACTTHREAD_INTEGRATED_VERIFICATION", product_search.PROVIDER_ENV
FAKE_KEY = "tvly-OFFLINE-TEST-NOT-A-KEY"
FIXTURES = Path.home() / ".factthread_local/alpha/evidence_retrieval/t240u/real_run2/records"


def tavily_ok(pages):
    rows = [{"title": t, "url": u, "content": b[:300], "score": 0.9} for u, (t, b) in pages.items()]
    return 200, json.dumps({"query": "q", "results": rows, "usage": {"credits": 1}, "request_id": "req-offline"})


class Http:
    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, url, headers, body, timeout):
        assert headers["Authorization"] == "Bearer " + FAKE_KEY
        self.requests.append(json.loads(body))
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, BaseException):
            raise r
        return r


def never_post(*_a, **_k):
    raise AssertionError("the real Tavily transport was reached in an offline test")


class Base(unittest.TestCase):
    env: dict[str, str] = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {xs.LEDGER_DIR_ENV: self.tmp.name, xs.RUN_ID_ENV: "", xs.MAX_CALLS_ENV: "", **self.env}
        for patcher in (mock.patch.dict(os.environ, env), mock.patch.object(xs, "urllib_post", never_post),
                        mock.patch.object(integrated_product, "_live_complete", P.no_live)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_job(self, claim, pages, complete, http=None, plan=None, injected_search=None):
        getter = P.Getter(pages)
        with P.Server(injected_search, getter, complete) as s:
            s.app.search_http_post = http
            if plan:
                p = mock.patch.object(check_server, "_user_claim_plan", lambda text, complete=None: {"plan": plan})
                p.start()
                self.addCleanup(p.stop)
            job = s.check(claim)
            view = s.wait(job["id"])
            record = s.app.jobs[job["id"]]["pipeline"]["claims"][0] if s.app.jobs[job["id"]].get("pipeline") else None
            return view, record, s.app


# ------------------------------------------------------------------------------------------------ provider resolution
class ProviderResolutionTests(Base):
    def test_acceptance_never_falls_back_when_tavily_is_missing(self):
        app = mock.Mock(search=None)
        with self.assertRaisesRegex(RuntimeError, "fallback is disabled"):
            product_search.for_check(app, env={PROV: "tavily", xs.KEY_ENV: "", "FACTTHREAD_ACCEPTANCE_FAIL_CLOSED": "1"})

    def test_product_search_does_not_reuse_answers_between_checks(self):
        http = Http(tavily_ok(T.pages_quake()))
        app = mock.Mock(search=None, _product_search=None, search_http_post=http)
        with mock.patch.dict(os.environ, {PROV: "tavily", xs.KEY_ENV: FAKE_KEY}):
            first, _ = product_search.for_check(app)
            second, _ = product_search.for_check(app)
            first("same synthetic query", 5)
            second("same synthetic query", 5)
        self.assertEqual(len(http.requests), 2)
        self.assertFalse(first.parent.share_answers)

    def test_default_is_the_shipped_search(self):
        for value in (None, "", "off", "ddgs", "default"):
            env = {} if value is None else {PROV: value}
            self.assertEqual(product_search.status(env), {"requested": "default", "used": "default", "fallback": None}, value)

    def test_tavily_without_a_key_falls_back_with_a_notice(self):
        st = product_search.status({PROV: "tavily", xs.KEY_ENV: "  "})
        self.assertEqual((st["used"], st["fallback"]), ("default", "key_missing"))
        app = mock.Mock(search=None)
        with mock.patch.dict(os.environ, {PROV: "tavily", xs.KEY_ENV: ""}):
            scoped, info = product_search.for_check(app)
        self.assertIsNone(scoped)
        self.assertEqual(info["notice"], product_search.NOTICE_ZH["key_missing"])

    def test_unknown_provider_falls_back_instead_of_crashing(self):
        st = product_search.status({PROV: "bing", xs.KEY_ENV: FAKE_KEY})
        self.assertEqual((st["used"], st["fallback"]), ("default", "unknown_provider"))

    def test_an_injected_search_is_always_kept(self):
        app = mock.Mock(search=lambda q, n: ([], None))
        with mock.patch.dict(os.environ, {PROV: "tavily", xs.KEY_ENV: FAKE_KEY}):
            self.assertEqual(product_search.for_check(app)[0], None)
            self.assertEqual(product_search.for_check(mock.Mock(search=None), {"search": object()})[1]["used"], "injected")

    def test_with_a_key_one_shared_backend_and_a_scoped_view_per_check(self):
        app = mock.Mock(search=None, _product_search=None, search_http_post=Http(tavily_ok(T.pages_quake())))
        with mock.patch.dict(os.environ, {PROV: "tavily", xs.KEY_ENV: FAKE_KEY}):
            a, info = product_search.for_check(app)
            b, _ = product_search.for_check(app)
        self.assertEqual(info["used"], "tavily")
        self.assertIs(a.parent, b.parent)
        self.assertEqual(a.parent.ledger.max_calls, product_search.PRODUCT_DEFAULT_MAX_CALLS)
        self.assertEqual(a.parent.ledger.run_id, product_search.PRODUCT_RUN_ID)
        self.assertTrue(str(a.parent.ledger.path).startswith(self.tmp.name))
        self.assertNotIn(FAKE_KEY, repr(a.parent) + json.dumps(info))

    def test_a_transient_bench_is_lifted_for_the_next_check_but_a_hard_bench_is_not(self):
        app = mock.Mock(search=None, _product_search=None, search_http_post=Http(tavily_ok(T.pages_quake())))
        with mock.patch.dict(os.environ, {PROV: "tavily", xs.KEY_ENV: FAKE_KEY}):
            a, _ = product_search.for_check(app)
            a.parent.benched["tavily"] = "consecutive_failures: 3 backend failures in a row"
            _b, info = product_search.for_check(app)
            self.assertEqual(info["benched_at_start"], {})
            a.parent.benched["tavily"] = "HTTP 429 rate_limited"
            _c, info = product_search.for_check(app)
            self.assertIn("tavily", info["benched_at_start"])

    def test_the_adapter_is_named_only_by_the_harness_and_the_product_provider(self):
        for f in [*(ROOT / "web").glob("*.py")]:
            if f.name != "product_search.py":
                self.assertNotRegex(f.read_text(encoding="utf-8"), r"\bexternal_search\b|TAVILY_API_KEY|api\.tavily\.com", f.name)
        src = (ROOT / "web" / "product_search.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"""\.env["']|open\(""")          # never opens an env file; key presence only via the adapter


# ------------------------------------------------------------------------------------------------ end to end, 1.1 + Tavily
class IntegratedWithTavilyTests(Base):
    env = {UI: "on", ALG: "on", PROV: "tavily", xs.KEY_ENV: FAKE_KEY}

    def test_completed_verdict_with_parts_evidence_ids_and_search_accounting(self):
        http = Http(tavily_ok(T.pages_quake()))
        complete = T.Scripted(T.approx_supported)
        view, record, _app = self.run_job(T.QCLAIM, T.pages_quake(), complete, http)
        self.assertEqual(view["status"], "done", view.get("error"))
        self.assertEqual(view["state"]["kind"], "verdict")
        self.assertEqual(view["state"]["verifier"], integrated_product.active_version())
        self.assertEqual(view["verdict"], "supported")
        q1 = view["card"]["q1_claimed"]
        self.assertEqual([c["id"] for c in q1["components"]], ["U1"])
        self.assertEqual((q1["components"][0]["relation"], q1["components"][0]["consistency"]), ("supported", "approximate"))
        self.assertTrue(q1["components"][0]["evidence_ids"][0].startswith("ev_"))
        self.assertEqual(q1["components_validation"]["status"], "valid")
        cited = [c for c in view["citations"] if c.get("evidence_id")]
        self.assertEqual(len(cited), 1)
        self.assertEqual(cited[0]["cited_by_units"], ["U1"])
        self.assertIn("13 years", cited[0]["quote"])
        self.assertFalse(view["judgment_trace"]["withheld"])
        self.assertEqual(view["search_provider"]["used"], "tavily")
        sp = record["search_provider"]
        self.assertEqual(sp["provider"], "tavily")
        self.assertGreaterEqual(sp["http_calls"], 1)
        self.assertEqual(sp["http_calls"], len(http.requests))
        self.assertEqual(sp["ledger_calls_sent"], len(http.requests))
        self.assertTrue(all(r["search_depth"] == "basic" for r in http.requests))
        self.assertNotIn(FAKE_KEY, json.dumps(view, ensure_ascii=False) + json.dumps(record, ensure_ascii=False))
        self.assertEqual(len(complete.calls), 1)

    def test_search_unavailable_is_its_own_state_and_sends_nothing_else(self):
        http = Http((429, json.dumps({"detail": {"error": "rate limit"}})))
        complete = T.Scripted()
        view, record, app = self.run_job(T.QCLAIM, T.pages_quake(), complete, http)
        self.assertEqual(view["status"], "done", view.get("error"))
        self.assertEqual(view["outcome"], "no_evidence_acquired")
        self.assertEqual(record["search_status"], "search_unavailable")
        st = view["state"]
        self.assertEqual(st["kind"], "search_unavailable")
        self.assertIn("tavily", st["search_benched"])
        self.assertTrue(any(c.startswith("search tavily: ") and "429" in c for c in st["causes"]), st["causes"])
        self.assertNotIn(FAKE_KEY, json.dumps(st, ensure_ascii=False))
        self.assertEqual(view["assessment"]["workflow_zh"], integrated_product.SEARCH_UNAVAILABLE_ZH)
        self.assertEqual(view["verdict_label"], "判断：" + integrated_product.SEARCH_UNAVAILABLE_ZH)
        self.assertIsNone(view["verdict"])
        self.assertNotEqual(view["verdict_label"], "证据不足")
        self.assertEqual(len(http.requests), 1)            # benched on the 429: never retried, nothing else sent
        self.assertEqual(complete.calls, [])                # no evidence, no model request
        self.assertEqual(app._product_search.ledger.calls_sent, 1)

    def test_genuine_zero_results_is_no_evidence_not_search_unavailable(self):
        http = Http((200, json.dumps({"query": "q", "results": [], "usage": {"credits": 1}})))
        view, record, _app = self.run_job(T.QCLAIM, {}, T.Scripted(), http)
        self.assertEqual(record["search_status"], "source_not_found")
        self.assertEqual(view["state"]["kind"], "no_evidence_acquired")
        self.assertEqual(view["assessment"]["workflow_zh"], "未取得证据（不是结论）")

    def test_insufficient_evidence_is_a_finished_uncertain_state(self):
        def r(by_url):
            e = by_url[T.NEWS][0]
            return T.reply("insufficient_evidence", [T.unit("U1", T.QCLAIM, "unverified", [], kind="number",
                                                            consistency="not_addressed", material_difference=False)], [e])
        view, _record, _app = self.run_job(T.QCLAIM, T.pages_quake(), T.Scripted(r, r), Http(tavily_ok(T.pages_quake())))
        self.assertEqual(view["state"]["kind"], "uncertain")
        self.assertEqual(view["state"]["note_zh"], integrated_product.UNCERTAIN_NOTE_ZH)
        self.assertEqual(view["verdict"], "insufficient_evidence")
        self.assertEqual(view["assessment"]["workflow_state"], "completed")

    def test_execution_failure_and_clarification_have_their_own_states(self):
        def forged(_by_url):
            return T.reply("supported", [T.unit("U1", T.QCLAIM, "supported", ["ev_0000000000000000"])], ["ev_0000000000000000"])
        view, _r, _a = self.run_job(T.QCLAIM, T.pages_quake(), T.Scripted(forged, forged), Http(tavily_ok(T.pages_quake())))
        self.assertEqual(view["state"]["kind"], "execution_failure")

        def quote(by_url):
            e = by_url[T.QPAGE][0]
            return T.reply("supported", [T.unit("U1", "The quoted words appear in a record of the statement", "supported", [e],
                                                kind="quotation", consistency="exact", material_difference=False)], [e])
        view, _r, _a = self.run_job(T.QUOTE_CLAIM, T.quote_pages(), T.Scripted(quote, quote), Http(tavily_ok(T.quote_pages())),
                                    plan=T.quote_plan())
        self.assertEqual(view["state"]["kind"], "clarification_required")
        self.assertIsNone(view["verdict"])


class IntegratedKeyMissingTests(Base):
    env = {UI: "on", ALG: "on", PROV: "tavily", xs.KEY_ENV: ""}

    def test_missing_key_falls_back_to_the_default_1_1_search_with_a_notice(self):
        default = T.Search(pages=T.pages_quake())
        with mock.patch.object(integrated_product._iv(), "IntegratedSearch", lambda: default):   # the active verifier
            view, record, app = self.run_job(T.QCLAIM, T.pages_quake(), T.Scripted(T.approx_supported), http=None)
        self.assertEqual(view["status"], "done", view.get("error"))
        self.assertEqual(view["verdict"], "supported")
        self.assertTrue(default.queries)                                   # the shipped 1.1 search answered
        self.assertIn(product_search.NOTICE_ZH["key_missing"], view["notices"])
        self.assertEqual(view["search_provider"]["fallback"], "key_missing")
        self.assertNotIn("search_provider", record)                        # no Tavily accounting: nothing was sent
        self.assertIsNone(getattr(app, "_product_search", None))


# ------------------------------------------------------------------------------------------------ baseline fallback
def baseline_judge(system, user):
    import injection
    span = injection.packet_from_user(user)["supplied_spans"][0]
    return json.dumps({"verdict": "supported", "explanation": "x", "evidence_refs": [span], "limitations": []})


class BaselineWithTavilyTests(Base):
    env = {UI: "off", ALG: "off", PROV: "tavily", xs.KEY_ENV: FAKE_KEY}

    def test_flag_off_baseline_uses_the_provider_and_never_reaches_1_1(self):
        def boom(*a, **k):
            raise AssertionError("1.1 reached with the UI flag off")
        http = Http(tavily_ok(T.pages_quake()))
        with mock.patch.object(integrated_product, "run", boom), mock.patch.object(integrated_product, "_iv", boom):
            view, record, _app = self.run_job(T.QCLAIM, T.pages_quake(), baseline_judge, http)
        self.assertEqual(view["status"], "done", view.get("error"))
        self.assertNotIn("verifier", view)
        self.assertEqual(view["state"], {**view["state"], "kind": "verdict", "verifier": "baseline"})
        self.assertGreaterEqual(len(http.requests), 1)
        self.assertEqual(record["search_provider"]["http_calls"], len(http.requests))

    def test_baseline_search_unavailable_state(self):
        http = Http((401, json.dumps({"detail": {"error": "Unauthorized"}})))
        view, record, _app = self.run_job(T.QCLAIM, T.pages_quake(), baseline_judge, http)
        self.assertEqual(view["status"], "done", view.get("error"))
        self.assertIn(record["search_status"], {"search_unavailable", "search_rate_limited"})
        self.assertEqual(view["state"]["kind"], "search_unavailable")
        self.assertIsNone(view["verdict"])
        self.assertEqual(len(http.requests), 1)


class BaselineDefaultTests(Base):
    env = {UI: "off", ALG: "off"}

    def test_default_baseline_view_is_unchanged(self):
        view, record, _app = self.run_job(T.QCLAIM, T.pages_quake(), baseline_judge, None,
                                          injected_search=T.Search(pages=T.pages_quake()))
        self.assertNotIn("state", view)                    # default baseline: no new field (the golden view tests hold)
        self.assertEqual(integrated_product.ui_state(record, view)["kind"], "verdict")
        self.assertNotIn("search_provider", record)
        self.assertNotIn("search_provider", view)          # nothing new in a default run's job meta either


# ------------------------------------------------------------------------------------------------ real-run replay (private)
@private(str(FIXTURES))
class RecordedRunReplayTests(unittest.TestCase):
    """The 12 real 1.1 outputs and 12 baseline records of t240u real_run2, replayed through the UI mapping only."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {UI: "on", ALG: "on"})
        p.start()
        self.addCleanup(p.stop)

    def view_of_i(self, name):
        out = json.loads((FIXTURES / f"I_{name}.json").read_text(encoding="utf-8"))
        skeleton = {"id": name, "claim": out["original_claim"], "search_status": "not_run", "fetch_status": "not_run",
                    "judge_status": "not_run"}
        record = integrated_product.to_record(out, skeleton, {})
        return out, record, check_server.public_view(record)

    def test_every_integrated_record_renders_its_state_parts_and_trace(self):
        for f in sorted(FIXTURES.glob("I_*.json")):
            name = f.stem[2:]
            out, _record, view = self.view_of_i(name)
            kind = view["state"]["kind"]
            self.assertEqual(kind, "uncertain" if out["label"] == "insufficient_evidence" else "verdict", name)
            self.assertEqual(view["verdict"], out["label"], name)
            q1 = view["card"]["q1_claimed"]
            self.assertTrue(q1["components"], name)                      # every claim shows how it was split
            self.assertEqual(view["judgment_trace"]["raw_model_verdict"], out["verification"]["adjudication"]["latest_judge_verdict"])
            json.dumps(view, ensure_ascii=False)

    def test_the_withheld_supported_case_shows_the_raw_judgment_and_the_gate(self):
        out, _record, view = self.view_of_i("p222_s02")
        self.assertEqual(view["state"]["kind"], "uncertain")
        tr = view["judgment_trace"]
        self.assertEqual((tr["raw_model_verdict"], tr["published_label"], tr["withheld"]), ("supported", "insufficient_evidence", True))
        self.assertTrue(any("verification_units_invalid" in r for r in tr["gate_reasons"]))
        q1 = view["card"]["q1_claimed"]
        self.assertEqual([c["id"] for c in q1["components"]], ["U1", "U2"])   # shown even though the unit block was invalid
        self.assertEqual(q1["components_validation"]["status"], "invalid")
        self.assertTrue(q1["key_terms"])
        self.assertIn("insufficient evidence", view["card"]["q6_rationale"]["text"])
        self.assertEqual(view["explanation"], view["card"]["q6_rationale"]["text"])

    def test_unverified_model_limitations_are_not_presented_as_source_facts(self):
        _out, record, _view = self.view_of_i("p222_s02")
        invented = "The evidence comes from the supplied webpage and is not an independent source."
        record["limitations"] = [invented]
        with mock.patch.dict(os.environ, {UI: "on"}):
            view = check_server.public_view(record)
        self.assertNotIn(invented, json.dumps(view))
        self.assertIn("not independently validated", view["limitations"][0])
        self.assertEqual(record["limitations"], [invented])

    def test_baseline_passage_failure_record_is_no_evidence_acquired(self):
        rec = json.loads((FIXTURES / "A_p222_s07.json").read_text(encoding="utf-8"))
        with mock.patch.dict(os.environ, {UI: "off"}):
            view = check_server.public_view(rec)
        self.assertNotIn("state", view)                    # that eval record carries no product search block
        state = integrated_product.ui_state(rec, view)
        self.assertEqual(state["kind"], "no_evidence_acquired")
        self.assertEqual(state["verifier"], "baseline")
        self.assertIsNone(view["verdict"])

    def test_search_cap_is_not_reported_as_a_completed_search(self):
        record = {"judge_status": "not_run", "search_provider": {"benched": {"tavily": "cap_reached: no request sent"}}}
        state = integrated_product.ui_state(record, {})
        self.assertEqual(state["kind"], "search_unavailable")
        self.assertIn("not sent", state["note_en"])


if __name__ == "__main__":
    unittest.main()
