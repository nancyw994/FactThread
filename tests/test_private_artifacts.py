"""Private Alpha preflight B: frozen artifacts with third-party full text live outside the public repository.

Public runs never read them and never get a placeholder; a private run reads the byte-identical original only with
an explicit opt-in and a matching SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import private_artifacts as pa  # noqa: E402


class RegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = json.loads((ROOT / pa.REGISTRY).read_text(encoding="utf-8"))["artifacts"]

    def test_registry_lists_the_22_frozen_files_with_hashes(self) -> None:
        self.assertEqual(len(self.reg), 22)
        for row in self.reg:
            self.assertTrue(row["path"].startswith("data/dev/"), row)
            self.assertRegex(row["sha256"], r"^[0-9a-f]{64}$")

    def test_no_moved_third_party_file_is_tracked(self) -> None:
        tracked = set(subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split())
        if not tracked:
            self.skipTest("not a git checkout")
        moved = {row["path"] for row in self.reg} | {
            "data/runs/2026-09-18-qwen25-3b/annotated.html", "data/runs/2026-09-18-qwen25-3b/annotated.md",
            "data/essays/rebuttal_marcus.md", "data/essays/shumer_2026-02-09.md",
            "data/essays/sunscreen_tanning_clevelandclinic.txt"}
        self.assertEqual(moved & tracked, set())
        self.assertEqual([p for p in tracked if p.startswith(("data/notes/", "data/uploads/", "data/runs/example-"))], [])

    def test_public_resolve_refuses_without_opt_in(self) -> None:
        rel = self.reg[0]["path"]
        with self.assertRaises(pa.PrivateArtifactUnavailable) as ctx:
            pa.resolve(ROOT, rel, env={})
        self.assertIn("FACTTHREAD_PRIVATE_ARTIFACTS=1", str(ctx.exception))

    def test_unlisted_paths_are_unchanged(self) -> None:
        self.assertEqual(pa.resolve(ROOT, "verify/human_gold.json", env={}), ROOT / "verify/human_gold.json")


class ResolveTests(unittest.TestCase):
    """A temporary repo root with its own registry, so no private data is needed."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root, self.private = base / "repo", base / "private"
        self.rel = "data/dev/x/articles.json"
        self.original = b'{"text": "frozen original"}\n'
        (self.root / "data/dev").mkdir(parents=True)
        (self.root / pa.REGISTRY).write_text(json.dumps({"artifacts": [
            {"path": self.rel, "sha256": hashlib.sha256(self.original).hexdigest(), "bytes": len(self.original)}]}))
        pa._registry.cache_clear()

    def tearDown(self) -> None:
        pa._registry.cache_clear()
        self.tmp.cleanup()

    def env(self, **extra):
        return {"FACTTHREAD_PRIVATE_CONTENT_DIR": str(self.private), **extra}

    def test_opt_in_reads_the_byte_identical_private_original(self) -> None:
        (self.private / "data/dev/x").mkdir(parents=True)
        (self.private / self.rel).write_bytes(self.original)
        for flag in ("FACTTHREAD_PRIVATE_ARTIFACTS", "FACTTHREAD_PRIVATE_TESTS"):
            path = pa.resolve(self.root, self.rel, env=self.env(**{flag: "1"}))
            self.assertEqual(path.read_bytes(), self.original)

    def test_a_modified_or_placeholder_copy_is_refused(self) -> None:
        (self.private / "data/dev/x").mkdir(parents=True)
        (self.private / self.rel).write_bytes(b'{"text": "placeholder"}\n')
        with self.assertRaises(pa.PrivateArtifactUnavailable):
            pa.resolve(self.root, self.rel, env=self.env(FACTTHREAD_PRIVATE_ARTIFACTS="1"))

    def test_a_file_back_at_the_public_path_is_never_used(self) -> None:
        (self.root / "data/dev/x").mkdir(parents=True)
        (self.root / self.rel).write_bytes(self.original)
        with self.assertRaises(pa.PrivateArtifactUnavailable):
            pa.resolve(self.root, self.rel, env=self.env())
        with self.assertRaises(pa.PrivateArtifactUnavailable):   # opted in, but no private copy
            pa.resolve(self.root, self.rel, env=self.env(FACTTHREAD_PRIVATE_ARTIFACTS="1"))


if __name__ == "__main__":
    unittest.main()
