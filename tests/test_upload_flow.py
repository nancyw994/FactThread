"""Upload endpoint and the upload -> article extraction -> page locator flow (no network, stub model)."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "web"))

import check_server  # noqa: E402
import ingest_document  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "documents"


def fake_ocr(image, size):
    return {"engine": "fake", "confidence_reliable": True, "lines": [
        {"text": "The Harbor Lights Festival opened in 1998.", "confidence": 0.95, "bbox": [0.02, 0.08, 0.6, 0.14]},
        {"text": "It attracted 42,000 visitors in 2019.", "confidence": 0.9, "bbox": [0.02, 0.3, 0.5, 0.12]},
    ]}


fake_ocr.engine_name = "fake"


def extract(text, repair):
    claims = []
    for sentence in [s.strip() for s in text.replace("\n", " ").split(".") if s.strip()]:
        quote = sentence + "."
        if quote in text:
            claims.append({"source_quote": quote, "normalized_claim": quote, "category": "checkable_fact", "missing_context": []})
    return {"claims": claims}


class UploadFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.app = check_server.App(
            extract=extract, jobs_dir=root / "jobs", cache_dir=root / "pages",
            ingest=lambda data, name: ingest_document.ingest(data, name, ocr_engine=fake_ocr),
        )
        self.server = check_server.serve(self.app, 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.tmp.cleanup()

    def upload(self, data, name="doc.pdf"):
        request = urllib.request.Request(
            self.base + "/api/upload", data=data, method="POST",
            headers={"Content-Type": "application/octet-stream", "X-Filename": urllib.parse.quote(name)},
        )
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def post(self, path, body):
        request = urllib.request.Request(
            self.base + path, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def wait(self, article_id):
        deadline = time.time() + 5
        while time.time() < deadline:
            with urllib.request.urlopen(f"{self.base}/api/articles/{article_id}") as response:
                snap = json.loads(response.read())
            if snap["status"] != "running":
                return snap
            time.sleep(0.02)
        raise AssertionError("extraction did not finish")

    def test_text_pdf_flows_into_article_with_page_locator(self):
        status, up = self.upload((FIX / "text_two_pages.pdf").read_bytes(), "festival.pdf")
        self.assertEqual(status, 200)
        self.assertEqual(up["parse_status"], "parsed")
        self.assertEqual(up["page_count"], 2)
        self.assertTrue(up["upload_id"])
        self.assertNotIn("line_boxes", json.dumps(up["pages"]))
        status, started = self.post("/api/articles", {"text": up["text"], "upload_id": up["upload_id"]})
        self.assertEqual(status, 202)
        snap = self.wait(started["id"])
        self.assertEqual(snap["source_document"]["filename"], "festival.pdf")
        by_quote = {c["source_quote"]: c for c in snap["candidates"]}
        parade = by_quote["The lantern parade has 300 participating boats."]
        self.assertEqual([p["page"] for p in parade["source_locator"]["pages"]], [2])
        self.assertFalse(parade["source_locator"]["ocr"])
        opened = by_quote["The Harbor Lights Festival opened in 1998."]
        self.assertEqual([p["page"] for p in opened["source_locator"]["pages"]], [1])

    def test_uploaded_document_is_linked_to_conversation_and_retains_locations(self):
        status, up = self.upload((FIX / "text_two_pages.pdf").read_bytes(), "festival.pdf")
        self.assertEqual(status, 200)
        status, conversation = self.post("/api/conversations", {"title": "Document check"})
        self.assertEqual(status, 201)
        path = "/api/conversations/" + conversation["id"] + "/messages"
        payload = {"text": "Document: festival.pdf", "idempotency_key": "document-1",
                   "article": {"text": up["text"], "upload_id": up["upload_id"]}}
        status, result = self.post(path, payload)
        self.assertEqual(status, 202)
        article_id = result["article"]["id"]
        snap = self.wait(article_id)
        self.assertEqual(snap["source_document"]["filename"], "festival.pdf")
        self.assertEqual(snap["source_text"], up["text"].strip())
        for candidate in snap["candidates"]:
            for start, end in candidate.get("source_ranges") or []:
                self.assertEqual(snap["source_text"][start:end], candidate["source_quote"])
        self.assertTrue(any(c.get("source_locator", {}).get("pages") for c in snap["candidates"]))
        with urllib.request.urlopen(self.base + "/api/conversations/" + conversation["id"]) as response:
            history = json.load(response)
        self.assertEqual(history["messages"][-1]["meta"]["article_id"], article_id)
        self.assertEqual(history["articles"][article_id]["source_document"]["filename"], "festival.pdf")
        status, duplicate = self.post(path, payload)
        self.assertEqual(status, 202)
        self.assertTrue(duplicate["idempotent_replay"])
        again = check_server.App(extract=extract, jobs_dir=Path(self.tmp.name) / "jobs", cache_dir=Path(self.tmp.name) / "pages")
        restored = again.conversation(conversation["id"])
        self.assertEqual(restored["articles"][article_id]["source_document"]["filename"], "festival.pdf")
        self.assertTrue(any(c.get("source_locator", {}).get("pages") for c in restored["articles"][article_id]["candidates"]))
        again.store.close()

    def test_original_is_private_and_restored_after_restart(self):
        data = (FIX / "text_two_pages.pdf").read_bytes()
        status, up = self.upload(data, "festival.pdf")
        self.assertEqual(status, 200)
        raw = self.app.uploads_dir / (up["upload_id"] + ".bin")
        self.assertEqual(raw.read_bytes(), data)
        self.assertEqual(raw.stat().st_mode & 0o777, 0o600)
        status, started = self.post("/api/articles", {"text": up["text"], "upload_id": up["upload_id"]})
        self.assertEqual(status, 202)
        self.wait(started["id"])
        with urllib.request.urlopen(self.base + "/api/articles/" + started["id"] + "/original") as response:
            self.assertEqual(response.headers["Content-Type"], "application/pdf")
            self.assertEqual(response.read(), data)
        again = check_server.App(extract=extract, jobs_dir=Path(self.tmp.name) / "jobs", cache_dir=Path(self.tmp.name) / "pages")
        self.assertEqual(again.article_original(started["id"])[0], data)
        raw.write_bytes(b"%PDF-1.4\ntampered")
        with self.assertRaises(KeyError):
            again.article_original(started["id"])
        raw.write_bytes(data)
        again.delete_article_original(started["id"])
        self.assertFalse(raw.exists())
        with self.assertRaises(KeyError):
            again.article_original(started["id"])
        again.store.close()

    def test_deleting_conversation_removes_unshared_original(self):
        data = (FIX / "text_two_pages.pdf").read_bytes()
        _, up = self.upload(data, "festival.pdf")
        _, conversation = self.post("/api/conversations", {"title": "Document check"})
        status, result = self.post("/api/conversations/" + conversation["id"] + "/messages",
                                   {"text": "Document", "article": {"text": up["text"], "upload_id": up["upload_id"]}})
        self.assertEqual(status, 202)
        self.wait(result["article"]["id"])
        raw = self.app.uploads_dir / (up["upload_id"] + ".bin")
        self.assertTrue(raw.exists())
        req = urllib.request.Request(self.base + "/api/conversations/" + conversation["id"], method="DELETE")
        with urllib.request.urlopen(req) as response:
            self.assertEqual(json.load(response)["originals_failed"], 0)
        self.assertFalse(raw.exists())

    def test_deleting_one_conversation_preserves_shared_original(self):
        data = (FIX / "text_two_pages.pdf").read_bytes()
        _, up = self.upload(data, "festival.pdf")
        conversations = [self.post("/api/conversations", {"title": "Document check"})[1] for _ in range(2)]
        for conversation in conversations:
            status, result = self.post("/api/conversations/" + conversation["id"] + "/messages",
                                       {"text": "Document", "article": {"text": up["text"], "upload_id": up["upload_id"]}})
            self.assertEqual(status, 202)
            self.wait(result["article"]["id"])
        req = urllib.request.Request(self.base + "/api/conversations/" + conversations[0]["id"], method="DELETE")
        with urllib.request.urlopen(req) as response:
            self.assertEqual(json.load(response)["originals_failed"], 0)
        self.assertTrue((self.app.uploads_dir / (up["upload_id"] + ".bin")).exists())

    def test_scan_flows_with_ocr_marked_locator(self):
        status, up = self.upload((FIX / "scan_one_page.pdf").read_bytes(), "scan.pdf")
        self.assertEqual(status, 200)
        self.assertTrue(up["review_required"])
        self.assertEqual(up["pages"][0]["method"], "ocr")
        status, started = self.post("/api/articles", {"text": up["text"], "upload_id": up["upload_id"]})
        snap = self.wait(started["id"])
        locator = snap["candidates"][0]["source_locator"]
        self.assertTrue(locator["ocr"])
        self.assertIn("OCR", locator["label"])
        self.assertEqual(len(locator["pages"][0]["boxes"]), 1)

    def test_image_upload_carries_authenticity_notice(self):
        status, up = self.upload((FIX / "screenshot_text.png").read_bytes(), "shot.png")
        self.assertEqual(status, 200)
        self.assertIn("不能证明", up["authenticity_notice"])
        status, started = self.post("/api/articles", {"text": up["text"], "upload_id": up["upload_id"]})
        snap = self.wait(started["id"])
        self.assertIn("不能证明", snap["source_document"]["authenticity_notice"])

    def test_failures_are_visible_and_422(self):
        for name, data, code in (
            ("e.pdf", (FIX / "encrypted.pdf").read_bytes(), "encrypted"),
            ("m.pdf", (FIX / "malformed.pdf").read_bytes(), "malformed"),
            ("x.pdf", b"<html>not a pdf</html>", "unsupported_type"),
        ):
            status, out = self.upload(data, name)
            self.assertEqual(status, 422, name)
            self.assertEqual(out["failure"], code, name)
            self.assertTrue(out["reason"])
            self.assertIsNone(out["upload_id"])
            self.assertEqual(out["text"], "")

    def test_oversize_rejected_without_reading_body(self):
        request = urllib.request.Request(
            self.base + "/api/upload", data=b"%PDF-" + b"0" * (ingest_document.MAX_UPLOAD_BYTES + 10),
            method="POST", headers={"Content-Type": "application/octet-stream"},
        )
        with self.assertRaises((urllib.error.HTTPError, urllib.error.URLError, ConnectionError)) as caught:
            urllib.request.urlopen(request)
        if isinstance(caught.exception, urllib.error.HTTPError):
            self.assertEqual(caught.exception.code, 413)

    def test_unknown_or_forged_upload_id_is_rejected(self):
        for bad in ("0123456789abcdef", "../../etc/passwd"):
            status, out = self.post("/api/articles", {"text": "The sky is blue.", "upload_id": bad})
            self.assertEqual(status, 400)
            self.assertIn("失效", out["error"])

    def test_edited_text_loses_locator_instead_of_guessing(self):
        status, up = self.upload((FIX / "text_two_pages.pdf").read_bytes(), "festival.pdf")
        edited = up["text"].replace("300 participating", "999 participating")
        status, started = self.post("/api/articles", {"text": edited, "upload_id": up["upload_id"]})
        snap = self.wait(started["id"])
        by_quote = {c["source_quote"]: c for c in snap["candidates"]}
        changed = by_quote["The lantern parade has 999 participating boats."]
        self.assertFalse(changed["source_locator"]["located"])
        untouched = by_quote["The Harbor Lights Festival opened in 1998."]
        self.assertTrue(untouched["source_locator"]["located"])

    def test_document_survives_restart(self):
        status, up = self.upload((FIX / "text_two_pages.pdf").read_bytes(), "festival.pdf")
        status, started = self.post("/api/articles", {"text": up["text"], "upload_id": up["upload_id"]})
        self.wait(started["id"])
        root = Path(self.tmp.name)
        again = check_server.App(extract=extract, jobs_dir=root / "jobs", cache_dir=root / "pages")
        snap = again.articles.snapshot(started["id"])
        self.assertEqual(snap["source_document"]["filename"], "festival.pdf")
        self.assertTrue(snap["candidates"][0]["source_locator"]["located"])
        self.assertIsNotNone(again.get_document(up["upload_id"]))  # re-read from local store

    def test_plain_text_article_has_no_document(self):
        status, started = self.post("/api/articles", {"text": "The sky is blue. Water is wet."})
        snap = self.wait(started["id"])
        self.assertIsNone(snap["source_document"])
        self.assertNotIn("source_locator", snap["candidates"][0])

    def test_upload_info(self):
        with urllib.request.urlopen(self.base + "/api/upload-info") as response:
            info = json.loads(response.read())
        self.assertEqual(info["max_bytes"], ingest_document.MAX_UPLOAD_BYTES)
        self.assertIn("ocr", info)


if __name__ == "__main__":
    unittest.main()
