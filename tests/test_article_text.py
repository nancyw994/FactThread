"""Article body extraction from a user-supplied URL (offline fixtures only)."""

from __future__ import annotations

import json
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))

import article_text as at  # noqa: E402

P1 = "Some 56% of people cast votes for Democrats in House races, compared to 42% who voted Republican."
P2 = "So far, Democrats have flipped 46 House seats currently held by Republicans this year."
P3 = "If Democrats win all the races where they are leading, they will have 260 seats in total."

CHROME = (
    '<header><a href="/">Home</a> <a href="/news">News</a> <a href="/sport">Sport</a></header>'
    '<nav class="site-menu">News Sport Business Innovation Culture Travel Earth Video Live</nav>'
    '<div class="share-tools">Share this story on Facebook Twitter Email and more places today</div>'
)
FOOTER = (
    '<aside class="related"><p>Related: another long story headline that should not be in the body text.</p></aside>'
    "<footer><p>Copyright 2026 Example News. All rights reserved. Terms of use apply here.</p></footer>"
)


def _sibling_page() -> str:
    return (
        "<html><head><title>Site | Midterms</title></head><body>" + CHROME +
        "<main><h1>The midterms were the largest win in 50 years</h1>"
        '<div class="storytext">'
        f"<p>{P1}</p><h3>Nearly 50 House seats flipped</h3><p>{P2}</p>"
        '<p class="credit">Getty Images</p>'
        f"<p>{P3}</p></div></main>" + FOOTER + "</body></html>"
    )


def _wrapped_page() -> str:
    blocks = "".join(
        f'<div data-component="text-block"><div class="grid"><div class="item"><p>{p}</p></div></div></div>'
        for p in (P1, P2, P3)
    )
    return (
        '<html><head><meta property="og:title" content="OG title"></head><body>' + CHROME +
        f"<main><article><h1>Leaders release peace declaration</h1>{blocks}</article></main>" + FOOTER +
        "</body></html>"
    )


class ExtractArticleTests(unittest.TestCase):
    def test_sibling_paragraphs_keep_title_subheads_and_body_only(self) -> None:
        result = at.extract_article(_sibling_page())
        self.assertEqual(result["title"], "The midterms were the largest win in 50 years")
        self.assertEqual(
            result["text"].split("\n\n"),
            ["The midterms were the largest win in 50 years", P1, "Nearly 50 House seats flipped", P2, P3],
        )
        for junk in ("Getty Images", "Share this story", "Copyright", "Related:", "Sport"):
            self.assertNotIn(junk, result["text"])

    def test_each_paragraph_in_its_own_wrapper_is_still_collected(self) -> None:
        result = at.extract_article(_wrapped_page())
        self.assertEqual(result["paragraphs"], [P1, P2, P3])
        self.assertTrue(result["text"].startswith("Leaders release peace declaration\n\n"))

    def test_paragraph_text_is_selected_not_rewritten(self) -> None:
        raw = _sibling_page().replace(P1, "Some 56% &amp; more of   people\n cast votes for Democrats in House races today.")
        result = at.extract_article(raw)
        self.assertIn("Some 56% & more of people cast votes for Democrats in House races today.", result["text"])

    def test_long_article_is_cut_at_a_paragraph_boundary(self) -> None:
        paragraph = "This sentence is part of a very long article body about elections. " * 10
        raw = "<html><body><article><h1>Long</h1>" + "".join(f"<p>{i} {paragraph}</p>" for i in range(40)) + "</article></body></html>"
        result = at.extract_article(raw)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["text"]), at.MAX_CHARS)
        self.assertTrue(result["text"].endswith(paragraph.strip()))


class FetchArticleTests(unittest.TestCase):
    def test_success_returns_text_and_final_url(self) -> None:
        def getter(url):
            return {"http_status": 200, "final_url": url + "?x=1", "raw": _sibling_page(), "truncated": False}

        result = at.fetch_article("https://news.example/story", getter=getter)
        self.assertTrue(result["ok"])
        self.assertEqual(result["final_url"], "https://news.example/story?x=1")
        self.assertEqual(result["paragraph_count"], 4)

    def test_blocked_page_is_an_error_with_a_paste_hint(self) -> None:
        result = at.fetch_article("https://news.example/x", getter=lambda url: {"http_status": 401, "raw": "", "error": "HTTP 401"})
        self.assertFalse(result["ok"])
        self.assertIn("HTTP 401", result["error"])
        self.assertIn("手动粘贴", result["error"])

    def test_page_without_body_paragraphs_is_an_error(self) -> None:
        raw = "<html><body>" + CHROME + "<p>Short teaser.</p></body></html>"
        result = at.fetch_article("https://news.example/", getter=lambda url: {"http_status": 200, "raw": raw})
        self.assertFalse(result["ok"])

    def test_non_http_url_is_rejected_without_fetching(self) -> None:
        def getter(url):
            raise AssertionError("must not fetch")

        for url in ("", "file:///etc/passwd", "news.example/story"):
            self.assertFalse(at.fetch_article(url, getter=getter)["ok"])


class FetchEndpointTests(unittest.TestCase):
    def test_endpoint_returns_text_or_422(self) -> None:
        import tempfile

        import check_server

        pages = {
            "https://news.example/ok": {"http_status": 200, "final_url": "https://news.example/ok", "raw": _wrapped_page()},
            "https://news.example/blocked": {"http_status": 403, "raw": "", "error": "HTTP 403"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            app = check_server.App(getter=lambda url: pages[url], jobs_dir=Path(tmp) / "jobs", cache_dir=Path(tmp) / "pages")
            server = check_server.serve(app, 0)
            host, port = server.server_address
            try:
                def post(url):
                    request = urllib.request.Request(
                        f"http://{host}:{port}/api/fetch-article",
                        data=json.dumps({"url": url}).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(request) as response:
                            return response.status, json.load(response)
                    except urllib.error.HTTPError as exc:
                        return exc.code, json.load(exc)

                status, body = post("https://news.example/ok")
                self.assertEqual(status, 200)
                self.assertIn(P2, body["text"])
                status, body = post("https://news.example/blocked")
                self.assertEqual(status, 422)
                self.assertFalse(body["ok"])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
