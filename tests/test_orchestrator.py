"""Slice 13: parallel per-claim orchestration is ordered, capped, cancellable, and equal to sequential."""

from __future__ import annotations

import copy
import json
import random
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))

import cancellation  # noqa: E402
import injection  # noqa: E402
import orchestrator  # noqa: E402
import search_evidence  # noqa: E402

CLAIMS = [
    "The Eiffel Tower is 330 metres tall.",
    "The Danube flows through ten countries.",
    "Mount Kilimanjaro is the highest mountain in Africa.",
    "The Great Barrier Reef lies off the coast of Queensland.",
    "Lake Baikal is the deepest lake in the world.",
]
KEYS = ["Eiffel", "Danube", "Kilimanjaro", "Barrier", "Baikal"]
VOLATILE = {"created_at", "sources_selected_at", "fetched_at", "retrieved_at", "elapsed_s", "checked_at", "read_at",
            "judged_at", "started_at", "finished_at", "selected_at", "queue_time", "total_time"}


def _strip(value):
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def _jitter() -> None:
    time.sleep(random.uniform(0, 0.02))


class Fakes:
    """Deterministic offline stand-ins: the answer depends only on the input, never on timing."""

    def __init__(self, *, shared_url: bool = False) -> None:
        self.shared_url = shared_url
        self.lock = threading.Lock()
        self.calls: list[tuple[str, str]] = []
        self.active = 0
        self.peak = 0

    def _enter(self, kind: str, what: str) -> None:
        with self.lock:
            self.calls.append((kind, what))
            self.active += 1
            self.peak = max(self.peak, self.active)

    def _leave(self) -> None:
        with self.lock:
            self.active -= 1

    def search(self, query: str, limit: int):
        self._enter("search", query)
        try:
            _jitter()
            index = next(i for i, key in enumerate(KEYS) if key in query)
            hits = [{"url": f"https://example.org/claim-{index}", "title": f"Page {index}", "quote": "snippet"}]
            if self.shared_url:
                hits.append({"url": "https://example.org/shared", "title": "Shared", "quote": "snippet"})
            return hits[:limit], None
        finally:
            self._leave()

    def getter(self, url: str) -> dict:
        self._enter("fetch", url)
        try:
            _jitter()
            if url.endswith("/shared"):
                body = " ".join(CLAIMS)
            else:
                body = CLAIMS[int(url.rsplit("-", 1)[1])]
            raw = f"<html><title>{url}</title><body><p>{body}</p></body></html>"
            return {"http_status": 200, "final_url": url, "raw": raw, "truncated": False, "error": None}
        finally:
            self._leave()

    def complete(self, system: str, user: str) -> str:
        self._enter("model", "")
        try:
            _jitter()
            spans = injection.packet_from_user(user)["supplied_spans"][:1]
            return json.dumps({"verdict": "supported", "explanation": "The fetched sentence states it.",
                               "evidence_refs": spans, "limitations": []})
        finally:
            self._leave()


def _run(fakes: Fakes, cache: Path, *, concurrency: int, judge_concurrency: int = 1, **kw):
    return search_evidence.investigate(
        [{"id": f"c{i}", "claim": claim, "human_label": "supported"} for i, claim in enumerate(CLAIMS)],
        search=fakes.search, getter=fakes.getter, complete=fakes.complete, judge="llm", model="stub-model",
        cache_dir=cache, allow_paid=False, allow_openrouter_fallback=False, sleeper=lambda _s: None, rng=lambda: 0,
        concurrency=concurrency, judge_concurrency=judge_concurrency, **kw,
    )


