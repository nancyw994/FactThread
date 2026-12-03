"""Experimental Structured Claim Understanding hook in web/articles.py.

Off (default): the extraction callable, candidates, page snapshot and saved file are exactly as before.
On: structured claims are attached beside the candidates, from the same extraction reply (no extra request).
Scripted extraction replies, no model and no network."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import articles  # noqa: E402
import claim_understanding as cu  # noqa: E402
import extract_claims  # noqa: E402
from network_guard import no_network  # noqa: E402

TEXT = "The Fjord Trust was founded in 2004. It manages 30 reserves, and it employs 12 rangers."
Q1, Q2 = "The Fjord Trust was founded in 2004.", "It manages 30 reserves, and it employs 12 rangers."
SEMANTIC = {"schema": cu.SEMANTIC_SCHEMA, "claims": [{
    "source_quote": Q2, "logical_operator": "and", "assertion_kind": "factual", "subclaims": [
        {"text": "The Fjord Trust manages 30 reserves.", "source_quotes": ["It manages 30 reserves"], "role": "conjunct",
         "context": [{"quote": Q1, "resolves": "It", "resolved_to": "Fjord Trust"}]},
        {"text": "The Fjord Trust employs 12 rangers.", "source_quotes": ["it employs 12 rangers"], "role": "conjunct",
         "context": [{"quote": Q1, "resolves": "it", "resolved_to": "Fjord Trust"}]}]}]}


def reply(with_semantic: bool) -> dict:
    out = {"claims": [
        {"id": "x1", "source_quote": Q1, "normalized_claim": Q1, "category": "checkable_fact", "missing_context": []},
        {"id": "x2", "source_quote": Q2, "normalized_claim": "The Fjord Trust manages 30 reserves and employs 12 rangers.",
         "category": "checkable_fact", "missing_context": []}], "finish_reason": "stop"}
    if with_semantic:
        out["claim_understanding"] = SEMANTIC
    return out


class Script:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), 0

    def __call__(self, text, repair):
        self.calls += 1
        return self.replies.pop(0)


class HookTests(unittest.TestCase):
    def run_book(self, extract, env: dict, folder: Path):
        with mock.patch.dict(os.environ, env, clear=False), no_network() as guard:
            for name in (cu.ENV, cu.SEMANTIC_ENV):
                if name not in env:
                    os.environ.pop(name, None)
            book = articles.ArticleBook(view=lambda *a, **k: {}, extract=extract, articles_dir=folder)
            snap = book.start_extract(TEXT)
            for _ in range(500):
                snap = book.snapshot(snap["id"])
                if snap["status"] != "running":
                    break
                time.sleep(0.01)
            path = folder / f"{snap['id']}.json"
            for _ in range(500):
                if path.exists() and json.loads(path.read_text(encoding="utf-8")).get("status") == snap["status"]:
                    break
                time.sleep(0.01)
            self.assertEqual(guard.attempts, [])
        return book, snap, json.loads(path.read_text(encoding="utf-8"))

    def test_off_by_default_nothing_changes(self) -> None:
        seen = []
        real = extract_claims.extract_claims

        def spy(text, complete):
            seen.append(complete)
            return real(text, complete)
        model = Script(reply(with_semantic=True))     # even a reply that carries a block is ignored when off
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(extract_claims, "extract_claims", spy):
            book, snap, saved = self.run_book(model, {}, Path(tmp))
        self.assertIs(seen[0], model)                  # the extraction callable is passed through untouched
        self.assertNotIn("claim_understanding", snap)
        self.assertNotIn("claim_understanding", saved)
        self.assertNotIn("claim_understanding", book.articles[snap["id"]] or {})
        self.assertEqual(model.calls, 1)

    def test_candidates_are_identical_with_the_flag_on_and_off(self) -> None:
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            _, off, saved_off = self.run_book(Script(reply(True)), {}, Path(a))
            _, on, saved_on = self.run_book(Script(reply(True)), {cu.ENV: "on", cu.SEMANTIC_ENV: "on"}, Path(b))
        self.assertEqual(off["candidates"], on["candidates"])
        self.assertEqual(saved_off["candidates"], saved_on["candidates"])
        self.assertEqual(off["extraction_status"], on["extraction_status"])
        drop = {"claim_understanding", "id"}
        self.assertEqual({k for k in on if k not in drop}, {k for k in off if k not in drop})

    def test_on_attaches_structured_claims_from_the_same_reply(self) -> None:
        model = Script(reply(with_semantic=True))
        with tempfile.TemporaryDirectory() as tmp:
            book, snap, saved = self.run_book(model, {cu.ENV: "on", cu.SEMANTIC_ENV: "on"}, Path(tmp))
            restored = articles.ArticleBook(view=lambda *a, **k: {}, extract=model, articles_dir=Path(tmp))
        self.assertEqual(model.calls, 1)              # no extra request for understanding
        block = snap["claim_understanding"]
        self.assertEqual(block["schema_version"], cu.VERSION)
        self.assertEqual(block["semantic_response"]["claims_validated"], 1)
        by_candidate = {c["source"]["candidate_id"]: c for c in block["claims"]}
        self.assertEqual(set(by_candidate), {"c1", "c2"})
        compound = by_candidate["c2"]
        self.assertEqual(compound["logical_structure"]["operator"], "and")
        self.assertEqual([s["text"] for s in compound["atomic_subclaims"]],
                         ["The Fjord Trust manages 30 reserves.", "The Fjord Trust employs 12 rangers."])
        self.assertEqual([s["grounding_status"] for s in compound["atomic_subclaims"]], ["context_resolved"] * 2)
        self.assertEqual(compound["decomposition_status"], "decomposed_complete")
        self.assertEqual(saved["claim_understanding"], block)
        self.assertEqual(restored.snapshot(snap["id"])["claim_understanding"], block)

    def test_on_without_a_semantic_block_is_deterministic_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, snap, _ = self.run_book(Script(reply(with_semantic=False)), {cu.ENV: "on"}, Path(tmp))
        block = snap["claim_understanding"]
        self.assertEqual(block["semantic_response"]["status"], "not_requested")
        self.assertEqual(block["status"], "ok")
        compound = [c for c in block["claims"] if c["source"]["candidate_id"] == "c2"][0]
        self.assertEqual(compound["decomposition_status"], "possible_compound_not_decomposed")
        self.assertEqual(compound["atomic_subclaims"], [])

    def test_a_failure_in_understanding_never_breaks_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cu, "understand_candidates", side_effect=RuntimeError("boom")):
            _, snap, _ = self.run_book(Script(reply(True)), {cu.ENV: "on"}, Path(tmp))
        self.assertEqual(snap["status"], "extracted")
        self.assertEqual(len(snap["candidates"]), 2)
        self.assertEqual(snap["claim_understanding"]["claims"], [])
        self.assertEqual(snap["claim_understanding"]["status"], "failed")   # never looks like a success
        self.assertTrue(snap["claim_understanding"]["errors"])

    def test_a_block_the_experimental_prompt_did_not_ask_for_is_not_used(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, snap, _ = self.run_book(Script(reply(with_semantic=True)), {cu.ENV: "on"}, Path(tmp))
        block = snap["claim_understanding"]
        self.assertEqual(block["semantic_response"]["status"], "not_requested")
        self.assertTrue(all(c["atomic_subclaims"] == [] for c in block["claims"]))


if __name__ == "__main__":
    unittest.main()
