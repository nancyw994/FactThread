"""Sprint 1 C + D end to end: FACTTHREAD_OFFLINE dev mode + FACTTHREAD_UNIFIED_INPUT, over real HTTP on 127.0.0.1.

Everything runs under NoNetworkTestCase: any non-loopback socket or curl/wget subprocess fails the test. The judge
is the dry-run provider, search/fetch are the synthetic corpus (web/offline_adapters.py). No model, no key, no web.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("web", "pipeline", "scripts", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import check_server  # noqa: E402
import intent_router  # noqa: E402
import offline_adapters  # noqa: E402
import unified_input  # noqa: E402
from network_guard import NoNetworkTestCase, OutboundNetworkBlocked, no_network  # noqa: E402

BASE = "https://example.com/offline/"
CLAIM = "Mira Selt won the Varnholt Prize in Geology in 2031."
PDF = ROOT / "tests" / "fixtures" / "documents" / "text_two_pages.pdf"


class NetworkGuardTests(unittest.TestCase):
    def test_guard_blocks_outbound_sockets_dns_and_curl_but_not_loopback(self) -> None:
        with no_network() as guard:
            with self.assertRaises(OutboundNetworkBlocked):
                socket.create_connection(("93.184.216.34", 443), timeout=1)
            with self.assertRaises(OutboundNetworkBlocked):
                socket.getaddrinfo("example.com", 443)
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            with self.assertRaises(OutboundNetworkBlocked):
                s.connect(("8.8.8.8", 53))
            s.close()
            with self.assertRaises(OutboundNetworkBlocked):
                subprocess.run(["curl", "-sS", "https://example.com"], check=False)
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            socket.create_connection(listener.getsockname(), timeout=1).close()   # loopback is fine
            listener.close()
        self.assertEqual(len(guard.attempts), 4)
        socket.getaddrinfo("127.0.0.1", 80)   # restored afterwards


class OfflineAdapterTests(NoNetworkTestCase):
    def setUp(self) -> None:
        self.ad = offline_adapters.OfflineAdapters(env={})

    def test_flag_is_off_by_default(self) -> None:
        self.assertFalse(offline_adapters.enabled({}))
        self.assertTrue(offline_adapters.enabled({"FACTTHREAD_OFFLINE": "on"}))
        self.assertFalse(unified_input.enabled({}))

    def test_fake_search_and_fetch_serve_only_the_synthetic_corpus(self) -> None:
        hits, err = self.ad.search("Varnholt Prize Mira Selt", 5)
        self.assertIsNone(err)
        self.assertEqual(hits[0]["url"], BASE + "varnholt-prize-2031")
        self.assertTrue(all(h["url"].startswith(BASE) for h in hits))
        self.assertEqual(self.ad.getter(BASE + "varnholt-prize-2031")["http_status"], 200)
        miss = self.ad.getter("https://news.example.org/real-article")
        self.assertIsNone(miss["http_status"])
        self.assertIn("nothing was fetched", miss["error"])
        self.assertEqual(self.net.attempts, [])

    def test_dry_run_judge_never_returns_a_real_verdict(self) -> None:
        reply = json.loads(self.ad.complete("system", "no packet here"))
        self.assertEqual(reply["verdict"], "insufficient_evidence")
        self.assertIn("DRY RUN", reply["explanation"])

    def test_dry_run_failure_scenarios_raise_like_a_provider(self) -> None:
        import dry_run_provider as dry

        with self.assertRaises(dry.DryRunRateLimit):
            offline_adapters.OfflineAdapters(scenario="rate_limit", env={}).complete("s", "u")
        with self.assertRaises(dry.DryRunProviderError):
            offline_adapters.OfflineAdapters(scenario="error", env={}).complete("s", "u")
        self.assertEqual(offline_adapters.OfflineAdapters(scenario="invalid_json", env={}).complete("s", "u"),
                         "this is not JSON {")
        with self.assertRaises(ValueError):
            offline_adapters.OfflineAdapters(scenario="nope", env={})

    def test_scheduler_wraps_the_dry_run_judge_when_enabled(self) -> None:
        ad = offline_adapters.OfflineAdapters(env={"FACTTHREAD_SCHEDULER": "on", "FACTTHREAD_SCHED_DRY_RUN_RPM": "600"})
        self.assertIsNotNone(ad._scheduler)
        json.loads(ad.complete("s", "u"))
        self.assertEqual(ad._scheduler.requests_sent, 1)

    def test_fake_extract_quotes_the_text_verbatim(self) -> None:
        text = "The Civic Party won 169 seats in Norland. Short one. Mira Selt won the prize in 2031."
        claims = self.ad.extract(text)["claims"]
        self.assertEqual([c["source_quote"] for c in claims],
                         ["The Civic Party won 169 seats in Norland.", "Mira Selt won the prize in 2031."])


class UnifiedHttpTests(NoNetworkTestCase):
    """The offline dev server end to end, with its own data directories."""

    def setUp(self) -> None:
        self.env = mock.patch.dict(os.environ, {"FACTTHREAD_OFFLINE": "1", "FACTTHREAD_UNIFIED_INPUT": "1"})
        self.env.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.app = check_server._offline_app(self.root)
        self.server = check_server.serve(self.app, 0)
        self.port = self.server.server_address[1]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.env.stop()
        self.tmp.cleanup()

    # ------------------------------------------------------------------ helpers
    def call(self, method: str, path: str, body=None, raw: bytes | None = None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=hdrs)
        res = conn.getresponse()
        payload = res.read()
        conn.close()
        try:
            return res.status, json.loads(payload)
        except ValueError:
            return res.status, payload

    def send(self, **body):
        return self.call("POST", "/api/unified", body)

    def wait_run(self, run_id: str) -> dict:
        for _ in range(400):
            status, view = self.call("GET", f"/api/jobs/{run_id}")
            if view.get("status") not in ("running", "cancelling"):
                return view
            time.sleep(0.02)
        self.fail("run did not finish")

    def wait_article(self, article_id: str, done=("extracted", "done", "error")) -> dict:
        for _ in range(400):
            status, view = self.call("GET", f"/api/articles/{article_id}")
            if view.get("status") in done:
                return view
            time.sleep(0.02)
        self.fail("article did not finish")

    # ------------------------------------------------------------------ tests
    def test_offline_app_uses_its_own_data_directories(self) -> None:
        base = self.root / "data" / "offline"
        self.assertEqual(self.app.db_path, base / "factthread.db")
        self.assertEqual(self.app.jobs_dir, base / "jobs")
        self.assertEqual(self.app.uploads_dir, base / "uploads")
        self.assertEqual(self.app.cache_dir, base / "cache")
        self.assertTrue(self.app.offline)

    def test_page_and_state_endpoint(self) -> None:
        status, body = self.call("GET", "/unified")
        self.assertEqual(status, 200)
        self.assertIn(b"unified input", body)
        status, state = self.call("GET", "/api/unified/state")
        self.assertEqual((status, state["offline"], state["active_run_id"]), (200, True, None))

    def test_single_claim_runs_end_to_end_with_the_dry_run_judge(self) -> None:
        status, r = self.send(text=CLAIM, mode="quick")
        self.assertEqual((status, r["state"], r["decision"]["intent"], r["action"]), (202, "dispatched", "check_claim",
                                                                                     "start_check"))
        view = self.wait_run(r["result"]["run_id"])
        self.assertEqual(view["status"], "done")
        self.assertEqual(view.get("mode"), "quick")
        self.assertEqual(view["verdict"], "insufficient_evidence")
        self.assertIn("DRY RUN", view.get("explanation") or "")
        ad = self.app.offline_adapters
        self.assertTrue(ad.searches)
        self.assertTrue(all(u.startswith(BASE) for u in ad.fetches))
        self.assertGreaterEqual(len(ad.provider.calls), 1)
        self.assertEqual(self.net.attempts, [])
        # follow-ups on the active run, recorded as state
        status, f = self.send(text="compare the evidence")
        self.assertEqual((f["state"], f["action"]), ("dispatched", "followup:compare_evidence"))
        self.wait_run(f["result"]["run_id"])
        status, rc = self.send(text="recheck")
        self.assertEqual((rc["state"], rc["action"]), ("dispatched", "followup:recheck"))
        self.wait_run(rc["result"]["run_id"])
        # Sprint 2: "why?" is answered from the saved record: no model call, no retrieval, no new run
        calls, searches, fetches = len(ad.provider.calls), len(ad.searches), len(ad.fetches)
        status, why = self.send(text="why?")
        self.assertEqual((why["state"], why["action"]), ("dispatched", "record_answer:why"))
        self.assertFalse(why["result"]["new_task"])
        self.assertNotIn("run_id", why["result"])
        answer = why["result"]["answer"]
        self.assertEqual((answer["model_called"], answer["new_retrieval"]), (False, False))
        self.assertIn("DRY RUN", answer["text"])
        self.assertEqual((len(ad.provider.calls), len(ad.searches), len(ad.fetches)), (calls, searches, fetches))
        _, state = self.call("GET", "/api/unified/state")
        self.assertEqual(state["active_run_id"], rc["result"]["run_id"])
        self.assertEqual([h["intent"] for h in state["history"]],
                         ["check_claim", "followup", "recheck", "record_answer"])

    def test_clarification_starts_nothing_until_the_user_chooses(self) -> None:
        status, r = self.send(urls=[BASE + "norland-assembly-election"])
        self.assertEqual((status, r["state"]), (200, "needs_clarification"))
        self.assertEqual(self.app.jobs, {})
        self.assertEqual(self.app.offline_adapters.fetches, [])
        labels = [o["intent"] for o in r["decision"]["options"]]
        self.assertEqual(labels, ["check_document", "inspect_source"])
        _, bad = self.send(choice=1, pending_id="000000000000")
        self.assertEqual(bad["state"], "invalid")
        status, chosen = self.send(choice=1, pending_id=r["pending_id"])
        self.assertEqual((chosen["state"], chosen["action"]), ("dispatched", "inspect_source"))
        x = chosen["result"]["inspection"]
        self.assertEqual((x["http_status"], x["ok"]), (200, True))
        self.assertIn("no verdict", x["note"])
        self.assertNotIn("verdict", x)
        self.assertEqual(self.app.jobs, {})   # inspection never starts a check

    def test_unsupported_and_invalid_requests_never_start_work(self) -> None:
        for body, state in ((dict(text="Is it true that Mira Selt won the Varnholt Prize in 2031?",
                                  urls=[BASE + "varnholt-prize-2031"]), "unsupported"),
                            (dict(text="who published this?", intent="inspect_source"), "unsupported"),
                            (dict(text=""), "invalid"), (dict(urls=["ftp://x"]), "invalid"),
                            (dict(text="recheck it"), "needs_clarification")):
            with self.subTest(body=body):
                status, r = self.send(**body)
                self.assertEqual((status, r["state"]), (200, state))
        self.assertEqual(self.app.jobs, {})
        self.assertEqual(self.app.offline_adapters.fetches, [])

    def test_sprint2_document_loop_in_one_conversation(self) -> None:
        """URL only -> suggested "Check this article" -> extract -> check one claim, then all -> record answers on a
        document claim (no model call) -> a recheck on that claim explicitly starts a new task. No /article page."""
        ad = self.app.offline_adapters
        _, conv = self.call("POST", "/api/conversations", {"title": "doc demo"})
        url = BASE + "norland-week-in-review"
        status, r = self.send(text=url, conversation_id=conv["id"])
        self.assertEqual(r["state"], "needs_clarification")
        self.assertEqual(r["decision"]["options"][0]["label"], "Check this article")
        self.assertTrue(r["decision"]["options"][0]["default"])
        status, r = self.send(text=url, conversation_id=conv["id"], choice=0, pending_id=r["pending_id"])
        self.assertEqual((r["state"], r["action"], r["result"]["new_task"]), ("dispatched", "extract_claims", True))
        aid = r["result"]["article_id"]
        article = self.wait_article(aid)
        ids = [c["id"] for c in article["candidates"]]
        self.assertGreaterEqual(len(ids), 2)
        self.call("POST", f"/api/articles/{aid}/check", {"ids": ids[:1]})            # one claim
        article = self.wait_article(aid, done=("done", "error"))
        self.assertEqual([c["candidate_id"] for c in article["claims"] if c.get("verdict")], ids[:1])
        rest, size = ids[1:], article["max_select"]        # "all": the UI sends batches of max_select
        for i in range(0, len(rest), size):
            status, _ = self.call("POST", f"/api/articles/{aid}/check", {"ids": rest[i:i + size]})
            self.assertEqual(status, 202)
            article = self.wait_article(aid, done=("done", "error"))
        self.assertEqual(sorted(c["candidate_id"] for c in article["claims"] if c.get("verdict")), sorted(ids))
        calls, fetches = len(ad.provider.calls), len(ad.fetches)
        for text, kind in (("why?", "why"), ("show sources", "sources"), ("show original excerpt", "excerpt"),
                           ("what is uncertain?", "uncertain"), ("explain the warning", "warning"),
                           ("show evidence", "evidence")):
            status, a = self.send(text=text, conversation_id=conv["id"], target_article_id=aid,
                                  target_candidate_id=ids[0])
            with self.subTest(text=text):
                self.assertEqual((a["state"], a["action"]), ("dispatched", f"record_answer:{kind}"))
                self.assertEqual(a["result"]["answer"]["record"], {"article_id": aid, "candidate_id": ids[0]})
                self.assertFalse(a["result"]["new_task"])
        warning = self.send(text="explain the warning", conversation_id=conv["id"], target_article_id=aid,
                            target_candidate_id=ids[0])[1]["result"]["answer"]
        self.assertEqual(warning["items"][0]["code"], "input_article_only")   # only the article itself was cited
        self.assertEqual((len(ad.provider.calls), len(ad.fetches)), (calls, fetches))
        status, rc = self.send(text="recheck", conversation_id=conv["id"], target_article_id=aid,
                               target_candidate_id=ids[0])
        self.assertEqual((rc["state"], rc["action"], rc["result"]["new_task"]), ("dispatched", "followup:recheck", True))
        view = self.wait_run(rc["result"]["run_id"])
        self.assertEqual(view["followup_type"], "recheck")
        self.assertGreater(len(ad.provider.calls), calls)
        self.assertEqual(self.net.attempts, [])

    def test_record_answer_on_an_unfinished_document_claim_is_refused(self) -> None:
        status, r = self.send(text="check this article " + BASE + "norland-week-in-review")
        aid = r["result"]["article_id"]
        article = self.wait_article(aid)
        status, a = self.send(text="why?", target_article_id=aid, target_candidate_id=article["candidates"][0]["id"])
        self.assertEqual(a["state"], "error")
        self.assertIn("no finished result", a["result"]["error"])

    def test_document_url_extracts_claims_then_the_existing_article_flow_checks_them(self) -> None:
        status, r = self.send(text="fact-check this article", urls=[BASE + "norland-week-in-review"])
        self.assertEqual((r["state"], r["action"]), ("dispatched", "extract_claims"))
        article = self.wait_article(r["result"]["article_id"])
        self.assertEqual(article["status"], "extracted")
        ids = [c["id"] for c in article["candidates"]][:2]
        self.assertEqual(len(article["candidates"]), 4)
        status, _ = self.call("POST", f"/api/articles/{article['id']}/check", {"ids": ids})
        self.assertEqual(status, 202)
        done = self.wait_article(article["id"], done=("done", "error"))
        self.assertEqual(done["status"], "done")
        self.assertEqual(self.net.attempts, [])

    def test_pasted_long_text_is_a_document(self) -> None:
        text = " ".join(["The Civic Party won 169 seats in the Assembly of Norland.",
                         "A majority required 172 seats in the Assembly.", "Turnout was 71 percent in the referendum.",
                         "Mira Selt won the Varnholt Prize in Geology in 2031."])
        status, r = self.send(text=text)
        self.assertEqual((r["decision"]["rule"], r["action"]), ("R10-long-text", "extract_claims"))
        self.assertEqual(self.wait_article(r["result"]["article_id"])["status"], "extracted")

    def test_uploaded_pdf_can_be_inspected_or_checked(self) -> None:
        status, up = self.call("POST", "/api/upload", raw=PDF.read_bytes(),
                               headers={"Content-Type": "application/octet-stream", "X-Filename": "two.pdf"})
        self.assertEqual(status, 200, up)
        att = {"upload_id": up["upload_id"], "kind": "pdf", "filename": "two.pdf"}
        _, r = self.send(text="summarize this document", attachments=[att])
        self.assertEqual((r["state"], r["action"]), ("dispatched", "inspect_source"))
        self.assertEqual(r["result"]["inspection"]["kind"], "upload")
        self.assertIn("authenticity_notice", r["result"]["inspection"])
        _, r = self.send(text="check the claims in this file", attachments=[att])
        self.assertEqual((r["state"], r["action"]), ("dispatched", "extract_claims"))
        self.assertIn(self.wait_article(r["result"]["article_id"])["status"], ("extracted", "error"))

    def test_upload_as_evidence_for_the_active_run(self) -> None:
        _, r = self.send(text=CLAIM)
        self.wait_run(r["result"]["run_id"])
        status, up = self.call("POST", "/api/upload", raw=PDF.read_bytes(),
                               headers={"Content-Type": "application/octet-stream", "X-Filename": "ev.pdf"})
        att = {"upload_id": up["upload_id"], "kind": "pdf", "filename": "ev.pdf"}
        _, f = self.send(text="use this as evidence", attachments=[att])
        self.assertEqual((f["state"], f["action"]), ("dispatched", "followup:upload_evidence"))
        self.assertEqual(self.wait_run(f["result"]["run_id"])["status"], "done")

    def test_conversation_mode_records_messages(self) -> None:
        status, conv = self.call("POST", "/api/conversations", {"title": "offline"})
        _, r = self.send(text=CLAIM, conversation_id=conv["id"])
        self.assertEqual(r["state"], "dispatched")
        self.wait_run(r["result"]["run_id"])
        _, full = self.call("GET", f"/api/conversations/{conv['id']}")
        self.assertTrue(any(m.get("run_id") == r["result"]["run_id"] for m in full["messages"]))
        status, missing = self.send(text=CLAIM, conversation_id="ffffffffffffffff")
        self.assertEqual(status, 404)


class FlagOffTests(NoNetworkTestCase):
    def test_unified_endpoints_do_not_exist_with_the_flag_off(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FACTTHREAD_UNIFIED_INPUT", None)
            with tempfile.TemporaryDirectory() as tmp:
                app = check_server.App(jobs_dir=Path(tmp) / "jobs", cache_dir=Path(tmp) / "pages")
                server = check_server.serve(app, 0)
                port = server.server_address[1]
                try:
                    for method, path, body in (("GET", "/unified", None), ("GET", "/api/unified/state", None),
                                               ("POST", "/api/unified", b"{}")):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        conn.request(method, path, body=body, headers={"Host": f"127.0.0.1:{port}",
                                                                       "Content-Type": "application/json"})
                        res = conn.getresponse()
                        res.read()
                        self.assertEqual(res.status, 404, path)
                        conn.close()
                    self.assertIsNone(getattr(app, "_unified", None))
                    self.assertFalse(getattr(app, "offline", False))
                finally:
                    server.shutdown()
                    server.server_close()


class DispatchMatrixTests(NoNetworkTestCase):
    """Each ready intent calls exactly one existing App method; non-ready decisions call none."""

    def test_matrix(self) -> None:
        app = mock.MagicMock()
        app._mine.return_value = True
        app.snapshot.return_value = {"status": "done", "kind": "check", "claim": CLAIM}
        app.start.return_value = {"id": "r1"}
        app.followup.return_value = {"id": "r2"}
        app.fetch_article.return_value = {"ok": True, "text": "Body text here. More body.", "final_url": BASE + "x"}
        app.article_view.side_effect = lambda v: {"id": "a1"}
        app.get_document.return_value = {"ok": True, "text": "Doc text.", "filename": "d.pdf"}
        s = unified_input.UnifiedSessions(app)
        cases = [({"text": CLAIM}, "start"), ({"text": "fact-check this article", "urls": [BASE + "x"]}, "fetch_article"),
                 ({"text": "inspect", "urls": [BASE + "x"]}, "fetch_article"), ({"text": "recheck"}, "followup"),
                 ({"text": "compare the evidence"}, "followup")]
        for payload, method in cases:
            with self.subTest(payload=payload):
                app.reset_mock(return_value=False, side_effect=False)
                out = s.handle(payload)
                self.assertEqual(out["state"], "dispatched", out)
                getattr(app, method).assert_called()
        app.reset_mock(return_value=False, side_effect=False)
        for payload in ({"text": "why?"}, {"urls": [BASE + "x"]}, {"text": "hi"},
                        {"text": "Is it true that Mira Selt won the prize in 2031?", "urls": [BASE + "x"]}):
            s.handle(payload)
        for name in ("start", "followup", "fetch_article", "post_message", "get_document"):
            getattr(app, name).assert_not_called()
        app.articles.start_extract.assert_not_called()


if __name__ == "__main__":
    unittest.main()
