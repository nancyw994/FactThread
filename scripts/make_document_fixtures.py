"""Regenerate the small synthetic document fixtures used by tests/test_ingest_document.py.

Everything here is invented text (a fictional "Harbor Lights Festival"); nothing
is copied from a third-party document. Run: .venv/bin/python scripts/make_document_fixtures.py
"""

from __future__ import annotations

import io
from pathlib import Path

from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pypdf import PdfReader, PdfWriter

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "documents"

PAGE1 = [
    "The Harbor Lights Festival opened in 1998.",
    "It attracted 42,000 visitors in 2019.",
    "The festival is held every August in Port Meridian.",
]
PAGE2 = [
    "Organizers reported a budget of 1.2 million dollars in 2023.",
    "The lantern parade has 300 participating boats.",
]
SCAN_LINES = [
    "The Harbor Lights Festival opened in 1998.",
    "It attracted 42,000 visitors in 2019.",
    "The lantern parade has 300 participating boats.",
]


def text_pdf() -> bytes:
    pdf = FPDF()
    pdf.set_auto_page_break(False)
    for lines in (PAGE1, PAGE2):
        pdf.add_page()
        pdf.set_font("Helvetica", size=14)
        for line in lines:
            pdf.cell(0, 10, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def text_image(lines: list[str], *, size: tuple[int, int] = (1400, 420)) -> Image.Image:
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    font = _font(44)
    for i, line in enumerate(lines):
        draw.text((40, 40 + i * 90), line, fill="black", font=font)
    return img


def blurry_image(lines: list[str]) -> Image.Image:
    """Small, grey, blurred text. Apple Vision misreads it (1998 -> 1908) but still reports confidence 1.0."""
    img = Image.new("RGB", (700, 160), (200, 200, 200))
    draw = ImageDraw.Draw(img)
    font = _font(14)
    for i, line in enumerate(lines):
        draw.text((20, 20 + i * 30), line, fill=(120, 120, 120), font=font)
    return img.filter(ImageFilter.GaussianBlur(1.5))


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def scan_pdf() -> bytes:
    """A PDF whose only page content is a raster image (no text layer)."""
    img = text_image(SCAN_LINES)
    pdf = FPDF(unit="pt", format=(700, 210))
    pdf.add_page()
    pdf.image(io.BytesIO(_png(img)), x=0, y=0, w=700)
    return bytes(pdf.output())


def mixed_pdf() -> bytes:
    """Page 1 has a text layer, page 2 is a scanned image."""
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(text_pdf())), pages=[0])
    writer.append(PdfReader(io.BytesIO(scan_pdf())), pages=[0])
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def encrypted_pdf() -> bytes:
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(text_pdf())))
    writer.encrypt("secret-user", "secret-owner")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "text_two_pages.pdf").write_bytes(text_pdf())
    (OUT / "scan_one_page.pdf").write_bytes(scan_pdf())
    (OUT / "mixed_text_then_scan.pdf").write_bytes(mixed_pdf())
    (OUT / "encrypted.pdf").write_bytes(encrypted_pdf())
    (OUT / "screenshot_text.png").write_bytes(_png(text_image(SCAN_LINES)))
    (OUT / "blurry_text.png").write_bytes(_png(blurry_image(SCAN_LINES)))
    (OUT / "malformed.pdf").write_bytes(text_pdf()[:700])
    for path in sorted(OUT.iterdir()):
        print(path.name, path.stat().st_size)


if __name__ == "__main__":
    main()