class RunOrderedTests(unittest.TestCase):
    def test_results_keep_input_order_and_the_cap_holds(self) -> None:
        active = 0
        peak = 0
        lock = threading.Lock()

        def work(n: int) -> int:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(random.uniform(0, 0.02))
            with lock:
                active -= 1
            return n * n

        self.assertEqual(orchestrator.run_ordered(range(20), work, concurrency=3), [n * n for n in range(20)])
        self.assertLessEqual(peak, 3)
        self.assertGreater(peak, 1)

    def test_one_is_the_plain_loop_on_the_calling_thread(self) -> None:
        names = orchestrator.run_ordered([1, 2], lambda _n: threading.current_thread().name, concurrency=1)
        self.assertEqual(names, [threading.current_thread().name] * 2)

    def test_the_callers_cancel_token_reaches_every_worker(self) -> None:
        token = cancellation.Token()
        started: list[int] = []
        lock = threading.Lock()

        def work(n: int) -> int:
            with lock:
                started.append(n)
            if n == 1:
                token.cancel()
            time.sleep(0.02)
            cancellation.check()
            return n

        with cancellation.scope(token):
            with self.assertRaises(cancellation.Cancelled):
                orchestrator.run_ordered(range(12), work, concurrency=2)
        self.assertLess(len(started), 12)  # pending items were never started

    def test_the_lowest_index_error_is_raised(self) -> None:
        def work(n: int) -> int:
            if n in {3, 5}:
                raise ValueError(str(n))
            return n

        with self.assertRaises(ValueError) as caught:
            orchestrator.run_ordered(range(8), work, concurrency=8)
        self.assertEqual(str(caught.exception), "3")

    def test_bounds_and_modes(self) -> None:
        self.assertEqual(orchestrator.retrieval_concurrency({}), 3)
        self.assertEqual(orchestrator.retrieval_concurrency({orchestrator.RETRIEVAL_ENV: "99"}), 8)
        self.assertEqual(orchestrator.retrieval_concurrency({orchestrator.RETRIEVAL_ENV: "x"}), 3)
        self.assertEqual(orchestrator.judge_concurrency({}), 1)
        self.assertEqual(orchestrator.judge_concurrency({orchestrator.JUDGE_ENV: "0"}), 1)
        self.assertEqual(orchestrator.mode("Quick", {}), "quick")
        self.assertEqual(orchestrator.mode("bogus", {}), "deep")
        self.assertEqual(orchestrator.mode(None, {orchestrator.MODE_ENV: "research"}), "research")
        self.assertEqual(orchestrator.mode_options("quick", env={}), {"iterative": False, "skeptic": False})
        self.assertEqual(orchestrator.mode_options("deep", env={}), {"iterative": True, "skeptic": False})
        self.assertEqual(orchestrator.mode_options("research", env={}), {"iterative": True, "skeptic": True})
        self.assertEqual(orchestrator.mode_options("deep", iterative_default=False, env={}),
                         {"iterative": False, "skeptic": False})


