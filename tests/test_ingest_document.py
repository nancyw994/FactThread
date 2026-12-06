import struct
import sys
import time
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import ingest_document as ing  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "documents"


def fixture(name: str) -> bytes:
    return (FIX / name).read_bytes()


def fake_engine(lines, *, reliable=True, engine="fake"):
    def run(image, size):
        assert Path(image).exists()
        return {"engine": engine, "confidence_reliable": reliable, "lines": lines}

    run.engine_name = engine
    return run


def line(text, conf, bbox=(0.1, 0.1, 0.5, 0.05)):
    return {"text": text, "confidence": conf, "bbox": list(bbox)}


def bomb_pdf(expanded_mb: int) -> bytes:
    """A small PDF whose page content stream inflates to `expanded_mb` MB of zeros."""
    comp = zlib.compressobj(9)
    chunk = b"\x00" * (1024 * 1024)
    body = b"".join(comp.compress(chunk) for _ in range(expanded_mb)) + comp.flush()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R >>",
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(body) + body + b"\nendstream",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def png_header_only(width: int, height: int) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"\x00")) + chunk(b"IEND", b"")


class TypeAndLimitTests(unittest.TestCase):
    def test_magic_bytes_decide_type_not_filename(self):
        self.assertEqual(ing.detect_kind(fixture("text_two_pages.pdf")), "pdf")
        self.assertEqual(ing.detect_kind(fixture("screenshot_text.png")), "image")
        out = ing.ingest(b"<html><script>alert(1)</script></html>", "evil.pdf")
        self.assertFalse(out["ok"])
        self.assertEqual(out["failure"], "unsupported_type")
        self.assertEqual(out["parse_status"], "failed")
        self.assertTrue(out["reason"])
        svg = ing.ingest(b'<svg xmlns="http://www.w3.org/2000/svg"><text>hi</text></svg>', "x.png")
        self.assertEqual(svg["failure"], "unsupported_type")

    def test_pdf_renamed_png_is_still_a_pdf(self):
        out = ing.ingest(fixture("text_two_pages.pdf"), "../../etc/passwd.png", ocr_engine=None)
        self.assertTrue(out["ok"])
        self.assertEqual(out["kind"], "pdf")
        self.assertEqual(out["filename"], "passwd.png")  # path components stripped

    def test_empty_and_oversize(self):
        self.assertEqual(ing.ingest(b"", "a.pdf")["failure"], "empty_file")
        big = b"%PDF-1.4\n" + b"0" * (ing.MAX_UPLOAD_BYTES + 1)
        out = ing.ingest(big, "big.pdf")
        self.assertEqual(out["failure"], "too_large")
        self.assertEqual(len(out["sha256"]), 64)

    def test_encrypted_and_malformed_fail_closed(self):
        enc = ing.ingest(fixture("encrypted.pdf"), "e.pdf", ocr_engine=None)
        self.assertFalse(enc["ok"])
        self.assertEqual(enc["failure"], "encrypted")
        self.assertEqual(enc["text"], "")
        bad = ing.ingest(fixture("malformed.pdf"), "m.pdf", ocr_engine=None)
        self.assertFalse(bad["ok"])
        self.assertIn(bad["failure"], {"malformed", "no_text"})
        junk = ing.ingest(b"%PDF-1.7\n" + bytes(range(256)) * 20, "j.pdf", ocr_engine=None)
        self.assertFalse(junk["ok"])

    def test_decompression_bomb_pdf_is_bounded(self):
        started = time.time()
        out = ing.ingest(bomb_pdf(600), "bomb.pdf", ocr_engine=None)
        self.assertLess(time.time() - started, ing.PARSE_TIMEOUT_S + 5)
        self.assertFalse(out["ok"])  # no usable text and no crash; the worker was contained
        self.assertEqual(out["text"], "")

    def test_image_bomb_rejected_before_decode(self):
        out = ing.ingest(png_header_only(60000, 60000), "bomb.png", ocr_engine=fake_engine([line("x", 1)]))
        self.assertFalse(out["ok"])
        self.assertEqual(out["failure"], "image_too_large")

    def test_corrupt_image(self):
        out = ing.ingest(b"\x89PNG\r\n\x1a\n" + b"garbage" * 50, "x.png", ocr_engine=fake_engine([line("x", 1)]))
        self.assertFalse(out["ok"])
        self.assertEqual(out["failure"], "malformed")

    def test_page_cap(self):
        from pypdf import PdfWriter
        import io

        writer = PdfWriter()
        for _ in range(ing_worker().MAX_PAGES + 1):
            writer.add_blank_page(100, 100)
        buf = io.BytesIO()
        writer.write(buf)
        out = ing.ingest(buf.getvalue(), "long.pdf", ocr_engine=None)
        self.assertEqual(out["failure"], "too_many_pages")


