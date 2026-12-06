"""Structured Claim Understanding on SAVED REAL extraction replies (the recorded Private Alpha smoke responses).

The recorded replies, the frozen article snapshots and the hand-written semantic blocks are private files on the
alpha machine (third-party text stays out of the repository); without them this test is skipped. Set
FACTTHREAD_PRIVATE_SMOKE_DIR to the smoke_extraction folder when HOME points elsewhere. No model, no network."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "web", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import test_claim_understanding_product_paths as paths  # noqa: E402

SMOKE = Path(os.environ.get("FACTTHREAD_PRIVATE_SMOKE_DIR")
             or Path.home() / ".factthread_local" / "alpha" / "smoke_extraction")
BLOCKS = SMOKE / "claim_understanding_dev" / "semantic_blocks_exp1.json"
ARTICLES = ROOT / "data" / "web" / "articles"
ARMS = {"arm2_voyager_low": ("e6e3fbd804ee793c", 8), "arm3_webb_low": ("eab5a523d5cd9124", 7),
        "arm4_nist_pdf_low": ("923e0f2f9531f15f", 8)}
AVAILABLE = BLOCKS.is_file() and all((SMOKE / "runs" / a / "raw_calls.json").is_file() and (ARTICLES / f"{i}.json").is_file()
                                     for a, (i, _) in ARMS.items())


def _replies(arm, block=None):
    out = []
    for i, call in enumerate(json.loads((SMOKE / "runs" / arm / "raw_calls.json").read_text(encoding="utf-8"))):
        content = call.get("raw_output") or ""
        if block is not None and i == 0:
            body = json.loads(content)
            body["claim_understanding"] = block
            content = json.dumps(body, ensure_ascii=False)
        out.append((content, call.get("finish_reason")))
    return out


@unittest.skipUnless(AVAILABLE, "recorded smoke replies are private files on the alpha machine only")
class RecordedRepliesTests(unittest.TestCase):
    def test_full_chain_on_recorded_replies(self) -> None:
        blocks = json.loads(BLOCKS.read_text(encoding="utf-8"))["blocks"]
        for arm, (article_id, published) in ARMS.items():
            frozen = json.loads((ARTICLES / f"{article_id}.json").read_text(encoding="utf-8"))
            text, document = frozen["text"], frozen.get("source_document") or None
            runs = {}
            for name, setting, block in (("off", {}, None), ("cu", {"cu": "on"}, None),
                                         ("recorded", {"cu": "on", "semantic": "on"}, None),
                                         ("block", {"cu": "on", "semantic": "on"}, blocks[arm])):
                fake = paths.FakeLLM(*_replies(arm, block))
                with paths.flags(**setting):
                    snap, saved = paths.run_article(text, fake, document=document)
                runs[name] = (snap, saved, len(fake.requests))
            off = runs["off"]
            with self.subTest(arm):
                self.assertEqual(len(off[0]["candidates"]), published)
                self.assertNotIn("claim_understanding", off[0])
                self.assertNotIn("claim_understanding", off[1])
                for name, (snap, saved, requests) in runs.items():
                    self.assertEqual(requests, off[2], name)                       # no extra request
                    self.assertEqual(snap["candidates"], off[0]["candidates"], name)   # claims preserved
                    self.assertEqual(saved["candidates"], off[1]["candidates"], name)
                self.assertEqual(runs["cu"][0]["claim_understanding"]["semantic_response"]["status"], "not_requested")
                self.assertEqual(runs["recorded"][0]["claim_understanding"]["semantic_response"]["status"], "absent")
                result = runs["block"][0]["claim_understanding"]
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["semantic_response"]["status"], "validated")
                self.assertEqual(len(result["claims"]), published)
                for record in result["claims"]:
                    self.assertNotIn("verdict", json.dumps(record))
                    for unit in [record] + record["atomic_subclaims"]:
                        for span in unit["source_spans"] + unit["context_spans"]:
                            self.assertEqual(text[span["start"]:span["end"]], span.get("text", text[span["start"]:span["end"]]))
                            if document:
                                self.assertTrue(span.get("pages"), (arm, unit["claim_id"]))
                    candidate = next(c for c in off[0]["candidates"] if c["id"] == record["source"]["candidate_id"])
                    self.assertEqual([[s["start"], s["end"]] for s in record["source_spans"]], candidate["source_ranges"])


if __name__ == "__main__":
    unittest.main()
