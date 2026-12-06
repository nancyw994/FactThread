# FactThread brand assets

`factthread-user-logo.png` is the supplied full logo artwork, used directly for the chat sidebar, welcome mark and assistant avatar. CSS crops the relevant area without modifying the supplied file and adapts its contrast for dark mode. `logo.svg` is a vector interpretation of its symbol for favicon and generated icon sizes (never edited by the build script). Derived files:
run `.venv/bin/python scripts/build_brand_assets.py` to rebuild the colour variants, `favicon.svg`, the 128/256/512
transparent PNGs and `apple-touch-icon.png` (headless Chrome renders the SVG; no network, no external assets).

- `brand.css`: palette tokens, the `.ft-mark` logo component (a CSS mask of `logo.svg`), sidebar rail, welcome hero, avatar.
- `brand.js`: sidebar collapse toggle and the welcome-screen hero.
- Served by `web/brand_assets.py` at `/static/brand/<file>`, `/favicon.ico`, `/apple-touch-icon.png` (allow-list, no traversal).
- Palette: teal #347C70, deep teal #24554D, cream #F8F6F0, text #242B29, white #FFFFFF. Status colours are not brand colours.
