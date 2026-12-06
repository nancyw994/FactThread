"""Brand assets and their wiring into the chat page (branding only; no model, search or network).

The official symbol in web/static/brand/logo.svg is the source of truth: these tests pin its geometry, check the
derived assets, the static route (allow-list, no traversal) and that the chat page uses one shared component.
"""

from __future__ import annotations

import re
import struct
import sys
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(ROOT / "tests"))

import brand_assets  # noqa: E402
import test_check_server as base_tests  # noqa: E402

BRAND = ROOT / "web" / "static" / "brand"
NS = "{http://www.w3.org/2000/svg}"
PATH_D = "M9 45 C13 40 18 36 22 35 M35 35 C44 38 50 37 55 20"
NODES = [("28", "34", "5.5"), ("9", "45", "6"), ("55", "20", "6")]


def symbol(file: str) -> tuple[ET.Element, ET.Element, list[tuple[str, str, str]]]:
    root = ET.parse(BRAND / file).getroot()
    path = next(root.iter(NS + "path"))
    nodes = [(c.get("cx"), c.get("cy"), c.get("r")) for c in root.iter(NS + "circle")]
    return root, path, nodes


def png_size(file: str) -> tuple[int, int, int]:
    data = (BRAND / file).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return width, height, data[25]  # colour type: 6 = RGBA


class AssetTests(unittest.TestCase):
    def test_requested_symbol_geometry_is_consistent(self) -> None:
        for file, colour in (("logo.svg", "#347C70"), ("logo-white.svg", "#FFFFFF"), ("logo-monochrome.svg", "#242B29")):
            root, path, nodes = symbol(file)
            self.assertEqual(root.get("viewBox"), "0 0 64 64", file)
            self.assertEqual(" ".join(path.get("d").split()), PATH_D, file)
            stroke = next(g for g in root.iter(NS + "g") if g.get("stroke"))
            self.assertEqual(stroke.get("stroke-width"), "3.5", file)
            self.assertEqual(stroke.get("stroke-linecap"), "round", file)
            self.assertEqual(stroke.get("stroke"), colour, file)
            self.assertEqual(nodes, NODES, file)   # open middle ring and two end nodes
            self.assertEqual(next(g for g in root.iter(NS + "g") if g.get("fill")).get("fill"), colour, file)

    def test_favicon_keeps_the_symbol_inside_a_cream_tile(self) -> None:
        root, path, nodes = symbol("favicon.svg")
        self.assertEqual(" ".join(path.get("d").split()), PATH_D)
        self.assertEqual(nodes, NODES)
        self.assertEqual(next(root.iter(NS + "rect")).get("fill"), "#F8F6F0")

    def test_no_external_references_or_gradients_in_any_brand_file(self) -> None:
        for file in BRAND.iterdir():
            if file.suffix in {".svg", ".css", ".js"}:
                text = file.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"https?://(?!www\.w3\.org/2000/svg)", file.name)
                self.assertNotRegex(text, r"(?i)gradient|<image|@import|box-shadow", file.name)

    def test_png_assets_have_the_requested_sizes_and_transparency(self) -> None:
        for size in (128, 256, 512):
            self.assertEqual(png_size(f"logo-{size}.png"), (size, size, 6))
        width, height, _ = png_size("apple-touch-icon.png")
        self.assertEqual((width, height), (180, 180))

    def test_supplied_logo_is_served_and_used_in_light_and_dark_themes(self) -> None:
        asset = brand_assets.lookup("/static/brand/factthread-user-logo.png")
        self.assertIsNotNone(asset)
        self.assertEqual(asset[1], "image/png")
        self.assertTrue(asset[0].startswith(b"\x89PNG\r\n\x1a\n"))
        styles = (BRAND / "redesign.css").read_text(encoding="utf-8")
        self.assertIn("factthread-user-logo.png", styles)
        self.assertIn(':root[data-theme="dark"] .ft-mark', styles)


class ServedTests(unittest.TestCase):
    def test_brand_files_are_served_with_the_right_types_and_nothing_else(self) -> None:
        with base_tests._Running(None, None, None) as base:
            for path, kind in (("/static/brand/logo.svg", "image/svg+xml"), ("/static/brand/logo-512.png", "image/png"),
                               ("/static/brand/brand.css", "text/css"), ("/static/brand/brand.js", "text/javascript"),
                               ("/favicon.ico", "image/svg+xml"), ("/apple-touch-icon.png", "image/png")):
                with urllib.request.urlopen(base + path) as response:
                    self.assertEqual(response.status, 200, path)
                    self.assertTrue(response.headers["Content-Type"].startswith(kind), path)
            for path in ("/static/brand/", "/static/brand/missing.svg", "/static/brand/../../check_server.py",
                         "/static/brand/%2e%2e%2fcheck_server.py", "/static/brand/_apple-touch-icon.svg", "/static/brand/..%5Ccheck_server.py",
                         "/static/other.css"):
                with self.assertRaises(urllib.error.HTTPError, msg=path) as caught:
                    urllib.request.urlopen(base + path)
                self.assertIn(caught.exception.code, (404, 400), path)

    def test_lookup_allow_list(self) -> None:
        self.assertIsNone(brand_assets.lookup("/static/brand/a/b.svg"))
        self.assertIsNone(brand_assets.lookup("/static/brand/logo.svg.bak"))
        self.assertIsNone(brand_assets.lookup("/static/brand/README.md"))
        self.assertIsNotNone(brand_assets.lookup("/static/brand/logo.svg"))


class ChatPageTests(unittest.TestCase):
    page = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")

    def test_title_favicon_and_brand_layer(self) -> None:
        self.assertIn("<title>FactThread</title>", self.page)
        for needle in ('rel="icon" type="image/svg+xml" href="/static/brand/favicon.svg"', 'rel="apple-touch-icon"',
                       'href="/static/brand/brand.css"', 'src="/static/brand/brand.js"', "Follow the evidence.", 'id="ft-collapse"'):
            self.assertIn(needle, self.page)

    def test_the_logo_is_one_shared_component_not_inline_svg(self) -> None:
        self.assertNotIn("<svg", self.page)
        self.assertNotIn("M12 13 L32 32", self.page)
        css = (BRAND / "brand.css").read_text(encoding="utf-8")
        self.assertEqual(css.count('url("/static/brand/logo.svg")'), 1, "one asset reference; everything else uses var(--ft-logo)")
        js = (BRAND / "brand.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("<svg", js)

    def test_brand_layer_leaves_verification_status_colours_alone(self) -> None:
        css = (BRAND / "brand.css").read_text(encoding="utf-8")
        for token in ("--ok:", "--bad:", "--warn:", ".pill", ".rel-"):
            self.assertNotIn(token, css)
        self.assertIn(".chip.running { color: var(--info)", css)   # progress / clarification stay off the brand teal
        self.assertIn(".state.clarification_required { border-color: var(--info)", css)

    def test_palette_in_brand_css(self) -> None:
        css = (BRAND / "brand.css").read_text(encoding="utf-8")
        for colour in ("#347C70", "#24554D", "#F8F6F0", "#242B29"):
            self.assertIn(colour, css)


if __name__ == "__main__":
    unittest.main()
