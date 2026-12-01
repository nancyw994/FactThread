"""Citation hygiene for Candidate evidence pieces (``citation-hygiene-1``, P1 of the minimal citation-quality fix,
approved by Nancy 2026-11-30). Pure, stdlib only, no model.

Used only by ``adaptive_reading`` (the D6k + Evidence-ID path behind ``FACTTHREAD_ADAPTIVE_READING``, default off).
The shipped flag-off path never imports this module.

``trim_bounds(body, start, end)`` moves a piece's start and end INWARD past boilerplate at its EDGES only:

* leading raw wiki/Parsoid markup: an attribute run such as ``…{"wt":"[[Vatican City]]"},…}}]}'>`` that ends in
  ``'>`` and contains ``"wt":`` / ``{{`` / ``}}`` / ``[[``, is markup-dense and has no prose sentence in it. The
  rendered infobox text AFTER the ``'>`` (e.g. "Dates and location 7–8 May 2025") is kept: it carries facts;
* navigation / consent / advertising lines and tokens (``Skip to content``, ``Toggle Mobile Menu``, ``Advertisement``,
  ``Prefer DW on Google``, a bare URL, ``Accept`` / ``Deny`` / ``Manage consent``, ``Copyright: © …``); short menu
  words are removed only inside a leading run that already started with an explicit navigation line;
* reference-list lines (``↑ …``, ``1 2 "Title" …``, a line holding ``Retrieved <date>`` or ``Archived from the
  original``) and the Wikipedia footer (``Retrieved from "https://…"``, ``Categories :``).

Nothing in the middle of a piece is touched, and a line that is not boilerplate stops the trim at that edge. The
result is always an exact slice ``body[new_start:new_end]`` inside ``[start, end]``, so Evidence-ID hashing, layer-1
exact-slice checks and authenticity are unchanged in kind (the ID is recomputed from the new offsets). A piece whose
whole text is boilerplate returns ``None`` (dropped). A piece with nothing to trim is returned unchanged, so short
or clean pieces are never dropped.
"""

from __future__ import annotations

import re
from typing import Any

VERSION = "citation-hygiene-1"
MIN_WORDS = 3            # a trimmed remainder with fewer real words than this is boilerplate-only -> dropped
MARKUP_DENSITY = 0.06    # share of {}[]|" characters in a leading run before it counts as raw markup
_MARKUP_CHARS = set('{}[]|"')
_MARKUP_SIGNAL = re.compile(r'"wt"\s*:|\{\{|\}\}|\[\[|\]\]|"i"\s*:\s*\d')
_ATTR_END = re.compile(r"'>")
_PROSE_SENTENCE = re.compile(r"[A-Z][^{}\[\]|\"<>\n]{80,}?[.!?](?:\s|$)")
_WORDS = re.compile(r"[^\W\d_]{2,}")

_NAV_LINES = {
    "skip to content", "skip to main content", "skip to navigation", "skip to footer", "toggle mobile menu",
    "toggle navigation", "menu", "main menu", "open menu", "close menu", "search", "advertisement", "advertising",
    "sponsored content", "share", "share this", "subscribe", "sign in", "log in", "login", "register", "accept",
    "accept all", "deny", "reject all", "manage consent", "manage services", "view preferences", "save preferences",
    "manage preferences", "cookie settings", "cookies", "read more about these purposes", "{title}", "back to top",
    "print", "email", "facebook", "twitter", "linkedin", "whatsapp", "close", "loading...", "jump to content",
}
_NAV_LINE_PATTERNS = (
    re.compile(r"^navigate to:", re.I),
    re.compile(r"^manage \{?\w+\}? vendors$", re.I),
    re.compile(r"^(?:copyright\s*:?\s*)?©.{0,160}$", re.I),
    re.compile(r"^all rights reserved\.?$", re.I),
    re.compile(r"^https?://\S+$"),
    re.compile(r"^prefer \w+ on google$", re.I),
    re.compile(r"^image:\s*\S.{0,40}$", re.I),
)
# Leading / trailing inline tokens on a line that also carries text (DW, ESPN layouts).
_LEAD_TOKENS = re.compile(
    r"^(?:\s*(?:https?://\S+|Skip to (?:main )?content|Skip to navigation|Prefer \w+ on Google|Advertisement))+\s*")
_TAIL_TOKENS = re.compile(r"\s*(?:Copyright\s*:?\s*)?©[^\n]{0,160}$")

# A "↑" line is a reference only when it looks like a citation (a quoted title followed by " ." or " (", a "(date)."
# author block, or a Retrieved / Archived / ISSN / ISBN / doi marker). A "↑" explanatory NOTE written as prose ("↑ The Premier League
# gained an additional Champions League place …") carries facts and is kept.
_CITATION_SHAPE = re.compile(r'"\s*[.(]|\(\s*(?:\d{1,2}\s+)?(?:[A-Z][a-z]+\s+)?(?:\d{1,2},\s+)?\d{4}\s*\)\s*\.|Retrieved\s|Archived\s|ISSN|ISBN|doi:')
_REF_LINE = (
    re.compile(r"^\s*[↑^]$"),
    re.compile(r'^\s*\d+(?:\s+\d+)*\s+"'),
    # numbered author citation: "1 2 Loffhagen, Emma (8 October 2025). …"
    re.compile(r"^\s*\d+(?:\s+\d+)*\s+[A-Z][^\n\",;]{0,40},\s[^\n\"]{0,80}?\((?:\d{1,2}\s+)?(?:[A-Z][a-z]+\s+)?(?:\d{1,2},\s+)?\d{4}\)\.\s"),
    re.compile(r"Retrieved\s+(?:\w+\s+\d{1,2},\s+\d{4}|\d{1,2}\s+\w+\s+\d{4}|\d{4}-\d{2}-\d{2})"),
    re.compile(r"Archived(?:\s+\(PDF\))?\s+from the original"),
    re.compile(r'^\s*Retrieved from\s+"?\s*https?://'),
    re.compile(r"^\s*(?:Hidden\s+)?Categories\s*:"),
)


