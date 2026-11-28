"""SSRF-guarded HTTP GET for every URL the pipeline fetches on a user's behalf.

Spec section 9 asks for: scheme allowlist, blocking of private / loopback /
link-local networks *after DNS resolution and on every redirect*, protection
against DNS rebinding, and time and size limits.

How each is done here (stdlib only; the transport stays system ``curl`` so TLS
keeps using the OS trust store, as before):

- Only ``http`` and ``https``, on ports 80, 443, 8080 and 8443, with no
  ``user:pass@`` in the URL.
- The host is resolved *by us* and every returned address must be globally
  routable. Anything private, loopback, link-local, multicast, reserved,
  unspecified, carrier-grade NAT or an IPv4-mapped form of those is refused.
  Decimal / hex / short IPv4 spellings are caught because the check runs on the
  resolved address, not on the spelling.
- curl is given the validated address with ``--resolve``, so the connection
  cannot be re-pointed by a second DNS answer (rebinding).
- Redirects are followed by this module, one hop at a time, and each hop goes
  through the same validation. curl never follows a redirect itself.
- ``--max-time`` bounds each hop, ``MAX_BYTES`` bounds the body (the download is
  stopped and the result is marked ``truncated``), and ``MAX_REDIRECTS`` bounds
  the chain.

Proxies (Slice 14): curl is run with ``--noproxy '*'`` and an environment with
every proxy variable removed, so a configured HTTP(S)/ALL proxy can no longer
resolve the name itself and bypass the pinned, validated address. A deployment
that *must* egress through a proxy needs a proxy that enforces the same rules;
this module does not support one.

A blocked or failed fetch is returned (``error`` set, ``blocked`` true for
policy refusals), never raised, so callers record a status instead of crashing.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit, urlunsplit

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_PORTS = frozenset({80, 443, 8080, 8443})
MAX_BYTES = 5_000_000
MAX_REDIRECTS = 5
TIMEOUT = 30
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

Resolver = Callable[[str, int], list[str]]
Runner = Callable[[list[str], int, float], dict[str, Any]]


class UnsafeUrl(ValueError):
    """The URL is refused by policy. The message is safe to show to the user."""


def system_resolver(host: str, port: int) -> list[str]:
    rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for row in rows:
        address = row[4][0]
        if address not in seen:
            seen.append(address)
    return seen


def is_public_address(address: str) -> bool:
    """True only for globally routable unicast addresses."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv6Address) and ip.sixtofour is not None:
        if not is_public_address(str(ip.sixtofour)):
            return False
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    return bool(ip.is_global)


