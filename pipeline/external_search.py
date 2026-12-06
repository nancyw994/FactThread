"""External (keyed JSON API) web search for FactThread: the Tavily adapter. EXPERIMENTAL, default OFF.

Nothing imports this module on a default path. It is reached only by an evaluation harness (``pipeline/eval_search_ab.py``)
or a later, separately authorized product wiring, and only when ``FACTTHREAD_SEARCH_PROVIDER=tavily`` is set (``search_from_env``).

API (checked 2026-12-04 against the vendor's reference, https://docs.tavily.com/documentation/api-reference/endpoint/search):
    POST https://api.tavily.com/search      ``Authorization: Bearer <TAVILY_API_KEY>``      JSON body
    {"query", "search_depth": "basic" (1 credit; "advanced" is 2), "max_results" (0-20, default 10),
     "include_raw_content" (default false), "include_usage" (default false)}
    200 -> {"query", "results": [{"title", "url", "content", "score", ...}], "response_time", "request_id", "usage": {"credits"}}
    errors: 400/422 bad request, 401 key wrong or missing, 429 rate limit (``Retry-After`` may be present), 432 key or plan
    limit, 433 pay-as-you-go limit, 434 flex-tier capacity, 5xx server error. Vendor query-length guidance: keep a query short;
    this adapter cuts a query at ``MAX_QUERY_CHARS`` characters.

Surface: ``ExternalSearch`` has the same surface as ``integrated_verification.IntegratedSearch`` (``search(query, limit) ->
(hits, error)``, ``calls``, ``attempts``, ``transport_kind``, ``benched``, ``backends``) so it can be injected as ``search`` into
1.1 ``verify()``. ``baseline_search`` wraps one for the shipped baseline (``search_evidence.investigate(search=...)``), whose
``SearchFn`` contract is the same tuple but which does not know ``SearchRateLimited``. Both arms of an A/B run can share ONE
``ExternalSearch``: an identical (query, limit) is answered from an in-process memo of earlier successful answers (no new
credit, recorded as ``cached``), so the two arms see identical search results.

Each HTTP call is classified (never retried, never silently replaced by another engine):
    200 + results with URLs        -> ok
    200 + ``results == []``        -> genuine_zero (the API says it found nothing)
    200 + invalid JSON / no usable results list / results without URLs -> parse_failure
    429, 432, 433, 401, 403        -> backend_failure, BENCHED for the rest of the run (nothing else will succeed)
    other 4xx/5xx, timeout, connection error -> backend_failure (benched after ``MAX_CONSECUTIVE_FAILURES`` in a row)
A cap on HTTP calls per run (``TavilyLedger``, default ``DEFAULT_MAX_CALLS`` = 200) is checked BEFORE each send; at the cap the
backend is benched with ``cap_reached`` and ``SearchRateLimited`` is raised exactly as for a rate-limited engine. Every call is
written to a local JSON ledger (separate from the Cerebras scheduler ledger) before it is sent.

The key is read from the environment only (the project's existing ``lib._load_env_file`` loads the worktree ``.env`` into the
environment when ``lib`` is imported; this module never opens ``.env``). It is held in memory, sent only in the Authorization
header, redacted from every recorded error, and never written to a ledger, log or exception message.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

ENDPOINT = "https://api.tavily.com/search"
DOCS_URL = "https://docs.tavily.com/documentation/api-reference/endpoint/search"
PROVIDERS = ("tavily",)
PROVIDER_ENV = "FACTTHREAD_SEARCH_PROVIDER"      # unset / off / ddgs = the shipped search; tavily = this adapter
KEY_ENV = "TAVILY_API_KEY"
MAX_CALLS_ENV = "FACTTHREAD_TAVILY_MAX_CALLS"
LEDGER_DIR_ENV = "FACTTHREAD_TAVILY_LEDGER_DIR"
RUN_ID_ENV = "FACTTHREAD_TAVILY_RUN_ID"
DEFAULT_MAX_CALLS = 200
DEFAULT_RUN_ID = "default"
MAX_QUERY_CHARS = 400
MAX_RESULTS_LIMIT = 20
MAX_CONSECUTIVE_FAILURES = 3
SEARCH_DEPTH = "basic"                           # 1 credit per request
SNIPPET_CHARS = 400                              # the same cap IntegratedSearch / lib.search_web apply
DEFAULT_TIMEOUT_S = 20.0
BENCH_STATUSES = {401: "auth", 403: "auth", 429: "rate_limited", 432: "quota", 433: "quota"}
OFF_VALUES = {"", "0", "off", "false", "no", "none", "ddgs", "default"}
REDACTED = "[redacted]"

HttpPost = Callable[[str, Mapping[str, str], bytes, float], "tuple[int, str]"]


def default_ledger_dir() -> Path:
    return Path.home() / "FactThread-alpha-data" / "tavily_ledger"


class TavilyCapReached(RuntimeError):
    """The hard cap on Tavily HTTP calls for this run is used up; nothing was sent."""


class AcceptanceSearchStopped(RuntimeError):
    """A live acceptance stop condition occurred; no further work should be dispatched."""


def _iv() -> Any:
    import integrated_verification   # frozen 1.1 module, imported unchanged and lazily (for its exception classes and helpers)

    return integrated_verification


def _config_error(message: str) -> Exception:
    return _iv().SearchConfigurationError(message)


# ================================================================================================ ledger
class TavilyLedger:
    """Per-run call counter in a local JSON file. ``reserve`` counts and persists a call BEFORE it is sent (so a crash still
    counts it) and refuses it at the cap; ``finish`` fills in what came back. The key and response bodies are never stored.
    Raising the cap is a configuration change; the count is never reset by this class."""

    VERSION = "tavily-ledger-1"

    def __init__(self, path: Path | str, max_calls: int | None = DEFAULT_MAX_CALLS, run_id: str = DEFAULT_RUN_ID):
        if max_calls is not None and int(max_calls) < 0:
            raise ValueError("max_calls must be >= 0")
        self.path, self.max_calls, self.run_id = Path(path), (int(max_calls) if max_calls is not None else None), run_id
        self._lock = threading.Lock()
        self._state = self._load()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, run_id: str | None = None, directory: Path | str | None = None,
                 max_calls: int | None = None) -> "TavilyLedger":
        env = os.environ if env is None else env
        rid = run_id or str(env.get(RUN_ID_ENV) or "").strip() or DEFAULT_RUN_ID
        raw = str(env.get(MAX_CALLS_ENV) or "").strip()
        try:
            cap = max_calls if max_calls is not None else (None if raw.lower() == "unlimited" else int(raw) if raw else DEFAULT_MAX_CALLS)
        except ValueError:
            raise ValueError(f"{MAX_CALLS_ENV} must be a whole number or 'unlimited', not {raw!r}") from None
        folder = Path(directory) if directory else (Path(str(env.get(LEDGER_DIR_ENV)).strip()).expanduser()
                                                    if str(env.get(LEDGER_DIR_ENV) or "").strip() else default_ledger_dir())
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in rid)
        return cls(folder / f"tavily__{safe}.json", cap, rid)

    def _load(self) -> dict[str, Any]:
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
            if (isinstance(state, dict) and state.get("version") == self.VERSION
                    and isinstance(state.get("entries"), list)
                    and type(state.get("calls_sent")) is int and state["calls_sent"] >= 0
                    and state["calls_sent"] == len(state["entries"])
                    and type(state.get("credits", 0)) is int and state.get("credits", 0) >= 0):
                return state
            raise ValueError("invalid Tavily ledger format")
        except FileNotFoundError:
            return {"version": self.VERSION, "run_id": self.run_id, "calls_sent": 0, "credits": 0, "entries": []}
        except (OSError, ValueError) as exc:
            raise ValueError("Tavily ledger is unreadable or invalid; refusing to reset its usage counter") from exc

    def _save(self) -> None:
        self._state["max_calls"] = self.max_calls
        self._state["saved_at"] = datetime.now(timezone.utc).isoformat()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + f".{uuid.uuid4().hex[:8]}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(self._state, handle, indent=1, sort_keys=True)
        os.replace(tmp, self.path)

    @property
    def calls_sent(self) -> int:
        return int(self._state["calls_sent"])

    @property
    def credits(self) -> int:
        return int(self._state.get("credits") or 0)

    def reserve(self, query: str) -> int:
        with self._lock:
            if self.max_calls is not None and self.calls_sent >= self.max_calls:
                raise TavilyCapReached(f"Tavily call cap reached: {self.calls_sent} of {self.max_calls} calls already sent for "
                                       f"run {self.run_id!r}; nothing was sent")
            self._state["calls_sent"] = self.calls_sent + 1
            self._state["entries"].append({"n": self.calls_sent, "at": datetime.now(timezone.utc).isoformat(),
                                           "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
                                           "query_chars": len(query), "status": "in_flight"})
            self._save()
            return self.calls_sent

    def finish(self, n: int, *, outcome: str, http_status: int | None, request_id: str | None, credits: int | None,
               detail: str = "") -> None:
        with self._lock:
            for entry in reversed(self._state["entries"]):
                if entry.get("n") == n:
                    entry.update(status="done", outcome=outcome, http_status=http_status, request_id=request_id,
                                 credits=credits, detail=detail[:200])
                    break
            self._state["credits"] = self.credits + int(credits or 0)
            self._save()

    def summary(self) -> dict[str, Any]:
        with self._lock:
            outs: dict[str, int] = {}
            for e in self._state["entries"]:
                outs[e.get("outcome") or e.get("status")] = outs.get(e.get("outcome") or e.get("status"), 0) + 1
            return {"run_id": self.run_id, "calls_sent": self.calls_sent, "max_calls": self.max_calls,
                    "credits": self.credits, "outcomes": outs, "path": str(self.path)}


# ================================================================================================ transport / classification
def ssl_context() -> ssl.SSLContext:
    """A VERIFYING TLS context. A python.org build has no default CA file (every https call then fails with CERTIFICATE_VERIFY_FAILED,
    seen in the first real run), so use ``certifi``'s bundle if it is installed, else the macOS system bundle, else the default.
    Verification is never switched off."""
    cafile = None
    try:
        import certifi

        cafile = certifi.where()
    except Exception:  # noqa: BLE001
        for candidate in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
            if os.path.isfile(candidate):
                cafile = candidate
                break
    if cafile and not os.path.isfile(cafile):
        cafile = None
    return ssl.create_default_context(cafile=cafile)


def urllib_post(url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> tuple[int, str]:
    """The one real network call of this module: (status, text). HTTP error statuses are returned, not raised."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=ssl_context()) as response:   # noqa: S310 - fixed https endpoint
            return int(response.status), response.read(2_000_000).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            text = exc.read(200_000).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            text = ""
        return int(exc.code), text


