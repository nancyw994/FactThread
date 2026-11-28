"""Slice 12: SQLite history, SSE events, cancel, follow-ups, upload-as-evidence, export, deletion."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))

import cancellation  # noqa: E402
import check_server  # noqa: E402
import injection  # noqa: E402

SENTENCE = "RFC 2606 reserves example.com for documentation."
PAGE = f"<html><title>RFC 2606</title><body><p>{SENTENCE}</p></body></html>"
URL = "https://example.com/rfc2606"


def _hits(query=None, limit=None):
    return [{"url": URL, "title": "RFC 2606", "quote": "snippet"}], None


class Calls:
    def __init__(self) -> None:
        self.search = 0
        self.get = 0
        self.judge = 0
        self.skeptic = 0


def _fakes(calls: Calls, *, search_gate=None, judge_gate=None, verdict="supported"):
    def search(query, limit):
        calls.search += 1
        if search_gate is not None:
            search_gate.wait(5)
        return _hits()

    def getter(url):
        calls.get += 1
        return {"http_status": 200, "final_url": url, "raw": PAGE, "truncated": False, "error": None}

    def complete(system, user):
        if "skeptic" in system:  # counter-search query generation (pipeline/skeptic.py)
            calls.skeptic += 1
            return json.dumps({"adversarial": "example.com reserved domain official", "neutral": "RFC 2606 reserved names"})
        packet = injection.packet_from_user(user)
        calls.judge += 1
        if judge_gate is not None:
            judge_gate.wait(5)
        span = packet["supplied_spans"][0]
        return json.dumps({"verdict": verdict, "explanation": "The fetched sentence states it.",
                           "evidence_refs": [span], "limitations": []})

    return search, getter, complete


class Env:
    def __init__(self, calls: Calls | None = None, root: Path | None = None, **gates) -> None:
        self.calls = calls or Calls()
        self.tmp = None
        if root is None:
            self.tmp = tempfile.TemporaryDirectory()
            root = Path(self.tmp.name)
        self.root = root
        search, getter, complete = _fakes(self.calls, **gates)
        self.app = check_server.App(
            search=search, getter=getter, complete=complete, jobs_dir=root / "jobs", cache_dir=root / "pages",
            sleeper=lambda s: None, rng=lambda: 0,
        )
        self.server = check_server.serve(self.app, 0)
        host, port = self.server.server_address
        self.base = f"http://{host}:{port}"

    def close(self, cleanup: bool = True) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.store.close()
        if cleanup and self.tmp is not None:
            self.tmp.cleanup()

    def req(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read().decode("utf-8")
                return response.status, (json.loads(raw) if raw.startswith(("{", "[")) else raw)
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def wait(self, run_id, statuses=("done",), timeout=5.0):
        deadline = time.time() + timeout
        last = {}
        while time.time() < deadline:
            _, last = self.req("GET", f"/api/jobs/{run_id}")
            if last.get("status") in statuses:
                return last
            time.sleep(0.02)
        raise AssertionError(f"run stayed {last.get('status')}: {last}")


class ConversationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = Env()

    def tearDown(self) -> None:
        self.env.close()

    def _conversation(self):
        status, conv = self.env.req("POST", "/api/conversations", {"title": ""})
        self.assertEqual(status, 201)
        return conv["id"]

    def _check(self, cid):
        status, out = self.env.req("POST", f"/api/conversations/{cid}/messages", {"text": SENTENCE})
        self.assertEqual(status, 202, out)
        return self.env.wait(out["run"]["id"])

    def test_history_survives_a_restart(self) -> None:
        cid = self._conversation()
        done = self._check(cid)
        self.assertEqual(done["verdict"], "supported")
        root = self.env.root
        self.env.close(cleanup=False)
        again = Env(root=root)
        try:
            status, conv = again.req("GET", f"/api/conversations/{cid}")
            self.assertEqual(status, 200)
            self.assertEqual([m["role"] for m in conv["messages"]], ["user", "assistant"])
            self.assertEqual(conv["title"], SENTENCE)
            restored = conv["runs"][done["id"]]
            self.assertEqual(restored["verdict"], "supported")
            self.assertEqual(restored["citations"][0]["quote"], SENTENCE)
            # Asking the same claim again reuses the stored run and makes no new calls.
            status, out = again.req("POST", f"/api/conversations/{cid}/messages", {"text": SENTENCE})
            self.assertTrue(out["run"]["reused"])
            self.assertEqual((again.calls.search, again.calls.get, again.calls.judge), (0, 0, 0))
        finally:
            again.close()
            self.env.tmp.cleanup()

    def test_a_run_in_flight_at_shutdown_comes_back_interrupted_without_a_verdict(self) -> None:
        self.env.app.store.create_run("deadbeefdeadbeef", kind="check", claim=SENTENCE, status="running")
        root = self.env.root
        self.env.close(cleanup=False)
        again = Env(root=root)
        try:
            _, view = again.req("GET", "/api/jobs/deadbeefdeadbeef")
            self.assertEqual(view["status"], "interrupted")
            self.assertIsNone(view["verdict"])
        finally:
            again.close()
            self.env.tmp.cleanup()

    def test_idempotency_key_returns_the_same_run(self) -> None:
        cid = self._conversation()
        body = {"text": SENTENCE, "idempotency_key": "client-key-0001"}
        _, first = self.env.req("POST", f"/api/conversations/{cid}/messages", body)
        _, second = self.env.req("POST", f"/api/conversations/{cid}/messages", body)
        self.assertEqual(first["run"]["id"], second["run"]["id"])
        self.assertTrue(second["idempotent_replay"])
        self.env.wait(first["run"]["id"])
        _, conv = self.env.req("GET", f"/api/conversations/{cid}")
        self.assertEqual(len(conv["messages"]), 2)

    def test_sse_streams_stages_result_and_done(self) -> None:
        gate = threading.Event()
        self.env.close()
        self.env = Env(search_gate=gate)
        _, run = self.env.req("POST", "/api/jobs", {"claim": SENTENCE})
        lines = []

        def read():
            with urllib.request.urlopen(f"{self.env.base}/api/jobs/{run['id']}/events", timeout=10) as response:
                self.assertTrue(response.headers["Content-Type"].startswith("text/event-stream"))
                for raw in response:
                    lines.append(raw.decode("utf-8").rstrip("\n"))

        reader = threading.Thread(target=read)
        reader.start()
        time.sleep(0.2)
        gate.set()
        reader.join(10)
        self.assertFalse(reader.is_alive())
        events = [line.removeprefix("event: ") for line in lines if line.startswith("event: ")]
        self.assertIn("stage", events)
        self.assertIn("result", events)
        self.assertEqual(events[-1], "status")
        self.assertIn('"done"', [line for line in lines if line.startswith("data: ")][-1])
        stage_data = [json.loads(l[6:]) for l, e in zip(lines[1:], lines) if e == "event: stage"]
        self.assertTrue(all("verdict" not in json.dumps(d) for d in stage_data))
        # Resume after the last id: nothing is replayed.
        last_id = [l for l in lines if l.startswith("id: ")][-1][4:]
        with urllib.request.urlopen(f"{self.env.base}/api/jobs/{run['id']}/events?after={last_id}", timeout=5) as response:
            self.assertNotIn("event:", response.read().decode("utf-8"))

    def test_cancel_during_search_stops_fetch_and_judge(self) -> None:
        gate = threading.Event()
        self.env.close()
        self.env = Env(search_gate=gate)
        _, run = self.env.req("POST", "/api/jobs", {"claim": SENTENCE})
        time.sleep(0.1)
        status, out = self.env.req("POST", f"/api/jobs/{run['id']}/cancel", {})
        self.assertEqual(status, 202)
        self.assertEqual(out["status"], "cancelling")
        gate.set()  # the in-flight search returns; its answer must be discarded
        view = self.env.wait(run["id"], ("cancelled",))
        self.assertIsNone(view["verdict"])
        self.assertEqual(self.env.calls.search, 1)
        self.assertEqual((self.env.calls.get, self.env.calls.judge), (0, 0))
        self.assertFalse((self.env.root / "jobs" / f"{run['id']}.json").exists())
        status, _ = self.env.req("POST", f"/api/jobs/{run['id']}/cancel", {})
        self.assertEqual(status, 409)

    def test_cancel_while_the_judge_answers_publishes_no_verdict(self) -> None:
        gate = threading.Event()
        self.env.close()
        self.env = Env(judge_gate=gate)
        _, run = self.env.req("POST", "/api/jobs", {"claim": SENTENCE})
        deadline = time.time() + 5
        while self.env.calls.judge == 0 and time.time() < deadline:
            time.sleep(0.01)
        self.env.req("POST", f"/api/jobs/{run['id']}/cancel", {})
        gate.set()  # the model answers "supported" after the cancel
        view = self.env.wait(run["id"], ("cancelled",))
        self.assertIsNone(view["verdict"])
        self.assertIsNone(view["explanation"])
        row = self.env.app.store.get_run(run["id"])
        self.assertEqual(row["status"], "cancelled")
        self.assertIsNone(row["pipeline"])
        self.assertIsNone(row["view"]["verdict"])
        self.assertIsNone(row["view"]["explanation"])

    def test_cancellation_token_blocks_calls_and_wakes_sleep(self) -> None:
        token = cancellation.Token()
        called = []
        guarded = cancellation.guard(lambda: called.append(1))
        sleep = cancellation.sleeper(time.sleep)
        with cancellation.scope(token):
            guarded()
            token.cancel()
            with self.assertRaises(cancellation.Cancelled):
                guarded()
            started = time.monotonic()
            with self.assertRaises(cancellation.Cancelled):
                sleep(30)
            self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(called, [1])
        self.assertFalse(issubclass(cancellation.Cancelled, Exception))

    def test_compare_and_primary_source_follow_ups_are_offline_and_list_reuse(self) -> None:
        cid = self._conversation()
        done = self._check(cid)
        before = (self.env.calls.search, self.env.calls.get, self.env.calls.judge)
        for ftype in ("compare_evidence", "find_primary_source"):
            _, out = self.env.req("POST", f"/api/conversations/{cid}/messages",
                                  {"followup": {"type": ftype, "run_id": done["id"]}})
            view = out["run"]
            self.assertEqual(view["status"], "done")
            self.assertEqual(view["parent_run_id"], done["id"])
            row = next(r for r in view["reuse"] if r["url"] == URL)
            self.assertEqual(row["status"], "reused")
            self.assertTrue(row["fetched_at"])
            self.assertEqual(view["answer"]["type"], ftype)
        self.assertTrue(view["answer"]["summary"])
        self.assertEqual((self.env.calls.search, self.env.calls.get, self.env.calls.judge), before)

    def test_challenge_rejudges_saved_pages_without_refetching(self) -> None:
        cid = self._conversation()
        done = self._check(cid)
        gets = self.env.calls.get
        _, out = self.env.req("POST", f"/api/conversations/{cid}/messages",
                              {"text": "I think this is wrong", "followup": {"type": "challenge", "run_id": done["id"]}})
        view = self.env.wait(out["run"]["id"])
        self.assertEqual(view["followup_type"], "challenge")
        original = [row for row in view["reuse"] if row["url"] == URL]
        self.assertEqual(original[0]["status"], "reused")
        self.assertEqual(self.env.calls.get, gets)  # the page cache served the saved copy
        self.assertGreaterEqual(self.env.calls.skeptic, 1)  # independent counter-search ran
        self.assertTrue(any("没有发给模型" in n for n in view["notices"]))

    def test_recheck_reads_pages_again(self) -> None:
        cid = self._conversation()
        done = self._check(cid)
        gets = self.env.calls.get
        _, out = self.env.req("POST", f"/api/conversations/{cid}/messages",
                              {"followup": {"type": "recheck", "run_id": done["id"], "as_of": "2020-01-01"}})
        view = self.env.wait(out["run"]["id"])
        self.assertGreater(self.env.calls.get, gets)
        self.assertEqual({r["status"] for r in view["reuse"]}, {"refetched"})
        self.assertTrue(any("今天的版本" in n for n in view["notices"]))
        status, bad = self.env.req("POST", f"/api/conversations/{cid}/messages",
                                   {"followup": {"type": "recheck", "run_id": done["id"], "as_of": "yesterday"}})
        self.assertEqual(status, 400)

    def test_uploaded_document_as_evidence_has_page_provenance_and_no_web_calls(self) -> None:
        claim = "The Harbor Lights Festival first opened in 1998."
        text = "Harbor Lights Festival notes, page one.\n\n" + claim
        start = text.index(claim)
        document = {
            "ok": True, "kind": "pdf", "filename": "notes.pdf", "parse_status": "parsed", "text": text,
            "pages": [
                {"page": 1, "method": "text_layer", "char_start": 0, "char_end": start - 2},
                {"page": 2, "method": "text_layer", "char_start": start, "char_end": len(text)},
            ],
        }
        upload_id = "0123456789abcdef"
        self.env.app.uploads[upload_id] = document
        cid = self._conversation()
        _, out = self.env.req("POST", f"/api/conversations/{cid}/messages", {
            "followup": {"type": "upload_evidence", "upload_id": upload_id, "claim": claim}})
        view = self.env.wait(out["run"]["id"])
        self.assertEqual(view["verdict"], "supported")
        self.assertEqual(view["evidence_scope"], "user_upload")
        citation = view["citations"][0]
        self.assertEqual(citation["role"], "user_upload")
        self.assertEqual(citation["url"], "")
        self.assertEqual(citation["source_locator"]["pages"][0]["page"], 2)
        self.assertEqual((self.env.calls.search, self.env.calls.get), (0, 0))
        self.assertTrue(any("不是独立来源" in n for n in view["notices"]))
        status, _ = self.env.req("POST", f"/api/conversations/{cid}/messages", {
            "followup": {"type": "upload_evidence", "upload_id": "ffffffffffffffff", "claim": SENTENCE}})
        self.assertEqual(status, 400)

    def test_export_feedback_and_delete(self) -> None:
        cid = self._conversation()
        done = self._check(cid)
        status, md = self.env.req("GET", f"/api/jobs/{done['id']}/export?format=md")
        self.assertEqual(status, 200)
        self.assertIn(SENTENCE, md)
        self.assertIn("支持", md)
        _, js = self.env.req("GET", f"/api/runs/{done['id']}/export")
        self.assertEqual(js["run"]["id"], done["id"])
        status, _ = self.env.req("POST", f"/api/jobs/{done['id']}/feedback", {"rating": "helpful"})
        self.assertEqual(status, 201)
        status, _ = self.env.req("POST", f"/api/jobs/{done['id']}/feedback", {"rating": "bogus"})
        self.assertEqual(status, 400)
        checkpoint = self.env.root / "jobs" / f"{done['id']}.json"
        self.assertTrue(checkpoint.exists())
        status, out = self.env.req("DELETE", f"/api/conversations/{cid}")
        self.assertEqual((status, out["runs_deleted"]), (200, 1))
        self.assertFalse(checkpoint.exists())
        self.assertIsNone(self.env.app.store.get_run(done["id"]))
        self.assertEqual(self.env.app.store.events(done["id"]), [])
        status, _ = self.env.req("GET", f"/api/jobs/{done['id']}")
        self.assertEqual(status, 404)
        status, _ = self.env.req("GET", f"/api/conversations/{cid}")
        self.assertEqual(status, 404)

    def test_chat_page_uses_server_history_sse_cancel_and_follow_ups(self) -> None:
        page = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
        for needle in ("EventSource", "/cancel", "/api/conversations", "idempotency_key", "compare_evidence",
                       "find_primary_source", "challenge", "recheck", "upload_evidence", "export?format=md"):
            self.assertIn(needle, page)

    def test_db_is_gitignored(self) -> None:
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("data/web/factthread.db", ignore)


if __name__ == "__main__":
    unittest.main()
