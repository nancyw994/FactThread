"""Cooperative cancellation for one verification run (Slice 12).

A run thread enters ``scope(token)``. Every outbound step (search query, page fetch,
model call, back-off sleep) calls ``check()`` first, so once the user cancels, no
further search, fetch or model request is started by that thread. A request that is
already on the wire is not interrupted; its answer is discarded by the caller.

``Cancelled`` derives from ``BaseException`` on purpose: pipeline code records
ordinary ``Exception``s as stage failures ("fetch_failed", "model_error"), and a
cancel must not be turned into such a status or into a verdict.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator


class Cancelled(BaseException):
    """The user cancelled this run. Not a failure and never a verdict.

    ``provider_status`` (optional): what the provider did with a request that was already on the wire when the
    cancel arrived (completed / timeout / rate_limited / error:<Type>). Kept for the record, never published."""

    provider_status: str | None = None


class Token:
    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason: str | None = None
        self.labels: dict = {}   # request-accounting labels for this run (e.g. run_id); never secrets
        self.force_fresh = False   # per-run option: the first read of each URL in this run is a live fetch, never a cached copy
        self._fresh: set[str] = set()
        self._fresh_lock = threading.Lock()

    def needs_fresh(self, url: str) -> bool:
        with self._fresh_lock:
            return url not in self._fresh

    def mark_fresh(self, url: str) -> None:
        with self._fresh_lock:
            self._fresh.add(url)

    def cancel(self, reason: str = "user") -> None:
        self.reason = reason
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, seconds: float) -> bool:
        return self._event.wait(max(0.0, seconds))


_local = threading.local()


def current() -> Token | None:
    return getattr(_local, "token", None)


@contextmanager
def scope(token: Token | None) -> Iterator[Token | None]:
    previous = current()
    _local.token = token
    try:
        yield token
    finally:
        _local.token = previous


_labels = threading.local()


def current_labels() -> dict:
    """Accounting labels for a model request made now: the run's token labels plus any ``labels()`` in effect."""
    token = current()
    out = dict(getattr(token, "labels", None) or {})
    for layer in getattr(_labels, "stack", []):
        out.update(layer)
    return out


@contextmanager
def labels(**values) -> Iterator[None]:
    """Name what the next model requests are for (purpose=initial/repair, round=2); read by the scheduler ledger."""
    stack = getattr(_labels, "stack", None)
    if stack is None:
        stack = _labels.stack = []
    stack.append({k: v for k, v in values.items() if v is not None})
    try:
        yield
    finally:
        stack.pop()


def cancelled_with(provider: str | None, reason: str = "user") -> Cancelled:
    exc = Cancelled(reason)
    exc.provider_status = provider
    return exc


def check() -> None:
    token = current()
    if token is not None and token.is_set():
        raise Cancelled(token.reason or "user")


def sleeper(base: Callable[[float], None] | None = None) -> Callable[[float], None]:
    """A back-off sleep that wakes as soon as the run is cancelled."""
    base = base or time.sleep

    def sleep(seconds: float) -> None:
        check()
        token = current()
        if token is None:
            base(seconds)
            return
        if base is time.sleep:
            token.wait(seconds)
        else:
            base(seconds)  # injected test sleepers stay instant
        check()

    return sleep


def guard(fn: Callable | None) -> Callable | None:
    """Wrap an injected search/getter/complete so a cancelled run never calls it."""
    if fn is None:
        return None

    def wrapped(*args, **kwargs):
        check()
        return fn(*args, **kwargs)

    wrapped.__wrapped__ = fn  # type: ignore[attr-defined]
    return wrapped