def _is_nav_line(line: str) -> bool:
    text = " ".join(line.split()).strip()
    if not text:
        return True
    return text.lower() in _NAV_LINES or any(p.search(text) for p in _NAV_LINE_PATTERNS)


def _is_menu_word_line(line: str) -> bool:
    """A short heading-like menu item: <= 4 words, no digit, no sentence punctuation."""
    text = " ".join(line.split()).strip()
    return bool(text) and len(text.split()) <= 4 and not any(c.isdigit() for c in text) and not text.endswith((".", "!", "?", ":"))


def _is_ref_line(line: str) -> bool:
    if re.match(r"^\s*[↑^]\s", line):
        return bool(_CITATION_SHAPE.search(line))
    return any(p.search(line) for p in _REF_LINE)


def _is_markup_segment(segment: str) -> bool:
    if not _MARKUP_SIGNAL.search(segment) or _PROSE_SENTENCE.search(segment):
        return False
    return sum(1 for c in segment if c in _MARKUP_CHARS) / max(1, len(segment)) >= MARKUP_DENSITY


def _leading_markup_end(text: str) -> int:
    """Offset just after the leading raw-markup run, or 0. The text is split at each ``'>``; consecutive segments
    from the start are removed only while EACH segment on its own is markup (signal, density, no prose sentence),
    so rendered text between two markup runs (an image caption, an infobox row) stops the trim and is kept."""
    best = 0
    for match in _ATTR_END.finditer(text):
        if not _is_markup_segment(text[best: match.end()]):
            break
        best = match.end()
    return best


def _lines(text: str) -> list[tuple[int, int]]:
    """(start, end) of each line, end excluding the newline."""
    out, pos = [], 0
    for part in text.split("\n"):
        out.append((pos, pos + len(part)))
        pos += len(part) + 1
    return out


def _trim_text(text: str) -> tuple[int, int, list[str]]:
    """(lo, hi, reasons) inside ``text``; lo == hi means nothing is left."""
    lo, hi, reasons = 0, len(text), []
    cut = _leading_markup_end(text)
    if cut:
        lo, reasons = cut, ["leading_markup"]
    # leading lines
    nav_run = False
    for s, e in _lines(text):
        if e <= lo:
            continue
        s = max(s, lo)
        line = text[s:e]
        if not line.strip():
            lo = min(e + 1, hi)
            continue
        if _is_nav_line(line):
            nav_run, lo = True, min(e + 1, hi)
            reasons.append("leading_navigation")
        elif nav_run and _is_menu_word_line(line):
            lo = min(e + 1, hi)
        elif _is_ref_line(line):
            lo = min(e + 1, hi)
            reasons.append("leading_reference_list")
        else:
            m = _LEAD_TOKENS.match(line)
            if m and m.end() > 0 and m.end() < len(line):
                lo = s + m.end()
                reasons.append("leading_navigation")
            break
    # trailing lines
    for s, e in reversed(_lines(text)):
        if s >= hi or e <= lo:
            if e <= lo:
                break
            continue
        e = min(e, hi)
        s = max(s, lo)
        line = text[s:e]
        if not line.strip() or _is_nav_line(line):
            hi = s
            if line.strip():
                reasons.append("trailing_navigation")
        elif _is_ref_line(line):
            hi = s
            reasons.append("trailing_reference_list")
        else:
            m = _TAIL_TOKENS.search(line)
            if m and m.start() > 0:
                hi = s + m.start()
                reasons.append("trailing_navigation")
            break
    if hi < lo:
        hi = lo
    return lo, hi, list(dict.fromkeys(reasons))


def trim(body: str, start: int, end: int) -> dict[str, Any]:
    """Full result: ``{start, end, action: kept|trimmed|dropped, reasons, chars_removed}`` (offsets into ``body``)."""
    if not (isinstance(start, int) and isinstance(end, int) and 0 <= start <= end <= len(body)):
        raise ValueError("trim needs 0 <= start <= end <= len(body)")
    text = body[start:end]
    lo, hi, reasons = _trim_text(text)
    if (lo, hi) == (0, len(text)) or not reasons:  # whitespace alone is never trimmed (offsets and ID stay put)
        return {"start": start, "end": end, "action": "kept", "reasons": [], "chars_removed": 0}
    rest = text[lo:hi]
    # whitespace only at the new edges
    lo += len(rest) - len(rest.lstrip())
    hi -= len(rest) - len(rest.rstrip())
    if hi <= lo or len(_WORDS.findall(text[lo:hi])) < MIN_WORDS:
        return {"start": None, "end": None, "action": "dropped", "reasons": reasons or ["boilerplate_only"],
                "chars_removed": len(text)}
    return {"start": start + lo, "end": start + hi, "action": "trimmed", "reasons": reasons,
            "chars_removed": len(text) - (hi - lo)}


def trim_bounds(body: str, start: int, end: int) -> tuple[int, int] | None:
    """New ``(start, end)`` with ``body[start:end]`` an exact slice inside the old bounds, or None if all boilerplate."""
    out = trim(body, start, end)
    return None if out["action"] == "dropped" else (out["start"], out["end"])


def is_boilerplate(text: str) -> bool:
    """True when every line of ``text`` is navigation / consent / reference-list / raw-markup boilerplate."""
    return trim(text, 0, len(text))["action"] == "dropped"
