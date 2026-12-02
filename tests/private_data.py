"""Private regression tests (Sprint 2 reproducibility).

Some regression tests replay saved artifacts that are NOT in the repository: model-run outputs, the local page cache
(third-party page text) and last-run summaries under data/dev/. Public tests must pass in a fresh clone without them,
so those tests are marked with ``@private(...)``:

* default (public run): they are SKIPPED with a reason that names the missing local data and how to enable them;
* ``FACTTHREAD_PRIVATE_TESTS=1`` (or ``scripts/run_private_tests.py``): they RUN; if the data is missing they ERROR
  (never silently skip), so a private run cannot hide a failure.
"""

from __future__ import annotations

import os
import unittest

ENV = "FACTTHREAD_PRIVATE_TESTS"
REASON = "private regression test (needs local data: {needs}); run scripts/run_private_tests.py or set " + ENV + "=1"


def enabled() -> bool:
    return str(os.environ.get(ENV) or "off").strip().lower() in {"on", "1", "true", "yes"}


def private(*needs: str):
    """Mark a test or TestCase as private. ``needs`` lists the untracked paths it reads (for the skip reason)."""
    return unittest.skipUnless(enabled(), REASON.format(needs=", ".join(needs) or "unspecified"))