def ing_worker():
    import ingest_worker

    return ingest_worker


class TextLayerTests(unittest.TestCase):
    def setUp(self):
        self.out = ing.ingest(fixture("text_two_pages.pdf"), "festival.pdf", ocr_engine=None)

    def test_text_pdf_parsed_with_page_provenance(self):
        out = self.out
        self.assertTrue(out["ok"])
        self.assertEqual(out["parse_status"], "parsed")
        self.assertEqual(out["page_count"], 2)
        self.assertFalse(out["review_required"])
        self.assertFalse(out["ocr"]["used"])
        self.assertIsNone(out["authenticity_notice"])
        self.assertIn("opened in 1998", out["text"])
        p1, p2 = out["pages"]
        self.assertEqual((p1["page"], p1["method"]), (1, "text_layer"))
        self.assertEqual(out["text"][p1["char_start"]:p1["char_end"]].splitlines()[0], "The Harbor Lights Festival opened in 1998.")
        self.assertTrue(out["text"][p2["char_start"]:p2["char_end"]].startswith("Organizers reported"))
        self.assertEqual(len(out["sha256"]), 64)

    def test_locate_maps_quote_to_page(self):
        text = self.out["text"]
        a = text.index("The lantern parade")
        loc = ing.locate(self.out, text, [[a, a + 20]])
        self.assertTrue(loc["located"])
        self.assertEqual([p["page"] for p in loc["pages"]], [2])
        self.assertFalse(loc["ocr"])
        self.assertIn("第 2 页", loc["label"])

    def test_locate_after_user_edit(self):
        edited = "Intro added by the user. " + self.out["text"]
        a = edited.index("It attracted 42,000")
        loc = ing.locate(self.out, edited, [[a, a + 36]])
        self.assertEqual([p["page"] for p in loc["pages"]], [1])
        # quote no longer in the document: no guessed page
        altered = edited.replace("42,000", "99,999")
        a = altered.index("It attracted 99,999")
        loc = ing.locate(self.out, altered, [[a, a + 20]])
        self.assertFalse(loc["located"])
        self.assertEqual(loc["pages"], [])

    def test_edited_document_does_not_guess_between_duplicate_passages(self):
        text = "Repeated sentence. Other content. Repeated sentence."
        doc = {"text": text, "kind": "pdf", "pages": [
            {"page": 1, "method": "text_layer", "char_start": 0, "char_end": len(text), "line_boxes": []}
        ]}
        edited = "New introduction. " + text
        start = edited.index("Repeated sentence.")
        result = ing.locate(doc, edited, [[start, start + len("Repeated sentence.")]])
        self.assertFalse(result["located"])
        self.assertEqual(result["pages"], [])
        unique = edited.index("Other content.")
        mixed = ing.locate(doc, edited, [[unique, unique + len("Other content.")], [start, start + len("Repeated sentence.")]])
        self.assertFalse(mixed["located"])
        self.assertEqual(mixed["pages"], [])

    def test_truncation_is_reported_not_silent(self):
        out = ing.ingest(fixture("text_two_pages.pdf"), "f.pdf", ocr_engine=None, max_chars=150)
        self.assertTrue(out["ok"])
        self.assertTrue(out["truncated"])
        self.assertLessEqual(len(out["text"]), 150)
        self.assertTrue(any("字符" in w for w in out["warnings"]))
        self.assertIsNone(out["pages"][1]["char_start"])  # page 2 did not make it in


