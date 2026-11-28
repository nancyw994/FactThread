"""Slice 15: shared page-cache expiry (FACTTHREAD_PAGE_CACHE_TTL_HOURS)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import acquire_url  # noqa: E402
import check_server  # noqa: E402
from test_article_followups import ARTICLE, extract  # noqa: E402
from test_conversations import SENTENCE, URL, Calls, _fakes  # noqa: E402

PAGE = "<html><title>t</title><body><p>RFC 2606 reserves example.com for documentation.</p></body></html>"


class Getter:
    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    def __call__(self, url):
        self.calls += 1
        if self.fail:
            return {"http_status": 503, "final_url": url, "raw": "", "truncated": False, "error": "HTTP 503"}
        return {"http_status": 200, "final_url": url, "raw": PAGE, "truncated": False, "error": None}


def age(cache: Path, url: str, hours: float | None) -> None:
    """Rewrite the saved copy's read time (None removes it)."""
    path = acquire_url._page_cache_path(cache, url)
    page = json.loads(path.read_text())
    if hours is None:
        page.pop("fetched_at", None)
    else:
        page["fetched_at"] = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    path.write_text(json.dumps(page))


class TtlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        self.getter = Getter()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def read(self):
        return acquire_url._cached_page(URL, getter=self.getter, refresh=False, cache_dir=self.cache)

    def env(self, value):
        return mock.patch.dict(os.environ, {acquire_url.PAGE_TTL_ENV: value})

    def test_no_ttl_means_a_copy_is_reused_however_old(self) -> None:
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop(acquire_url.PAGE_TTL_ENV, None)
            self.read()
            age(self.cache, URL, 24 * 400)
            self.assertEqual(self.read()[1], "hit")
            self.assertEqual(self.getter.calls, 1)
        for value in ("0", "off", "", "nonsense", "-3"):
            with self.env(value):
                self.assertIsNone(acquire_url.page_ttl_seconds(), value)
                self.assertEqual(self.read()[1], "hit")

    def test_fresh_copy_is_a_hit_and_an_old_one_is_read_again(self) -> None:
        with self.env("24"):
            self.assertEqual(self.read()[1], "fetched")
            self.assertEqual(self.read()[1], "hit")
            self.assertEqual(self.getter.calls, 1)
            age(self.cache, URL, 23)
            self.assertEqual(self.read()[1], "hit")
            age(self.cache, URL, 25)
            old = json.loads(acquire_url._page_cache_path(self.cache, URL).read_text())["fetched_at"]
            page, state = self.read()
            self.assertEqual(state, "fetched")
            self.assertEqual(self.getter.calls, 2)
            self.assertEqual(page["replaced_fetched_at"], old)
            on_disk = json.loads(acquire_url._page_cache_path(self.cache, URL).read_text())
            self.assertGreater(on_disk["fetched_at"], old)
            self.assertEqual(self.read()[1], "hit")  # refreshed copy is fresh again

    def test_failed_reread_keeps_the_old_copy_and_reports_the_failure(self) -> None:
        with self.env("1"):
            self.read()
            age(self.cache, URL, 5)
            path = acquire_url._page_cache_path(self.cache, URL)
            before = path.read_text()
            self.getter.fail = True
            page, state = self.read()
            self.assertEqual(state, "fetched")
            self.assertNotIn(page["fetch_status"], {"ok", "truncated"})  # not silently served stale
            self.assertEqual(path.read_text(), before)

    def test_copy_without_a_read_time_or_unreadable_counts_as_expired_under_a_ttl(self) -> None:
        with self.env("24"):
            self.read()
            age(self.cache, URL, None)
            self.assertEqual(self.read()[1], "fetched")
            acquire_url._page_cache_path(self.cache, URL).write_text("{not json")
            self.assertEqual(self.read()[1], "fetched")
            self.assertEqual(self.read()[1], "hit")

    def test_two_threads_on_an_expired_page_read_it_once(self) -> None:
        with self.env("1"):
            self.read()
            age(self.cache, URL, 9)
            states = []
            gate = threading.Barrier(2)

            def work():
                gate.wait()
                states.append(self.read()[1])

            threads = [threading.Thread(target=work) for _ in range(2)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(sorted(states), ["fetched", "hit"])
            self.assertEqual(self.getter.calls, 2)  # the first read plus one refresh

    def test_expired_pages_lists_only_old_ones(self) -> None:
        with self.env("24"):
            self.read()
            other = "https://example.org/b"
            acquire_url._cached_page(other, getter=self.getter, refresh=False, cache_dir=self.cache)
            age(self.cache, other, 100)
            listed = acquire_url.expired_pages(self.cache, acquire_url.page_ttl_seconds())
            self.assertEqual(listed, [acquire_url._page_cache_path(self.cache, other)])
            self.assertEqual(acquire_url.expired_pages(self.cache, None), [])


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls = Calls()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        search, getter, complete = _fakes(self.calls)
        self.app = check_server.App(
            search=search, getter=getter, complete=complete, extract=extract, jobs_dir=self.root / "jobs",
            cache_dir=self.root / "pages", sleeper=lambda s: None, rng=lambda: 0,
        )
        self.patch = mock.patch.dict(os.environ, {acquire_url.PAGE_TTL_ENV: "24"})
        self.patch.start()

    def tearDown(self) -> None:
        self.patch.stop()
        self.app.store.close()
        self.tmp.cleanup()

    def run_claim(self):
        job = self.app.start(SENTENCE)
        import time
        deadline = time.time() + 5
        while self.app.snapshot(job["id"])["status"] == "running" and time.time() < deadline:
            time.sleep(0.02)
        return job["id"]

    def test_purge_keeps_pages_a_saved_run_used_and_deletes_unreferenced_expired_ones(self) -> None:
        self.run_claim()
        cache = self.root / "pages"
        stray = "https://example.org/unused"
        acquire_url._cached_page(stray, getter=Getter(), refresh=False, cache_dir=cache)
        age(cache, URL, 500)
        age(cache, stray, 500)
        report = self.app.purge_expired_pages(apply=False)
        self.assertEqual((report["expired"], report["kept_referenced"], report["deleted"]), (2, 1, 1))
        self.assertTrue(acquire_url._page_cache_path(cache, stray).exists())  # dry run removed nothing
        report = self.app.purge_expired_pages(apply=True)
        self.assertEqual(report["deleted"], 1)
        self.assertFalse(acquire_url._page_cache_path(cache, stray).exists())
        self.assertTrue(acquire_url._page_cache_path(cache, URL).exists())
        self.assertEqual(self.app.purge_expired_pages(apply=True)["deleted"], 0)

    def test_purge_does_nothing_without_a_ttl(self) -> None:
        self.run_claim()
        age(self.root / "pages", URL, 500)
        with mock.patch.dict(os.environ, {acquire_url.PAGE_TTL_ENV: "0"}):
            report = self.app.purge_expired_pages(apply=True)
        self.assertEqual((report["ttl_hours"], report["deleted"]), (None, 0))

    def test_challenge_after_the_ttl_reads_the_page_again_and_says_so(self) -> None:
        run_id = self.run_claim()
        age(self.root / "pages", URL, 30)
        gets = self.calls.get
        view = self.app.followup(run_id, "challenge", text="hmm")
        import time
        deadline = time.time() + 5
        while self.app.snapshot(view["id"])["status"] == "running" and time.time() < deadline:
            time.sleep(0.02)
        done = self.app.snapshot(view["id"])
        self.assertGreater(self.calls.get, gets)
        self.assertEqual([r["status"] for r in done["reuse"] if r["url"] == URL], ["refetched"])
        self.assertTrue(any("过期" in n for n in done["notices"]))


if __name__ == "__main__":
    unittest.main()
