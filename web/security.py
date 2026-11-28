"""Request hardening for the local check server (Slice 14).

* **Host / Origin checks** (DNS-rebinding and cross-site request defence). The server binds to
  127.0.0.1, but a web page in the user's browser can still try to reach it: by rebinding its own
  domain to 127.0.0.1 (wrong ``Host``) or by posting a "simple" cross-site form (foreign ``Origin``).
  Requests whose Host is not an allowed name, or whose Origin/Referer is not this server, are refused.
  JSON endpoints also require ``Content-Type: application/json`` so a cross-site caller would need
  a CORS pre-flight, which this server never grants.
* **Authentication and ownership** (optional, ``FACTTHREAD_AUTH=token``). Bearer tokens are listed
  in a JSON file named by ``FACTTHREAD_AUTH_TOKENS_FILE`` as ``{"<sha256 of token>": "<user id>"}``:
  only hashes are stored and compared (constant time). With auth off (default) every request is the
  single local user ``local``.
* **Rate limiting**: a token bucket per user (or client address) for requests that start work
  (``FACTTHREAD_RATE_LIMIT_PER_MIN``, default 30; 0 disables).
* **Safe logging**: one access line per request (method, path without query, status, ms, user)
  and exception logs, both passed through ``redact`` so key-like strings never reach the log.
* **Security headers** on every response.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

LOCAL_USER = "local"
AUTH_ENV = "FACTTHREAD_AUTH"
TOKENS_ENV = "FACTTHREAD_AUTH_TOKENS_FILE"
HOSTS_ENV = "FACTTHREAD_ALLOWED_HOSTS"
RATE_ENV = "FACTTHREAD_RATE_LIMIT_PER_MIN"
RATE_DEFAULT = 30
ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
# The pages are single files with inline script/style; nothing is loaded from another origin.
CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)

_SECRET_TEXT = re.compile(
    r"(gsk_[A-Za-z0-9]{8,}|sk-[A-Za-z0-9_-]{8,}|csk-[A-Za-z0-9]{8,}|xai-[A-Za-z0-9]{8,}|"
    r"(?i:bearer)\s+[A-Za-z0-9._~+/=-]{8,}|"
    r"(?i:(?:api[_-]?key|secret|token|password|authorization)[\"']?\s*[:=]\s*[\"']?)(?i:bearer\s+)?[^\s\"',;]{4,})"
)


def redact(text: Any) -> str:
    """Replace anything that looks like a credential. Over-redaction is fine; leaking is not."""
    return _SECRET_TEXT.sub("[redacted]", str(text))


def log(line: str) -> None:
    try:
        sys.stderr.write(redact(line).rstrip("\n") + "\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 — logging must never break a request
        pass


ACCESS_LOG = False


def access(line: str) -> None:
    if ACCESS_LOG:
        log(line)


def log_exception(context: str = "") -> None:
    log(f"[error] {context} " + traceback.format_exc())


def valid_id(value: str) -> bool:
    return bool(ID.match(value or ""))


# ------------------------------------------------------------------ host / origin
def allowed_hosts(port: int, env: dict[str, str] | None = None) -> set[str]:
    env = os.environ if env is None else env
    names = {"127.0.0.1", "localhost", "[::1]"}
    names |= {h.strip().lower() for h in str(env.get(HOSTS_ENV) or "").split(",") if h.strip()}
    return names | {f"{name}:{port}" for name in names}


def host_ok(host: str | None, allowed: set[str]) -> bool:
    return bool(host) and host.strip().lower() in allowed


def origin_ok(origin: str | None, referer: str | None, host: str | None) -> bool:
    """Same-origin only. No Origin and no Referer (curl, scripts) is allowed: a browser always sends
    Origin on a cross-site POST, so its absence is not a cross-site browser request."""
    source = origin if origin not in (None, "") else referer
    if source in (None, ""):
        return True
    if source == "null":
        return False
    parts = urlsplit(source)
    return parts.scheme in {"http", "https"} and bool(host) and parts.netloc.lower() == str(host).lower()


# ------------------------------------------------------------------ auth
class Auth:
    def __init__(self, env: dict[str, str] | None = None) -> None:
        env = os.environ if env is None else env
        self.enabled = str(env.get(AUTH_ENV) or "off").strip().lower() == "token"
        self.hashes: dict[str, str] = {}
        if self.enabled:
            path = env.get(TOKENS_ENV)
            if not path:
                raise SystemExit(f"{AUTH_ENV}=token needs {TOKENS_ENV} (a JSON file of sha256(token) -> user id).")
            loaded = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
            if not isinstance(loaded, dict) or not loaded:
                raise SystemExit(f"{TOKENS_ENV} must be a non-empty JSON object.")
            for digest, user in loaded.items():
                if not re.fullmatch(r"[0-9a-f]{64}", str(digest)) or not valid_id(str(user)):
                    raise SystemExit(f"{TOKENS_ENV}: keys must be sha256 hex digests and values short user ids.")
                self.hashes[str(digest)] = str(user)

    def user(self, authorization: str | None, cookie: str | None = None) -> str | None:
        """The user id for a request, or None when auth is on and the token is missing or wrong."""
        if not self.enabled:
            return LOCAL_USER
        token = None
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        elif cookie:
            for part in cookie.split(";"):
                name, _, value = part.strip().partition("=")
                if name == "factthread_token" and value:
                    token = value
        if not token:
            return None
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        found = None
        for known, user in self.hashes.items():
            if hmac.compare_digest(known, digest):
                found = user
        return found


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ rate limit
class RateLimiter:
    """Token bucket per key: ``per_minute`` requests, refilled continuously. 0 disables."""

    def __init__(self, per_minute: int | None = None, clock=time.monotonic) -> None:
        if per_minute is None:
            try:
                per_minute = int(os.environ.get(RATE_ENV, RATE_DEFAULT))
            except ValueError:
                per_minute = RATE_DEFAULT
        self.capacity = max(0, per_minute)
        self.clock = clock
        self.buckets: dict[str, tuple[float, float]] = {}
        self.lock = threading.Lock()

    def take(self, key: str) -> float | None:
        """None if allowed, else seconds until the next request would be allowed."""
        if self.capacity <= 0:
            return None
        now = self.clock()
        rate = self.capacity / 60.0
        with self.lock:
            tokens, last = self.buckets.get(key, (float(self.capacity), now))
            tokens = min(float(self.capacity), tokens + (now - last) * rate)
            if tokens >= 1:
                self.buckets[key] = (tokens - 1, now)
                return None
            self.buckets[key] = (tokens, now)
            return (1 - tokens) / rate
