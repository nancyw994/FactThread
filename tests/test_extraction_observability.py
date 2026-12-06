"""Article/PDF claim extraction observability (product path: web/articles.provider_extract -> llm_client -> scheduler).

A fake OpenAI client stands in for Cerebras: no network (NoNetworkTestCase), no key file read (a placeholder key is
set in the environment and the fake never sends it anywhere), and the scheduler ledger lives in a temporary folder.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import articles  # noqa: E402
import cancellation  # noqa: E402
import evidence_ids  # noqa: E402
import llm_client  # noqa: E402
from network_guard import NoNetworkTestCase  # noqa: E402

ARTICLE = ("Page one says the bridge opened in 1932. "
           "The bridge is 503 metres long. "
           "Page two says the bridge carried 160,000 vehicles a day in 2019.")
Q1, Q2, Q3 = "the bridge opened in 1932.", "The bridge is 503 metres long.", "the bridge carried 160,000 vehicles a day in 2019."


def claim(quote: str) -> dict:
    return {"id": "c", "source_quote": quote, "normalized_claim": quote, "category": "checkable_fact",
            "missing_context": [], "verification_scope": "external_fact"}


GOOD = json.dumps({"claims": [claim(Q1), claim(Q2), claim(Q3)]})
DRAFT = "We need to output JSON. Draft: " + json.dumps({"claims": [claim(Q1)]}) + " Now refine each rule"


def reply(content, finish="stop", prompt=2400, completion=900, reasoning=500, reasoning_text=None) -> dict:
    return {"content": content, "finish": finish, "prompt": prompt, "completion": completion, "reasoning": reasoning,
            "reasoning_text": reasoning_text}


class FakeClient:
    """Records every request's parameters (never the messages' text) and answers from a script."""

    def __init__(self, script: list[dict]):
        self.script = list(script)
        self.sent: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(with_raw_response=self))

    def create(self, **kwargs):
        self.sent.append({k: v for k, v in kwargs.items() if k != "messages"}
                         | {"message_chars": sum(len(m["content"]) for m in kwargs["messages"])})
        r = self.script.pop(0)
        usage = {"prompt_tokens": r["prompt"], "completion_tokens": r["completion"],
                 "total_tokens": r["prompt"] + r["completion"],
                 "completion_tokens_details": {"reasoning_tokens": r["reasoning"]}}
        message = SimpleNamespace(content=r["content"], reasoning=r["reasoning_text"], model_extra={})
        parsed = SimpleNamespace(
            choices=[SimpleNamespace(finish_reason=r["finish"], message=message)], model="gpt-oss-120b",
            usage=SimpleNamespace(model_dump=lambda: dict(usage), model_extra={}, total_tokens=usage["total_tokens"]))
        return SimpleNamespace(status_code=200, headers={}, parse=lambda: parsed)


class ExtractionCase(NoNetworkTestCase):
    max_tokens = "178785"

    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger_dir = Path(self.tmp.name) / "ledger"
        env = {
            "FACTTHREAD_SCHEDULER": "1", "FACTTHREAD_PROVIDER": "cerebras", "FACTTHREAD_OPENROUTER_FALLBACK": "0",
            "FACTTHREAD_ALLOW_PAID": "0", "FACTTHREAD_OFFLINE": "0", "FACTTHREAD_ALPHA": "0",
            "FACTTHREAD_SCHED_ON_RATE_LIMIT": "stop", "FACTTHREAD_SCHED_ON_SERVER_ERROR": "stop",
            "FACTTHREAD_SCHED_STATE_DIR": str(self.ledger_dir),
            "FACTTHREAD_SCHED_CEREBRAS_RPM": "6000",   # the observed 5 rpm default would space test requests 12 s apart
            "FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS": "10", "FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS": self.max_tokens,
            "CEREBRAS_API_KEY": "offline-test-placeholder",   # not a key: the fake client sends nothing anywhere
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        saved = (dict(llm_client._SCHEDULERS), dict(llm_client._POOLS))
        llm_client._SCHEDULERS.clear()
        llm_client._POOLS.clear()

        def restore() -> None:
            llm_client._SCHEDULERS.clear()
            llm_client._SCHEDULERS.update(saved[0])
            llm_client._POOLS.clear()
            llm_client._POOLS.update(saved[1])
        self.addCleanup(restore)

    def fake(self, *script: dict) -> FakeClient:
        client = FakeClient(list(script))
        patcher = mock.patch.object(llm_client, "_client", lambda target, timeout=None: client)
        patcher.start()
        self.addCleanup(patcher.stop)
        return client

    def run_book(self, *, document: dict | None = None, text: str = ARTICLE) -> tuple[dict, dict]:
        folder = Path(self.tmp.name) / "articles"
        book = articles.ArticleBook(view=lambda *a, **k: {}, articles_dir=folder,
                                    documents=(lambda uid: document) if document else None)
        snap = book.start_extract(text, upload_id="0123456789abcdef" if document else None)
        for _ in range(500):
            snap = book.snapshot(snap["id"])
            if snap["status"] != "running":
                break
            time.sleep(0.01)
        path = folder / f"{snap['id']}.json"
        saved: dict = {}
        for _ in range(500):   # the status flips under the lock just before the file is written
            if path.exists():
                saved = json.loads(path.read_text(encoding="utf-8"))
                if saved.get("status") == snap["status"]:
                    break
            time.sleep(0.01)
        return snap, saved

    def ledger(self) -> dict:
        files = [p for p in self.ledger_dir.glob("*.json") if not p.name.startswith("pool__")]
        if not files:
            return {"requests_sent": 0, "tokens_charged": 0, "entries": []}
        state = json.loads(files[0].read_text(encoding="utf-8"))
        return {"requests_sent": state.get("requests_sent"), "tokens_charged": state.get("tokens_charged"),
                "entries": list((state.get("ledger") or {}).values())}


class ExtractionObservabilityTests(ExtractionCase):
    def test_normal_json_is_extracted_with_a_labelled_ledger_entry_and_a_private_call_record(self) -> None:
        client = self.fake(reply(GOOD))
        snap, saved = self.run_book()
        self.assertEqual((snap["status"], snap["extraction_status"]), ("extracted", "completed"))
        self.assertEqual(len(snap["candidates"]), 3)
        self.assertEqual(len(client.sent), 1)
        call = saved["extraction_calls"][0]
        self.assertEqual(call["raw_output"], GOOD)
        self.assertEqual((call["finish_reason"], call["reasoning_tokens"], call["purpose"]), ("stop", 500, "extraction"))
        self.assertEqual(call["article_id"], snap["id"])
        self.assertTrue(call["ledger_request_id"])
        entry = self.ledger()["entries"][0]
        self.assertEqual((entry["purpose"], entry["article_id"], entry["run_id"]),
                         ("extraction", snap["id"], f"article-{snap['id']}-extract"))
        self.assertEqual((entry["status"], entry["tokens_charged"], entry["usage_reported"], entry["charge_basis"]),
                         ("ok", 3300, 3300, "actual_usage"))
        self.assertGreater(entry["reserved_tokens"], articles.EXTRACTION_MAX_COMPLETION_TOKENS)
        self.assertEqual(call["ledger_request_id"], entry.get("request_id") or call["ledger_request_id"])

    def test_reasoning_that_exhausts_the_budget_is_a_truncation_not_an_extraction(self) -> None:
        # the unchanged parser would have accepted the reasoning draft that llm_client substitutes for empty content
        self.assertEqual(len(articles._parse_extract(DRAFT)["claims"]), 1)
        client = self.fake(reply("", finish="length", completion=4096, reasoning=4096, reasoning_text=DRAFT))
        snap, saved = self.run_book()
        self.assertEqual((snap["status"], snap["extraction_status"]), ("error", "output_truncated"))
        self.assertEqual(snap["candidates"], [])
        self.assertIn("reasoning_tokens=4096", snap["error"])
        self.assertEqual(len(client.sent), 1)   # no repair request
        call = saved["extraction_calls"][0]
        self.assertEqual((call["content_source"], call["reasoning_text"]), ("reasoning", DRAFT))
        self.assertEqual(self.ledger()["entries"][0]["tokens_charged"], 6496)

    def test_finish_reason_length_with_truncated_content_fails_explicitly(self) -> None:
        truncated = GOOD[: len(GOOD) // 2]
        client = self.fake(reply(truncated, finish="length", completion=4096, reasoning=3500))
        snap, saved = self.run_book()
        self.assertEqual(snap["extraction_status"], "output_truncated")
        self.assertEqual(snap["candidates"], [])
        self.assertIn("finish_reason=length", snap["error"])
        self.assertEqual(snap["extraction_diagnostics"][-1]["stage"], "output_truncated")
        self.assertEqual(saved["extraction_calls"][0]["raw_output"], truncated)
        self.assertEqual(len(client.sent), 1)

    def test_empty_content_fails_explicitly(self) -> None:
        client = self.fake(reply("", completion=300, reasoning=300))
        snap, _ = self.run_book()
        self.assertEqual(snap["extraction_status"], "empty_content")
        self.assertEqual(snap["candidates"], [])
        self.assertEqual(len(client.sent), 1)

    def test_invalid_json_is_a_parse_failure_without_a_new_request(self) -> None:
        client = self.fake(reply("Here are the claims: c1 the bridge"))
        snap, saved = self.run_book()
        self.assertEqual(snap["extraction_status"], "parse_failed")
        self.assertEqual(snap["candidates"], [])
        self.assertEqual(len(client.sent), 1)
        self.assertEqual(saved["extraction_calls"][0]["raw_output"], "Here are the claims: c1 the bridge")

    def test_pdf_candidates_keep_their_page_and_exact_source_range(self) -> None:
        self.fake(reply(GOOD))
        page_one = "Page one says the bridge opened in 1932. The bridge is 503 metres long. "
        document = {"ok": True, "kind": "pdf", "filename": "bridge.pdf", "text": ARTICLE, "pages": [
            {"page": 1, "method": "text_layer", "char_start": 0, "char_end": len(page_one)},
            {"page": 2, "method": "text_layer", "char_start": len(page_one), "char_end": len(ARTICLE)}]}
        snap, _ = self.run_book(document=document)
        located = {c["source_quote"]: c["source_locator"] for c in snap["candidates"]}
        self.assertEqual({q: [p["page"] for p in loc["pages"]] for q, loc in located.items()},
                         {Q1: [1], Q2: [1], Q3: [2]})
        self.assertEqual(located[Q3]["label"], "第 2 页")
        for candidate in snap["candidates"]:
            for start, end in candidate["source_ranges"]:
                self.assertEqual(ARTICLE[start:end], candidate["source_quote"])

    def test_ledger_matches_the_requests_sent(self) -> None:
        client = self.fake(reply(GOOD), reply(GOOD, prompt=2000, completion=700))
        self.run_book()
        self.run_book(text=ARTICLE + " The bridge is painted red.")
        ledger = self.ledger()
        self.assertEqual(ledger["requests_sent"], len(client.sent))
        self.assertEqual(len(ledger["entries"]), len(client.sent))
        self.assertEqual(ledger["tokens_charged"], sum(e["tokens_charged"] for e in ledger["entries"]))
        self.assertEqual(ledger["tokens_charged"], 3300 + 2700)
        self.assertTrue(all(e.get("purpose") == "extraction" and e.get("article_id") for e in ledger["entries"]))

    def test_extraction_calls_stay_out_of_the_page_snapshot(self) -> None:
        self.fake(reply(GOOD, reasoning_text="private reasoning"))
        snap, saved = self.run_book()
        shown = json.dumps(snap, ensure_ascii=False)
        self.assertNotIn("extraction_calls", shown)
        self.assertNotIn("raw_output", shown)
        self.assertNotIn("private reasoning", shown)
        self.assertEqual(saved["extraction_calls"][0]["reasoning_text"], "private reasoning")


class OverBudgetTests(ExtractionCase):
    max_tokens = "3000"   # smaller than one extraction reservation

    def test_over_budget_request_is_refused_before_anything_is_sent(self) -> None:
        client = self.fake(reply(GOOD))
        snap, _ = self.run_book()
        self.assertEqual(snap["extraction_status"], "request_failed")
        self.assertEqual(client.sent, [])
        ledger = self.ledger()
        self.assertEqual((ledger["requests_sent"], ledger["tokens_charged"]), (0, 0))
        entry = ledger["entries"][0]
        self.assertEqual((entry["status"], entry["purpose"], entry["charge_basis"], entry["tokens_charged"]),
                         ("budget_exhausted", "extraction", "none", 0))


class AdaptiveJudgeLabelTests(NoNetworkTestCase):
    def test_evidence_id_judge_requests_carry_their_purpose(self) -> None:
        import test_evidence_ids as fixtures

        seen: list[dict] = []

        class Labelled(fixtures.Scripted):
            def __call__(self, system, user):
                seen.append(cancellation.current_labels())
                return super().__call__(system, user)

        ids = [span["evidence_id"] for span in fixtures.spans()]
        bogus = evidence_ids.span_id(fixtures.SID_A, fixtures.sha("x"), 0, 1)
        model = Labelled(fixtures.reply("refuted", [bogus]), fixtures.reply("insufficient_evidence", [ids[1]]))
        judged = evidence_ids.judge_with_ids(fixtures.row(), fixtures.BODIES, complete=model, pages=fixtures.PAGES)
        self.assertEqual([labels.get("purpose") for labels in seen], ["initial", "repair"])
        self.assertEqual(judged["verdict"], "insufficient_evidence")


if __name__ == "__main__":
    unittest.main()
