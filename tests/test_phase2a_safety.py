"""Private Alpha Phase 2A safety fixes (offline: no network, no model, no real ledger, no real cache).

1. alpha guard: phase 2 needs a known sub-phase; 2A is baseline only with cumulative caps (23 requests, 178785
   reservation-based tokens); unknown sub-phases are refused unless exactly ``2B-authorized``.
2. scheduler: a provider 5xx or a timeout enters the same persistent ``stopped`` state a 429 stop uses; every later
   request is refused in-process and after a restart; the existing 429 stop is unchanged; the UI shows the reason.
3. evidence integrity: provenance hashes come from fetched bytes only; previously contaminated real URLs are fetched
   live again (no URL or content blocklist); a verified live copy is reused and recorded as
   ``verified_live_cache_hit`` (a fresh read as ``live_fetch``); a per-run force-fresh option (the A1 recheck)
   guarantees ``live_fetch``; ordinary live-cache reuse is never reported as contamination.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests", "scripts"):
    sys.path.insert(0, str(ROOT / sub))

import acquire_url  # noqa: E402
import alpha_guard as ag  # noqa: E402
import cancellation  # noqa: E402
import check_server  # noqa: E402
import llm_client  # noqa: E402
import scheduler as sch  # noqa: E402
import search_evidence  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402
from test_alpha_guard import REAL  # noqa: E402
from test_scheduler import FakeClock, RateLimitedError, make, req  # noqa: E402

REAL_2A = {**REAL, "FACTTHREAD_ALPHA_PHASE": "2", "FACTTHREAD_ALPHA_SUBPHASE": "2A",
           "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "23", "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "178785",
           "FACTTHREAD_SCHED_CEREBRAS_TPD": "200000"}


def without(env, *names):
    return {k: v for k, v in env.items() if k not in names}


def refused(env, needle):
    problems = ag.errors(env, port=8220)
    return any(needle in p for p in problems)


class Guard2ATests(unittest.TestCase):
    def test_the_2a_config_passes_and_phase_1_is_unchanged(self) -> None:
        self.assertEqual(ag.errors(REAL_2A, port=8220), [])
        self.assertEqual(ag.errors(REAL, port=8220), [])
        self.assertEqual(ag.errors({**REAL, "FACTTHREAD_ALPHA_PHASE": "3", "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "250000"},
                                   port=8220), [])   # sub-phase rules apply to phase 2 only

    def test_phase_2_needs_a_known_subphase(self) -> None:
        self.assertTrue(refused(without(REAL_2A, "FACTTHREAD_ALPHA_SUBPHASE"), "FACTTHREAD_ALPHA_SUBPHASE must be"))
        for bad in ("", "2", "2a", "2B", "2C", "2A ", "3A", "2B-authorised", "2B-authorized-x"):
            env = {**REAL_2A, "FACTTHREAD_ALPHA_SUBPHASE": bad}
            if bad.strip() == "2A":
                continue   # surrounding whitespace is stripped like every other value
            self.assertTrue(refused(env, "unknown sub-phase"), bad)

    def test_2b_is_accepted_only_when_exactly_authorized_and_keeps_the_cumulative_caps(self) -> None:
        env = {**REAL_2A, "FACTTHREAD_ALPHA_SUBPHASE": "2B-authorized", "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "35"}
        self.assertEqual(ag.errors(env, port=8220), [])
        self.assertTrue(refused({**env, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "36"}, "at most 35"))
        self.assertTrue(refused({**env, "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "178786"}, "at most 178785"))
        # adaptive still needs its own authorization flag; 2A never allows it
        self.assertTrue(refused({**env, "FACTTHREAD_ADAPTIVE_READING": "1"}, "adaptive reading is only allowed"))
        self.assertEqual(ag.errors({**env, "FACTTHREAD_ADAPTIVE_READING": "1", "FACTTHREAD_ALPHA_ADAPTIVE_AUTHORIZED": "1"},
                                   port=8220), [])

    def test_2a_is_baseline_only(self) -> None:
        flags = ("FACTTHREAD_ADAPTIVE_READING", "FACTTHREAD_ALPHA_ADAPTIVE_AUTHORIZED",   # adaptive / Evidence-ID
                 "FACTTHREAD_CITATION_PROMPT_EXPERIMENT",                                   # P4
                 "FACTTHREAD_CLAIM_EVIDENCE_MAP",                                           # CEM
                 "FACTTHREAD_CITATION_SUBSPAN",                                             # E1
                 "FACTTHREAD_PASSAGE_FALLBACK", "FACTTHREAD_PASSAGE_COVERAGE", "FACTTHREAD_NO_RELEVANT_PASSAGE",
                 "FACTTHREAD_COMPOUND_POLICY", "FACTTHREAD_PROVENANCE_VERDICTS", "FACTTHREAD_SOME_NEW_EXPERIMENT")
        for name in flags:
            for value in ("1", "true", "2"):
                self.assertTrue(refused({**REAL_2A, name: value}, name), (name, value))
        for name in flags:   # explicit off values are fine (nothing is enabled); P4 keeps its older stricter rule
            if name == "FACTTHREAD_CITATION_PROMPT_EXPERIMENT":
                continue
            self.assertEqual(ag.errors({**REAL_2A, name: "0"}, port=8220), [], name)

    def test_2a_caps_are_cumulative_and_must_be_set(self) -> None:
        self.assertTrue(refused({**REAL_2A, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "24"}, "at most 23"))
        self.assertTrue(refused({**REAL_2A, "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "178786"}, "at most 178785"))
        self.assertTrue(refused(without(REAL_2A, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS"), "MAX_REQUESTS"))
        self.assertTrue(refused(without(REAL_2A, "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS"), "MAX_TOKENS"))
        self.assertTrue(refused({**REAL_2A, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "0"}, "MAX_REQUESTS"))
        self.assertEqual(ag.errors({**REAL_2A, "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "22",
                                    "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": "170000"}, port=8220), [])

    def test_the_server_error_stop_cannot_be_switched_off(self) -> None:
        for name in ("FACTTHREAD_SCHED_ON_SERVER_ERROR", "FACTTHREAD_SCHED_CEREBRAS_ON_SERVER_ERROR"):
            self.assertTrue(refused({**REAL_2A, name: "continue"}, "must be stop"))
            self.assertTrue(refused({**REAL, name: "continue"}, "must be stop"))
            self.assertEqual(ag.errors({**REAL_2A, name: "stop"}, port=8220), [])

    def test_the_check_server_refuses_to_start_on_a_refused_2a_config(self) -> None:
        env = {**REAL_2A, "FACTTHREAD_ADAPTIVE_READING": "1"}
        self.assertNotEqual(ag.errors(env, port=8220, root=ROOT), [])


class ServerErrorStopTests(unittest.TestCase):
    def _http_error(self, code: int, cls=RuntimeError):
        exc = cls(f"HTTP {code}")
        exc.status_code = code
        return exc

    def test_provider_5xx_stops_and_later_requests_are_refused_without_a_send(self) -> None:
        for code in (500, 502, 503, 504):
            with self.subTest(code=code):
                s, clock, prov = make(sch.Limits(rpm=60, on_server_error="stop"), fail={0: self._http_error(code)})
                out = s.submit(req(1))
                self.assertEqual(out.status, "error")
                self.assertIn(f"provider 5xx (HTTP {code})", out.detail)
                self.assertTrue(str(s.stopped).startswith("server_error:r1"))
                for i in (2, 3):
                    later = s.submit(req(i))
                    self.assertEqual(later.status, "stopped")
                    self.assertIn("provider 5xx", later.detail)
                    self.assertIn("survives a restart", later.detail)
                self.assertEqual(len(prov.calls), 1, "nothing is sent after the stop")

    def test_sdk_internal_server_error_without_a_status_code_counts_as_5xx(self) -> None:
        class InternalServerError(RuntimeError):
            pass
        s, _, prov = make(sch.Limits(rpm=60, on_server_error="stop"), fail={0: InternalServerError("boom")})
        self.assertEqual(s.submit(req(1)).status, "error")
        self.assertEqual(s.submit(req(2)).status, "stopped")
        self.assertEqual(len(prov.calls), 1)

    def test_timeout_stops_the_scheduler(self) -> None:
        gate = __import__("threading").Event()

        def slow(payload, timeout):
            gate.wait(2)
            return {"text": "late"}
        s = sch.Scheduler("cerebras", "gpt-oss-120b", sch.Limits(tpm=100000, safety=1.0, request_timeout_s=0.05,
                                                                  on_server_error="stop"), slow)
        out = s.submit(req(1))
        gate.set()
        self.assertEqual(out.status, "timeout")
        self.assertTrue(str(s.stopped).startswith("timeout:r1"))
        later = s.submit(req(2))
        self.assertEqual(later.status, "stopped")
        self.assertIn("provider timeout", later.detail)

    def test_an_sdk_timeout_error_stops_the_scheduler(self) -> None:
        class APITimeoutError(RuntimeError):
            pass
        s, _, prov = make(sch.Limits(rpm=60, on_server_error="stop"), fail={0: APITimeoutError("Request timed out.")})
        out = s.submit(req(1))
        self.assertEqual(out.status, "timeout")
        self.assertEqual(s.submit(req(2)).status, "stopped")
        self.assertEqual(len(prov.calls), 1)

    def test_the_stop_is_saved_in_the_ledger_and_survives_a_restart(self) -> None:
        for kind, fail in (("5xx", {0: self._http_error(503)}), ("timeout", {0: type("ReadTimeout", (RuntimeError,), {})("t")})):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp) / "ledger.json"
                s, _, prov = make(sch.Limits(rpm=60, on_server_error="stop"), fail=fail, state_path=state)
                s.submit(req(1))
                saved = json.loads(state.read_text())
                self.assertTrue(saved["stopped"], "the stop is persisted without any external step")
                self.assertEqual(saved["ledger"]["r1"]["status"], "error" if kind == "5xx" else "timeout")
                # a new process: restore the ledger, then ask for a model request
                s2, _, prov2 = make(sch.Limits(rpm=60, on_server_error="stop"), state_path=state)
                s2.restore(sch.load_state(state))
                out = s2.submit(req(2))
                self.assertEqual(out.status, "stopped")
                self.assertEqual(len(prov2.calls), 0)
                self.assertEqual(json.loads(state.read_text())["ledger"]["r2"]["status"], "stopped")
                s2.resume()   # only an explicit decision clears it
                self.assertEqual(s2.submit(req(3)).status, "ok")

    def test_the_429_stop_is_unchanged_and_also_survives_a_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "ledger.json"
            s, clock, prov = make(sch.Limits(rpm=60, on_rate_limit="stop", on_server_error="stop"),
                                  fail={0: RateLimitedError(retry_after=5.0)}, state_path=state)
            out = s.submit(req(1))
            self.assertEqual(out.status, "rate_limited")
            self.assertIn("429: not retried (policy stop)", out.detail)
            self.assertTrue(str(s.stopped).startswith("rate_limited:"))
            clock.now += 600
            self.assertEqual(s.submit(req(2)).status, "stopped")
            s2, _, prov2 = make(sch.Limits(rpm=60, on_rate_limit="stop"), state_path=state)
            s2.restore(sch.load_state(state))
            self.assertEqual(s2.submit(req(3)).status, "stopped")
            self.assertEqual(len(prov.calls) + len(prov2.calls), 1)

    def test_a_429_under_park_policy_still_does_not_stop(self) -> None:
        s, clock, prov = make(sch.Limits(rpm=60, on_rate_limit="park", on_server_error="stop"),
                              fail={0: RateLimitedError(retry_after=5.0)})
        self.assertEqual(s.submit(req(1)).status, "rate_limited")
        self.assertIsNone(s.stopped)

    def test_other_errors_do_not_stop(self) -> None:
        for exc in (self._http_error(400), self._http_error(404), ValueError("bad json"), RuntimeError("boom")):
            s, _, prov = make(sch.Limits(rpm=60, on_server_error="stop"), fail={0: exc})
            self.assertEqual(s.submit(req(1)).status, "error")
            self.assertIsNone(s.stopped, repr(exc))
            self.assertEqual(s.submit(req(2)).status, "ok")

    def test_the_old_behaviour_is_the_library_default(self) -> None:
        self.assertEqual(sch.Limits().on_server_error, "continue")
        s, _, prov = make(sch.Limits(rpm=60), fail={0: self._http_error(503)})
        self.assertEqual(s.submit(req(1)).status, "error")
        self.assertEqual(s.submit(req(2)).status, "ok")
        with self.assertRaises(ValueError):
            sch.Limits(on_server_error="retry")
        self.assertEqual(sch.limits_for("cerebras", {"FACTTHREAD_SCHED_ON_SERVER_ERROR": "stop"}).on_server_error, "stop")

    def test_the_stop_blocks_waiting_requests_and_does_not_send_them(self) -> None:
        s, clock, prov = make(sch.Limits(rpm=2, safety=1.0, on_server_error="stop"), fail={0: self._http_error(500)})
        self.assertEqual(s.submit(req(1)).status, "error")
        self.assertEqual(s.submit(req(2)).status, "stopped")   # even though the request bucket would make it wait
        self.assertEqual(len(prov.calls), 1)


class LlmClientStopTests(NoNetworkTestCase):
    TARGET = {"provider": "cerebras", "model": "m", "api_key": "dry", "base_url": "http://dry.invalid", "key_name": "X",
              "route_reason": "test"}

    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.dict(os.environ, {}, clear=False)
        patch.start()
        self.addCleanup(patch.stop)
        for name in list(os.environ):
            if name.startswith("FACTTHREAD_SCHED") or name in ("FACTTHREAD_OFFLINE", "FACTTHREAD_ALPHA"):
                os.environ.pop(name)
        os.environ.update({"FACTTHREAD_SCHEDULER": "1", "FACTTHREAD_SCHED_STATE_DIR": self.tmp.name,
                           "FACTTHREAD_SCHED_CEREBRAS_RPM": "600", "FACTTHREAD_SCHED_ON_RATE_LIMIT": "stop"})
        llm_client._SCHEDULERS.clear()
        self.addCleanup(llm_client._SCHEDULERS.clear)

    def _send(self, calls, code=503):
        def send(client, target):
            calls.append(1)
            exc = RuntimeError(f"HTTP {code}")
            exc.status_code = code
            raise exc
        return send

    def test_only_the_alpha_forces_the_5xx_stop(self) -> None:
        self.assertEqual(llm_client.scheduler_for("cerebras", "m", "X").limits.on_server_error, "continue")
        llm_client._SCHEDULERS.clear()
        os.environ["FACTTHREAD_ALPHA"] = "1"
        self.assertEqual(llm_client.scheduler_for("cerebras", "m", "X").limits.on_server_error, "stop")

    def test_5xx_then_next_request_both_report_a_stop_and_nothing_is_resent_or_switched(self) -> None:
        os.environ["FACTTHREAD_ALPHA"] = "1"
        calls: list[int] = []
        with mock.patch.object(llm_client, "_client", lambda target, timeout=None: object()):
            with self.assertRaises(llm_client.RateLimited) as first:
                llm_client._scheduled_send(dict(self.TARGET), self._send(calls), 100)
            self.assertEqual(first.exception.factthread_budget_exhausted["kind"], "stopped")
            self.assertTrue(first.exception.factthread_no_fallback)
            with self.assertRaises(llm_client.RateLimited) as second:
                llm_client._scheduled_send(dict(self.TARGET), self._send(calls), 100)
            self.assertEqual(second.exception.factthread_budget_exhausted["kind"], "stopped")
            self.assertIn("provider 5xx", second.exception.factthread_budget_exhausted["detail"])
        self.assertEqual(len(calls), 1)
        # a restart (new process): the ledger on disk still refuses the model request
        llm_client._SCHEDULERS.clear()
        with mock.patch.object(llm_client, "_client", lambda target, timeout=None: object()):
            with self.assertRaises(llm_client.RateLimited) as third:
                llm_client._scheduled_send(dict(self.TARGET), self._send(calls), 100)
        self.assertEqual(third.exception.factthread_budget_exhausted["kind"], "stopped")
        self.assertEqual(len(calls), 1)

    def test_a_4xx_is_not_a_stop_and_keeps_the_existing_error_path(self) -> None:
        os.environ["FACTTHREAD_ALPHA"] = "1"
        calls: list[int] = []
        with mock.patch.object(llm_client, "_client", lambda target, timeout=None: object()):
            for _ in range(2):
                with self.assertRaises(RuntimeError) as ctx:
                    llm_client._scheduled_send(dict(self.TARGET), self._send(calls, 400), 100)
                self.assertNotIsInstance(ctx.exception, llm_client.RateLimited)
        self.assertEqual(len(calls), 2)

    def test_the_run_view_shows_the_stopped_reason_and_offers_no_retry(self) -> None:
        detail = "stopped after a provider 5xx error (server_error:abc); no model request was sent"
        record = {"id": "c", "claim": "x", "judge_status": "rate_limited", "search_status": "ok", "fetch_status": "ok",
                  "budget_exhausted": {"kind": "stopped", "detail": detail}}
        view = check_server.public_view(record, None)
        self.assertEqual(view["stages"]["judge"], {"status": "stopped", "label": "已停止"})
        self.assertFalse(view["can_continue"])
        self.assertIsNone(view["retry_at"])
        self.assertIn(detail, view["status_note"])
        self.assertEqual(view["budget_exhausted"]["kind"], "stopped")
        self.assertIn("已停止", view["verdict_label"])
        page = (ROOT / "web" / "unified.html").read_text(encoding="utf-8")
        self.assertIn('judge === "stopped"', page)
        self.assertIn("Stopped — no verdict yet", page)


URL = "https://www.rfc-editor.org/rfc/rfc2606.html"
LIVE = "<html><title>RFC 2606</title><body><p>LIVE COPY: the four names .test .example .invalid .localhost are reserved.</p></body></html>"
OLD_FIXTURE = "<html><title>RFC 2606</title><body><p>a few top level domain names are reserved for use in documentation</p></body></html>"


def _resp(raw: str) -> dict:
    return {"http_status": 200, "final_url": URL, "raw": raw, "truncated": False, "error": None}


class EvidenceIntegrityTests(NoNetworkTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / "live_cache"
        self.addCleanup(self.tmp.cleanup)
        self.live_reads: list[str] = []
        self.body = LIVE
        env = mock.patch.dict(os.environ, {acquire_url.EVIDENCE_MODE_ENV: "live"})
        env.start()
        self.addCleanup(env.stop)
        net = mock.patch.object(acquire_url, "_http_get", self._live_get)   # stands in for the network (getter=None path)
        net.start()
        self.addCleanup(net.stop)

    def _live_get(self, url: str) -> dict:
        self.live_reads.append(url)
        return _resp(self.body)

    def _read(self, url: str = URL):
        return acquire_url._cached_page(url, getter=None, refresh=False, cache_dir=self.cache)

    def _path(self):
        return acquire_url._page_cache_path(self.cache, URL)

    def _rewrite(self, **changes):
        page = json.loads(self._path().read_text())
        for key, value in changes.items():
            if key.startswith("acq_"):
                page["acquisition"][key[4:]] = value
            else:
                page[key] = value
        self._path().write_text(json.dumps(page))

    def _record(self, url: str = URL) -> dict:
        record = search_evidence._blank({"id": "c", "claim": "RFC 2606 reserves .test and .example."}, 0)
        record["selected"] = [{"url": url, "title": "RFC", "snippet": ""}]
        return record

    # -- no synthetic hash ------------------------------------------------------------------------------------
    def test_provenance_hashes_are_computed_from_the_fetched_text(self) -> None:
        page, state = self._read()
        self.assertEqual(state, "fetched")
        self.assertEqual(page["raw_sha256"], hashlib.sha256(LIVE.encode("utf-8")).hexdigest())
        self.assertEqual(page["content_sha256"], hashlib.sha256(page["body"].encode("utf-8")).hexdigest())
        acq = page["acquisition"]
        self.assertEqual((acq["acquisition"], acq["raw_sha256"], acq["content_sha256"]),
                         ("live_fetch", page["raw_sha256"], page["content_sha256"]))

    def test_a_hash_supplied_by_the_fetcher_is_ignored(self) -> None:
        fake = "f" * 64
        response = {**_resp(LIVE), "content_sha256": fake, "raw_sha256": fake, "sha256": fake}
        page = acquire_url.fetch_page(URL, getter=lambda u: response)
        self.assertNotEqual(page["content_sha256"], fake)
        self.assertNotEqual(page.get("raw_sha256"), fake)
        self.assertEqual(page["raw_sha256"], hashlib.sha256(LIVE.encode("utf-8")).hexdigest())

    def test_synthetic_or_missing_hashes_are_never_reused(self) -> None:
        cases = {
            "placeholder zeros": dict(raw_sha256="0" * 64, acq_raw_sha256="0" * 64),
            "hash of nothing": dict(raw_sha256=acquire_url.EMPTY_SHA256, acq_raw_sha256=acquire_url.EMPTY_SHA256),
            "not hex": dict(raw_sha256="not-a-hash", acq_raw_sha256="not-a-hash"),
            "response hash missing": dict(raw_sha256=None, acq_raw_sha256=None),
            "response hash differs from the record": dict(acq_raw_sha256="a" * 64),
        }
        for name, changes in cases.items():
            with self.subTest(name):
                self._read()
                self._rewrite(**changes)
                reads = len(self.live_reads)
                page, state = self._read()
                self.assertEqual(state, "fetched", name)
                self.assertEqual(len(self.live_reads), reads + 1, "the page is read live again")
                self.assertTrue(page["acquisition"].get("rejected_cached_copy"))
                self.assertEqual(page["acquisition"]["acquisition"], "live_fetch")

    def test_a_copy_without_a_response_hash_from_the_previous_version_is_read_again(self) -> None:
        self._read()
        self._rewrite(raw_sha256=None, acq_raw_sha256=None, acq_version="acquisition-1")
        _, state = self._read()
        self.assertEqual(state, "fetched")

    def test_a_future_fetch_time_is_rejected(self) -> None:
        self._read()
        future = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._rewrite(fetched_at=future, acq_fetched_at=future)
        _, state = self._read()
        self.assertEqual(state, "fetched")

    # -- contaminated URLs are not blocklisted -----------------------------------------------------------------------
    def test_a_previously_contaminated_url_is_fetched_live_and_then_reused_normally(self) -> None:
        # Phase 1 history: the URL was served from a synthetic copy and marked contaminated in an annotation sidecar
        sidecar = Path(self.tmp.name) / "annotations.json"
        sidecar.write_text(json.dumps({"runs": {"9d87ac802d1f8c89": {"retrieval_contaminated": True,
                                                                     "contaminated_urls": [URL]}}}))
        with mock.patch.dict(os.environ, {"FACTTHREAD_RUN_ANNOTATIONS": str(sidecar)}):
            self.cache.mkdir(parents=True)
            old = acquire_url.fetch_page(URL, getter=lambda u: _resp(OLD_FIXTURE))
            self._path().parent.mkdir(parents=True, exist_ok=True)
            self._path().write_text(json.dumps(old))
            first, state1 = self._read()
            self.assertEqual((state1, len(self.live_reads)), ("fetched", 1))
            self.assertEqual(first["acquisition"]["acquisition"], "live_fetch")
            self.assertIn("LIVE COPY", first["body"])
            # the real page may legitimately have any content, even text identical to the old fixture: provenance,
            # not content or URL, decides
            self.body = OLD_FIXTURE
            self._path().unlink()
            same, state2 = self._read()
            self.assertEqual(state2, "fetched")
            self.assertIn("reserved for use in documentation", same["body"])
            third, state3 = self._read()
            self.assertEqual(state3, "hit")
            self.assertIsNone(acquire_url.acquisition_problem(third, URL, "live"))
        self.assertFalse(any("blocklist" in str(p).lower() for p in (ROOT / "pipeline" / "acquire_url.py",)),
                         "no blocklist machinery")
        source = (ROOT / "pipeline" / "acquire_url.py").read_text(encoding="utf-8").lower()
        self.assertNotIn("blocklist", source)
        self.assertNotIn("contaminated_urls", source)

    # -- live_fetch vs verified_live_cache_hit -------------------------------------------------------------------------
    def test_live_fetch_then_verified_live_cache_hit_in_the_run_record(self) -> None:
        first = self._record()
        search_evidence._continue_fetch(first, getter=None, cache_dir=self.cache)
        row = first["fetches"][0]
        self.assertEqual((row["page_cache"], row["acquisition_use"], row["acquisition"]["acquisition"]), ("fetched", "live_fetch", "live_fetch"))
        second = self._record()
        search_evidence._continue_fetch(second, getter=None, cache_dir=self.cache)
        row2 = second["fetches"][0]
        self.assertEqual((row2["page_cache"], row2["acquisition_use"], row2["acquisition"]["acquisition"]),
                         ("hit", "verified_live_cache_hit", "verified_live_cache_hit"))
        self.assertEqual(row2["acquisition"]["original_fetched_at"], row["acquisition"]["fetched_at"])
        self.assertEqual(row2["content_sha256"], row["content_sha256"])
        self.assertEqual(len(self.live_reads), 1)
        # an ordinary reuse is not a contamination finding
        self.assertNotIn("rejected_cached_copy", row2["acquisition"])
        self.assertIsNone(acquire_url.acquisition_problem(json.loads(self._path().read_text()), URL, "live"))

    def test_an_injected_getter_is_never_recorded_as_live_fetch(self) -> None:
        record = self._record()
        search_evidence._continue_fetch(record, getter=lambda u: _resp(LIVE), cache_dir=self.cache)
        self.assertEqual(record["fetches"][0]["acquisition_use"], "injected_fetch")

    def test_the_export_lists_the_acquisition_of_every_read(self) -> None:
        record = self._record()
        search_evidence._continue_fetch(record, getter=None, cache_dir=self.cache)
        rows = check_server._reads({**record, "named_sources": []})
        self.assertEqual(rows[0]["acquisition"], "live_fetch")
        self.assertTrue(rows[0]["fetched_at"])
        self.assertEqual(rows[0]["content_sha256"], record["fetches"][0]["content_sha256"])
        again = self._record()
        search_evidence._continue_fetch(again, getter=None, cache_dir=self.cache)
        self.assertEqual(check_server._reads({**again, "named_sources": []})[0]["acquisition"], "verified_live_cache_hit")

    def test_without_an_evidence_mode_nothing_new_is_recorded(self) -> None:
        os.environ.pop(acquire_url.EVIDENCE_MODE_ENV)
        record = self._record()
        search_evidence._continue_fetch(record, getter=lambda u: _resp(LIVE), cache_dir=self.cache)
        row = record["fetches"][0]
        self.assertNotIn("acquisition", row)
        self.assertNotIn("acquisition_use", row)
        page = json.loads(self._path().read_text())
        self.assertNotIn("raw_sha256", page)
        self.assertNotIn("raw_sha256", check_server._reads({**record, "named_sources": []})[0])

    # -- per-run force-fresh -------------------------------------------------------------------------------------------
    def test_force_fresh_always_fetches_once_per_url_and_run(self) -> None:
        self._read()   # a verified live copy is already saved
        self.assertEqual(len(self.live_reads), 1)
        token = cancellation.Token()
        token.force_fresh = True
        with cancellation.scope(token):
            page, state = self._read()
            self.assertEqual((state, len(self.live_reads)), ("fetched", 2))
            self.assertEqual(page["acquisition"]["acquisition"], "live_fetch")
            self.assertTrue(page["replaced_fetched_at"])
            again, state_again = self._read()   # same run, same URL: the page just read for this run
            self.assertEqual((state_again, len(self.live_reads)), ("hit", 2))
        _, outside = self._read()   # another run without the option reuses the verified copy
        self.assertEqual((outside, len(self.live_reads)), ("hit", 2))
        other = cancellation.Token()
        other.force_fresh = True
        with cancellation.scope(other):
            _, state_other = self._read()
        self.assertEqual((state_other, len(self.live_reads)), ("fetched", 3), "each run gets its own fresh read")

    def test_force_fresh_in_a_run_records_live_fetch_and_the_default_records_a_hit(self) -> None:
        self._read()
        for force, want_state, want_use in ((False, "hit", "verified_live_cache_hit"), (True, "fetched", "live_fetch")):
            token = cancellation.Token()
            token.force_fresh = force
            record = self._record()
            with cancellation.scope(token):
                result = search_evidence.investigate(
                    [{"id": "c", "claim": "RFC 2606 reserves .test and .example for testing."}],
                    search=lambda q, n: ([{"url": URL, "title": "RFC 2606", "quote": "s"}], None), getter=None,
                    judge="none", cache_dir=self.cache)
            fetch = result["claims"][0]["fetches"][0]
            self.assertEqual((fetch["page_cache"], fetch["acquisition_use"]), (want_state, want_use), force)

    def test_the_recheck_follow_up_requests_force_fresh_and_the_token_carries_it(self) -> None:
        from test_conversations import Calls, _fakes

        calls = Calls()
        search, getter, complete = _fakes(calls)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = check_server.App(search=search, getter=getter, complete=complete, jobs_dir=root / "jobs",
                                   cache_dir=root / "pages", sleeper=lambda s: None, rng=lambda: 0)
            plans: list[dict] = []
            real_spawn = app._spawn

            def spy(job, previous, **plan):
                plans.append(dict(plan))
                real_spawn(job, previous, **plan)
                plans[-1]["token_force_fresh"] = job["token"].force_fresh
            app._spawn = spy
            run = app.start("RFC 2606 reserves example.com for documentation.")
            deadline = time.time() + 20
            while app.snapshot(run["id"])["status"] in {"queued", "running"} and time.time() < deadline:
                time.sleep(0.02)
            gets = calls.get
            follow = app.followup(run["id"], "recheck")
            deadline = time.time() + 20
            while app.snapshot(follow["id"])["status"] in {"queued", "running"} and time.time() < deadline:
                time.sleep(0.02)
            time.sleep(0.1)
            self.assertFalse(plans[0].get("force_fresh"), "an ordinary check does not force fresh reads")
            self.assertTrue(plans[0]["token_force_fresh"] is False)
            self.assertTrue(plans[-1]["force_fresh"])
            self.assertTrue(plans[-1]["token_force_fresh"])
            self.assertGreater(calls.get, gets, "the recheck read the pages again")


if __name__ == "__main__":
    unittest.main()