class OcrTests(unittest.TestCase):
    def test_scan_pdf_marked_ocr_with_boxes_and_review(self):
        engine = fake_engine([line("The Harbor Lights Festival opened in 1998.", 0.97), line("It attracted 42,000 visitors in 2019.", 0.95)])
        out = ing.ingest(fixture("scan_one_page.pdf"), "scan.pdf", ocr_engine=engine)
        self.assertTrue(out["ok"])
        self.assertEqual(out["parse_status"], "ocr")
        self.assertTrue(out["review_required"])
        self.assertEqual(out["pages"][0]["method"], "ocr")
        self.assertEqual(out["pages"][0]["ocr"]["engine"], "fake")
        self.assertEqual(out["extraction_quality"], "ocr")
        self.assertEqual(len(out["pages"][0]["line_boxes"]), 2)
        self.assertTrue(any("OCR" in w for w in out["warnings"]))
        a = out["text"].index("It attracted")
        loc = ing.locate(out, out["text"], [[a, a + 10]])
        self.assertTrue(loc["ocr"])
        self.assertIn("OCR", loc["label"])
        self.assertEqual(len(loc["pages"][0]["boxes"]), 1)

    def test_low_confidence_scan(self):
        engine = fake_engine([line("The Harbcr Lights Fesliva1 opened ln 19g8.", 0.41), line("It attracled 42,OOO visit0rs.", 0.38)])
        out = ing.ingest(fixture("scan_one_page.pdf"), "scan.pdf", ocr_engine=engine)
        self.assertEqual(out["parse_status"], "ocr_low_confidence")
        self.assertEqual(out["extraction_quality"], "low")
        self.assertEqual(out["pages"][0]["ocr"]["low_confidence_lines"], 2)

    def test_unreliable_engine_never_gets_plain_ocr_label(self):
        engine = fake_engine([line("The Harbor Lights Festival opened in 1998 and ran for years.", 1.0)], reliable=False)
        out = ing.ingest(fixture("screenshot_text.png"), "s.png", ocr_engine=engine)
        self.assertEqual(out["parse_status"], "ocr_low_confidence")
        self.assertTrue(any("不可靠" in w for w in out["warnings"]))

    def test_ocr_text_is_not_rewritten(self):
        engine = fake_engine([line("It attracted 4Z,000 vis1tors in 2O19.", 0.9)])
        out = ing.ingest(fixture("screenshot_text.png"), "s.png", ocr_engine=engine)
        self.assertIn("4Z,000 vis1tors in 2O19", out["text"])  # error kept, never "fixed"

    def test_image_carries_authenticity_notice(self):
        out = ing.ingest(fixture("screenshot_text.png"), "s.png", ocr_engine=fake_engine([line("A sentence long enough to count as text for the page.", 0.95)]))
        self.assertIn("不能证明", out["authenticity_notice"])
        self.assertEqual(out["kind"], "image")

    def test_mixed_pdf_keeps_per_page_method(self):
        engine = fake_engine([line("The lantern parade has 300 participating boats and more text.", 0.96)])
        out = ing.ingest(fixture("mixed_text_then_scan.pdf"), "m.pdf", ocr_engine=engine)
        self.assertEqual([p["method"] for p in out["pages"]], ["text_layer", "ocr"])
        a = out["text"].index("The lantern")
        self.assertEqual([p["page"] for p in ing.locate(out, out["text"], [[a, a + 11]])["pages"]], [2])
        b = out["text"].index("The Harbor")
        self.assertFalse(ing.locate(out, out["text"], [[b, b + 11]])["ocr"])

    def test_no_engine_fails_closed_for_scan_but_partial_for_mixed(self):
        out = ing.ingest(fixture("scan_one_page.pdf"), "s.pdf", ocr_engine=None)
        self.assertFalse(out["ok"])
        self.assertEqual(out["failure"], "ocr_unavailable")
        mixed = ing.ingest(fixture("mixed_text_then_scan.pdf"), "m.pdf", ocr_engine=None)
        self.assertTrue(mixed["ok"])
        self.assertEqual(mixed["parse_status"], "partial")
        self.assertTrue(any("2" in w for w in mixed["warnings"]))

    def test_engine_exception_fails_closed(self):
        def boom(image, size):
            raise RuntimeError("engine crashed")

        out = ing.ingest(fixture("screenshot_text.png"), "s.png", ocr_engine=boom)
        self.assertFalse(out["ok"])
        self.assertEqual(out["failure"], "ocr_failed")

    def test_blank_ocr_result_fails(self):
        out = ing.ingest(fixture("screenshot_text.png"), "s.png", ocr_engine=fake_engine([]))
        self.assertFalse(out["ok"])
        self.assertEqual(out["failure"], "ocr_failed")

    def test_tesseract_tsv_grouping(self):
        header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
        rows = [
            "5\t1\t1\t1\t1\t1\t100\t50\t200\t40\t96.5\tHello",
            "5\t1\t1\t1\t1\t2\t320\t50\t200\t40\t90.0\tworld",
            "5\t1\t1\t1\t2\t1\t100\t120\t200\t40\t30.0\tnois3",
            "5\t1\t1\t1\t2\t2\t320\t120\t200\t40\t-1\t",
        ]
        out = ing.parse_tesseract_tsv("\n".join([header] + rows), (1000, 500))
        self.assertTrue(out["confidence_reliable"])
        self.assertEqual([l["text"] for l in out["lines"]], ["Hello world", "nois3"])
        self.assertAlmostEqual(out["lines"][0]["confidence"], 0.9325, places=3)
        self.assertEqual(out["lines"][0]["bbox"], [0.1, 0.1, 0.42, 0.08])

    def test_suspect_ratio(self):
        self.assertEqual(ing.suspect_ratio("It opened in 1998 and drew 42,000 visitors on the 3rd day."), 0.0)
        self.assertGreater(ing.suspect_ratio("Fesliva1 opened ln 19g8 w1th 42,OOO v1sitors"), 0.3)

    def test_ocr_engine_selection_off(self):
        import os

        old = os.environ.get("FACTTHREAD_OCR")
        os.environ["FACTTHREAD_OCR"] = "off"
        try:
            self.assertIsNone(ing.default_ocr_engine())
            self.assertFalse(ing.ocr_status()["available"])
        finally:
            if old is None:
                os.environ.pop("FACTTHREAD_OCR")
            else:
                os.environ["FACTTHREAD_OCR"] = old


