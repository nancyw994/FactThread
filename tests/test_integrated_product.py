"""Integrated Verification 1.1 wired into the conversational UI (web/integrated_product.py; t224u Track B).

OFFLINE FIXTURES ONLY: search hits, pages and judge replies are synthetic fixtures (shared with
tests/test_integrated_verification.py) passed through the real HTTP handler, the real job runner and the frozen 1.1
``verify()``. Nothing touches the network or a model; a passing run proves wiring and display rules, not answer quality.

Flags: FACTTHREAD_UI_INTEGRATED_VERIFICATION (product route, default off) and FACTTHREAD_INTEGRATED_VERIFICATION (the
frozen module's own guard)."""

from __future__ import annotations

import html
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline"), str(ROOT / "web"), str(ROOT / "tests")]

import check_server  # noqa: E402
import integrated_product  # noqa: E402
import test_integrated_verification as T  # noqa: E402

UI = integrated_product.FLAG
ALG = "FACTTHREAD_INTEGRATED_VERIFICATION"


def to_html(title: str, body: str) -> str:
    paras = "".join(f"<p>{html.escape(p)}</p>" for p in body.split("\n\n"))
    return f"<html><head><title>{html.escape(title)}</title></head><body>{paras}</body></html>"


class Getter:
    def __init__(self, pages):
        self.pages, self.urls = pages, []

    def __call__(self, url):
        self.urls.append(url)
        if url not in self.pages:
            return {"http_status": 404, "final_url": url, "raw": "", "truncated": False, "error": "HTTP 404"}
        title, body = self.pages[url]
        return {"http_status": 200, "final_url": url, "raw": to_html(title, body), "truncated": False, "error": None}


