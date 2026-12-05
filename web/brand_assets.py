"""Serve the FactThread brand files in web/static/brand/ (logo, favicon, brand.css, brand.js).

Static, read-only, GET only, no data: a fixed allow-list by file name (no path segments, no leading underscore).
Used by check_server for /static/brand/<file>, /favicon.ico (the SVG favicon, for pages without a <link>) and
/apple-touch-icon.png.
"""

from __future__ import annotations

from pathlib import Path

BRAND_DIR = Path(__file__).resolve().parent / "static" / "brand"
TYPES = {".svg": "image/svg+xml", ".png": "image/png", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8"}
PREFIX = "/static/brand/"


def lookup(path: str) -> tuple[bytes, str] | None:
    """(body, content type) for a brand URL path, or None when it is not a brand file."""
    if path == "/favicon.ico":
        name = "favicon.svg"
    elif path == "/apple-touch-icon.png":
        name = "apple-touch-icon.png"
    elif path.startswith(PREFIX):
        name = path[len(PREFIX):]
    else:
        return None
    if not name or "/" in name or "\\" in name or name.startswith((".", "_")) or Path(name).suffix not in TYPES:
        return None
    file = BRAND_DIR / name
    if not file.is_file():
        return None
    return file.read_bytes(), TYPES[file.suffix]
