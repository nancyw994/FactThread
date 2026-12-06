"""Frozen evaluation artifacts kept outside the public repository (Private Alpha preflight B).

``data/dev/PRIVATE_ARTIFACTS.json`` lists each moved file's original path and SHA-256. ``resolve(root, rel)``
returns the path to read:

* for a path that is not listed: ``root / rel`` (unchanged behaviour);
* for a listed path: the private original under ``FACTTHREAD_PRIVATE_CONTENT_DIR`` (default
  ``~/.factthread_local/private_content``), only with an explicit opt-in (``FACTTHREAD_PRIVATE_ARTIFACTS=1`` or
  ``FACTTHREAD_PRIVATE_TESTS=1``) and only if its SHA-256 matches the registry. Otherwise ``PrivateArtifactUnavailable``
  is raised. A file at the old public path is never used for a listed artifact, and no placeholder is substituted.
"""

from __future__ import annotations

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path

REGISTRY = Path("data/dev/PRIVATE_ARTIFACTS.json")
OPT_IN = ("FACTTHREAD_PRIVATE_ARTIFACTS", "FACTTHREAD_PRIVATE_TESTS")
DIR_ENV = "FACTTHREAD_PRIVATE_CONTENT_DIR"


class PrivateArtifactUnavailable(FileNotFoundError):
    pass


def enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return any(str(env.get(name) or "").strip().lower() in {"1", "on", "true", "yes"} for name in OPT_IN)


def private_dir(env=None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get(DIR_ENV) or Path.home() / ".factthread_local" / "private_content").expanduser()


@lru_cache(maxsize=4)
def _registry(root: str) -> dict[str, dict]:
    path = Path(root) / REGISTRY
    if not path.is_file():
        return {}
    return {row["path"]: row for row in json.loads(path.read_text(encoding="utf-8"))["artifacts"]}


def is_private(root: Path, rel: str) -> bool:
    return str(rel) in _registry(str(root))


def resolve(root: Path, rel: str, env=None) -> Path:
    entry = _registry(str(root)).get(str(rel))
    if entry is None:
        return Path(root) / rel
    if not enabled(env):
        raise PrivateArtifactUnavailable(
            f"{rel} is a private frozen artifact (third-party full text, not in the public repository); "
            f"set FACTTHREAD_PRIVATE_ARTIFACTS=1 with the private copy under {DIR_ENV}")
    path = private_dir(env) / rel
    if not path.is_file():
        raise PrivateArtifactUnavailable(f"private copy of {rel} not found under {private_dir(env)}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != entry["sha256"]:
        raise PrivateArtifactUnavailable(f"private copy of {rel} does not match its frozen SHA-256; refusing to use it")
    return path