class Server:
    def __init__(self, search, getter, complete):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = check_server.App(search=search, getter=getter, complete=complete, jobs_dir=root / "jobs",
                                    cache_dir=root / "pages", sleeper=lambda s: None, rng=lambda: 0)
        self.server = check_server.serve(self.app, 0)
        host, port = self.server.server_address
        self.base = f"http://{host}:{port}"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def req(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        r = urllib.request.Request(self.base + path, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def check(self, claim):
        status, job = self.req("POST", "/api/jobs", {"claim": claim})
        assert status == 202, (status, job)
        return job

    def wait(self, job_id, timeout=8):
        deadline = time.time() + timeout
        while time.time() < deadline:
            _, v = self.req("GET", f"/api/jobs/{job_id}")
            if v["status"] not in ("running", "cancelling"):
                return v
            time.sleep(0.02)
        raise AssertionError("job stayed running")


def no_live(*_a, **_k):
    raise AssertionError("a live adapter was built in an offline test")


class Base(unittest.TestCase):
    env = {UI: "on", ALG: "on"}

    def setUp(self):
        p = mock.patch.dict(os.environ, self.env)
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch.object(integrated_product, "_live_complete", no_live)
        p2.start()
        self.addCleanup(p2.stop)

    def run_claim(self, claim, pages, complete, search=None, plan=None):
        search = search or T.Search(pages=pages)
        getter = Getter(pages)
        patcher = mock.patch.object(check_server, "_user_claim_plan", lambda text, complete=None: {"plan": plan}) if plan else None
        if patcher:
            patcher.start()
            self.addCleanup(patcher.stop)
        with Server(search, getter, complete) as s:
            job = s.check(claim)
            view = s.wait(job["id"])
            _, exported = s.req("GET", f"/api/jobs/{job['id']}/export?format=json") if False else (None, None)
            return view, s, getter


def q5(view):
    return [u["text"] for u in view["card"]["q5_uncertain"]]


class FlagOffTests(Base):
    env = {UI: "off", ALG: "off"}

    def test_default_is_off(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(integrated_product.enabled())
            self.assertEqual(integrated_product.expected_version("x"), "x")

    def test_flag_off_runs_the_shipped_baseline_and_never_reaches_1_1(self):
        def boom(*a, **k):
            raise AssertionError("integrated path reached with the UI flag off")

        def judge(system, user):
            import injection
            span = injection.packet_from_user(user)["supplied_spans"][0]
            return json.dumps({"verdict": "supported", "explanation": "x", "evidence_refs": [span], "limitations": []})

        with mock.patch.object(integrated_product, "run", boom), mock.patch.object(integrated_product, "_iv", boom):
            pages = T.pages_quake()
            view, _s, _g = self.run_claim(T.QCLAIM, pages, judge)
        self.assertEqual(view["status"], "done")
        self.assertNotIn("verifier", view)
        self.assertNotEqual(view["assessment"].get("rule"), "IV1.1")


class CompletedTests(Base):
    def test_research_diagnostics_do_not_overwrite_completed_outcome(self):
        url = "https://www.nature.com/articles/synthetic-paper"
        claim = "The study measured an increase."
        body = "Research article. The study measured an increase in cultured cells."
        def reply(by_url):
            evidence = by_url[url][0]
            return T.reply("supported", [T.unit("U1", claim, "supported", [evidence], kind="fact", consistency="exact", material_difference=False)], [evidence])
        view, _, _ = self.run_claim(claim, {url:("Research article", body)}, T.Scripted(reply, reply))
        self.assertEqual(view["status"], "done", view.get("error"))
        self.assertEqual(view["outcome"], "completed")
        self.assertTrue(any("Retraction status is not verified" in text for text in q5(view)))

    def test_view_error_is_terminal_and_next_check_can_recover(self):
        pages = T.pages_quake()
        with Server(T.Search(pages=pages), Getter(pages), T.Scripted(T.approx_supported, T.approx_supported)) as s:
            original = s.app._view
            def fail_completed(record, *args, **kwargs):
                if record.get("judge_status") == "completed":
                    raise RuntimeError("synthetic view error")
                return original(record, *args, **kwargs)
            with mock.patch.object(s.app, "_view", side_effect=fail_completed):
                failed = s.wait(s.check(T.QCLAIM)["id"])
            self.assertEqual(failed["status"], "error")
            self.assertIn("synthetic view error", failed["error"])
            recovered = s.wait(s.check(T.QCLAIM + " Again.")["id"])
            self.assertEqual(recovered["status"], "done", recovered.get("error"))

    def test_supported_maps_citations_units_provenance_and_explanation(self):
        complete = T.Scripted(T.approx_supported)
        view, _s, _g = self.run_claim(T.QCLAIM, T.pages_quake(), complete)
        self.assertEqual(view["status"], "done", view.get("error"))
        self.assertEqual(view["verifier"], integrated_product.active_version())
        self.assertEqual(view["outcome"], "completed")
        a = view["assessment"]
        self.assertEqual((a["label"], a["workflow_state"], a["rule"]), ("supported", "completed", "IV1.1"))
        self.assertEqual(a["audit_status"], "passed")                 # shipped layer-1 re-audit ran on the mapped refs
        self.assertEqual(a["audit_l1"]["status"], "passed")
        self.assertEqual((view["verdict"], view["verdict_label"]), ("supported", "支持"))
        self.assertEqual(view["explanation"], "synthetic")
        cites = view["citations"]
        self.assertEqual(len(cites), 1)
        self.assertTrue(cites[0]["cited"])
        self.assertEqual(cites[0]["url"], T.OFFICIAL)
        self.assertIn("13 years", cites[0]["quote"])
        self.assertIn("官方机构", cites[0]["role_label"])             # 1.1 provenance class on the existing role label
        card = view["card"]
        self.assertEqual(card["q2_evidence"]["status"], "cited")
        self.assertEqual(card["q6_rationale"]["text"], "synthetic")
        lines = q5(view)
        self.assertTrue(any(t.startswith("核查单元 U1（支持 · 数字 · 近似）") and "ev_" in t for t in lines), lines)
        self.assertTrue(any(t.startswith("近似：") for t in lines), lines)
        self.assertEqual(view["integrated_accounting"]["initial_judge"], 1)
        self.assertEqual(len(complete.calls), 1)

    def test_completed_insufficient_is_a_finished_judgment(self):
        def r(by_url):
            e = by_url[T.NEWS][0]
            return T.reply("insufficient_evidence", [T.unit("U1", T.QCLAIM, "unverified", [], kind="number",
                                                            consistency="not_addressed", material_difference=False)], [e])
        view, _s, _g = self.run_claim(T.QCLAIM, T.pages_quake(), T.Scripted(r, r))
        a = view["assessment"]
        self.assertEqual((a["label"], a["workflow_state"], a["workflow_zh"]), ("insufficient_evidence", "completed", "已完成"))
        self.assertEqual(view["verdict_label"], "证据不足")
        self.assertEqual(view["outcome"], "completed")


class OtherOutcomeTests(Base):
    def test_no_evidence_acquired_is_not_the_insufficient_pill(self):
        def search(q, limit):
            return [{"title": "gone", "url": "https://gone.example/x", "quote": ""}], None
        complete = T.Scripted()
        view, _s, getter = self.run_claim(T.QCLAIM, {}, complete, search=search)
        self.assertEqual(view["status"], "done", view.get("error"))
        a = view["assessment"]
        self.assertEqual(view["outcome"], "no_evidence_acquired")
        self.assertIsNone(a["label"])
        self.assertIsNone(view["verdict"])
        self.assertEqual(a["workflow_state"], "no_evidence_acquired")
        self.assertEqual(a["workflow_zh"], "未取得证据（不是结论）")
        self.assertNotEqual(view["verdict_label"], "证据不足")
        self.assertEqual(view["card"]["q2_evidence"]["status"], "none")
        self.assertTrue(any("fetch https://gone.example/x" in t for t in q5(view)), q5(view))
        self.assertEqual(complete.calls, [])                          # no model request without evidence
        self.assertEqual(view["stages"]["fetch"]["status"], "fetch_failed")

    def test_execution_failure_is_separate(self):
        def forged(_by_url):
            return T.reply("supported", [T.unit("U1", T.QCLAIM, "supported", ["ev_0000000000000000"])], ["ev_0000000000000000"])
        view, _s, _g = self.run_claim(T.QCLAIM, T.pages_quake(), T.Scripted(forged, forged))
        a = view["assessment"]
        self.assertEqual(view["outcome"], "execution_failure")
        self.assertEqual((a["label"], a["workflow_state"], a["workflow_zh"]), (None, "failed", "未完成（执行失败）"))
        self.assertIsNone(view["verdict"])
        self.assertEqual(view["verdict_label"], "判断：未完成（执行失败）")
        self.assertEqual(view["stages"]["judge"]["label"], "引用未通过")
        self.assertEqual(view["card"]["q2_evidence"]["status"], "retrieved_not_cited")   # evidence shown, nothing cited
        self.assertEqual(view["citations"][0]["cited"], False)

    def test_clarification_required_has_its_own_state(self):
        def r(by_url):
            e = by_url[T.QPAGE][0]
            return T.reply("supported", [T.unit("U1", "The quoted words appear in a record of the statement", "supported", [e],
                                                kind="quotation", consistency="exact", material_difference=False)], [e])
        view, _s, _g = self.run_claim(T.QUOTE_CLAIM, T.quote_pages(), T.Scripted(r, r), plan=T.quote_plan())
        a = view["assessment"]
        self.assertEqual(view["outcome"], "clarification_required", q5(view))
        self.assertEqual((a["label"], a["workflow_state"], a["workflow_zh"]), (None, "clarification_required", "需要澄清"))
        self.assertIsNone(view["verdict"])
        self.assertEqual(view["verdict_label"], "判断：需要澄清")
        self.assertEqual(view["stages"]["judge"]["label"], "需要澄清")
        lines = q5(view)
        self.assertTrue(any(t.startswith("需要你澄清：") for t in lines), lines)
        self.assertTrue(any(t.startswith("理解一（引语是否原话）：证据中有逐字原文") for t in lines), lines)
        self.assertTrue(any("Jane Q. Public" in t for t in lines if t.startswith("理解二")), lines)


class ProtectionTests(Base):
    def test_budget_exhausted_keeps_the_shipped_budget_display(self):
        def refused(system, user):
            exc = RuntimeError("budget")
            exc.factthread_budget_exhausted = {"kind": "requests", "detail": "61/68 + 1"}
            raise exc
        view, _s, _g = self.run_claim(T.QCLAIM, T.pages_quake(), refused)
        self.assertEqual(view["status"], "done", view.get("error"))
        self.assertEqual(view["outcome"], "execution_failure")
        self.assertEqual(view["stages"]["judge"]["label"], "预算已用尽")
        self.assertEqual(view["verdict_label"], "判断：未完成（预算已用尽）")
        self.assertFalse(view["can_continue"])
        self.assertIsNone(view["verdict"])

    def test_cancel_sends_nothing_after_it(self):
        started, release = threading.Event(), threading.Event()
        calls = []

        def search(q, limit):
            calls.append(q)
            started.set()
            release.wait(3)
            return [{"title": t, "url": u, "quote": ""} for u, (t, _b) in T.pages_quake().items()], None
        complete = T.Scripted(T.approx_supported)
        getter = Getter(T.pages_quake())
        with Server(search, getter, complete) as s:
            job = s.check(T.QCLAIM)
            self.assertTrue(started.wait(3))
            status, _ = s.req("POST", f"/api/jobs/{job['id']}/cancel", {})
            self.assertIn(status, (200, 202))
            release.set()
            view = s.wait(job["id"])
        self.assertEqual(view["status"], "cancelled")
        self.assertEqual(len(calls), 1)            # the second round-1 query was never sent
        self.assertEqual(getter.urls, [])          # no fetch after the cancel
        self.assertEqual(complete.calls, [])       # no model request after the cancel
        self.assertIsNone(view.get("verdict"))

    def test_ui_flag_without_the_algorithm_flag_is_an_explicit_error(self):
        with mock.patch.dict(os.environ, {UI: "on", ALG: "off"}):
            complete = T.Scripted(T.approx_supported)
            with Server(T.Search(pages=T.pages_quake()), Getter(T.pages_quake()), complete) as s:
                job = s.check(T.QCLAIM)
                view = s.wait(job["id"])
        self.assertEqual(view["status"], "error")
        self.assertIn("FACTTHREAD_INTEGRATED_VERIFICATION is off", view["error"])
        self.assertEqual(complete.calls, [])

    def test_saved_record_survives_restart_and_flag_switch_reruns(self):
        complete = T.Scripted(T.approx_supported, T.approx_supported)
        with Server(T.Search(pages=T.pages_quake()), Getter(T.pages_quake()), complete) as s:
            job = s.check(T.QCLAIM)
            first = s.wait(job["id"])
            again = s.check(T.QCLAIM)                     # same claim, flag on: the saved 1.1 run is reused
            self.assertEqual(again["id"], job["id"])
            self.assertEqual(len(complete.calls), 1)
            restored = check_server.App(search=None, getter=None, complete=None, jobs_dir=s.app.jobs_dir,
                                        cache_dir=s.app.cache_dir)
            view = restored.snapshot(job["id"])
            self.assertEqual((view["verdict"], view["outcome"]), ("supported", "completed"))
            self.assertEqual(view["citations"][0]["quote"], first["citations"][0]["quote"])
            with mock.patch.dict(os.environ, {UI: "off"}):
                self.assertEqual(integrated_product.expected_version("source-selection-5"), "source-selection-5")

    def test_version_matches_the_frozen_module(self):
        self.assertEqual(integrated_product.VERSION, T.iv.VERSION)

    def test_exports_carry_the_outcome(self):
        complete = T.Scripted(T.approx_supported)
        with Server(T.Search(pages=T.pages_quake()), Getter(T.pages_quake()), complete) as s:
            job = s.check(T.QCLAIM)
            s.wait(job["id"])
            with urllib.request.urlopen(s.base + f"/api/jobs/{job['id']}/export?format=json") as resp:
                exported = json.loads(resp.read().decode("utf-8"))
            with urllib.request.urlopen(s.base + f"/api/jobs/{job['id']}/export?format=md") as resp:
                md = resp.read().decode("utf-8")
        text = json.dumps(exported, ensure_ascii=False)
        self.assertIn('"outcome": "completed"', text)
        self.assertIn("13 years", md)
        self.assertNotIn("raw_reply", text)


class ReuseOnlyCompletedRunsTests(Base):
    """t245u: resubmitting the same claim text reuses an earlier run ONLY when that run completed; a failed run
    (search unavailable, no evidence acquired, execution failure, judge not run ...) is checked again, fresh."""

    def test_completed_run_rule(self):
        done = {"integrated": {"outcome": {"status": "completed"}}}
        self.assertTrue(check_server._completed_run(done))
        for st in ("execution_failure", "no_evidence_acquired", "clarification_required", None):
            self.assertFalse(check_server._completed_run({"integrated": {"outcome": {"status": st}}, "judge_status": "completed"}), st)
        self.assertTrue(check_server._completed_run({"judge_status": "completed"}))
        for js in ("not_run", "failed", "rate_limited", None):
            self.assertFalse(check_server._completed_run({"judge_status": js, "search_status": "search_unavailable",
                                                          "fetches": [{"url": "x"}]}), js)

    def test_a_failed_run_is_not_reused_and_a_fresh_run_completes(self):
        def forged(_by_url):
            return T.reply("supported", [T.unit("U1", T.QCLAIM, "supported", ["ev_0000000000000000"])], ["ev_0000000000000000"])
        complete = T.Scripted(forged, forged)
        with Server(T.Search(pages=T.pages_quake()), Getter(T.pages_quake()), complete) as s:
            first = s.wait(s.check(T.QCLAIM)["id"])
            self.assertEqual(first["outcome"], "execution_failure")
            n = len(complete.calls)
            complete.script = complete.script[:n] + [T.approx_supported, T.approx_supported]   # the model now answers well
            again = s.check(T.QCLAIM)
            self.assertNotEqual(again["id"], first["id"])              # a new run, not the failed one
            self.assertFalse(again.get("reused"))
            second = s.wait(again["id"])
            self.assertEqual((second["outcome"], second["verdict"]), ("completed", "supported"))
            self.assertGreater(len(complete.calls), n)
            third = s.check(T.QCLAIM)                                 # now a completed run exists: reused
            self.assertEqual(third["id"], again["id"])
            self.assertTrue(third.get("reused"))

    def test_no_evidence_acquired_is_checked_again(self):
        def search(q, limit):
            return [{"title": "gone", "url": "https://gone.example/x", "quote": ""}], None
        with Server(search, Getter({}), T.Scripted()) as s:
            first = s.wait(s.check(T.QCLAIM)["id"])
            self.assertEqual(first["outcome"], "no_evidence_acquired")
            again = s.check(T.QCLAIM)
            self.assertNotEqual(again["id"], first["id"])
            self.assertFalse(again.get("reused"))
            s.wait(again["id"])

    def test_search_unavailable_is_checked_again(self):
        def search(q, limit):
            return [], "search unavailable: name resolution failed (DNS)"
        with Server(search, Getter({}), T.Scripted()) as s:
            first = s.wait(s.check(T.QCLAIM)["id"])
            self.assertIsNone(first["verdict"])
            again = s.check(T.QCLAIM)
            self.assertNotEqual(again["id"], first["id"])
            s.wait(again["id"])


class BaselineReuseTests(unittest.TestCase):
    """Default (flag off) baseline path: a run whose search failed is checked again, not shown again."""

    def test_baseline_search_failure_is_not_reused(self):
        with mock.patch.dict(os.environ, {UI: "off", ALG: "off"}):
            def search(q, limit=5):
                return [], "search unavailable: name resolution failed (DNS)"
            with Server(search, Getter({}), T.Scripted()) as s:
                first = s.wait(s.check(T.QCLAIM)["id"])
                self.assertIsNone(first.get("verdict"))
                again = s.check(T.QCLAIM)
                self.assertNotEqual(again["id"], first["id"])
                self.assertFalse(again.get("reused"))
                s.wait(again["id"])


if __name__ == "__main__":
    unittest.main()