def _scrub(text: str, key: str | None) -> str:
    text = str(text)
    if key:
        text = text.replace(key, REDACTED)
    return text


def _api_error(text: str) -> str:
    try:
        data = json.loads(text)
        err = (data.get("detail") or {}).get("error") if isinstance(data, dict) and isinstance(data.get("detail"), dict) else None
        if isinstance(data, dict) and isinstance(data.get("detail"), list) and data["detail"]:
            err = (data["detail"][0] or {}).get("msg")
        return str(err or "")[:200]
    except (ValueError, AttributeError, TypeError):
        return ""


def classify_tavily_call(status: int | None, text: str | None, exc: BaseException | None = None, *,
                         key: str | None = None) -> dict[str, Any]:
    """{outcome, detail, rows, bench, request_id, credits} for one Tavily call (see the module docstring)."""
    out: dict[str, Any] = {"outcome": "backend_failure", "detail": "", "rows": [], "bench": None, "request_id": None, "credits": None}
    if exc is not None:
        timeout = isinstance(exc, (socket.timeout, TimeoutError)) or "timed out" in str(exc).lower() or \
            (isinstance(exc, urllib.error.URLError) and isinstance(getattr(exc, "reason", None), (socket.timeout, TimeoutError)))
        out["detail"] = ("timeout: " if timeout else "exception: ") + _scrub(f"{type(exc).__name__}: {exc}", key)[:200]
        return out
    if status != 200:
        extra = _api_error(text or "")
        label = BENCH_STATUSES.get(int(status or 0))
        if label:
            out["bench"] = label
            out["detail"] = (f"rate_limited: HTTP {status}" if label == "rate_limited" else f"{label}: HTTP {status}")
        elif status in (400, 422):
            out["detail"] = f"bad_request: HTTP {status}"
        elif status == 434:
            out["detail"] = "capacity: HTTP 434"
        elif isinstance(status, int) and status >= 500:
            out["detail"] = f"server_error: HTTP {status}"
        else:
            out["detail"] = f"HTTP {status}"
        if extra:
            out["detail"] += " - " + _scrub(extra, key)
        return out
    try:
        data = json.loads(text or "")
    except ValueError:
        out.update(outcome="parse_failure", detail=f"HTTP 200 body of {len(text or '')} chars is not valid JSON")
        return out
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        out.update(outcome="parse_failure", detail="HTTP 200 JSON has no 'results' list")
        return out
    out["request_id"] = str(data.get("request_id")) if data.get("request_id") else None
    usage = data.get("usage")
    if isinstance(usage, dict) and isinstance(usage.get("credits"), (int, float)):
        out["credits"] = int(usage["credits"])
    rows = [r for r in results if isinstance(r, dict) and isinstance(r.get("url"), str) and r["url"].strip()]
    if rows:
        out.update(outcome="ok", detail=f"{len(rows)} result(s)", rows=rows)
    elif results:
        out.update(outcome="parse_failure", detail=f"HTTP 200 with {len(results)} result(s), none with a url")
    else:
        out.update(outcome="genuine_zero", detail="HTTP 200: the API returned no results")
    return out


