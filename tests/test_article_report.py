"""Slice 15: article report (header, caveats, export), fetch provenance, paywall and content-type notices."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import article_report  # noqa: E402
import article_text as at  # noqa: E402
import check_server  # noqa: E402
import test_article_followups as followups  # noqa: E402
from test_article_text import _sibling_page  # noqa: E402
from test_conversations import SENTENCE, Calls, _fakes  # noqa: E402

TWO_CLAIMS = (
    f"{SENTENCE} In my view this is the most sensible policy ever written. "
    "Commentators expect the registry to grow next year."
)


def two_claim_extract(text, repair):
    def claim(quote, category, selected=True):
        return {"source_quote": quote, "normalized_claim": quote, "category": category, "missing_context": []}

    return {"claims": [
        claim(SENTENCE, "checkable_fact"),
        claim("In my view this is the most sensible policy ever written.", "opinion"),
        claim("Commentators expect the registry to grow next year.", "prediction"),
    ]}


class ReportTests(followups.ArticleFollowupTests):
    """Reuses the harness of the follow-up tests (same fakes, same server)."""

    def start(self) -> None:
        search, getter, complete = _fakes(self.calls)
        self.app = check_server.App(
            search=search, getter=getter, complete=complete, extract=two_claim_extract, jobs_dir=self.root / "jobs",
            cache_dir=self.root / "pages", sleeper=lambda s: None, rng=lambda: 0,
        )
        self.server = check_server.serve(self.app, 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    # the inherited follow-up tests are not repeated here
    test_offline_follow_ups_reuse_the_saved_claim_with_zero_calls = None
    test_challenge_reuses_saved_pages_and_does_not_send_the_challenge_text = None
    test_recheck_reads_again_and_marks_pages_refetched = None
    test_followups_survive_restart_and_a_recheck_of_the_claim_marks_them_stale = None
    test_refusals = None
    test_idempotency_key_replays_the_same_followup = None
    test_uploaded_document_is_evidence_for_an_article_claim_with_page_locator = None
    test_the_source_document_itself_is_flagged_as_not_independent = None

    def raw(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as response:
            return response.status, response.headers["Content-Type"], response.read().decode("utf-8")

    def extracted(self):
        _, started = self.req("POST", "/api/articles", {"text": TWO_CLAIMS})
        return started["id"], self.wait_article(started["id"])

    def test_header_counts_what_was_checked_skipped_and_never_scores_the_article(self) -> None:
        aid, snap = self.extracted()
        by_type = {c["fact_type"]: c["id"] for c in snap["candidates"]}
        self.req("POST", f"/api/articles/{aid}/check", {"ids": [by_type["checkable_fact"]]})
        self.wait_article(aid)
        _, _, body = self.raw(f"/api/articles/{aid}/report")
        report = json.loads(body)["report"]
        head = report["header"]
        self.assertEqual((head["detected"], head["checked"], head["skipped"], head["failed"], head["pending"]), (3, 1, 2, 0, 0))
        self.assertEqual(head["by_verdict"], {"supported": 1})
        self.assertEqual(head["skipped_by_reason"], {"观点": 1, "预测": 1})
        self.assertIsNone(head["overall_score"])
        self.assertNotIn("%", json.dumps(head))
        states = {row["fact_type"]: row["state"] for row in report["claims"]}
        self.assertEqual(states, {"checkable_fact": "checked", "opinion": "skipped", "prediction": "skipped"})
        checked = next(r for r in report["claims"] if r["state"] == "checked")
        self.assertEqual(checked["citations"][0]["quote"], SENTENCE)
        text = " ".join(report["caveats"])
        self.assertIn("没有给整篇文章打总分", text)
        self.assertIn("2 条候选论点没有被核查", text)

    def test_markdown_export_and_followups_and_upload_caveat(self) -> None:
        aid, snap = self.extracted()
        cid = next(c["id"] for c in snap["candidates"] if c["fact_type"] == "checkable_fact")
        self.req("POST", f"/api/articles/{aid}/check", {"ids": [cid]})
        self.wait_article(aid)
        self.req("POST", f"/api/articles/{aid}/followup", {"candidate_id": cid, "type": "compare_evidence"})
        status, ctype, md = self.raw(f"/api/articles/{aid}/report?format=md")
        self.assertEqual(status, 200)
        self.assertTrue(ctype.startswith("text/markdown"))
        for needle in ("# FactThread 文章核查报告", "提取到 3 条候选；已核查 1", "结论：支持", "追问 对比证据", SENTENCE):
            self.assertIn(needle, md)
        self.assertNotIn("总分：", md.replace("没有给整篇文章打总分", ""))

    def test_cancelled_or_unfinished_claims_show_as_pending_not_failed(self) -> None:
        aid, snap = self.extracted()
        cid = next(c["id"] for c in snap["candidates"] if c["fact_type"] == "checkable_fact")
        view = self.app.article_view(self.app.articles.snapshot(aid))
        view["claims"] = [{"candidate_id": cid, "claim": SENTENCE, "verdict": None, "verdict_label": "判断：等待重试",
                           "assessment": {"workflow_state": "pending"}, "followups": []}]
        view["cancelled"] = True
        report = article_report.build(view)
        self.assertEqual(report["header"]["pending"], 1)
        self.assertEqual(report["header"]["failed"], 0)
        self.assertTrue(any("取消过" in c for c in report["caveats"]))
        view["claims"][0]["assessment"] = {"workflow_state": "failed", "reason_code": "retrieval_failed"}
        failed = article_report.build(view)
        self.assertEqual(failed["header"]["failed"], 1)
        self.assertTrue(any("不是对论点的判断" in c for c in failed["caveats"]))

    def test_unknown_article_report_is_404(self) -> None:
        status, _ = self.req("GET", "/api/articles/0123456789abcdef/report")
        self.assertEqual(status, 404)


class FetchProvenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.pages = {"https://news.example/story": {"http_status": 200, "final_url": "https://news.example/story",
                                                      "raw": _sibling_page(), "content_type": "text/html"}}
        self.app = check_server.App(getter=lambda url: self.pages[url], extract=two_claim_extract,
                                    jobs_dir=root / "jobs", cache_dir=root / "pages")
        self.server = check_server.serve(self.app, 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.store.close()
        self.tmp.cleanup()

    def post(self, path, body):
        request = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def wait(self, article_id):
        import time
        for _ in range(250):
            with urllib.request.urlopen(f"{self.base}/api/articles/{article_id}") as response:
                snap = json.loads(response.read())
            if snap["status"] != "running":
                return snap
            time.sleep(0.02)
        raise AssertionError("still running")

    def test_fetched_text_carries_read_time_and_fingerprint_into_the_article_and_report(self) -> None:
        status, fetched = self.post("/api/fetch-article", {"url": "https://news.example/story"})
        self.assertEqual(status, 200)
        self.assertRegex(fetched["fetched_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(len(fetched["content_sha256"]), 64)
        _, started = self.post("/api/articles", {"text": fetched["text"], "article_source_url": "https://news.example/story"})
        snap = self.wait(started["id"])
        self.assertEqual(snap["source_fetch"]["content_sha256"], fetched["content_sha256"])
        self.assertEqual(snap["source_fetch"]["fetched_at"], fetched["fetched_at"])
        with urllib.request.urlopen(f"{self.base}/api/articles/{started['id']}/report?format=md") as response:
            md = response.read().decode()
        self.assertIn(fetched["content_sha256"][:16], md)
        # an edited text was not fetched by the server: no provenance is claimed for it
        _, edited = self.post("/api/articles", {"text": fetched["text"] + " Added by the user."})
        self.assertIsNone(self.wait(edited["id"])["source_fetch"])

    def test_provenance_survives_a_restart(self) -> None:
        _, fetched = self.post("/api/fetch-article", {"url": "https://news.example/story"})
        _, started = self.post("/api/articles", {"text": fetched["text"]})
        self.wait(started["id"])
        again = check_server.App(jobs_dir=Path(self.tmp.name) / "jobs", cache_dir=Path(self.tmp.name) / "pages")
        try:
            self.assertEqual(again.articles.snapshot(started["id"])["source_fetch"]["fetched_at"], fetched["fetched_at"])
        finally:
            again.store.close()


class NoticeTests(unittest.TestCase):
    def fetch(self, **response):
        base = {"http_status": 200, "final_url": "https://news.example/x", "raw": ""}
        base.update(response)
        return at.fetch_article("https://news.example/x", getter=lambda url: base)

    def test_pdf_and_image_urls_point_to_upload_and_are_not_parsed_as_html(self) -> None:
        pdf = self.fetch(content_type="application/pdf", raw="%PDF-1.7 not html")
        self.assertFalse(pdf["ok"])
        self.assertEqual(pdf["reason"], "content_type")
        self.assertIn("上传文件", pdf["error"])
        image = self.fetch(content_type="image/png", raw="x")
        self.assertIn("OCR", image["error"])
        other = self.fetch(content_type="application/json", raw="{}")
        self.assertIn("不是网页", other["error"])

    def test_html_unknown_and_xhtml_types_are_read(self) -> None:
        for kind in ("text/html", "application/xhtml+xml", None):
            self.assertTrue(self.fetch(content_type=kind, raw=_sibling_page())["ok"], kind)

    def test_paywall_signals_warn_when_text_was_read_and_explain_when_it_was_not(self) -> None:
        walled = _sibling_page().replace("</body>", '<div class="paywall-gate">Subscribe to continue reading</div></body>')
        ok = self.fetch(raw=walled)
        self.assertTrue(ok["ok"])
        self.assertTrue(ok["paywall_suspected"])
        self.assertTrue(ok["paywall_signals"])
        self.assertFalse(self.fetch(raw=_sibling_page())["paywall_suspected"])
        teaser = ('<html><head><script type="application/ld+json">{"isAccessibleForFree": "False"}</script></head>'
                  "<body><p>One teaser paragraph only, with a handful of words in it.</p></body></html>")
        failed = self.fetch(raw=teaser)
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["paywall_suspected"])
        self.assertIn("订阅墙", failed["error"])
        self.assertIn("不会绕过", failed["error"])
        refused = self.fetch(http_status=402, raw='<p class="paywall">Pay</p>', error="HTTP 402")
        self.assertTrue(refused["paywall_suspected"])
        self.assertIn("不会绕过", refused["error"])
        plain = self.fetch(http_status=404, raw="", error="HTTP 404")
        self.assertNotIn("paywall_suspected", plain)

    def test_the_paywall_prompt_is_not_part_of_the_extracted_article(self) -> None:
        walled = _sibling_page().replace("</body>", "<p>Subscribe to continue reading, or sign in here.</p></body>")
        self.assertNotIn("Subscribe to continue", self.fetch(raw=walled)["text"])


if __name__ == "__main__":
    unittest.main()
