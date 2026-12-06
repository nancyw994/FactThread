"""Dry-run model provider (``dry-run-provider-1``): a scripted stand-in for an OpenAI-compatible chat endpoint.

No network, no key, no model. Used by tests, by the scheduler integration tests and by the offline dev mode
(``web/offline_adapters.py``). Every reply says it is a dry run; nothing it returns is evidence.

Scenarios (one per call, from ``script`` in order, then ``default``):
    ok             a reply (``content`` or the generator's output) with usage tokens
    rate_limit     raises ``DryRunRateLimit`` (status 429, ``retry_after`` seconds, ``response.headers``)
    timeout        blocks until ``release()`` or ``hang_s`` elapses (the caller's timeout fires first), then raises
                   ``TimeoutError``
    invalid_json   returns content that is not JSON
    error          raises ``DryRunProviderError`` (status 500)
    cancel         cancels the current ``cancellation`` token (the run's own token), then returns an ok reply that
                   the caller must discard

Two call shapes:
    provider(payload, timeout=None)          -> DryRunResponse   (scheduler ``send`` shape)
    provider.client().chat.completions.create(**kwargs)          (OpenAI client shape, for scripts/llm_client)
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import cancellation

VERSION = "dry-run-provider-1"
SCENARIOS = ("ok", "rate_limit", "timeout", "invalid_json", "error", "cancel")
DRY_RUN_NOTE = "DRY RUN: no model was called; this reply is synthetic and is not evidence."


class DryRunRateLimit(RuntimeError):
    def __init__(self, retry_after: float | None):
        super().__init__("429 Too Many Requests (dry run)")
        self.status_code = 429
        self.retry_after = retry_after
        headers = {"retry-after": str(retry_after)} if retry_after is not None else {}
        self.response = type("DryRunHTTPResponse", (), {"headers": headers, "status_code": 429})()


class DryRunProviderError(RuntimeError):
    def __init__(self, message: str = "500 provider error (dry run)"):
        super().__init__(message)
        self.status_code = 500


@dataclass
class _Usage:
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def model_dump(self) -> dict[str, int]:
        return {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
                "total_tokens": self.total_tokens}


@dataclass
class _Message:
    content: str
    role: str = "assistant"


@dataclass
class _Choice:
    message: _Message
    finish_reason: str = "stop"


@dataclass
class DryRunResponse:
    content: str
    usage: _Usage
    model: str = "dry-run"
    choices: list[_Choice] = field(default_factory=list)
    dry_run: bool = True

    def __post_init__(self) -> None:
        if not self.choices:
            self.choices = [_Choice(_Message(self.content))]


def _chars(payload: Any) -> int:
    if isinstance(payload, str):
        return len(payload)
    if isinstance(payload, dict) and isinstance(payload.get("messages"), list):
        return sum(len(str(m.get("content") or "")) for m in payload["messages"] if isinstance(m, dict))
    return len(json.dumps(payload, default=str)) if payload is not None else 0


class DryRunProvider:
    def __init__(self, script: Iterable[str] | None = None, *, default: str = "ok",
                 content: str | Callable[[Any], str] | None = None, retry_after: float | None = 30.0,
                 completion_tokens: int = 64, hang_s: float = 5.0):
        script = list(script or [])
        for name in script + [default]:
            if name not in SCENARIOS:
                raise ValueError(f"unknown dry-run scenario {name!r}")
        self._script, self.default = script, default
        self._content = content
        self.retry_after, self.completion_tokens, self.hang_s = retry_after, completion_tokens, hang_s
        self._release = threading.Event()
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []

    def release(self) -> None:
        self._release.set()

    def _next(self) -> str:
        with self._lock:
            return self._script.pop(0) if self._script else self.default

    def _reply(self, payload: Any) -> str:
        if callable(self._content):
            return self._content(payload)
        if isinstance(self._content, str):
            return self._content
        return json.dumps({"dry_run": True, "note": DRY_RUN_NOTE})

    def __call__(self, payload: Any = None, timeout: float | None = None) -> DryRunResponse:
        scenario = self._next()
        with self._lock:
            self.calls.append({"scenario": scenario, "timeout": timeout, "chars": _chars(payload)})
        usage = _Usage(prompt_tokens=-(-_chars(payload) // 4), completion_tokens=self.completion_tokens)
        if scenario == "rate_limit":
            raise DryRunRateLimit(self.retry_after)
        if scenario == "error":
            raise DryRunProviderError()
        if scenario == "timeout":
            self._release.wait(self.hang_s)
            raise TimeoutError("dry-run provider did not answer")
        if scenario == "invalid_json":
            return DryRunResponse("this is not JSON {", usage)
        if scenario == "cancel":
            token = cancellation.current()
            if token is not None:
                token.cancel("dry_run")
        return DryRunResponse(self._reply(payload), usage)

    # OpenAI client shape --------------------------------------------------------------------------------
    def client(self) -> Any:
        provider = self

        class _Completions:
            def create(self, **kwargs: Any) -> DryRunResponse:
                return provider({"messages": kwargs.get("messages") or []}, timeout=kwargs.get("timeout"))

        class _Chat:
            completions = _Completions()

        class _Client:
            chat = _Chat()

        return _Client()
