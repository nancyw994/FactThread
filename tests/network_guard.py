"""Test helper: fail on any outbound network use (Sprint 1, dev offline mode).

``with no_network():`` (or ``NoNetworkTestCase``) patches socket connect / create_connection / getaddrinfo so that
any non-loopback address raises ``OutboundNetworkBlocked``, and refuses to start curl/wget subprocesses
(pipeline/safe_fetch.py fetches pages with curl). Loopback (127.0.0.1 / ::1 / localhost) stays allowed so tests
can talk to an in-process test server. Every blocked attempt is recorded in ``attempts``.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import socket
import subprocess
import unittest
from pathlib import Path
from typing import Any, Iterator

_LOCAL_NAMES = {"localhost", "localhost.localdomain", ""}
_BLOCKED_TOOLS = {"curl", "wget"}


class OutboundNetworkBlocked(AssertionError):
    pass


def _loopback(host: Any) -> bool:
    if host is None:
        return True
    host = host.decode() if isinstance(host, bytes) else str(host)
    if host.lower() in _LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


class _Guard:
    def __init__(self) -> None:
        self.attempts: list[str] = []

    def _block(self, what: str) -> None:
        import traceback

        where = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_stack()
                 if "/tests/test_" in f.filename.replace("\\", "/")]
        self.attempts.append(what + (f"  (from {where[-1]})" if where else ""))
        raise OutboundNetworkBlocked(f"outbound network blocked in offline tests: {what}")


@contextlib.contextmanager
def no_network() -> Iterator[_Guard]:
    guard = _Guard()
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_create, real_getaddrinfo = socket.create_connection, socket.getaddrinfo
    real_popen_init = subprocess.Popen.__init__

    def connect(self, address, *a, **kw):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _loopback(address[0]):
            guard._block(f"connect {address!r}")
        return real_connect(self, address, *a, **kw)

    def connect_ex(self, address, *a, **kw):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _loopback(address[0]):
            guard._block(f"connect_ex {address!r}")
        return real_connect_ex(self, address, *a, **kw)

    def create_connection(address, *a, **kw):
        if not _loopback(address[0]):
            guard._block(f"create_connection {address!r}")
        return real_create(address, *a, **kw)

    def getaddrinfo(host, *a, **kw):
        if not _loopback(host):
            guard._block(f"getaddrinfo {host!r}")
        return real_getaddrinfo(host, *a, **kw)

    def popen_init(self, args, *a, **kw):
        argv = [args] if isinstance(args, (str, bytes)) else list(args)
        first = str(argv[0]).split()[0] if argv else ""
        if os.path.basename(first) in _BLOCKED_TOOLS:
            guard._block(f"subprocess {first}")
        return real_popen_init(self, args, *a, **kw)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    socket.create_connection, socket.getaddrinfo = create_connection, getaddrinfo
    subprocess.Popen.__init__ = popen_init
    try:
        yield guard
    finally:
        socket.socket.connect, socket.socket.connect_ex = real_connect, real_connect_ex
        socket.create_connection, socket.getaddrinfo = real_create, real_getaddrinfo
        subprocess.Popen.__init__ = real_popen_init


class NoNetworkTestCase(unittest.TestCase):
    """Every test in a subclass runs under ``no_network()``; ``self.net`` holds the recorded attempts."""

    def run(self, result=None):  # noqa: D401 - unittest hook
        with no_network() as guard:
            self.net = guard
            return super().run(result)
