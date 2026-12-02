"""Run the whole unittest suite with outbound network blocked (Sprint 1 C).

    .venv/bin/python scripts/run_tests_offline.py

Installs tests/network_guard.no_network() for the entire run: any non-loopback socket, DNS lookup or curl/wget
subprocess raises, and the attempts are listed at the end. Exit code is non-zero if a test failed or any outbound
attempt was made (even one a test caught and ignored).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from network_guard import no_network  # noqa: E402


def main() -> int:
    with no_network() as guard:
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT / "tests"))
        result = unittest.TextTestRunner(verbosity=1).run(suite)
    print(f"outbound network attempts: {len(guard.attempts)}")
    for attempt in guard.attempts[:50]:
        print("  ", attempt)
    return 0 if result.wasSuccessful() and not guard.attempts else 1


if __name__ == "__main__":
    raise SystemExit(main())
