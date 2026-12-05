"""Rebuild the derived brand assets in web/static/brand/ from the official symbol, web/static/brand/logo.svg.

    .venv/bin/python scripts/build_brand_assets.py

logo.svg is the single source of truth and is never rewritten here. Everything else is derived from it:
  logo-white.svg, logo-monochrome.svg   same geometry, only the colour changes
  favicon.svg                           symbol (unchanged geometry, scaled 0.8125) on a rounded warm-cream tile
  logo-128/256/512.png                  transparent, rendered from logo.svg by headless Chrome (vector -> raster)
  apple-touch-icon.png                  180x180, symbol on warm cream with padding, rendered from the same SVG
Offline: no network access, no external image or font. Needs a local Chrome (override with CHROME=/path).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BRAND = Path(__file__).resolve().parents[1] / "web" / "static" / "brand"
TEAL, WHITE, INK, CREAM = "#347C70", "#FFFFFF", "#242B29", "#F8F6F0"
CHROME = os.environ.get("CHROME") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def recolor(svg: str, color: str) -> str:
    assert svg.count(TEAL) == 2, "logo.svg must carry the brand teal on the stroke and on the node group"
    return svg.replace(TEAL, color)


def symbol_body(svg: str) -> str:
    return re.search(r"<svg[^>]*>(.*)</svg>", svg, re.S).group(1).strip("\n")


def render(svg_path: Path, size: int, out: Path, background: str = "00000000") -> None:
    html = (f"<!doctype html><meta charset=utf-8><style>html,body{{margin:0;background:transparent;overflow:hidden}}"
            f"img{{display:block;width:{size}px;height:{size}px}}</style><img src='file://{svg_path}'>")
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "r.html"
        page.write_text(html, encoding="utf-8")
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                        f"--default-background-color={background}", f"--window-size={size},{size}",
                        "--force-device-scale-factor=1", f"--screenshot={out}", f"file://{page}"],
                       check=True, capture_output=True, timeout=60)


def main() -> int:
    logo = (BRAND / "logo.svg").read_text(encoding="utf-8")
    (BRAND / "logo-white.svg").write_text(recolor(logo, WHITE), encoding="utf-8")
    (BRAND / "logo-monochrome.svg").write_text(recolor(logo, INK), encoding="utf-8")
    body = "\n".join("  " + line.strip() for line in symbol_body(logo).splitlines() if line.strip())
    (BRAND / "favicon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none">\n'
        f'  <rect width="64" height="64" rx="14" fill="{CREAM}"/>\n'
        '  <g transform="translate(6 6) scale(0.8125)">\n' + body + "\n  </g>\n</svg>\n", encoding="utf-8")
    # apple-touch-icon: a square cream tile (iOS rounds the corners itself); symbol at 62% for safe padding.
    tile = BRAND / "_apple-touch-icon.svg"
    tile.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none">\n'
                    f'  <rect width="64" height="64" fill="{CREAM}"/>\n  <g transform="translate(12.16 12.16) scale(0.62)">\n{body}\n  </g>\n</svg>\n',
                    encoding="utf-8")
    try:
        for size in (128, 256, 512):
            render(BRAND / "logo.svg", size, BRAND / f"logo-{size}.png")
        render(tile, 180, BRAND / "apple-touch-icon.png", background="F8F6F0FF")
    finally:
        tile.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
