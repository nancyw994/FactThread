"""Provider-call scheduler (``call-scheduler-1``). Reached only behind FACTTHREAD_SCHEDULER (default off) via
scripts/llm_client.py, or in FACTTHREAD_OFFLINE dev mode; no module imports it at import time.

Why: the P4 regression run spaced Judge calls by a fixed 6 s and hit the Cerebras free tier's 5 requests/minute
(429 on call 10). A fixed gap ignores tokens/minute, day quotas, other callers and what the provider reports. This
module decides WHEN one call to ONE provider/model may start. It never chooses or changes the provider.

Design
* ``Limits``           config-driven (``limits_for(provider, env)``): requests/minute (rpm), tokens/minute (tpm),
                       optional requests/day (rpd) and tokens/day (tpd), a safety factor, burst, per-request timeout,
                       maximum queue wait, and an optional run budget (``max_requests``). Nothing is hard-coded per
                       call site; ``PROVIDER_DEFAULTS`` only holds values observed so far (Cerebras: 5 rpm).
* ``TokenBucket``      continuous refill (capacity / period per second). One bucket per enabled limit. A request
                       needs 1 request-token from every request bucket and ``estimated_tokens`` from every token bucket.
                       Burst defaults to 1 for request buckets, i.e. evenly spaced calls (5 rpm -> one call per 12 s).
* pre-call estimate    ``estimate_tokens(prompt_chars, max_completion)`` (chars/4 + completion allowance); after the
                       call ``settle`` charges the difference between real usage and the estimate (bucket may go
                       negative, which delays the next call: no budget is invented).
* provider headers     ``observe_headers`` reads ``x-ratelimit-remaining-*`` / ``x-ratelimit-reset-*`` (OpenAI-style
                       and Cerebras-style names) and can only make the local buckets MORE conservative.
* 429 / retry-after    never retried automatically. Policy ``stop`` (default, for experiments: the run stops and
                       reports) or ``park`` (product: no call starts before ``retry_at``; the caller shows "rate
                       limited, retry at ..." and resumes explicitly). No paid fallback, no provider switch.
* provider 5xx/timeout Policy ``on_server_error`` ``stop`` (default ``continue`` keeps the old behaviour; the Private Alpha forces ``stop``): a provider 5xx or a
                       timeout is never retried and ALSO stops the scheduler exactly like a 429 stop: ``stopped`` is
                       persisted in the ledger, every later request returns ``stopped`` (in-process and after a
                       restart) until an explicit ``resume()``. It does not depend on any external poller.
* timeout              ``send`` gets ``timeout=`` (the HTTP client should honour it) and the scheduler also enforces a
                       hard deadline in a worker thread; a late answer is discarded. Tokens stay charged.
* cancellation         ``pipeline/cancellation.Token``: checked before queueing, while waiting (sleeps in slices)
                       and before sending. A cancelled waiting request returns its reservation; an in-flight request's
                       answer is discarded (same rule as cancellation.py: a request on the wire is not interrupted).
* recovery             ``snapshot()`` / ``restore()`` (JSON-able; ``save_state`` writes atomically). The ledger keeps
                       one entry per request id; ``run_batch`` skips ids already ``ok`` so a resumed run never repeats
                       a completed call, and restored buckets keep their (time-adjusted) levels so a restart cannot burst.

* fairness             strict FIFO: each ``submit`` takes a ticket; only the head of the queue may reserve budget,
                       later requests wait behind it (a large-token head blocks smaller requests; no reordering).
* unknown in-flight    with ``state_path`` set, a request is written to the ledger as ``in_flight`` BEFORE it is sent.
                       After a restart ``restore`` marks it ``unknown``: the provider may or may not have processed
                       (and billed) it. Such an id is NEVER resent automatically; ``submit`` returns
                       ``unknown_needs_resolution`` until ``resolve(id, "completed" | "abandon" | "resend")``.

* shared quota         ``SharedQuota``: provider/account-level limits shared by several (provider, model) schedulers,
                       e.g. every model behind one API key. Quotas are NOT assumed to be independent per model: a
                       request needs budget from its own buckets AND every attached pool (reserved atomically), real
                       usage is reconciled in both, and by default a 429 on one model parks every scheduler on the
                       same pool (the provider rarely says whether the limit hit was per model or per account).
                       ``llm_client`` attaches one pool per provider + key name; its limits come from
                       ``FACTTHREAD_SCHED_<PROVIDER>_SHARED_<RPM|TPM|RPD|TPD>`` (none set = 429 sharing only).
                       FIFO holds within one scheduler; across schedulers of a pool, order is first-come at
                       admission, not a global queue.

Scope limit (important): limits are enforced per process. Several processes (two servers, a server plus an eval
script, two machines) sharing one API key each believe they own the whole quota, so the provider can still return
429. A shared quota needs a shared store (file lock / SQLite / Redis) or one process that owns all calls; until then
run one model-calling process per key, or give each process an explicit share via ``FACTTHREAD_SCHED_*``.

Statuses returned in ``Outcome.status``: ok, rate_limited, timeout, cancelled, error, stopped, parked,
budget_exhausted, too_large, max_wait_exceeded, provider_mismatch, unknown_needs_resolution, abandoned. Only ``ok``
carries a result; ``error`` / ``rate_limited`` / ``timeout`` carry the original exception in ``Outcome.error`` (never
serialised).

Pure stdlib; clock and sleep are injectable (tests use a fake clock). It makes no network or model call itself:
``send`` is always supplied by the caller.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import cancellation

VERSION = "call-scheduler-1"
_EPS = 1e-9          # bucket units treated as equal
_MIN_WAIT = 1e-3     # seconds; smallest wait ever requested (keeps a float clock moving)
ENV_PREFIX = "FACTTHREAD_SCHED_"
STATUSES = ("ok", "rate_limited", "timeout", "cancelled", "error", "stopped", "parked", "budget_exhausted",
            "too_large", "max_wait_exceeded", "provider_mismatch", "unknown_needs_resolution", "abandoned")
RESOLUTIONS = ("completed", "abandon", "resend")

# Observed values only. Cerebras gpt-oss-120b free tier: 429 at 5 requests/minute in the P4 run (2026-12-01).
# Its token and day limits were not measured; set them through FACTTHREAD_SCHED_* or learn them from headers.
PROVIDER_DEFAULTS: dict[str, dict[str, Any]] = {
    "cerebras": {"rpm": 5},
}


@dataclass(frozen=True)
class Limits:
    rpm: float | None = None              # requests per minute
    tpm: float | None = None              # tokens per minute (prompt + completion)
    rpd: float | None = None              # requests per day
    tpd: float | None = None              # tokens per day
    safety: float = 0.9                   # use this share of each published limit
    burst: float = 1.0                    # request-bucket capacity (1 = evenly spaced)
    request_timeout_s: float = 120.0
    max_wait_s: float = 900.0             # longest a request may wait in the queue
    max_requests: int | None = None       # run budget, counts every attempt sent (a 429 counts)
    max_tokens: int | None = None         # cumulative token budget (persisted); TPD is a refilling bucket, this is not
    on_rate_limit: str = "stop"           # stop | park
    default_park_s: float = 60.0          # park time when a 429 carries no retry-after
    on_server_error: str = "continue"     # stop | continue: with stop, a provider 5xx or a timeout stops the scheduler (persisted); the alpha forces stop

    def __post_init__(self) -> None:
        for name in ("rpm", "tpm", "rpd", "tpd"):
            value = getattr(self, name)
            if value is not None and not (isinstance(value, (int, float)) and value > 0):
                raise ValueError(f"{name} must be a positive number or None")
        if not 0 < self.safety <= 1:
            raise ValueError("safety must be in (0, 1]")
        if self.burst < 1:
            raise ValueError("burst must be >= 1")
        if self.request_timeout_s <= 0 or self.max_wait_s < 0 or self.default_park_s <= 0:
            raise ValueError("timeouts must be positive")
        if self.max_requests is not None and self.max_requests < 0:
            raise ValueError("max_requests must be >= 0")
        if self.max_tokens is not None and self.max_tokens < 0:
            raise ValueError("max_tokens must be >= 0")
        if self.on_rate_limit not in ("stop", "park"):
            raise ValueError("on_rate_limit must be 'stop' or 'park'")
        if self.on_server_error not in ("stop", "continue"):
            raise ValueError("on_server_error must be 'stop' or 'continue'")


_ENV_FIELDS = {"RPM": ("rpm", float), "TPM": ("tpm", float), "RPD": ("rpd", float), "TPD": ("tpd", float),
               "SAFETY": ("safety", float), "BURST": ("burst", float), "TIMEOUT_S": ("request_timeout_s", float),
               "MAX_WAIT_S": ("max_wait_s", float), "MAX_REQUESTS": ("max_requests", int), "MAX_TOKENS": ("max_tokens", int),
               "ON_RATE_LIMIT": ("on_rate_limit", str), "DEFAULT_PARK_S": ("default_park_s", float),
               "ON_SERVER_ERROR": ("on_server_error", str)}


def limits_for(provider: str, env: Mapping[str, str] | None = None, **overrides: Any) -> Limits:
    """Provider defaults, then ``FACTTHREAD_SCHED_<FIELD>``, then ``FACTTHREAD_SCHED_<PROVIDER>_<FIELD>`` (provider-
    specific wins), then explicit overrides."""
    env = os.environ if env is None else env
    pname = re.sub(r"[^A-Z0-9]", "_", str(provider or "").upper())
    values: dict[str, Any] = dict(PROVIDER_DEFAULTS.get(str(provider or "").lower(), {}))
    for suffix, (name, cast) in _ENV_FIELDS.items():
        raw = str(env.get(f"{ENV_PREFIX}{pname}_{suffix}") or env.get(ENV_PREFIX + suffix) or "").strip()
        if not raw:
            continue
        if raw.lower() in ("off", "none", "0") and name in ("rpm", "tpm", "rpd", "tpd", "max_requests", "max_tokens"):
            values[name] = None
            continue
        values[name] = cast(raw.lower()) if cast is str else cast(raw)
    values.update(overrides)
    return Limits(**values)


def estimate_tokens(prompt_chars: int, max_completion: int = 0) -> int:
    """Conservative pre-call estimate: about 4 characters per token for the prompt, plus the completion allowance."""
    return int(math.ceil(max(0, int(prompt_chars)) / 4.0)) + max(0, int(max_completion))


class TokenBucket:
    """Continuous-refill bucket. ``level`` may go negative after ``charge`` (real usage above the estimate)."""

    def __init__(self, name: str, capacity: float, period_s: float, now: float, level: float | None = None):
        if capacity <= 0 or period_s <= 0:
            raise ValueError("bucket capacity and period must be positive")
        self.name = name
        self.capacity = float(capacity)
        self.rate = self.capacity / float(period_s)   # units per second
        self.period_s = float(period_s)
        self.level = self.capacity if level is None else float(level)
        self.updated = float(now)

    def refill(self, now: float) -> None:
        if now > self.updated:
            self.level = min(self.capacity, self.level + (now - self.updated) * self.rate)
        self.updated = max(self.updated, now)   # a clock that goes back never adds budget

    def wait_for(self, amount: float, now: float) -> float:
        self.refill(now)
        if self.level >= amount - _EPS:   # float refill must not leave a 1e-15 s wait that never ends
            return 0.0
        return max(_MIN_WAIT, (amount - self.level) / self.rate)

    def take(self, amount: float, now: float) -> None:
        self.refill(now)
        self.level -= amount

    def charge(self, amount: float) -> None:
        self.level -= amount

    def clamp(self, remaining: float, now: float, reset_s: float | None = None) -> None:
        """Provider says only ``remaining`` units are left: never hold more than that (more conservative only)."""
        self.refill(now)
        if remaining < self.level:
            self.level = float(remaining)
        if reset_s is not None and remaining <= 0 and reset_s > 0:
            # nothing left until reset: make the bucket need reset_s to reach one unit
            self.level = min(self.level, 1.0 - reset_s * self.rate)

    def state(self) -> dict[str, float]:
        return {"capacity": self.capacity, "period_s": self.period_s, "level": self.level, "updated": self.updated}


def _make_buckets(limits: "Limits", now: float) -> tuple[list[TokenBucket], list[TokenBucket]]:
    s = limits.safety
    requests: list[TokenBucket] = []
    tokens: list[TokenBucket] = []
    if limits.rpm:
        cap = limits.burst   # capacity = burst, refill = rpm*safety per minute
        requests.append(TokenBucket("rpm", cap, 60.0 * cap / (limits.rpm * s), now))
    if limits.rpd:
        requests.append(TokenBucket("rpd", limits.rpd * s, 86400.0, now))
    if limits.tpm:
        tokens.append(TokenBucket("tpm", limits.tpm * s, 60.0, now))
    if limits.tpd:
        tokens.append(TokenBucket("tpd", limits.tpd * s, 86400.0, now))
    return requests, tokens


def _restore_buckets(buckets: list[TokenBucket], saved: Mapping[str, Any], now: float) -> None:
    for b in buckets:
        st = saved.get(b.name)
        if not st:
            continue
        b.level = min(b.capacity, float(st.get("level", b.capacity)))
        b.updated = float(st.get("updated", now))
        b.refill(now)
        if now < b.updated:
            b.updated = now


class SharedQuota:
    """Provider/account-level quota shared by several ``Scheduler`` instances (see module docstring).

    Lock order: a scheduler takes its own lock, then pool locks sorted by name; a pool never takes a scheduler lock.
    """

    def __init__(self, name: str, limits: "Limits", *, clock: Callable[[], float] = time.time,
                 park_members_on_429: bool = True, state_path: Path | str | None = None):
        self.name, self.limits, self._clock = str(name), limits, clock
        self.park_members_on_429 = park_members_on_429
        self.lock = threading.RLock()
        self.request_buckets, self.token_buckets = _make_buckets(limits, clock())
        self.parked_until: float | None = None
        self.parked_by: str | None = None
        self.requests_sent = 0
        self.tokens_charged = 0
        self.state_path = Path(state_path) if state_path else None

    def blocked(self, now: float) -> float | None:
        return self.parked_until if self.parked_until is not None and now < self.parked_until else None

    def wait_needed(self, tokens: int, now: float) -> float:
        wait = 0.0
        for b in self.request_buckets:
            wait = max(wait, b.wait_for(1.0, now))
        for b in self.token_buckets:
            wait = max(wait, b.wait_for(float(tokens), now))
        return wait

    def too_large(self, tokens: int) -> bool:
        return any(tokens > b.capacity for b in self.token_buckets)

    def take(self, tokens: int, now: float) -> None:
        for b in self.request_buckets:
            b.take(1.0, now)
        for b in self.token_buckets:
            b.take(float(tokens), now)
        self.requests_sent += 1
        self.tokens_charged += tokens

    def refund(self, tokens: int) -> None:
        with self.lock:
            for b in self.request_buckets:
                b.charge(-1.0)
            for b in self.token_buckets:
                b.charge(-float(tokens))
            self.requests_sent -= 1
            self.tokens_charged -= tokens
            self.persist()

    def settle(self, delta: int) -> None:
        with self.lock:
            for b in self.token_buckets:
                b.charge(float(delta))
            self.tokens_charged += delta
            self.persist()

    def park(self, until: float, by: str) -> None:
        with self.lock:
            if self.parked_until is None or until > self.parked_until:
                self.parked_until, self.parked_by = until, by
            for b in self.request_buckets:
                b.level = min(b.level, 0.0)
            self.persist()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            now = self._clock()
            for b in self.request_buckets + self.token_buckets:
                b.refill(now)
            return {"version": VERSION, "pool": self.name, "limits": asdict(self.limits), "saved_at": now,
                    "buckets": {b.name: b.state() for b in self.request_buckets + self.token_buckets},
                    "parked_until": self.parked_until, "parked_by": self.parked_by,
                    "requests_sent": self.requests_sent, "tokens_charged": self.tokens_charged}

    def restore(self, state: Mapping[str, Any]) -> None:
        if state.get("version") != VERSION or state.get("pool") != self.name:
            raise ValueError("shared quota state belongs to another pool or version")
        with self.lock:
            _restore_buckets(self.request_buckets + self.token_buckets, state.get("buckets") or {}, self._clock())
            self.parked_until, self.parked_by = state.get("parked_until"), state.get("parked_by")
            self.requests_sent = int(state.get("requests_sent") or 0)
            self.tokens_charged = int(state.get("tokens_charged") or 0)

    def persist(self) -> None:
        if self.state_path is not None:
            save_state(self.state_path, self.snapshot())


def shared_limits_for(provider: str, env: Mapping[str, str] | None = None) -> "Limits":
    """Account-level limits: ``FACTTHREAD_SCHED_<PROVIDER>_SHARED_<RPM|TPM|RPD|TPD>`` (unset = no shared bucket)."""
    env = os.environ if env is None else env
    pname = re.sub(r"[^A-Z0-9]", "_", str(provider or "").upper())
    values: dict[str, Any] = {}
    for suffix in ("RPM", "TPM", "RPD", "TPD"):
        raw = str(env.get(f"{ENV_PREFIX}{pname}_SHARED_{suffix}") or "").strip()
        if raw and raw.lower() not in ("off", "none", "0"):
            values[suffix.lower()] = float(raw)
    safety = str(env.get(f"{ENV_PREFIX}{pname}_SHARED_SAFETY") or "").strip()
    if safety:
        values["safety"] = float(safety)
    return Limits(**values)


@dataclass
class Request:
    request_id: str
    provider: str
    model: str
    estimated_tokens: int
    payload: Any = None


@dataclass
class Outcome:
    request_id: str
    status: str
    result: Any = None
    waited_s: float = 0.0
    latency_s: float | None = None
    tokens_charged: int = 0
    retry_at: float | None = None
    detail: str = ""
    error: Any = None

    def public(self) -> dict[str, Any]:
        # Not asdict(self): it deep-copies every field first, including the provider's exception, and the SDK's
        # exceptions (APIConnectionError, APIStatusError) cannot be deep-copied. That raised a TypeError in the
        # middle of recording a failed request and left its ledger entry "in_flight".
        return {f.name: getattr(self, f.name) for f in fields(self) if f.name not in ("result", "error")}


def provider_status(box: Mapping[str, Any]) -> str:
    """What the provider actually did with a sent request: completed / timeout / rate_limited / error:<Type>."""
    exc = box.get("error")
    if exc is None:
        return "completed"
    if isinstance(exc, cancellation.Cancelled):
        return "not_sent"
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return "timeout"
    if _rate_limit_error(exc)[0]:
        return "rate_limited"
    return f"error:{type(exc).__name__}"


def _parse_duration(raw: Any) -> float | None:
    """'12', '12.5', '120ms', '1s', '6m0s', '1h2m3.5s' -> seconds."""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    total, matched = 0.0, False
    for value, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", text):
        matched = True
        total += float(value) * {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    return total if matched else None


def _rate_limit_error(exc: BaseException) -> tuple[bool, float | None]:
    """(is a 429, retry-after seconds). Same tests as scripts/llm_client.is_rate_limit, without importing it."""
    status = getattr(exc, "status_code", None)
    is_429 = status == 429 or type(exc).__name__ in ("RateLimited", "RateLimitError")
    retry = _parse_duration(getattr(exc, "retry_after", None))
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if retry is None and headers is not None and hasattr(headers, "get"):
        retry = _parse_duration(headers.get("retry-after"))
    return is_429, retry


def server_error_status(exc: BaseException) -> int | None:
    """The provider's 5xx status carried by an error (HTTP status attribute, the response's, or the SDK's
    InternalServerError), else None. A 429, a 4xx or a non-HTTP error is not a 5xx."""
    for source in (exc, getattr(exc, "response", None)):
        for name in ("status_code", "status"):
            value = getattr(source, name, None)
            if isinstance(value, int) and not isinstance(value, bool) and 500 <= value <= 599:
                return value
    return 500 if type(exc).__name__ == "InternalServerError" else None


class Scheduler:
    """One scheduler per (provider, model). ``submit`` blocks until the call may start, runs ``send`` and returns
    an ``Outcome``; it never raises for provider errors (``cancellation.Cancelled`` is turned into a status too)."""

    def __init__(self, provider: str, model: str, limits: Limits, send: Callable[..., Any], *,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] | None = None,
                 usage_of: Callable[[Any], int | None] | None = None, wait_slice_s: float = 1.0,
                 state_path: Path | str | None = None, shared: Iterable[SharedQuota] = ()):
        self.provider, self.model, self.limits = str(provider), str(model), limits
        self.shared: list[SharedQuota] = sorted(shared, key=lambda q: q.name)
        self._send, self._clock = send, clock
        self._sleep = sleep or time.sleep
        self._usage_of = usage_of or _default_usage
        self._slice = max(0.001, float(wait_slice_s))
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._queue: deque[int] = deque()
        self._tickets_issued = 0
        self.state_path = Path(state_path) if state_path else None
        self.request_buckets, self.token_buckets = _make_buckets(limits, clock())
        self.parked_until: float | None = None
        self.stopped: str | None = None
        self.requests_sent = 0
        self.tokens_charged = 0
        self.ledger: dict[str, dict[str, Any]] = {}
        self._extra: dict[str, dict[str, Any]] = {}   # accounting labels of requests being decided (not persisted)

    # ------------------------------------------------------------------ admission
    def _blocked(self, now: float, tokens: int = 0) -> tuple[str, float | None] | None:
        if self.stopped:
            return "stopped", None
        if self.limits.max_requests is not None and self.requests_sent >= self.limits.max_requests:
            return "budget_exhausted", None
        if self.limits.max_tokens is not None and self.tokens_charged + tokens > self.limits.max_tokens:
            return "budget_exhausted", None   # cumulative admission limit (settled + in-flight reservations + this request): never refills, survives restarts via the ledger
        if self.parked_until is not None and now < self.parked_until:
            return "parked", self.parked_until
        for pool in self.shared:
            until = pool.blocked(now)
            if until is not None:
                return "parked", until
        return None

    def _wait_needed(self, tokens: int, now: float) -> float:
        wait = 0.0
        for b in self.request_buckets:
            wait = max(wait, b.wait_for(1.0, now))
        for b in self.token_buckets:
            wait = max(wait, b.wait_for(float(tokens), now))
        for pool in self.shared:
            wait = max(wait, pool.wait_needed(tokens, now))
        return wait

    def _too_large(self, tokens: int) -> bool:
        return any(tokens > b.capacity for b in self.token_buckets) or any(p.too_large(tokens) for p in self.shared)

    def _stopped_detail(self) -> str:
        """Why the scheduler refuses every request (kept in the ledger entry of each refused request)."""
        reason = str(self.stopped or "")
        kind = reason.split(":", 1)[0]
        what = {"rate_limited": "a provider 429", "server_error": "a provider 5xx error",
                "timeout": "a provider timeout"}.get(kind, "an earlier stop")
        return (f"stopped after {what} ({reason}); the stop is saved in the ledger and survives a restart; "
                f"no model request was sent")

    def _too_large_detail(self, tokens: int) -> str:
        """Fail fast (Private Alpha preflight D): a request whose estimate can never fit a token bucket is refused at
        once, before queueing and again if a capacity shrinks while it waits; it is never sent, charged or retried."""
        caps = [(b.name, b.capacity) for b in self.token_buckets]
        caps += [(f"shared:{p.name}:{b.name}", b.capacity) for p in self.shared for b in p.token_buckets]
        name, cap = min(((n, c) for n, c in caps if tokens > c), key=lambda item: item[1], default=("?", 0.0))
        return (f"estimate {tokens} tokens exceeds the {name} bucket capacity {cap:.0f}; refused without sending "
                f"(it could never be admitted); lower the prompt or max_completion_tokens")

    def _budget_detail(self, tokens: int) -> str:
        """Which cumulative budget refused the request (kind is the first word: ``request`` or ``token``)."""
        if self.limits.max_requests is not None and self.requests_sent >= self.limits.max_requests:
            return (f"request budget exhausted: {self.requests_sent} of {self.limits.max_requests} requests already "
                    f"sent; nothing was sent")
        return (f"token budget exhausted: {self.tokens_charged} tokens charged + estimate {tokens} exceeds the "
                f"cumulative cap {self.limits.max_tokens}; nothing was sent")

    def _record(self, out: Outcome) -> Outcome:
        with self._lock:
            entry = out.public()
            extra = self._extra.pop(out.request_id, None)
            if extra:   # request accounting (Phase 1 remediation P1): which run/purpose, reservation vs actual usage
                entry.update(extra)
                entry["charge_basis"] = ("actual_usage" if out.status == "ok" and extra.get("usage_reported") is not None
                                         else "none" if not out.tokens_charged else "reservation")
            self.ledger[out.request_id] = entry
            self._persist()
        return out

    def _persist(self) -> None:
        if self.state_path is not None:
            save_state(self.state_path, self.snapshot())

    # ------------------------------------------------------------------ public
    def submit(self, request: Request, token: cancellation.Token | None = None) -> Outcome:
        start = self._clock()
        rid = request.request_id
        labels = cancellation.current_labels()
        if labels:
            with self._lock:
                self._extra[rid] = {**{k: labels[k] for k in sorted(labels)},
                                    "reserved_tokens": max(0, int(request.estimated_tokens)), "usage_reported": None}
        if request.provider != self.provider or request.model != self.model:
            return self._record(Outcome(rid, "provider_mismatch",
                                        detail=f"scheduler is bound to {self.provider}/{self.model}"))
        with self._lock:
            prior = (self.ledger.get(rid) or {}).get("status")
        if prior in ("unknown", "in_flight"):   # ledger entry kept as is: an explicit resolve() is required
            return Outcome(rid, "unknown_needs_resolution",
                           detail="sent before a restart (or still in flight); outcome unknown; never resent "
                                  "automatically; call resolve()")
        if prior == "abandoned":
            return Outcome(rid, "abandoned", detail="abandoned by an explicit resolution; not resent")
        tokens = max(0, int(request.estimated_tokens))
        if self._too_large(tokens):
            return self._record(Outcome(rid, "too_large", detail=self._too_large_detail(tokens)))
        with self._cond:
            ticket = self._tickets_issued
            self._tickets_issued += 1
            self._queue.append(ticket)
        try:
            while True:
                if token is not None and token.is_set():
                    return self._record(Outcome(rid, "cancelled", waited_s=self._clock() - start,
                                                detail="before send"))
                with self._cond:
                    if self._queue[0] != ticket:            # strict FIFO: wait behind the head
                        self._cond.wait(0.01)
                        continue
                    for pool in self.shared:                # sorted by name: fixed lock order
                        pool.lock.acquire()
                    try:
                        now = self._clock()
                        blocked = self._blocked(now, tokens)
                        if not blocked and self._too_large(tokens):   # a capacity shrank while queued
                            blocked = ("too_large", None)
                        wait = 0.0 if blocked else self._wait_needed(tokens, now)
                        if not blocked and wait <= 0:
                            for b in self.request_buckets:
                                b.take(1.0, now)
                            for b in self.token_buckets:
                                b.take(float(tokens), now)
                            self.requests_sent += 1
                            self.tokens_charged += tokens
                            for pool in self.shared:
                                pool.take(tokens, now)
                                pool.persist()
                    finally:
                        for pool in reversed(self.shared):
                            pool.lock.release()
                    if blocked:
                        status, retry_at = blocked
                        detail = (self._too_large_detail(tokens) if status == "too_large"
                                  else self._budget_detail(tokens) if status == "budget_exhausted"
                                  else self._stopped_detail() if status == "stopped" else "")
                        return self._record(Outcome(rid, status, waited_s=now - start, retry_at=retry_at,
                                                    detail=detail))
                    if wait <= 0:
                        break
                if (now - start) + wait > self.limits.max_wait_s:
                    return self._record(Outcome(rid, "max_wait_exceeded", waited_s=now - start,
                                                retry_at=now + wait))
                pause = min(wait, self._slice)
                if token is not None and self._sleep is time.sleep:
                    token.wait(pause)
                else:
                    self._sleep(pause)
        finally:
            with self._cond:
                if ticket in self._queue:
                    self._queue.remove(ticket)
                self._cond.notify_all()
        waited = self._clock() - start
        if token is not None and token.is_set():   # cancelled in the instant after admission: give it back
            self._refund(tokens)
            return self._record(Outcome(rid, "cancelled", waited_s=waited, detail="before send"))
        return self._record(self._run(request, tokens, waited, token))

    def _refund(self, tokens: int) -> None:
        with self._lock:
            for b in self.request_buckets:
                b.charge(-1.0)
            for b in self.token_buckets:
                b.charge(-float(tokens))
            self.requests_sent -= 1
            self.tokens_charged -= tokens
        for pool in self.shared:
            pool.refund(tokens)

    def _run(self, request: Request, tokens: int, waited: float, token: cancellation.Token | None) -> Outcome:
        rid = request.request_id
        box: dict[str, Any] = {}
        done = threading.Event()
        timeout = self.limits.request_timeout_s

        def work() -> None:
            try:
                with cancellation.scope(token):
                    box["result"] = self._send(request.payload, timeout=timeout)
            except BaseException as exc:   # noqa: BLE001 - reported as a status, never re-raised
                box["error"] = exc
            finally:
                done.set()

        sent_at = self._clock()
        with self._lock:   # written (and persisted) BEFORE sending: a crash leaves an "in_flight" entry
            self.ledger[rid] = {"request_id": rid, "status": "in_flight", "dispatched_at": sent_at,
                                "tokens_charged": tokens, **{k: v for k, v in (self._extra.get(rid) or {}).items()
                                                             if k != "usage_reported"}}
            self._persist()
        worker = threading.Thread(target=work, name=f"sched-{rid}", daemon=True)
        worker.start()
        finished = done.wait(timeout)
        latency = self._clock() - sent_at
        if not finished:
            stop = self._stop_on_server_error(f"timeout:{rid}")
            return Outcome(rid, "timeout", waited_s=waited, latency_s=latency, tokens_charged=tokens,
                           detail=f"no answer within {timeout:g}s; a late answer is discarded" + stop,
                           error=TimeoutError(f"no answer within {timeout:g}s"))
        if token is not None and token.is_set():
            # the request was sent and stays charged; the provider's real outcome is kept in ``detail``
            return Outcome(rid, "cancelled", waited_s=waited, latency_s=latency, tokens_charged=tokens,
                           detail=f"cancelled while in flight; provider: {provider_status(box)}; answer discarded",
                           error=box.get("error"))
        if "error" in box:
            exc = box["error"]
            if isinstance(exc, cancellation.Cancelled):
                return Outcome(rid, "cancelled", waited_s=waited, latency_s=latency, tokens_charged=tokens)
            is_429, retry = _rate_limit_error(exc)
            if is_429:
                out = self._on_429(rid, waited, latency, tokens, retry)
                out.error = exc
                return out
            code = server_error_status(exc)
            if code is not None:
                stop = self._stop_on_server_error(f"server_error:{rid}")
                return Outcome(rid, "error", waited_s=waited, latency_s=latency, tokens_charged=tokens,
                               detail=f"{type(exc).__name__}: provider 5xx (HTTP {code}); not retried" + stop, error=exc)
            if provider_status(box) == "timeout":   # the SDK's own timeout (e.g. APITimeoutError)
                stop = self._stop_on_server_error(f"timeout:{rid}")
                return Outcome(rid, "timeout", waited_s=waited, latency_s=latency, tokens_charged=tokens,
                               detail=f"{type(exc).__name__}: provider timeout; not retried" + stop, error=exc)
            return Outcome(rid, "error", waited_s=waited, latency_s=latency, tokens_charged=tokens,
                           detail=type(exc).__name__, error=exc)
        result = box.get("result")
        used = self._usage_of(result)
        if rid in self._extra:
            self._extra[rid]["usage_reported"] = used
        charged = tokens
        if used is not None and used != tokens:
            with self._lock:
                for b in self.token_buckets:
                    b.charge(float(used - tokens))
                self.tokens_charged += used - tokens
            charged = used
            for pool in self.shared:
                pool.settle(used - tokens)
        return Outcome(rid, "ok", result=result, waited_s=waited, latency_s=latency, tokens_charged=charged)

    def _stop_on_server_error(self, reason: str) -> str:
        """Provider 5xx / timeout: enter the same persistent ``stopped`` state a 429 stop uses (the caller's ``_record``
        writes it to the ledger). Returns a detail suffix; empty when the policy is ``continue``."""
        if self.limits.on_server_error != "stop":
            return ""
        with self._lock:
            if not self.stopped:
                self.stopped = reason
            self._persist()   # saved before anything else can be admitted or the process can restart
        return " (policy stop: no further model request will be sent)"

    def _on_429(self, rid: str, waited: float, latency: float, tokens: int, retry: float | None) -> Outcome:
        with self._lock:
            now = self._clock()
            retry_at = now + (retry if retry is not None else self.limits.default_park_s)
            self.parked_until = max(self.parked_until or 0.0, retry_at)
            for b in self.request_buckets:   # the provider's window is full: start ours empty too
                b.level = min(b.level, 0.0)
            if self.limits.on_rate_limit == "stop":
                self.stopped = f"rate_limited:{rid}"
        for pool in self.shared:
            if pool.park_members_on_429:   # not assumed to be a per-model limit
                pool.park(retry_at, f"{self.provider}/{self.model}:{rid}")
        return Outcome(rid, "rate_limited", waited_s=waited, latency_s=latency, tokens_charged=tokens,
                       retry_at=retry_at, detail="429: not retried (policy " + self.limits.on_rate_limit + ")")

    def observe_headers(self, headers: Mapping[str, Any] | None) -> None:
        """Make local buckets more conservative from x-ratelimit-* response headers. Unknown names are ignored."""
        if not headers:
            return
        h = {str(k).lower(): v for k, v in headers.items()}
        with self._lock:
            now = self._clock()
            for bucket in self.request_buckets + self.token_buckets:
                kind = "requests" if bucket.name in ("rpm", "rpd") else "tokens"
                window = "day" if bucket.name.endswith("d") else "minute"
                names = [f"x-ratelimit-remaining-{kind}-{window}"]
                if window == "minute":
                    names.append(f"x-ratelimit-remaining-{kind}")
                for name in names:
                    if name in h:
                        try:
                            remaining = float(h[name])
                        except (TypeError, ValueError):
                            continue
                        reset = _parse_duration(h.get(name.replace("remaining", "reset")))
                        bucket.clamp(remaining, now, reset)
                        break
            retry = _parse_duration(h.get("retry-after"))
            if retry:
                self.parked_until = max(self.parked_until or 0.0, now + retry)

    def resolve(self, request_id: str, resolution: str) -> dict[str, Any]:
        """Explicit decision for an ``unknown`` request: ``completed`` (treat as done, e.g. the answer was found in
        logs), ``abandon`` (never send it), ``resend`` (forget it; the next submit sends it and is charged again)."""
        if resolution not in RESOLUTIONS:
            raise ValueError(f"resolution must be one of {RESOLUTIONS}")
        with self._lock:
            entry = self.ledger.get(request_id)
            if not entry or entry.get("status") != "unknown":
                raise ValueError("only an 'unknown' request can be resolved")
            if resolution == "resend":
                self.ledger.pop(request_id)
                out: dict[str, Any] = {"request_id": request_id, "status": "forgotten_for_resend"}
            else:
                entry = dict(entry, status="ok" if resolution == "completed" else "abandoned",
                             detail=f"resolved manually: {resolution}")
                self.ledger[request_id] = entry
                out = entry
            self._persist()
        return out

    def unknown_requests(self) -> list[str]:
        with self._lock:
            return sorted(r for r, e in self.ledger.items() if e.get("status") == "unknown")

    def resume(self) -> None:
        """Explicit human/caller decision after a stop. Does not clear a park that has not expired."""
        with self._lock:
            self.stopped = None

    def run_batch(self, requests: Iterable[Request], token: cancellation.Token | None = None,
                  on_outcome: Callable[[Outcome], None] | None = None) -> dict[str, Any]:
        """Submit in order; skip ids already ``ok`` in the ledger (resume); stop at the first non-ok status that
        blocks the run (stopped, parked, rate_limited, budget_exhausted, cancelled, max_wait_exceeded)."""
        sent, skipped, outcomes = 0, 0, []
        halt = None
        for req in requests:
            if self.ledger.get(req.request_id, {}).get("status") in ("ok", "abandoned"):
                skipped += 1
                continue
            out = self.submit(req, token)
            outcomes.append(out)
            if on_outcome:
                on_outcome(out)
            if out.latency_s is not None:   # the request actually reached ``send``
                sent += 1
            if out.status in ("stopped", "parked", "rate_limited", "budget_exhausted", "cancelled",
                              "max_wait_exceeded", "unknown_needs_resolution"):
                halt = out.status
                break
        return {"sent": sent, "skipped_completed": skipped, "halted": halt,
                "outcomes": [o.public() for o in outcomes]}

    # ------------------------------------------------------------------ recovery
    def snapshot(self) -> dict[str, Any]:
        with self._lock:   # RLock: safe to call from _persist while the lock is held
            now = self._clock()
            for b in self.request_buckets + self.token_buckets:
                b.refill(now)
            return {"version": VERSION, "provider": self.provider, "model": self.model,
                    "limits": asdict(self.limits), "saved_at": now,
                    "buckets": {b.name: b.state() for b in self.request_buckets + self.token_buckets},
                    "parked_until": self.parked_until, "stopped": self.stopped,
                    "requests_sent": self.requests_sent, "tokens_charged": self.tokens_charged,
                    "shared_pools": [q.name for q in self.shared],
                    "ledger": dict(self.ledger)}

    def restore(self, state: Mapping[str, Any]) -> None:
        """Load a snapshot of the SAME provider/model. Bucket levels refill only for real elapsed time; a clock
        that went backwards keeps the saved (lower) level. Limits come from the current config, not the file."""
        if state.get("version") != VERSION:
            raise ValueError("scheduler state version mismatch")
        if state.get("provider") != self.provider or state.get("model") != self.model:
            raise ValueError("scheduler state belongs to another provider/model")
        with self._lock:
            now = self._clock()
            saved = state.get("buckets") or {}
            for b in self.request_buckets + self.token_buckets:
                st = saved.get(b.name)
                if not st:
                    continue
                b.level = min(b.capacity, float(st.get("level", b.capacity)))
                b.updated = float(st.get("updated", now))
                b.refill(now)
                if now < b.updated:
                    b.updated = now
            self.parked_until = state.get("parked_until")
            self.stopped = state.get("stopped")
            self.requests_sent = int(state.get("requests_sent") or 0)
            self.tokens_charged = int(state.get("tokens_charged") or 0)
            ledger = {k: dict(v) for k, v in (state.get("ledger") or {}).items()}
            for entry in ledger.values():
                if entry.get("status") == "in_flight":
                    entry["status"] = "unknown"
                    entry["detail"] = "sent before a restart; the provider may have processed it; not resent"
            self.ledger = ledger
            self._persist()


def save_state(path: Path | str, state: Mapping[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def load_state(path: Path | str) -> dict[str, Any] | None:
    path = Path(path)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _default_usage(result: Any) -> int | None:
    """Real total tokens from a result shaped like scripts/llm_client.ask_llm_usage's (``usage.total_tokens``)."""
    usage = result.get("usage") if isinstance(result, Mapping) else getattr(result, "usage", None)
    if isinstance(usage, Mapping):
        total = usage.get("total_tokens")
    else:
        total = getattr(usage, "total_tokens", None)
    return int(total) if isinstance(total, (int, float)) and not isinstance(total, bool) else None
