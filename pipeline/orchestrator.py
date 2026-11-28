"""Per-claim orchestration with concurrency caps and run modes (Slice 13).

Two phases of ``search_evidence.investigate`` can run claims side by side:

* retrieval (search + page fetch): network I/O against DuckDuckGo and public pages;
* judge (one model call per claim): bounded by the free-tier provider's tokens per minute.

Both caps come from the environment and default to the sequential path where a
provider limit is the binding constraint:

* ``FACTTHREAD_RETRIEVAL_CONCURRENCY`` — claims searched/fetched at once in the web app
  (default 3, the article batch size; 1..8). Callers that do not pass a value
  (the evaluation runners) stay sequential, so saved evaluations stay reproducible.
* ``FACTTHREAD_JUDGE_CONCURRENCY`` — model calls at once (default 1; 1..4). Groq's free tier
  allows 8 000 tokens per minute for ``openai/gpt-oss-120b`` and one judge call is ~2.5 k
  tokens, so parallel judge calls mostly turn into 429 waits; it stays 1 unless measured.

Guarantees (tests/test_orchestrator.py):

* results come back in input order, whatever order the workers finish in;
* on cached / offline inputs the payload is identical to the sequential run;
* the caller's cancellation token is entered in every worker thread, so a cancel stops
  new searches, fetches and model calls in all of them; pending work is dropped;
* a rate-limit pause seen by one worker stops the others from starting new requests
  (the shared provider cooldown file is still the cross-run signal).

Modes (Spec §4 Quick / Deep / Research) only choose which existing, separately measured
arms run; they add no new behaviour. ``deep`` is the default and equals the shipped web
pipeline (iterative retrieval on, skeptic off). See docs/evaluation.md §3A.12 for the
per-mode cost/latency read from saved hard-set artifacts.
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from typing import Any, Callable, Sequence, TypeVar

import cancellation

T = TypeVar("T")
R = TypeVar("R")

RETRIEVAL_ENV = "FACTTHREAD_RETRIEVAL_CONCURRENCY"
JUDGE_ENV = "FACTTHREAD_JUDGE_CONCURRENCY"
MODE_ENV = "FACTTHREAD_MODE"
RETRIEVAL_DEFAULT, RETRIEVAL_MAX = 3, 8
JUDGE_DEFAULT, JUDGE_MAX = 1, 4

MODES: dict[str, dict[str, Any]] = {
    "quick": {"iterative": False, "skeptic": False, "label": "Quick: one retrieval round, no counter-search"},
    "deep": {"iterative": True, "skeptic": False, "label": "Deep: up to two retrieval rounds (default)"},
    "research": {"iterative": True, "skeptic": True, "label": "Research: two retrieval rounds plus an independent counter-search"},
}
DEFAULT_MODE = "deep"


def _bounded(raw: Any, default: int, high: int) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return max(1, min(high, value))


def retrieval_concurrency(env: dict[str, str] | None = None) -> int:
    return _bounded((os.environ if env is None else env).get(RETRIEVAL_ENV), RETRIEVAL_DEFAULT, RETRIEVAL_MAX)


def judge_concurrency(env: dict[str, str] | None = None) -> int:
    return _bounded((os.environ if env is None else env).get(JUDGE_ENV), JUDGE_DEFAULT, JUDGE_MAX)


def mode(value: Any = None, env: dict[str, str] | None = None) -> str:
    """A known mode name. Unknown or empty values fall back to the default, never to a guess."""
    raw = value if value not in (None, "") else (os.environ if env is None else env).get(MODE_ENV)
    name = str(raw or "").strip().lower()
    return name if name in MODES else DEFAULT_MODE


def mode_options(value: Any = None, *, iterative_default: bool = True, env: dict[str, str] | None = None) -> dict[str, bool]:
    """investigate() flags for a mode. ``iterative_default`` keeps the FACTTHREAD_ITERATIVE_RETRIEVAL kill switch."""
    chosen = MODES[mode(value, env)]
    return {"iterative": bool(chosen["iterative"]) and iterative_default, "skeptic": bool(chosen["skeptic"])}


def run_ordered(items: Sequence[T], fn: Callable[[T], R], *, concurrency: int) -> list[R]:
    """Apply ``fn`` to every item with at most ``concurrency`` running at once; results in input order.

    ``concurrency <= 1`` (or one item) is a plain loop on the calling thread, i.e. the old path.
    The caller's cancellation token is entered in each worker. On the first exception (a
    ``cancellation.Cancelled`` included) no further item is started, running items finish,
    and the exception of the lowest-index failing item is raised; a cancel wins over errors.
    """
    items = list(items)
    if concurrency <= 1 or len(items) <= 1:
        return [fn(item) for item in items]
    token = cancellation.current()
    stop = threading.Event()

    def task(item: T) -> R:
        with cancellation.scope(token):
            if stop.is_set():
                raise _Skipped()
            cancellation.check()
            return fn(item)

    with ThreadPoolExecutor(max_workers=min(concurrency, len(items)), thread_name_prefix="factthread-claim") as pool:
        futures = [pool.submit(task, item) for item in items]
        done, _pending = wait(futures, return_when=FIRST_EXCEPTION)
        if any(f.exception() is not None for f in done if not f.cancelled()):
            stop.set()
            for future in futures:
                future.cancel()
        wait(futures)
    errors = [f.exception() for f in futures if not f.cancelled() and f.exception() is not None]
    errors = [e for e in errors if not isinstance(e, _Skipped)]
    if errors:
        cancelled = next((e for e in errors if isinstance(e, cancellation.Cancelled)), None)
        raise cancelled or errors[0]
    return [f.result() for f in futures]


class _Skipped(Exception):
    """An item not started because an earlier item failed."""


class Gate:
    """Shared pause state for one phase: a rate limit seen by one worker pauses the others."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.paused = False
        self.tries = 0
