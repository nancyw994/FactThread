"""Untrusted-file parser. Runs in a child process with resource limits (see ingest_document).

Usage: python ingest_worker.py <pdf|image> <input-path> <workdir>

Reads one file, never the network, writes only inside <workdir>, prints ONE JSON
object on stdout. It never raises to the caller: any failure becomes
{"ok": false, "failure": <code>, "detail": <short>}.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

MAX_PAGES = 50
MAX_OCR_PAGES = 10
MIN_TEXT_CHARS = 20  # fewer non-space characters on a page means "no usable text layer"
MAX_PAGE_TEXT = 200_000
MAX_IMAGE_PIXELS = 40_000_000
OCR_LONG_SIDE = 2400


def _fail(code: str, detail: str = "") -> dict:
    return {"ok": False, "failure": code, "detail": detail[:200]}


def parse_pdf(path: Path, workdir: Path) -> dict:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            return _fail("encrypted", "PDF is encrypted")
        count = len(reader.pages)
    except Exception as exc:  # noqa: BLE001 — every parser error is "malformed" to the caller
        if "encrypt" in str(exc).lower() or "password" in str(exc).lower():
            return _fail("encrypted", type(exc).__name__)
        return _fail("malformed", f"{type(exc).__name__}: {exc}")
    if count < 1:
        return _fail("malformed", "no pages")
    if count > MAX_PAGES:
        return _fail("too_many_pages", f"{count} pages")

    pages: list[dict] = []
    ocr_needed: list[int] = []
    for index in range(count):
        entry: dict = {"page": index + 1, "text": "", "error": None, "image": None}
        try:
            text = reader.pages[index].extract_text() or ""
            entry["text"] = text[:MAX_PAGE_TEXT]
        except (PyPdfError, Exception) as exc:  # noqa: BLE001
            entry["error"] = f"{type(exc).__name__}: {exc}"[:200]
        if len("".join(entry["text"].split())) < MIN_TEXT_CHARS:
            ocr_needed.append(index)
        pages.append(entry)

    render_note = None
    if ocr_needed:
        try:
            import pypdfium2 as pdfium

            document = pdfium.PdfDocument(str(path))
            for rank, index in enumerate(ocr_needed):
                if rank >= MAX_OCR_PAGES:
                    pages[index]["error"] = pages[index]["error"] or "ocr_page_cap"
                    continue
                try:
                    page = document[index]
                    width, height = page.get_size()
                    if width <= 0 or height <= 0:
                        raise ValueError("empty page box")
                    scale = min(4.0, OCR_LONG_SIDE / max(width, height))
                    if scale <= 0.05:
                        raise ValueError("page box too large")
                    image = page.render(scale=scale).to_pil().convert("RGB")
                    target = workdir / f"page_{index + 1}.png"
                    image.save(target, "PNG")
                    pages[index]["image"] = str(target)
                    pages[index]["image_size"] = list(image.size)
                except Exception as exc:  # noqa: BLE001
                    pages[index]["error"] = f"render_failed: {type(exc).__name__}"[:200]
        except Exception as exc:  # noqa: BLE001
            render_note = f"render_unavailable: {type(exc).__name__}"
            for index in ocr_needed:
                pages[index]["error"] = pages[index]["error"] or render_note
    return {"ok": True, "kind": "pdf", "page_count": count, "pages": pages}


def parse_image(path: Path, workdir: Path) -> dict:
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(path) as probe:
            fmt = (probe.format or "").upper()
            width, height = probe.size
            if width < 1 or height < 1:
                return _fail("malformed", "empty image")
            if width * height > MAX_IMAGE_PIXELS:
                return _fail("image_too_large", f"{width}x{height}")
            probe.seek(0)
            image = ImageOps.exif_transpose(probe)  # also drops EXIF from the working copy
            image = image.convert("RGB")
    except Image.DecompressionBombError as exc:
        return _fail("image_too_large", str(exc))
    except Exception as exc:  # noqa: BLE001
        return _fail("malformed", f"{type(exc).__name__}: {exc}")
    if max(image.size) > OCR_LONG_SIDE:
        ratio = OCR_LONG_SIDE / max(image.size)
        image = image.resize((max(1, round(image.width * ratio)), max(1, round(image.height * ratio))))
    target = workdir / "image.png"
    image.save(target, "PNG")
    return {
        "ok": True,
        "kind": "image",
        "page_count": 1,
        "format": fmt,
        "original_size": [width, height],
        "pages": [{"page": 1, "text": "", "error": None, "image": str(target), "image_size": list(image.size)}],
    }


def main(argv: list[str]) -> int:
    try:
        mode, source, work = argv[1], Path(argv[2]), Path(argv[3])
        result = parse_pdf(source, work) if mode == "pdf" else parse_image(source, work) if mode == "image" else _fail("unsupported_type")
    except Exception as exc:  # noqa: BLE001
        result = _fail("malformed", f"{type(exc).__name__}: {exc}")
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