def resolve_api_key(env: Mapping[str, str] | None = None) -> str:
    """The Tavily key from the environment (after the project's own .env loader ran). Raises SearchConfigurationError, with no
    key material in the message, when it is missing."""
    if env is None:
        try:
            import lib   # noqa: F401 - importing the shipped lib runs its existing .env loader (setdefault into os.environ)
        except Exception:  # noqa: BLE001 - a missing optional client must not hide the real error below
            pass
        env = os.environ
    key = str(env.get(KEY_ENV) or "").strip()
    if not key:
        raise _config_error(f"{KEY_ENV} is not set: add it to the environment or the worktree .env (never to a tracked file); "
                            "no Tavily request was made")
    return key


# ================================================================================================ the search object
class ExternalSearch:
    """``search(query, limit) -> (hits, error)`` over one keyed JSON API. See the module docstring."""

    backends = ("tavily",)

    def __init__(self, provider: str = "tavily", *, http_post: HttpPost | None = None, api_key: str | None = None,
                 env: Mapping[str, str] | None = None, ledger: TavilyLedger | None = None, max_results: int | None = None,
                 timeout: float = DEFAULT_TIMEOUT_S, share_answers: bool = True,
                 max_consecutive_failures: int = MAX_CONSECUTIVE_FAILURES, include_raw_content: bool = False):
        if provider not in PROVIDERS:
            raise _config_error(f"unknown external search provider {provider!r}; known: {', '.join(PROVIDERS)}")
        self.provider = provider
        self._key = api_key.strip() if api_key and api_key.strip() else resolve_api_key(env)
        self._post = http_post or urllib_post
        self.ledger = ledger if ledger is not None else TavilyLedger.from_env(env)
        self.max_results, self.timeout = max_results, float(timeout)
        self.share_answers, self.max_consecutive_failures = bool(share_answers), int(max_consecutive_failures)
        self.include_raw_content = bool(include_raw_content)
        self.transport_kind = f"external_{provider}"
        self.region = None
        self.calls: list[dict[str, Any]] = []
        self.benched: dict[str, str] = {}
        self.attempts = 0                       # HTTP requests actually sent (cache hits and refused calls are not attempts)
        self._memo: dict[tuple[str, int], tuple[list[dict[str, str]], dict[str, Any]]] = {}
        self._failures = 0
        self._lock = threading.Lock()

    def __repr__(self) -> str:                  # never show the key
        return f"ExternalSearch(provider={self.provider!r}, attempts={self.attempts}, benched={sorted(self.benched)})"

    # -- request
    def _body(self, query: str, limit: int) -> bytes:
        count = self.max_results if self.max_results is not None else limit
        body: dict[str, Any] = {"query": query, "search_depth": SEARCH_DEPTH, "max_results": max(1, min(int(count), MAX_RESULTS_LIMIT)),
                                "include_usage": True}
        if self.include_raw_content:
            body["include_raw_content"] = True
        return json.dumps(body).encode("utf-8")

    def _record(self, query: str, limit: int, engine: dict[str, Any], hits: int, outcome: str, scope: "ScopedSearch | None" = None) -> None:
        call = {"query": query, "region": self.region, "transport": self.transport_kind, "engines": [engine],
                "hits": hits, "outcome": outcome, "benched": dict(self.benched)}
        self.calls.append(call)
        if scope is not None:
            scope.calls.append(call)

    def scoped(self) -> "ScopedSearch":
        """A per-claim view for a record of its own: same backend, answers, bench and ledger, but its own ``calls`` / ``attempts``
        (the frozen ``verify`` persists ``search.calls`` whole, which on the shared object would hold every earlier claim)."""
        return ScopedSearch(self)

    def _engine(self, outcome: str, detail: str, hits: int, status: int | None, chars: int | None, **more: Any) -> dict[str, Any]:
        return {"backend": "tavily", "outcome": outcome, "detail": detail, "hits": hits,
                "status_codes": [status] if status is not None else None, "page_chars": chars,
                "status": "ok" if outcome == "ok" else ("no_results" if outcome.endswith("zero") else "error"),
                "error": None if outcome in ("ok", "genuine_zero") else detail, **more}

    def _hits(self, rows: list[dict[str, Any]], limit: int) -> list[dict[str, str]]:
        import search_evidence

        hits: list[dict[str, str]] = []
        seen: set[str] = set()
        for row in rows:
            url = str(row.get("url") or "").strip()
            key = search_evidence._url_key(url)
            if not url or key in seen:
                continue
            seen.add(key)
            body = str(row.get("content") or "")[:SNIPPET_CHARS]
            hits.append({"title": str(row.get("title") or url), "url": url, "quote": body, "snippet": body, "engine": "tavily"})
        return hits[:limit]

    def __call__(self, query: str, limit: int) -> tuple[list[dict[str, str]], str | None]:
        with self._lock:
            return self._call(query, limit)

    def _call(self, query: str, limit: int, scope: "ScopedSearch | None" = None) -> tuple[list[dict[str, str]], str | None]:
        iv = _iv()
        q = " ".join(str(query or "").split())[:MAX_QUERY_CHARS]
        if not q:
            self._record(str(query), limit, self._engine("configuration_error", "empty query: nothing was sent", 0, None, None),
                         0, "configuration_error", scope)
            return [], "external search: the query is empty; nothing was sent"
        memo = self._memo.get((q, limit)) if self.share_answers else None
        if memo is not None:
            hits, info = memo
            self._record(q, limit, self._engine(info["outcome"], "answered from this run's earlier identical search (no new call)",
                                                len(hits), info.get("status"), info.get("chars"), cached=True), len(hits), info["outcome"], scope)
            if hits:
                return [dict(h) for h in hits], None
            return [], f"external search found nothing [{info['outcome']}] (tavily: {info['outcome']} - cached answer)"
        if self.benched:
            return self._refused(q, limit, "; ".join(f"{k}: {v}" for k, v in self.benched.items()), scope)
        try:
            n = self.ledger.reserve(q)
        except TavilyCapReached as exc:
            self.benched["tavily"] = "cap_reached: " + str(exc)
            return self._refused(q, limit, str(exc), scope)
        self.attempts += 1
        if scope is not None:
            scope.attempts += 1
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json", "Accept": "application/json"}
        status: int | None = None
        text: str | None = None
        exc_seen: BaseException | None = None
        started = time.monotonic()
        try:
            status, text = self._post(ENDPOINT, headers, self._body(q, limit), self.timeout)
        except Exception as exc:  # noqa: BLE001 - a transport failure is a classified outcome, never a verdict
            exc_seen = exc
        res = classify_tavily_call(status, text, exc_seen, key=self._key)
        hits = self._hits(res["rows"], limit) if res["outcome"] == "ok" else []
        self.ledger.finish(n, outcome=res["outcome"], http_status=status, request_id=res["request_id"], credits=res["credits"],
                           detail=res["detail"])
        if res["outcome"] == "backend_failure":
            self._failures += 1
        else:
            self._failures = 0
        if res["bench"]:
            self.benched["tavily"] = res["detail"]
        elif self._failures >= self.max_consecutive_failures:
            self.benched["tavily"] = f"consecutive_failures: {self._failures} backend failures in a row (last: {res['detail']})"
        chars = len(text) if text is not None else None
        extra = {"request_id": res["request_id"], "credits": res["credits"], "elapsed_s": round(time.monotonic() - started, 3)}
        self._record(q, limit, self._engine(res["outcome"], res["detail"], len(hits), status, chars, **extra), len(hits), res["outcome"], scope)
        if str(os.environ.get("FACTTHREAD_ACCEPTANCE_FAIL_CLOSED") or "").lower() in {"1", "on", "true", "yes"} and (
            res["outcome"] == "backend_failure" or res.get("bench")
        ):
            self.benched["tavily"] = "acceptance_stop: " + res["detail"]
            raise AcceptanceSearchStopped("Acceptance stopped after a search provider failure: " + res["detail"])
        if self.share_answers and res["outcome"] in ("ok", "genuine_zero"):
            self._memo[(q, limit)] = ([dict(h) for h in hits], {"outcome": res["outcome"], "status": status, "chars": chars})
        if hits:
            return hits, None
        if self.benched:
            raise iv.SearchRateLimited("the external search backend is benched for this run: " +
                                       "; ".join(f"{k}: {v}" for k, v in self.benched.items()))
        return [], f"external search found nothing [{res['outcome']}] (tavily: {res['outcome']} - {res['detail']})"

    def _refused(self, q: str, limit: int, why: str, scope: "ScopedSearch | None" = None) -> tuple[list[dict[str, str]], str | None]:
        """Nothing was sent: the backend is benched (or the call cap is reached)."""
        self._record(q, limit, self._engine("backend_failure", "not sent - " + why[:200], 0, None, None), 0, "backend_failure", scope)
        if "acceptance_stop:" in why:
            raise AcceptanceSearchStopped("Acceptance is stopped; no further search was sent")
        raise _iv().SearchRateLimited("the external search backend is benched for this run: " +
                                      "; ".join(f"{k}: {v}" for k, v in self.benched.items()))

    def summary(self) -> dict[str, Any]:
        outs: dict[str, int] = {}
        for c in self.calls:
            outs[c["outcome"]] = outs.get(c["outcome"], 0) + 1
        return {"provider": self.provider, "queries": len(self.calls), "http_calls": self.attempts,
                "cached_answers": sum(1 for c in self.calls if c["engines"][0].get("cached")), "outcomes": outs,
                "benched": dict(self.benched), "ledger": self.ledger.summary()}