def validate_url(url: str, *, resolver: Resolver | None = None) -> dict[str, Any]:
    """Return ``{"url", "scheme", "host", "port", "addresses"}`` or raise UnsafeUrl."""
    text = (url or "").strip()
    if not text:
        raise UnsafeUrl("网址为空。")
    if re.search(r"[\s\x00-\x1f]", text):
        raise UnsafeUrl("网址含有空白或控制字符。")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise UnsafeUrl("网址格式无效。") from exc
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UnsafeUrl("只允许 http 和 https 网址。")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UnsafeUrl("网址不能包含用户名或密码。")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise UnsafeUrl("网址没有主机名。")
    port = port or (443 if scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise UnsafeUrl(f"不允许访问端口 {port}。")
    try:
        addresses = (resolver or system_resolver)(host, port)
    except OSError as exc:
        raise UnsafeUrl("主机名无法解析。") from exc
    if not addresses:
        raise UnsafeUrl("主机名没有解析到地址。")
    bad = [item for item in addresses if not is_public_address(item)]
    if bad:
        raise UnsafeUrl("该网址指向内网、本机或保留地址，已拒绝访问。")
    return {"url": text, "scheme": scheme, "host": host, "port": port, "addresses": addresses}


_PROXY_VARS = {"http_proxy", "https_proxy", "all_proxy", "ftp_proxy", "no_proxy", "curl_home", "curl_ca_bundle_proxy"}


def _no_proxy_env() -> dict[str, str]:
    """The process environment without proxy settings (any case) and without curl config files."""
    env = {k: v for k, v in os.environ.items() if k.lower() not in _PROXY_VARS}
    env["CURL_HOME"] = "/nonexistent"  # never read a user ~/.curlrc (could add -x or -L)
    return env


def _run_curl(argv: list[str], max_bytes: int, timeout: float) -> dict[str, Any]:
    """Run curl, stream stdout, stop at ``max_bytes``. Headers come from the -D file."""
    with tempfile.TemporaryDirectory() as tmp:
        header_path = Path(tmp) / "headers"
        process = subprocess.Popen(
            [*argv, "-D", str(header_path), "-o", "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_no_proxy_env(),
        )
        chunks: list[bytes] = []
        total = 0
        exceeded = False
        timer = threading.Timer(timeout + 5, process.kill)
        timer.start()
        try:
            assert process.stdout is not None
            while True:
                chunk = process.stdout.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    exceeded = True
                    chunks.append(chunk[: max(0, len(chunk) - (total - max_bytes))])
                    process.kill()
                    break
                chunks.append(chunk)
            stderr = (process.stderr.read() if process.stderr else b"").decode("utf-8", "replace")
            process.wait()
        finally:
            timer.cancel()
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
        headers = header_path.read_text(encoding="utf-8", errors="replace") if header_path.is_file() else ""
        return {
            "returncode": 0 if exceeded else process.returncode,
            "body": b"".join(chunks),
            "headers": headers,
            "stderr": stderr.strip(),
            "exceeded": exceeded,
        }


def _parse_headers(text: str) -> tuple[int | None, dict[str, str], int | None, str]:
    blocks = [block for block in re.split(r"\r?\n\r?\n", text) if block.strip().upper().startswith("HTTP/")]
    if not blocks:
        return None, {}, None, "utf-8"
    lines = blocks[-1].splitlines()
    status = None
    match = re.match(r"HTTP/\S+\s+(\d{3})", lines[0])
    if match:
        status = int(match.group(1))
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name:
            headers[name.strip().lower()] = value.strip()
    charset = "utf-8"
    found = re.search(r"charset=([^\s;]+)", headers.get("content-type", ""), re.IGNORECASE)
    if found:
        charset = found.group(1).strip("\"'")
    declared = headers.get("content-length", "")
    return status, headers, int(declared) if declared.isdigit() else None, charset


def fetch(
    url: str,
    *,
    user_agent: str,
    http1: bool = False,
    max_bytes: int = MAX_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    timeout: float = TIMEOUT,
    resolver: Resolver | None = None,
    runner: Runner | None = None,
) -> dict[str, Any]:
    """GET ``url`` with SSRF validation on every hop.

    Returns ``{"http_status", "final_url", "raw", "truncated", "error", "blocked", "redirects"}``.
    """
    current = (url or "").strip()
    hops: list[str] = []
    for _ in range(max_redirects + 1):
        try:
            target = validate_url(current, resolver=resolver)
        except UnsafeUrl as exc:
            return _result(None, current, "", False, f"blocked: {exc}", True, hops)
        argv = [
            "curl", "-q", "-sS",  # -q first: never read a ~/.curlrc
            "--noproxy", "*",
            "--proto", "=http,https",
            "--proto-redir", "=http,https",
            "-A", user_agent,
            "--max-time", str(int(timeout)),
            "--resolve", f"{target['host']}:{target['port']}:{','.join(target['addresses'])}",
            *(["--http1.1"] if http1 else []),
            target["url"],
        ]
        out = (runner or _run_curl)(argv, max_bytes, timeout)
        status, headers, declared, charset = _parse_headers(out.get("headers") or "")
        if out.get("returncode") not in (0, None) and not out.get("exceeded"):
            message = (out.get("stderr") or "curl failed").strip()
            return _result(None, current, "", False, message, False, hops)
        if status in REDIRECT_STATUSES and headers.get("location"):
            hops.append(current)
            current = urljoin(current, headers["location"])
            continue
        body = out.get("body") or b""
        ctype = (headers.get("content-type") or "").split(";")[0].strip().lower() or None
        truncated = bool(out.get("exceeded")) or (declared is not None and declared > len(body))
        if status is not None and status >= 400:
            return _result(status, current, "", truncated, f"HTTP {status}", False, hops, ctype)
        return _result(status, current, body.decode(charset, errors="replace"), truncated, None, False, hops, ctype)
    return _result(None, current, "", False, "重定向次数过多。", False, hops)


def _result(status: int | None, final: str, raw: str, truncated: bool, error: str | None, blocked: bool, hops: list[str],
            content_type: str | None = None) -> dict[str, Any]:
    parts = urlsplit(final)
    if parts.scheme and parts.netloc and not parts.path:
        final = urlunsplit(parts._replace(path="/"))  # same spelling curl's url_effective used
    return {
        "http_status": status,
        "final_url": final,
        "raw": raw,
        "truncated": truncated,
        "error": error,
        "blocked": blocked,
        "redirects": list(hops),
        "content_type": content_type,
    }
