"""Slice 14: request guards, token auth + ownership, rate limiting, headers, redacted logs, safe errors."""

from __future__ import annotations

import http.client
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import check_server  # noqa: E402
import security  # noqa: E402
from test_conversations import SENTENCE, Calls, _fakes  # noqa: E402

TOKENS = {"alice": "alice-token-0123456789", "bob": "bob-token-9876543210"}


class Server:
    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        env = dict(env or {})
        if env.get(security.AUTH_ENV) == "token":
            path = root / "tokens.json"
            path.write_text(json.dumps({security.hash_token(t): u for u, t in TOKENS.items()}), encoding="utf-8")
            env[security.TOKENS_ENV] = str(path)
        self.calls = Calls()
        search, getter, complete = _fakes(self.calls)
        with mock.patch.dict(os.environ, env):
            self.app = check_server.App(search=search, getter=getter, complete=complete, jobs_dir=root / "jobs",
                                        cache_dir=root / "pages", sleeper=lambda s: None, rng=lambda: 0)
        self.server = check_server.serve(self.app, 0)
        self.port = self.server.server_address[1]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.store.close()
        self.tmp.cleanup()

    def req(self, method, path, payload=None, *, user=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        body = raw if raw is not None else (None if payload is None else json.dumps(payload).encode("utf-8"))
        sent = {"Content-Type": "application/json"} if body is not None else {}
        if user:
            sent["Authorization"] = f"Bearer {TOKENS[user]}"
        sent.update(headers or {})
        conn.request(method, path, body=body, headers=sent)
        response = conn.getresponse()
        data = response.read().decode("utf-8")
        conn.close()
        try:
            parsed = json.loads(data)
        except ValueError:
            parsed = data
        return response.status, parsed, dict(response.getheaders())

    def wait(self, run_id, user=None):
        for _ in range(300):
            status, view, _ = self.req("GET", f"/api/jobs/{run_id}", user=user)
            if status == 200 and view.get("status") not in ("running",):
                return view
            time.sleep(0.02)
        raise AssertionError("run did not finish")


class GuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.s = Server()

    def tearDown(self) -> None:
        self.s.close()

    def test_foreign_host_is_refused_dns_rebinding(self) -> None:
        status, _, _ = self.s.req("GET", "/api/conversations", headers={"Host": "evil.example:80"})
        self.assertEqual(status, 421)

    def test_cross_site_post_is_refused_and_same_origin_allowed(self) -> None:
        status, _, _ = self.s.req("POST", "/api/conversations", {"title": "x"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.s.req("POST", "/api/conversations", {"title": "x"}, headers={"Origin": "null"})
        self.assertEqual(status, 403)
        status, _, _ = self.s.req("POST", "/api/conversations", {"title": "x"},
                                  headers={"Origin": f"http://127.0.0.1:{self.s.port}"})
        self.assertEqual(status, 201)

    def test_form_encoded_post_is_refused(self) -> None:
        status, _, _ = self.s.req("POST", "/api/jobs", raw=b"claim=x",
                                  headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 415)
        status, _, _ = self.s.req("POST", "/api/jobs", raw=b'{"claim":"x"}', headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertEqual(self.s.calls.search, 0)

    def test_bad_ids_and_security_headers(self) -> None:
        status, _, _ = self.s.req("GET", "/api/jobs/..%2F..%2Fetc")
        self.assertEqual(status, 404)
        status, _, headers = self.s.req("GET", "/chat")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertIn("frame-ancestors 'none'", headers.get("Content-Security-Policy", ""))
        _, _, api_headers = self.s.req("GET", "/api/conversations")
        self.assertEqual(api_headers.get("Referrer-Policy"), "no-referrer")

    def test_rate_limit_returns_429_with_retry_after(self) -> None:
        self.s.app.limiter = security.RateLimiter(2)
        codes = [self.s.req("POST", "/api/fetch-article", {"url": "http://127.0.0.1/x"})[0] for _ in range(3)]
        self.assertNotEqual(codes[0], 429)
        self.assertEqual(codes[2], 429)
        status, body, headers = self.s.req("POST", "/api/fetch-article", {"url": "http://127.0.0.1/x"})
        self.assertEqual(status, 429)
        self.assertGreaterEqual(int(headers["Retry-After"]), 1)
        self.assertIn("retry_after_s", body)
        # reading is never rate limited
        self.assertEqual(self.s.req("GET", "/api/conversations")[0], 200)

    def test_unexpected_error_is_a_safe_500_and_the_log_is_redacted(self) -> None:
        secret = "gsk_" + "A" * 40

        def boom(*_a, **_k):
            raise RuntimeError(f"provider said api_key={secret}")

        self.s.app.list_conversations = boom  # type: ignore[method-assign]
        stderr = io.StringIO()
        with redirect_stderr(stderr), mock.patch.object(security, "ACCESS_LOG", True):
            status, body, _ = self.s.req("GET", "/api/conversations")
        self.assertEqual(status, 500)
        self.assertNotIn(secret, json.dumps(body))
        self.assertNotIn("Traceback", json.dumps(body))
        log = stderr.getvalue()
        self.assertIn("[error]", log)
        self.assertIn("[access] GET /api/conversations 500", log)
        self.assertNotIn(secret, log)


class RedactTests(unittest.TestCase):
    def test_key_like_strings_are_removed(self) -> None:
        for text in ["gsk_" + "x1" * 20, "sk-or-v1-" + "a" * 30, "csk-" + "b" * 30, "Authorization: Bearer abcdefghijkl",
                     "api_key=hello1234", '"token": "zzzzzzzz"', "password=hunter22"]:
            self.assertNotIn(text.split()[-1].split("=")[-1].strip('"'), security.redact(f"before {text} after"))
        self.assertEqual(security.redact("GET /api/jobs/abc 200"), "GET /api/jobs/abc 200")

    def test_origin_rules(self) -> None:
        self.assertTrue(security.origin_ok(None, None, "127.0.0.1:1"))
        self.assertTrue(security.origin_ok("http://127.0.0.1:1", None, "127.0.0.1:1"))
        self.assertFalse(security.origin_ok("http://127.0.0.1:2", None, "127.0.0.1:1"))
        self.assertFalse(security.origin_ok(None, "https://evil.example/page", "127.0.0.1:1"))

    def test_rate_limiter_refills(self) -> None:
        clock = [0.0]
        limiter = security.RateLimiter(60, clock=lambda: clock[0])
        for _ in range(60):
            self.assertIsNone(limiter.take("k"))
        self.assertIsNotNone(limiter.take("k"))
        clock[0] += 1.0
        self.assertIsNone(limiter.take("k"))
        self.assertIsNone(security.RateLimiter(0).take("k"))


class AuthOwnershipTests(unittest.TestCase):
    def test_session_requires_valid_token_and_sets_http_only_cookie(self) -> None:
        server = Server({security.AUTH_ENV: "token"})
        try:
            self.assertEqual(server.req("POST", "/api/session")[0], 401)
            self.assertEqual(server.req("POST", "/api/session", headers={"Authorization": "Bearer invalid-token-123456"})[0], 401)
            self.assertEqual(server.req("POST", "/api/session", user="alice", headers={"Origin": "https://evil.example"})[0], 403)
            status, _, headers = server.req("POST", "/api/session", user="alice")
            self.assertEqual(status, 200)
            cookie = headers["Set-Cookie"]
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Strict", cookie)
            self.assertEqual(server.req("GET", "/api/conversations", headers={"Cookie": cookie.split(';')[0]})[0], 200)
        finally:
            server.close()

    def setUp(self) -> None:
        self.s = Server({security.AUTH_ENV: "token"})

    def tearDown(self) -> None:
        self.s.close()

    def test_rename_is_persistent_and_requires_conversation_ownership(self) -> None:
        status, conv, _ = self.s.req("POST", "/api/conversations", {"title": "Original"}, user="alice")
        self.assertEqual(status, 201)
        path = "/api/conversations/" + conv["id"] + "/rename"
        self.assertEqual(self.s.req("POST", path, {"title": "Other"}, user="bob")[0], 404)
        self.assertEqual(self.s.req("POST", path, {"title": "Revised"}, user="alice")[0], 200)
        self.assertEqual(self.s.req("GET", "/api/conversations/" + conv["id"], user="alice")[1]["title"], "Revised")
        self.assertEqual(self.s.req("POST", path, {"title": "  "}, user="alice")[0], 400)

    def test_unified_state_requires_conversation_ownership(self) -> None:
        with mock.patch.dict(os.environ, {"FACTTHREAD_UNIFIED_INPUT": "on"}):
            status, conversation, _ = self.s.req("POST", "/api/conversations", {"title": "private"}, user="alice")
            self.assertEqual(status, 201)
            path = "/api/unified/state?conversation_id=" + conversation["id"]
            self.assertEqual(self.s.req("GET", path, user="alice")[0], 200)
            self.assertEqual(self.s.req("GET", path, user="bob")[0], 404)

    def test_clarification_result_is_owned_by_requester(self) -> None:
        self.s.app.store.set_owner("run", "original", "alice")
        with mock.patch.object(self.s.app, "clarify", return_value={"id": "clarified"}):
            status, _, _ = self.s.req("POST", "/api/jobs/original/clarify", {"choice": "answer", "answer": "example"}, user="alice")
        self.assertEqual(status, 202)
        self.assertEqual(self.s.app.store.owner_of("run", "clarified"), "alice")

    def test_no_or_wrong_token_is_401(self) -> None:
        self.assertEqual(self.s.req("GET", "/api/conversations")[0], 401)
        self.assertEqual(self.s.req("GET", "/api/conversations", headers={"Authorization": "Bearer nope-nope-nope"})[0], 401)
        self.assertEqual(self.s.req("GET", "/api/conversations", user="alice")[0], 200)

    def test_objects_are_private_to_their_owner(self) -> None:
        status, conv, _ = self.s.req("POST", "/api/conversations", {"title": "mine"}, user="alice")
        self.assertEqual(status, 201)
        status, out, _ = self.s.req("POST", f"/api/conversations/{conv['id']}/messages",
                                    {"text": SENTENCE, "idempotency_key": "key-0001"}, user="alice")
        self.assertEqual(status, 202)
        run_id = out["run"]["id"]
        self.s.wait(run_id, user="alice")
        # bob sees nothing of alice's: list, conversation, run, events, export, follow-up, delete
        self.assertEqual(self.s.req("GET", "/api/conversations", user="bob")[1]["conversations"], [])
        self.assertEqual(len(self.s.req("GET", "/api/conversations", user="alice")[1]["conversations"]), 1)
        for method, path in [("GET", f"/api/conversations/{conv['id']}"), ("GET", f"/api/jobs/{run_id}"),
                             ("GET", f"/api/jobs/{run_id}/events"), ("GET", f"/api/jobs/{run_id}/export"),
                             ("DELETE", f"/api/jobs/{run_id}"), ("DELETE", f"/api/conversations/{conv['id']}")]:
            self.assertEqual(self.s.req(method, path, user="bob")[0], 404, path)
        self.assertEqual(self.s.req("POST", f"/api/jobs/{run_id}/followup", {"type": "compare_evidence"}, user="bob")[0], 404)
        self.assertEqual(self.s.req("POST", f"/api/conversations/{conv['id']}/messages", {"text": "x"}, user="bob")[0], 404)
        # bob's own identical claim gets his own run, not alice's
        status, bob_view, _ = self.s.req("POST", "/api/jobs", {"claim": SENTENCE, "idempotency_key": "key-0001"}, user="bob")
        self.assertEqual(status, 202)
        self.assertNotEqual(bob_view["id"], run_id)
        self.assertEqual(self.s.req("GET", f"/api/jobs/{bob_view['id']}", user="bob")[0], 200)
        self.assertEqual(self.s.req("GET", f"/api/jobs/{bob_view['id']}", user="alice")[0], 404)
        # alice can still delete her own
        self.assertEqual(self.s.req("DELETE", f"/api/conversations/{conv['id']}", user="alice")[0], 200)

    def test_english_markdown_download_works_without_custom_header(self) -> None:
        status, job, _ = self.s.req("POST", "/api/jobs", {"claim": SENTENCE}, user="alice")
        self.assertEqual(status, 202)
        self.s.wait(job["id"], user="alice")
        status, body, _ = self.s.req("GET", f"/api/jobs/{job['id']}/export?format=md&lang=en", user="alice")
        self.assertEqual(status, 200)
        self.assertIn("# FactThread check record", body)
        self.assertIn(SENTENCE, body)

    def test_another_users_upload_cannot_be_referenced(self) -> None:
        self.s.app.store.set_owner("upload", "0123456789abcdef", "alice")
        status, _, _ = self.s.req("POST", "/api/articles", {"text": "Some text.", "upload_id": "0123456789abcdef"}, user="bob")
        self.assertEqual(status, 404)

    def test_original_file_requires_both_article_and_upload_ownership(self) -> None:
        data = b"%PDF-1.4\nsynthetic-document\n"
        self.s.app.ingest = lambda _data, _name: {"ok": True, "kind": "pdf", "filename": "synthetic.pdf", "text": SENTENCE,
                                                   "sha256": hashlib.sha256(data).hexdigest(), "pages": []}
        self.s.app.articles.extract_complete = lambda _text, _repair: {"claims": []}
        status, uploaded, _ = self.s.req("POST", "/api/upload", user="alice", raw=data,
                                         headers={"Content-Type": "application/octet-stream", "X-Filename": "synthetic.pdf"})
        self.assertEqual(status, 200)
        status, article, _ = self.s.req("POST", "/api/articles", {"text": SENTENCE, "upload_id": uploaded["upload_id"]}, user="alice")
        self.assertEqual(status, 202)
        path = "/api/articles/" + article["id"] + "/original"
        self.assertEqual(self.s.req("GET", path, user="bob")[0], 404)
        self.assertEqual(self.s.req("DELETE", path, user="bob")[0], 404)
        status, body, headers = self.s.req("GET", path, user="alice")
        self.assertEqual((status, body, headers["Content-Type"]), (200, data.decode(), "application/pdf"))
        self.assertEqual(self.s.req("DELETE", path, user="alice")[0], 200)
        self.assertEqual(self.s.req("GET", path, user="alice")[0], 404)

    def test_other_users_article_and_clarification_endpoints_are_denied(self) -> None:
        self.s.app.store.set_owner("article", "article123", "alice")
        self.s.app.store.set_owner("run", "run123", "alice")
        requests = [("GET", "/api/articles/article123", None),
                    ("GET", "/api/articles/article123/report?format=md", None),
                    ("POST", "/api/articles/article123/check", {}),
                    ("POST", "/api/articles/article123/followup", {}),
                    ("POST", "/api/articles/article123/cancel", {}),
                    ("POST", "/api/articles/article123/continue", {}),
                    ("POST", "/api/jobs/run123/clarify", {"choice": "answer", "answer": "x"}),
                    ("POST", "/api/jobs/run123/cancel", {}),
                    ("POST", "/api/jobs/run123/feedback", {"rating": "helpful"})]
        for method, path, payload in requests:
            with self.subTest(path=path):
                self.assertEqual(self.s.req(method, path, payload, user="bob")[0], 404)

    def test_database_and_derived_upload_permissions_are_private(self) -> None:
        self.assertEqual(self.s.app.db_path.stat().st_mode & 0o777, 0o600)
        for folder in (self.s.app.jobs_dir, self.s.app.runs_dir, self.s.app.uploads_dir, self.s.app.cache_dir):
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.s.app.ingest = lambda _data, _filename: {"ok": True, "text": "synthetic", "pages": []}
        result = self.s.app.upload(b"synthetic", "fixture.pdf")
        path = self.s.app.uploads_dir / (result["upload_id"] + ".json")
        self.assertEqual(self.s.app.uploads_dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.s.app.record_feedback({"note": "synthetic"}, owner="alice")
        self.assertEqual((self.s.app.jobs_dir.parent / "feedback.jsonl").stat().st_mode & 0o777, 0o600)

    def test_authenticated_articles_do_not_share_fetch_provenance(self) -> None:
        self.assertIsNone(self.s.app.articles.fetch_lookup)

    def test_product_cache_is_private_and_not_legacy_evaluation_cache(self) -> None:
        self.assertEqual(self.s.app.cache_dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.s.app.articles.cache_dir, self.s.app.cache_dir)

    def test_auth_on_without_a_token_file_refuses_to_start(self) -> None:
        with mock.patch.dict(os.environ, {security.AUTH_ENV: "token"}):
            os.environ.pop(security.TOKENS_ENV, None)
            with self.assertRaises(SystemExit):
                security.Auth()


if __name__ == "__main__":
    unittest.main()


class RetentionTests(unittest.TestCase):
    def test_purge_removes_only_old_finished_history(self) -> None:
        s = Server()
        try:
            status, conv, _ = s.req("POST", "/api/conversations", {"title": "old"})
            status, out, _ = s.req("POST", f"/api/conversations/{conv['id']}/messages", {"text": SENTENCE})
            s.wait(out["run"]["id"])
            status, fresh, _ = s.req("POST", "/api/conversations", {"title": "new"})
            s.app.store._exec("UPDATE conversations SET updated_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (conv["id"],))
            dry = s.app.purge_older_than(30)
            self.assertEqual((dry["conversations"], dry["apply"]), (1, False))
            self.assertIsNotNone(s.app.store.get_conversation(conv["id"]))
            done = s.app.purge_older_than(30, apply=True)
            self.assertEqual(done["conversations"], 1)
            self.assertIsNone(s.app.store.get_conversation(conv["id"]))
            self.assertIsNotNone(s.app.store.get_conversation(fresh["id"]))
            self.assertEqual(s.req("GET", f"/api/jobs/{out['run']['id']}")[0], 404)
            with self.assertRaises(ValueError):
                s.app.purge_older_than(0)
        finally:
            s.close()