class ParallelEqualsSequentialTests(unittest.TestCase):
    def test_offline_cold_cache_parallel_equals_sequential(self) -> None:
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            seq_fakes, par_fakes = Fakes(), Fakes()
            sequential = _run(seq_fakes, Path(a), concurrency=1)
            parallel = _run(par_fakes, Path(b), concurrency=4, judge_concurrency=3)
        self.assertEqual([c["id"] for c in parallel["claims"]], [f"c{i}" for i in range(len(CLAIMS))])
        self.assertEqual(_strip(parallel), _strip(sequential))
        self.assertEqual(sorted(seq_fakes.calls), sorted(par_fakes.calls))
        self.assertGreater(par_fakes.peak, 1)
        self.assertEqual(seq_fakes.peak, 1)
        self.assertTrue(all(c["verdict"] == "supported" for c in parallel["claims"]))

    def test_cached_run_with_a_shared_page_is_identical_and_fetches_it_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            warm = Fakes(shared_url=True)
            _run(warm, cache, concurrency=4)
            self.assertEqual(sum(1 for kind, url in warm.calls if url.endswith("/shared")), 1)
            seq = _run(Fakes(shared_url=True), cache, concurrency=1)
            par_fakes = Fakes(shared_url=True)
            par = _run(par_fakes, cache, concurrency=5, judge_concurrency=2)
        self.assertEqual(_strip(par), _strip(seq))
        self.assertFalse([c for c in par_fakes.calls if c[0] == "fetch"])  # every page from cache

    def test_cold_cache_shared_page_differs_only_in_the_cache_label(self) -> None:
        """Known, documented difference: two claims racing for one uncached URL fetch it once; which of
        them reports ``fetched`` and which ``hit`` depends on timing. Everything else is identical."""
        def label_free(payload):
            text = json.dumps(_strip(payload), sort_keys=True)
            return text.replace('"hit"', '"fetched"')

        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            seq = _run(Fakes(shared_url=True), Path(a), concurrency=1)
            par_fakes = Fakes(shared_url=True)
            par = _run(par_fakes, Path(b), concurrency=5)
        self.assertEqual(label_free(par), label_free(seq))
        self.assertEqual(sum(1 for kind, url in par_fakes.calls if url.endswith("/shared")), 1)

    def test_saved_run_resumed_in_parallel_makes_no_calls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = _run(Fakes(), Path(tmp), concurrency=1)
            seq_again, par_again = Fakes(), Fakes()
            resumed_seq = _run(seq_again, Path(tmp), concurrency=1, previous=copy.deepcopy(first))
            resumed_par = _run(par_again, Path(tmp), concurrency=4, judge_concurrency=4, previous=copy.deepcopy(first))
        self.assertEqual(seq_again.calls, [])
        self.assertEqual(par_again.calls, [])
        self.assertEqual(_strip(resumed_par), _strip(resumed_seq))
        self.assertEqual([c["verdict"] for c in resumed_par["claims"]], [c["verdict"] for c in first["claims"]])

    def test_a_judge_rate_limit_in_one_worker_pauses_the_rest(self) -> None:
        fakes = Fakes()

        def limited(system: str, user: str) -> str:
            fakes._enter("model", "")
            fakes._leave()
            raise RuntimeError("429 rate limit")

        fakes.complete = limited  # type: ignore[method-assign]
        with tempfile.TemporaryDirectory() as tmp:
            result = _run(fakes, Path(tmp), concurrency=3, judge_concurrency=2)
        statuses = [c["judge_status"] for c in result["claims"]]
        self.assertNotIn("completed", statuses)
        self.assertIn("rate_limited", statuses)
        self.assertIn("not_run", statuses)
        self.assertTrue(all(c["verdict"] is None for c in result["claims"]))
        self.assertLessEqual(statuses.count("rate_limited"), 2)  # at most the in-flight workers

    def test_cancel_during_parallel_search_stops_every_worker(self) -> None:
        token = cancellation.Token()
        fakes = Fakes()
        original = fakes.search

        def search(query: str, limit: int):
            result = original(query, limit)
            token.cancel()
            return result

        with tempfile.TemporaryDirectory() as tmp, cancellation.scope(token):
            with self.assertRaises(cancellation.Cancelled):
                search_evidence.investigate(
                    [{"id": f"c{i}", "claim": c} for i, c in enumerate(CLAIMS)],
                    search=cancellation.guard(search), getter=cancellation.guard(fakes.getter),
                    complete=cancellation.guard(fakes.complete), judge="llm", model="stub-model",
                    cache_dir=Path(tmp), sleeper=cancellation.sleeper(lambda _s: None), rng=lambda: 0,
                    concurrency=3, judge_concurrency=2,
                )
        kinds = [kind for kind, _ in fakes.calls]
        self.assertNotIn("model", kinds)
        self.assertLessEqual(kinds.count("search"), 3)  # only searches already on the wire


if __name__ == "__main__":
    unittest.main()


