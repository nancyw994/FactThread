"""Private Alpha Phase 1 remediation (offline, no network, no model, no real ledger).

P0 evidence cache isolation: a live-mode read never uses a synthetic / injected / legacy copy of a page, even for the
same URL; the alpha guard refuses a real configuration whose page cache is shared with the repository, production or
an offline cache. P1 request accounting: ledger entries name the run, purpose, round, reservation and actual usage; an
iterative run's record lists every judge request. P1 final assessment: after insufficient -> supported, the current
conclusion (verdict, reasoning, evidence, limitations, attribution) is round 2's; round 1 stays in history. P2 cancel UI:
finished stages stay finished, the running one shows cancelled, no automatic retry prompt; Private Alpha label.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests", "scripts"):
    sys.path.insert(0, str(ROOT / sub))

import acquire_url  # noqa: E402
import alpha_guard  # noqa: E402
import cancellation  # noqa: E402
import check_server  # noqa: E402
import run_accounting  # noqa: E402
import scheduler as sch  # noqa: E402
import search_evidence  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402
from test_slice7 import Script, html  # noqa: E402

URL = "https://www.rfc-editor.org/rfc/rfc2606.html"
SYNTHETIC = "<html><title>RFC 2606</title><body><p>a few top level domain names are reserved for use in documentation</p></body></html>"
LIVE = "<html><title>RFC 2606</title><body><p>LIVE COPY: the four names .test .example .invalid .localhost are reserved.</p></body></html>"


def _resp(raw: str) -> dict:
    return {"http_status": 200, "final_url": URL, "raw": raw, "truncated": False, "error": None}


class EvidenceIsolationTests(NoNetworkTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / "live_cache"
        self.addCleanup(self.tmp.cleanup)
        self.live_reads: list[str] = []

    def _live_get(self, url: str) -> dict:   # stands in for the network (getter=None path)
        self.live_reads.append(url)
        return _resp(LIVE)

    def _read_live(self, url: str = URL):
        with mock.patch.dict(os.environ, {acquire_url.EVIDENCE_MODE_ENV: "live"}), \
                mock.patch.object(acquire_url, "_http_get", self._live_get):
            return acquire_url._cached_page(url, getter=None, refresh=False, cache_dir=self.cache)

    def test_synthetic_copy_of_the_same_url_is_never_used_by_the_live_path(self) -> None:
        # offline/test path writes a synthetic copy of the URL (no evidence mode, injected getter)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(acquire_url.EVIDENCE_MODE_ENV, None)
            page, state = acquire_url._cached_page(URL, getter=lambda u: _resp(SYNTHETIC), refresh=False, cache_dir=self.cache)
        self.assertEqual(state, "fetched")
        self.assertIn("reserved for use in documentation", page["body"])
        # the real (live) path asks for the same URL: the synthetic copy is rejected and the page is read live
        page, state = self._read_live()
        self.assertEqual(state, "fetched")
        self.assertEqual(self.live_reads, [URL])
        self.assertIn("LIVE COPY", page["body"])
        self.assertNotIn("reserved for use in documentation", page["body"])
        self.assertEqual(page["acquisition"]["mode"], "live")
        self.assertIn("provenance cannot be confirmed", page["acquisition"]["rejected_cached_copy"])
        kept = list((self.cache / "rejected").glob("*.json"))
        self.assertEqual(len(kept), 1, "the rejected copy is kept aside, never deleted")
        self.assertIn("reserved for use in documentation", json.loads(kept[0].read_text())["body"])
        # the live copy is reused afterwards (with matching URL, time and content hash)
        page2, state2 = self._read_live()
        self.assertEqual(state2, "hit")
        self.assertEqual(self.live_reads, [URL])
        self.assertEqual(json.loads((self.cache / acquire_url.CACHE_MARKER).read_text())["evidence_mode"], "live")

    def test_legacy_copy_is_used_only_without_an_evidence_mode(self) -> None:
        path = acquire_url._page_cache_path(self.cache, URL)
        path.parent.mkdir(parents=True)
        legacy = acquire_url.fetch_page(URL, getter=lambda u: _resp(SYNTHETIC))
        path.write_text(json.dumps(legacy), encoding="utf-8")
        os.environ.pop(acquire_url.EVIDENCE_MODE_ENV, None)
        _, state = acquire_url._cached_page(URL, getter=lambda u: _resp(LIVE), refresh=False, cache_dir=self.cache)
        self.assertEqual(state, "hit", "default (dev/eval) behaviour is unchanged")
        page, state = self._read_live()
        self.assertEqual((state, self.live_reads), ("fetched", [URL]))

    def test_injected_copy_written_in_live_mode_is_not_reused_as_live(self) -> None:
        with mock.patch.dict(os.environ, {acquire_url.EVIDENCE_MODE_ENV: "live"}):
            page, _ = acquire_url._cached_page(URL, getter=lambda u: _resp(SYNTHETIC), refresh=False, cache_dir=self.cache)
        self.assertEqual(page["acquisition"]["mode"], "injected")
        _, state = self._read_live()
        self.assertEqual(state, "fetched")

    def test_tampered_live_copy_is_rejected(self) -> None:
        self._read_live()
        path = acquire_url._page_cache_path(self.cache, URL)
        saved = json.loads(path.read_text())
        saved["body"] = "a few top level domain names are reserved for use in documentation"
        path.write_text(json.dumps(saved))
        page, state = self._read_live()
        self.assertEqual(state, "fetched")
        self.assertIn("content hash", page["acquisition"]["rejected_cached_copy"])

    def test_cache_marked_for_another_mode_is_refused(self) -> None:
        self.cache.mkdir(parents=True)
        (self.cache / acquire_url.CACHE_MARKER).write_text(json.dumps({"evidence_mode": "synthetic"}))
        with self.assertRaises(RuntimeError):
            self._read_live()
        self.assertEqual(self.live_reads, [])

    def test_fetch_record_carries_provenance_in_live_mode(self) -> None:
        with mock.patch.dict(os.environ, {acquire_url.EVIDENCE_MODE_ENV: "live"}), \
                mock.patch.object(acquire_url, "_http_get", self._live_get):
            result = search_evidence.investigate(
                [{"id": "c", "claim": "RFC 2606 reserves .test and .example for testing."}],
                search=lambda q, n: ([{"url": URL, "title": "RFC 2606", "quote": "s"}], None), getter=None,
                judge="none", cache_dir=self.cache)
        fetch = result["claims"][0]["fetches"][0]
        acq = fetch["acquisition"]
        self.assertEqual((acq["mode"], acq["evidence_mode"], acq["url"]), ("live", "live", URL))
        self.assertEqual(acq["content_sha256"], fetch["content_sha256"])
        self.assertTrue(acq["fetched_at"])

    def test_default_mode_writes_no_acquisition_field(self) -> None:
        os.environ.pop(acquire_url.EVIDENCE_MODE_ENV, None)
        page, _ = acquire_url._cached_page(URL, getter=lambda u: _resp(SYNTHETIC), refresh=False, cache_dir=self.cache)
        self.assertNotIn("acquisition", page)


class GuardTests(unittest.TestCase):
    def _real(self, **over) -> dict:
        env = {"FACTTHREAD_ALPHA": "1", "FACTTHREAD_ALPHA_PHASE": "1", "FACTTHREAD_AUTH": "token",
               "FACTTHREAD_AUTH_TOKENS_FILE": "/x/tokens.json", "FACTTHREAD_SCHEDULER": "1", "FACTTHREAD_PROVIDER": "cerebras",
               "FACTTHREAD_SCHED_STATE_DIR": "/x/real_ledger", "FACTTHREAD_DEFAULT_MAX_COMPLETION_TOKENS": "4096",
               "FACTTHREAD_ALPHA_FORBIDDEN_ROOTS": "/prod/FactThread",
               **{f"FACTTHREAD_SCHED_CEREBRAS_{k}": "10" for k in alpha_guard.BUDGET_KEYS}}
        env.update(over)
        return {k: v for k, v in env.items() if v is not None}

    def _cache_errors(self, env: dict) -> list[str]:
        return [e for e in alpha_guard.errors(env, root=ROOT) if "CACHE" in e or "EVIDENCE" in e]

    def test_real_mode_needs_live_evidence_and_its_own_cache(self) -> None:
        errs = self._cache_errors(self._real())
        self.assertTrue(any("FACTTHREAD_EVIDENCE_MODE" in e for e in errs))
        self.assertTrue(any("FACTTHREAD_PAGE_CACHE_DIR" in e for e in errs))

    def test_repository_production_and_offline_caches_are_refused(self) -> None:
        for path, word in ((str(ROOT / "data" / "dev" / "url" / "cache"), "repository"),
                           ("/prod/FactThread/data/dev/url/cache", "production"),
                           ("/x/data/offline/cache", "offline")):
            errs = self._cache_errors(self._real(FACTTHREAD_EVIDENCE_MODE="live", FACTTHREAD_PAGE_CACHE_DIR=path))
            self.assertTrue(any(word in e for e in errs), (path, errs))
        errs = self._cache_errors(self._real(FACTTHREAD_EVIDENCE_MODE="live", FACTTHREAD_PAGE_CACHE_DIR="relative/cache"))
        self.assertTrue(any("absolute" in e for e in errs))

    def test_unmarked_cache_with_pages_is_refused_and_a_new_or_live_cache_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "evidence_cache_live"
            env = self._real(FACTTHREAD_EVIDENCE_MODE="live", FACTTHREAD_PAGE_CACHE_DIR=str(cache))
            self.assertEqual(self._cache_errors(env), [])
            (cache / "pages").mkdir(parents=True)
            (cache / "pages" / "x.json").write_text("{}")
            self.assertTrue(any("unknown provenance" in e for e in self._cache_errors(env)))
            (cache / alpha_guard.CACHE_MARKER).write_text(json.dumps({"evidence_mode": "live"}))
            self.assertEqual(self._cache_errors(env), [])
            (cache / alpha_guard.CACHE_MARKER).write_text(json.dumps({"evidence_mode": "synthetic"}))
            self.assertTrue(any("not live" in e for e in self._cache_errors(env)))

    def test_offline_may_not_claim_live_evidence(self) -> None:
        env = {"FACTTHREAD_ALPHA": "1", "FACTTHREAD_OFFLINE": "1", "FACTTHREAD_AUTH": "token",
               "FACTTHREAD_AUTH_TOKENS_FILE": "/x", "FACTTHREAD_DRY_RUN_SCHED_STATE_DIR": "/x/dry",
               "FACTTHREAD_EVIDENCE_MODE": "live"}
        self.assertTrue(any("offline" in e and "live" in e for e in alpha_guard.errors(env)))

    def test_marker_names_agree(self) -> None:
        self.assertEqual(alpha_guard.CACHE_MARKER, acquire_url.CACHE_MARKER)
        self.assertEqual(alpha_guard.EVIDENCE_MODE_ENV, acquire_url.EVIDENCE_MODE_ENV)
        self.assertEqual(alpha_guard.PAGE_CACHE_DIR_ENV, acquire_url.PAGE_CACHE_DIR_ENV)


class FakeResult:
    def __init__(self, total: int) -> None:
        self.usage = {"prompt_tokens": total - 10, "completion_tokens": 10, "total_tokens": total}


class LedgerAccountingTests(unittest.TestCase):
    def _sched(self, **limits) -> sch.Scheduler:
        base = dict(rpm=100, tpm=1_000_000, rpd=1000, tpd=10_000_000, burst=1.0, safety=1.0)
        base.update(limits)
        return sch.Scheduler("dry_run", "dry-run", sch.Limits(**base), lambda payload, timeout: payload())

    def test_entries_name_run_purpose_round_and_separate_usage_from_reservation(self) -> None:
        s = self._sched(max_requests=3)
        token = cancellation.Token()
        token.labels = {"run_id": "run1"}
        with cancellation.scope(token):
            with cancellation.labels(purpose="initial"):
                s.submit(sch.Request("a", "dry_run", "dry-run", 500, payload=lambda: FakeResult(321)), token)
            with cancellation.labels(round=2), cancellation.labels(purpose="repair"):
                s.submit(sch.Request("b", "dry_run", "dry-run", 500,
                                     payload=lambda: (_ for _ in ()).throw(RuntimeError("provider 500"))), token)
        s.submit(sch.Request("c", "dry_run", "dry-run", 500, payload=lambda: FakeResult(100)))   # no run: no labels
        a, b, c = s.ledger["a"], s.ledger["b"], s.ledger["c"]
        self.assertEqual((a["run_id"], a["purpose"], a["reserved_tokens"], a["usage_reported"], a["charge_basis"]),
                         ("run1", "initial", 500, 321, "actual_usage"))
        self.assertEqual(a["tokens_charged"], 321)
        self.assertEqual((b["status"], b["round"], b["purpose"], b["charge_basis"], b["tokens_charged"]),
                         ("error", 2, "repair", "reservation", 500))
        self.assertNotIn("run_id", c, "without a run nothing changes in the ledger entry")
        summary = run_accounting.summarize("run1", {k: {**v} for k, v in s.ledger.items()})
        self.assertEqual((summary["requests_sent"], summary["tokens_charged"], summary["tokens_actual_usage"],
                          summary["tokens_reservation_only"]), (2, 821, 321, 500))
        self.assertEqual(summary["by_status"], {"ok": 1, "error": 1})

    def test_budget_exhausted_and_cancel_before_send_are_not_sent(self) -> None:
        s = self._sched(max_requests=1)
        token = cancellation.Token()
        token.labels = {"run_id": "r"}
        with cancellation.scope(token):
            s.submit(sch.Request("a", "dry_run", "dry-run", 100, payload=lambda: FakeResult(90)), token)
            s.submit(sch.Request("b", "dry_run", "dry-run", 100, payload=lambda: FakeResult(90)), token)
            token.cancel()
            s.submit(sch.Request("c", "dry_run", "dry-run", 100, payload=lambda: FakeResult(90)), token)
        summary = run_accounting.summarize("r", dict(s.ledger))
        self.assertEqual((summary["requests_sent"], summary["requests_not_sent"]), (1, 2))
        self.assertEqual(s.ledger["b"]["status"], "budget_exhausted")
        self.assertEqual(s.ledger["b"]["charge_basis"], "none")

    def test_reconciliation_against_the_record(self) -> None:
        entries = {"a": {"request_id": "a", "status": "ok", "tokens_charged": 10, "run_id": "r", "charge_basis": "actual_usage"}}
        good = {"judge_requests": [{"scheduler_request_ids": ["a"]}]}
        self.assertTrue(run_accounting.summarize("r", entries, good)["reconciled"])
        self.assertFalse(run_accounting.summarize("r", entries, {"judge_requests": []})["reconciled"])

    def test_pre_label_ledger_entries_are_marked_inferred_and_compared_with_the_legacy_record(self) -> None:
        # Phase 1 shape: entries without run ids; the old record counted only the round-1 request
        entries = {"a": {"request_id": "a", "status": "ok", "tokens_charged": 3088},
                   "b": {"request_id": "b", "status": "ok", "tokens_charged": 3167},
                   "c": {"request_id": "c", "status": "cancelled", "tokens_charged": 6196,
                         "detail": "cancelled while in flight; provider: completed; answer discarded"}}
        record = {"judge_requests": [{"purpose": "initial"}],
                  "call_usage": {"request_attempts": 1, "prompt_tokens": 2249, "completion_tokens": 839}}
        out = run_accounting.summarize("r", entries, record, extra_ids=["a", "b"])
        self.assertEqual([r["charge_basis"] for r in out["requests"]], ["actual_usage", "actual_usage"])
        self.assertTrue(all(r["charge_basis_inferred"] for r in out["requests"]))
        self.assertIsNone(out["reconciled"])
        self.assertEqual(out["legacy_record"], {"request_attempts": 1, "tokens": 3088, "matches_ledger": False})
        cancelled = run_accounting.summarize("r3", entries, None, extra_ids=["c"])
        self.assertEqual((cancelled["requests"][0]["charge_basis"], cancelled["tokens_reservation_only"]), ("reservation", 6196))


class FinalAssessmentTests(NoNetworkTestCase):
    def test_insufficient_then_supported_uses_only_the_adopted_assessment(self) -> None:
        def judge(packet: dict) -> str:
            spans = packet["supplied_spans"]
            text = " ".join(s["quote"] for s in spans)
            if "4 March 2025" in text:
                return json.dumps({"verdict": "supported", "explanation": "ROUND TWO: the official record gives the date.",
                                   "evidence_refs": [s for s in spans if "4 March 2025" in s["quote"]],
                                   "limitations": ["round two: excerpt only"]})
            return json.dumps({"verdict": "insufficient_evidence", "explanation": "ROUND ONE: no page gives the date.",
                               "evidence_refs": spans, "limitations": ["round one: the date is not stated"]})

        script = Script(judge=judge)
        with tempfile.TemporaryDirectory() as tmp:
            record = search_evidence.investigate(
                [{"id": "c1", "claim": "The Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span."}],
                search=script.search, getter=html, judge="llm", model="stub", complete=script.complete,
                cache_dir=Path(tmp), allow_openrouter_fallback=False, allow_paid=False, iterative=True)["claims"][0]
        rounds = record["retrieval_rounds"]
        self.assertEqual((rounds["status"], record["verdict"]), ("adopted", "supported"))
        self.assertTrue(record["explanation"].startswith("ROUND TWO"))
        self.assertIn("round two: excerpt only", record["limitations"])
        self.assertFalse(any("round one" in str(x) for x in record["limitations"]), record["limitations"])
        self.assertTrue(all("4 March 2025" in r["quote"] for r in record["evidence_refs"]))
        # history keeps round 1 whole, apart from the current conclusion
        self.assertEqual(rounds["round1"]["verdict"], "insufficient_evidence")
        self.assertIn("round one: the date is not stated", rounds["round1"]["limitations"])
        self.assertTrue(rounds["round1"]["explanation"].startswith("ROUND ONE"))
        # every judge request of the run is in the record
        self.assertEqual(script.judge_calls, 2)
        self.assertEqual([r.get("round", 1) for r in record["judge_requests"]], [1, 2])
        self.assertEqual(len(record["judge_requests"]), 2)
        view = check_server.public_view(record)
        self.assertNotIn("round one", " ".join(map(str, view["limitations"])))

    def test_usage_of_both_rounds_is_summed(self) -> None:
        import iterative

        one = {"calls": 1, "prompt_tokens": 2249, "completion_tokens": 839, "elapsed_s": 1.024, "cost_usd": "unknown",
               "served_models": ["cerebras/gpt-oss-120b"], "requests": [{"purpose": "initial"}], "request_attempts": 1,
               "successful_calls": 1, "cache_hits": 0, "cost_reported_calls": 0}
        two = {**one, "prompt_tokens": 2400, "completion_tokens": 767, "elapsed_s": 0.689}
        merged = iterative._merge_usage(one, two)
        self.assertEqual((merged["calls"], merged["request_attempts"], merged["prompt_tokens"], merged["completion_tokens"]),
                         (2, 2, 4649, 1606))
        self.assertEqual([r.get("round", 1) for r in merged["requests"]], [1, 2])
        self.assertEqual(merged["cost_usd"], "unknown")

    def test_round_two_judge_failure_is_still_counted(self) -> None:
        def bad(packet: dict) -> str:
            spans = packet["supplied_spans"]
            if any("4 March 2025" in s["quote"] for s in spans):
                ref = dict(spans[-1], quote=spans[-1]["quote"].replace("4 March", "5 March"))
                return json.dumps({"verdict": "supported", "explanation": "x", "evidence_refs": [ref], "limitations": []})
            return Script._default(packet)

        script = Script(judge=bad)
        with tempfile.TemporaryDirectory() as tmp:
            record = search_evidence.investigate(
                [{"id": "c1", "claim": "The Harbor Bridge reopened to traffic on 4 March 2025 after repairs on the main span."}],
                search=script.search, getter=html, judge="llm", model="stub", complete=script.complete,
                cache_dir=Path(tmp), allow_openrouter_fallback=False, allow_paid=False, iterative=True)["claims"][0]
        self.assertEqual(record["retrieval_rounds"]["status"], "judge_failed")
        self.assertEqual(record["verdict"], "insufficient_evidence")
        rounds_seen = [r.get("round", 1) for r in record["judge_requests"]]
        self.assertEqual(rounds_seen.count(2), script.judge_calls - rounds_seen.count(1))
        self.assertIn(2, rounds_seen)


class CancelUiTests(NoNetworkTestCase):
    def test_cancelled_stages_keep_finished_work(self) -> None:
        stages = {"search": {"status": "ok", "label": "完成"}, "fetch": {"status": "ok", "label": "完成"},
                  "judge": {"status": "running", "label": "进行中"}}
        out = check_server._cancelled_stages(stages, "judge")
        self.assertEqual([out[k]["status"] for k in ("search", "fetch", "judge")], ["ok", "ok", "cancelled"])
        early = check_server._cancelled_stages({"search": {"status": "running"}, "fetch": {"status": "not_run"},
                                                "judge": {"status": "not_run"}}, "search")
        self.assertEqual([early[k]["status"] for k in ("search", "fetch", "judge")], ["cancelled", "not_run", "not_run"])
        self.assertEqual(early["fetch"]["label"], "未开始")

    def test_a_cancelled_record_without_saved_stages_shows_unknown_not_not_started(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = check_server.App(jobs_dir=Path(tmp) / "jobs", cache_dir=Path(tmp) / "pages")
            view = app._stopped_view("c", "cancelled", None)
            self.assertEqual({s["status"] for s in view["stages"].values()}, {"unknown"})
            self.assertEqual({s["status"] for s in app._stopped_view("c", "interrupted", None)["stages"].values()}, {"not_run"})

    def test_cancel_during_judge_keeps_search_and_fetch_and_restart_keeps_them(self) -> None:
        import test_cancellation_semantics as tcs
        from test_conversations import Calls, _fakes

        calls = Calls()
        judge = tcs.GatedJudge(calls)
        search, getter, _ = _fakes(calls)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = check_server.App(search=search, getter=getter, complete=judge, jobs_dir=root / "jobs",
                                   cache_dir=root / "pages", sleeper=lambda s: None, rng=lambda: 0)
            run = app.start("RFC 2606 reserves example.com for documentation.")
            tcs._wait_judge(calls)
            app.cancel(run["id"])
            judge.gate.set()
            deadline = time.time() + 5
            while app.snapshot(run["id"])["status"] != "cancelled" and time.time() < deadline:
                time.sleep(0.02)
            view = app.snapshot(run["id"])
            self.assertEqual(view["status"], "cancelled")
            self.assertIsNone(view["verdict"])
            self.assertEqual([view["stages"][k]["status"] for k in ("search", "fetch", "judge")], ["ok", "ok", "cancelled"])
            again = check_server.App(search=search, getter=getter, complete=judge, jobs_dir=root / "jobs",
                                     cache_dir=root / "pages", sleeper=lambda s: None, rng=lambda: 0)
            restored = again.snapshot(run["id"])
            self.assertEqual([restored["stages"][k]["status"] for k in ("search", "fetch", "judge")], ["ok", "ok", "cancelled"])
            # an explicit new check of the same claim is a new task (new run id), not a reuse of the cancelled one
            new = again.start("RFC 2606 reserves example.com for documentation.")
            self.assertNotEqual(new["id"], run["id"])
            judge.gate.set()
            # let the new task finish writing its record before the temporary folder is removed
            deadline = time.time() + 10
            while again.snapshot(new["id"])["status"] in {"queued", "running"} and time.time() < deadline:
                time.sleep(0.02)
            time.sleep(0.1)

    def test_page_has_no_automatic_retry_on_cancelled_and_names_private_alpha(self) -> None:
        page = (ROOT / "web" / "unified.html").read_text(encoding="utf-8")
        start = page.index('} else if (v.status === "cancelled") {')
        block = page[start: page.index("} else {", start)]
        self.assertNotIn('data-act="retry"', block)
        self.assertIn("new task", block)
        self.assertIn("stepsHtml(v.stages, true)", block)
        self.assertIn('"Private Alpha"', page)
        self.assertIn("annotationHtml", page)

    def test_annotation_marks_a_run_without_changing_its_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            note = Path(tmp) / "annotations.json"
            note.write_text(json.dumps({"runs": {"r1": {"retrieval_contaminated": True, "label": "Retrieval contaminated",
                                                        "summary": "s", "private_path": "/secret/path",
                                                        "ledger_request_ids": ["a"]}}}))
            with mock.patch.dict(os.environ, {run_accounting.ANNOTATIONS_ENV: str(note)}):
                loaded = run_accounting.load_annotations()
            self.assertTrue(loaded["r1"]["retrieval_contaminated"])
            public = run_accounting.public_annotation(loaded["r1"])
            self.assertNotIn("private_path", public)
            self.assertNotIn("ledger_request_ids", public)


if __name__ == "__main__":
    unittest.main()
