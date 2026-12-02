"""Run the full suite INCLUDING private regression tests (tests/private_data.py), with outbound network blocked.

    .venv/bin/python scripts/run_private_tests.py

Private tests read local, untracked artifacts (saved model-run outputs, the page cache, last-run summaries under
data/dev/). Missing data makes them ERROR here, never skip. Public runs (plain unittest discover) skip them.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["FACTTHREAD_PRIVATE_TESTS"] = "1"
sys.path.insert(0, str(ROOT / "tests"))

from network_guard import no_network  # noqa: E402


def main() -> int:
    with no_network() as guard:
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT / "tests"))
        result = unittest.TextTestRunner(verbosity=1).run(suite)
    print(f"outbound network attempts: {len(guard.attempts)}")
    return 0 if result.wasSuccessful() and not guard.attempts else 1


if __name__ == "__main__":
    raise SystemExit(main())