@unittest.skipUnless(ing.default_ocr_engine(), "no local OCR engine installed")
class RealOcrTests(unittest.TestCase):
    def test_real_engine_reads_screenshot(self):
        out = ing.ingest(fixture("screenshot_text.png"), "s.png")
        self.assertTrue(out["ok"])
        self.assertIn("1998", out["text"])
        self.assertTrue(out["review_required"])
        self.assertIn("ocr", out["pages"][0]["method"])

    def test_real_engine_reads_scanned_pdf(self):
        out = ing.ingest(fixture("scan_one_page.pdf"), "s.pdf")
        self.assertTrue(out["ok"])
        self.assertIn("42,000", out["text"])
        self.assertEqual(out["pages"][0]["method"], "ocr")


class SandboxTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists(), "macOS only")
    def test_sandbox_blocks_network_and_outside_writes(self):
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as scratch:
            work = Path(scratch).resolve()
            outside = Path.home() / ".factthread_sandbox_probe"
            code = (
                "import socket\n"
                "try:\n open(%r,'w').write('x'); print('WROTE')\nexcept OSError: print('write-blocked')\n"
                "try:\n socket.create_connection(('1.1.1.1',53),2); print('NET')\nexcept OSError: print('net-blocked')\n"
                "open(%r,'w').write('1'); print('scratch-ok')\n"
            ) % (str(outside), str(work / "ok"))
            done = subprocess.run(ing._sandbox_prefix(work) + [sys.executable, "-c", code], capture_output=True, text=True)
            self.assertEqual(done.stdout.split(), ["write-blocked", "net-blocked", "scratch-ok"])
            self.assertFalse(outside.exists())


if __name__ == "__main__":
    unittest.main()
