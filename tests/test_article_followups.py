"""Slice 15: follow-ups and uploaded evidence for article claims (no network, stub model)."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import check_server  # noqa: E402
from test_conversations import SENTENCE, URL, Calls, _fakes  # noqa: E402

ARTICLE = f"Notes on domains. {SENTENCE} More commentary follows here."


def extract(text, repair):
    return {"claims": [{"source_quote": SENTENCE, "normalized_claim": SENTENCE, "category": "checkable_fact",
                        "missing_context": []}]}


class ArticleFollowupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls = Calls()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.start()

    def start(self) -> None:
        search, getter, complete = _fakes(self.calls)
        self.app = check_server.App(
            search=search, getter=getter, complete=complete, extract=extract, jobs_dir=self.root / "jobs",
            cache_dir=self.root / "pages", sleeper=lambda s: None, rng=lambda: 0,
        )
        self.server = check_server.serve(self.app, 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.store.close()

    def tearDown(self) -> None:
        self.stop()
        self.tmp.cleanup()

    def req(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def wait_article(self, article_id):
        deadline = time.time() + 5
        while time.time() < deadline:
            _, snap = self.req("GET", f"/api/articles/{article_id}")
            if snap["status"] != "running":
                return snap
            time.sleep(0.02)
        raise AssertionError("article stayed running")

    def wait_run(self, run_id):
        deadline = time.time() + 5
        while time.time() < deadline:
            _, view = self.req("GET", f"/api/jobs/{run_id}")
            if view["status"] not in {"running", "cancelling"}:
                return view
            time.sleep(0.02)
        raise AssertionError("run stayed running")

    def checked_article(self):
        _, started = self.req("POST", "/api/articles", {"text": ARTICLE})
        snap = self.wait_article(started["id"])
        cid = snap["candidates"][0]["id"]
        self.req("POST", f"/api/articles/{started['id']}/check", {"ids": [cid]})
        snap = self.wait_article(started["id"])
        self.assertEqual(snap["claims"][0]["verdict"], "supported")
        return started["id"], cid

    def test_offline_follow_ups_reuse_the_saved_claim_with_zero_calls(self) -> None:
        aid, cid = self.checked_article()
        before = (self.calls.search, self.calls.get, self.calls.judge)
        for ftype in ("compare_evidence", "find_primary_source"):
            status, run = self.req("POST", f"/api/articles/{aid}/followup", {"candidate_id": cid, "type": ftype})
            self.assertEqual(status, 202, run)
            self.assertEqual(run["status"], "done")
            self.assertEqual(run["followup_type"], ftype)
            self.assertTrue(any(r["url"] == URL and r["status"] == "reused" for r in run["reuse"]))
        self.assertEqual((self.calls.search, self.calls.get, self.calls.judge), before)
        _, snap = self.req("GET", f"/api/articles/{aid}")
        listed = snap["claims"][0]["followups"]
        self.assertEqual([f["type"] for f in listed], ["compare_evidence", "find_primary_source"])
        self.assertFalse(any(f["stale"] for f in listed))
        self.assertEqual(snap["claims"][0]["verdict"], "supported")  # the article verdict is untouched

    def test_challenge_reuses_saved_pages_and_does_not_send_the_challenge_text(self) -> None:
        aid, cid = self.checked_article()
        gets = self.calls.get
        status, run = self.req("POST", f"/api/articles/{aid}/followup",
                               {"candidate_id": cid, "type": "challenge", "text": "I do not believe this"})
        self.assertEqual(status, 202, run)
        view = self.wait_run(run["id"])
        self.assertEqual(view["status"], "done")
        self.assertEqual(self.calls.get, gets)
        self.assertTrue(any("没有发给模型" in n for n in view["notices"]))
        self.assertTrue(any(r["url"] == URL and r["status"] == "reused" for r in view["reuse"]))

    def test_recheck_reads_again_and_marks_pages_refetched(self) -> None:
        aid, cid = self.checked_article()
        gets = self.calls.get
        _, run = self.req("POST", f"/api/articles/{aid}/followup", {"candidate_id": cid, "type": "recheck"})
        view = self.wait_run(run["id"])
        self.assertGreater(self.calls.get, gets)
        self.assertEqual({r["status"] for r in view["reuse"]}, {"refetched"})

    def test_followups_survive_restart_and_a_recheck_of_the_claim_marks_them_stale(self) -> None:
        aid, cid = self.checked_article()
        self.req("POST", f"/api/articles/{aid}/followup", {"candidate_id": cid, "type": "compare_evidence"})
        self.stop()
        self.start()
        _, snap = self.req("GET", f"/api/articles/{aid}")
        self.assertEqual(len(snap["claims"][0]["followups"]), 1)
        status, _ = self.req("POST", f"/api/articles/{aid}/check", {"ids": [cid], "retry": True})
        self.assertEqual(status, 202)
        snap = self.wait_article(aid)
        self.req("POST", f"/api/articles/{aid}/followup", {"candidate_id": cid, "type": "find_primary_source"})
        _, snap = self.req("GET", f"/api/articles/{aid}")
        stale = {f["type"]: f["stale"] for f in snap["claims"][0]["followups"]}
        self.assertEqual(stale, {"compare_evidence": True, "find_primary_source": False})

    def test_refusals(self) -> None:
        _, started = self.req("POST", "/api/articles", {"text": ARTICLE})
        snap = self.wait_article(started["id"])
        cid = snap["candidates"][0]["id"]
        status, out = self.req("POST", f"/api/articles/{started['id']}/followup", {"candidate_id": cid, "type": "compare_evidence"})
        self.assertEqual(status, 400)  # never selected for checking
        aid, cid = self.checked_article()
        status, _ = self.req("POST", f"/api/articles/{aid}/followup", {"candidate_id": cid, "type": "nope"})
        self.assertEqual(status, 400)
        status, _ = self.req("POST", f"/api/articles/{aid}/followup", {"candidate_id": "zzzz", "type": "compare_evidence"})
        self.assertEqual(status, 400)
        status, _ = self.req("POST", "/api/articles/0123456789abcdef/followup", {"candidate_id": cid, "type": "compare_evidence"})
        self.assertEqual(status, 404)

    def test_idempotency_key_replays_the_same_followup(self) -> None:
        aid, cid = self.checked_article()
        body = {"candidate_id": cid, "type": "compare_evidence", "idempotency_key": "article-fu-0001"}
        _, first = self.req("POST", f"/api/articles/{aid}/followup", body)
        _, second = self.req("POST", f"/api/articles/{aid}/followup", body)
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["idempotent_replay"])

    def test_uploaded_document_is_evidence_for_an_article_claim_with_page_locator(self) -> None:
        aid, cid = self.checked_article()
        calls = (self.calls.search, self.calls.get)
        text = "Reference sheet, page one.\n\n" + SENTENCE
        start = text.index(SENTENCE)
        upload_id = "0123456789abcdef"
        self.app.uploads[upload_id] = {
            "ok": True, "kind": "pdf", "filename": "ref.pdf", "parse_status": "parsed", "text": text,
            "pages": [{"page": 1, "method": "text_layer", "char_start": 0, "char_end": start - 2},
                      {"page": 2, "method": "ocr", "char_start": start, "char_end": len(text)}],
        }
        status, run = self.req("POST", f"/api/articles/{aid}/followup",
                               {"candidate_id": cid, "type": "upload_evidence", "upload_id": upload_id})
        self.assertEqual(status, 202, run)
        view = self.wait_run(run["id"])
        self.assertEqual(view["evidence_scope"], "user_upload")
        self.assertEqual((self.calls.search, self.calls.get), calls)  # only the uploaded file was read
        cite = view["citations"][0]
        self.assertEqual(cite["source_locator"]["pages"][0]["page"], 2)
        self.assertTrue(cite["source_locator"]["ocr"])
        self.assertTrue(any("不是独立来源" in n for n in view["notices"]))
        _, snap = self.req("GET", f"/api/articles/{aid}")
        fu = [f for f in snap["claims"][0]["followups"] if f["type"] == "upload_evidence"][0]
        self.assertEqual(fu["evidence_scope"], "user_upload")
        self.assertEqual(fu["citations"][0]["source_locator"]["pages"][0]["page"], 2)
        self.assertEqual(snap["claims"][0]["verdict"], "supported")
        status, _ = self.req("POST", f"/api/articles/{aid}/followup",
                             {"candidate_id": cid, "type": "upload_evidence", "upload_id": "ffffffffffffffff"})
        self.assertEqual(status, 400)

    def test_the_source_document_itself_is_flagged_as_not_independent(self) -> None:
        text = ARTICLE
        upload_id = "abcdefabcdefabcd"
        document = {"ok": True, "kind": "pdf", "filename": "src.pdf", "parse_status": "parsed", "text": text,
                    "pages": [{"page": 1, "method": "text_layer", "char_start": 0, "char_end": len(text)}]}
        self.app.uploads[upload_id] = document
        _, started = self.req("POST", "/api/articles", {"text": text, "upload_id": upload_id})
        snap = self.wait_article(started["id"])
        cid = snap["candidates"][0]["id"]
        self.req("POST", f"/api/articles/{started['id']}/check", {"ids": [cid]})
        self.wait_article(started["id"])
        _, run = self.req("POST", f"/api/articles/{started['id']}/followup",
                          {"candidate_id": cid, "type": "upload_evidence", "upload_id": upload_id})
        view = self.wait_run(run["id"])
        self.assertTrue(any("文章本身" in n for n in view["notices"]))


if __name__ == "__main__":
    unittest.main()