class ScopedSearch:
    """See ``ExternalSearch.scoped``: callable with the ``IntegratedSearch`` surface, a private ``calls`` / ``attempts``."""

    def __init__(self, parent: ExternalSearch):
        self.parent = parent
        self.calls: list[dict[str, Any]] = []
        self.attempts = 0
        self.transport_kind, self.backends = parent.transport_kind, parent.backends

    @property
    def benched(self) -> dict[str, str]:
        return self.parent.benched

    def __call__(self, query: str, limit: int) -> tuple[list[dict[str, str]], str | None]:
        with self.parent._lock:
            return self.parent._call(query, limit, self)


class baseline_search:
    """Adapter for the shipped baseline: ``search_evidence.investigate(..., search=baseline_search(shared))``. Same tuple
    contract; ``SearchRateLimited`` (benched / cap reached) becomes an error string, which the baseline reports as a rate-limited
    or unavailable search instead of crashing. Attributes (``calls``, ``attempts``...) are delegated to the shared object, and
    the baseline's one rate-limit retry hits the benched object, so it sends nothing."""

    def __init__(self, shared: ExternalSearch):
        self.shared = shared

    def __call__(self, query: str, limit: int) -> tuple[list[dict[str, str]], str | None]:
        try:
            return self.shared(query, limit)
        except _iv().SearchRateLimited as exc:
            return [], f"rate limit: {exc}"

    def __getattr__(self, name: str) -> Any:
        return getattr(self.shared, name)


def search_from_env(env: Mapping[str, str] | None = None, *, http_post: HttpPost | None = None, ledger: TavilyLedger | None = None,
                    **kwargs: Any) -> ExternalSearch | None:
    """None unless ``FACTTHREAD_SEARCH_PROVIDER`` names a provider (default: nothing uses an external search)."""
    source = os.environ if env is None else env
    name = str(source.get(PROVIDER_ENV) or "").strip().lower()
    if name in OFF_VALUES:
        return None
    if name not in PROVIDERS:
        raise _config_error(f"{PROVIDER_ENV}={name!r} is not a known provider ({', '.join(PROVIDERS)}); unset it for the shipped search")
    return ExternalSearch(name, http_post=http_post, env=env, ledger=ledger, **kwargs)