class ArticleCancelAndModeTests(unittest.TestCase):
    def _book(self, root: Path, search, getter, complete):
        import check_server

        def extract(text: str, repair):
            return {"claims": [{"source_quote": c, "normalized_claim": c, "category": "checkable_fact",
                                "missing_context": []} for c in CLAIMS[:3]]}

        return check_server.article_mode.ArticleBook(
            view=check_server.public_view, extract=extract, search=search, getter=getter, complete=complete,
            cache_dir=root / "cache", articles_dir=root / "articles", sleeper=lambda _s: None, rng=lambda: 0,
        )

    @staticmethod
    def _wait(book, article_id, done):
        for _ in range(400):
            snap = book.snapshot(article_id)
            if done(snap):
                return snap
            time.sleep(0.01)
        raise AssertionError("article did not settle")

    def test_cancel_stops_all_parallel_claims_and_keeps_them_continuable(self) -> None:
        release = threading.Event()
        fakes = Fakes()

        def search(query: str, limit: int):
            hits = fakes.search(query, limit)
            release.wait(5)
            return hits

        with tempfile.TemporaryDirectory() as tmp:
            book = self._book(Path(tmp), search, fakes.getter, fakes.complete)
            article = self._wait(book, CLAIMS_TEXT and book.start_extract(CLAIMS_TEXT)["id"],
                                 lambda s: s["status"] == "extracted")
            ids = [c["id"] for c in article["candidates"]]
            started = book.start_check(article["id"], ids, {})
            self.assertEqual(started["mode"], "quick")
            self._wait(book, article["id"], lambda s: s["can_cancel"] and len(fakes.calls) >= 1)
            book.cancel(article["id"])
            release.set()
            snap = self._wait(book, article["id"], lambda s: s["status"] != "running")
            self.assertTrue(snap["cancelled"])
            kinds = [kind for kind, _ in fakes.calls]
            self.assertNotIn("model", kinds)
            self.assertNotIn("fetch", kinds)
            self.assertLessEqual(kinds.count("search"), 3)
            self.assertTrue(all(c.get("verdict") in (None, "") for c in snap["claims"]))
            self.assertTrue(snap["can_continue"])
            with self.assertRaises(RuntimeError):
                book.cancel(article["id"])
            again = book.continue_article(article["id"])
            self.assertFalse(again["cancelled"])
            final = self._wait(book, article["id"], lambda s: s["status"] != "running")
            self.assertEqual([c.get("candidate_id") for c in final["claims"]], ids)
            self.assertIn("model", [kind for kind, _ in fakes.calls])

    def test_check_server_records_the_requested_mode(self) -> None:
        import check_server

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fakes = Fakes()
            app = check_server.App(search=fakes.search, getter=fakes.getter, complete=fakes.complete,
                                   jobs_dir=root / "jobs", cache_dir=root / "cache", sleeper=lambda _s: None,
                                   rng=lambda: 0)
            quick = app.start(CLAIMS[0], mode="quick")
            for _ in range(400):
                if app.snapshot(quick["id"])["status"] != "running":
                    break
                time.sleep(0.01)
            self.assertEqual(app.snapshot(quick["id"])["mode"], "quick")
            deep = app.start(CLAIMS[0])  # different mode: not reused from the quick run
            self.assertNotEqual(deep["id"], quick["id"])
            self.assertEqual(deep["mode"], "deep")
            for _ in range(400):
                if app.snapshot(deep["id"])["status"] != "running":
                    break
                time.sleep(0.01)


CLAIMS_TEXT = " ".join(CLAIMS[:3])


class ModeCostTests(unittest.TestCase):
    def test_mode_costs_add_measured_parts_and_mark_research_as_estimate(self) -> None:
        import eval_modes

        shipped = {"a": {"calls": 1, "seconds": 2.0, "tokens": 2000}, "b": {"calls": 2, "seconds": 4.0, "tokens": 5000}}
        extra_iter = {"a": {"calls": 1, "seconds": 1.0, "tokens": 1000}, "b": {"calls": 0, "seconds": 0, "tokens": 0}}
        extra_skep = {"a": {"calls": 2, "seconds": 3.0, "tokens": 4000}, "b": {"calls": 2, "seconds": 3.0, "tokens": 4000}}
        out = eval_modes.summarize(shipped, extra_iter, extra_skep)["modes"]
        self.assertEqual(out["quick"]["tokens_per_claim_mean"], 3500)
        self.assertEqual(out["deep"]["tokens_per_claim_mean"], 4000)
        self.assertEqual(out["research"]["tokens_per_claim_mean"], 8000)
        self.assertEqual(out["deep"]["model_seconds_per_claim_p50"], 3.5)
        self.assertFalse(out["research"]["measured"])
        self.assertTrue(out["deep"]["measured"])
