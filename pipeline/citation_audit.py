"""Citation audit. Layer 2: does the cited text bear on the claim and fit the verdict?
Layer 1 re-audit (``layer1``, bottom of this file): was every cited span really read in this run?

Layer 1 (``judge_evidence.validate_refs`` / ``search_evidence._bind_citations``)
proves that every quote is an exact slice of a page that was actually read.
It says nothing about whether that slice has anything to do with the claim.
Layer 2 is a deterministic, stdlib-only cross-check of that second question.

It is **not** an entailment model. It compares lexical *anchors*:

* numbers   every number in the claim (dates, counts, percentages; ``40%`` ==
            ``0.40``, ``1.2 million`` == ``1,200,000``, ``three`` == ``3``)
* names     capitalised tokens of the claim (people, places, organisations,
            months, products)
* content   the remaining content words (crude plural/suffix folding)

Rules (version ``citation-audit-l2-1``; thresholds fixed before evaluation, see
docs/evaluation.md §3A.8):

* per reference  ``bears_on`` = shares a claim name (or the claim has none) and
                 covers >= ``BEARS_ON_CONTENT`` of the claim's content words or
                 at least one claim number.
* ``supported``  over all cited text together: every claim number appears, at
                 least ``SUPPORTED_NAMES`` of the claim's names appear, content
                 coverage >= ``SUPPORTED_CONTENT``, and some reference bears on
                 the claim.
* ``refuted`` / ``disputed`` (``conflicting_evidence``)  some reference bears on
                 the claim and at least ``REFUTED_NAMES`` of its names appear: a
                 refutation has to be about the same subject. A changed number
                 or name is expected and is not flagged.
* anything else (insufficient evidence, no verdict)  ``not_applicable``.

What it cannot do: tell a quote that *states* the claim from one that merely
repeats its words in a different relation, catch negation or a reversed
comparison, accept a paraphrase that shares no words, or convert units
(miles vs kilometres). A flag means "the cited text does not visibly carry the
claim's anchors"; it is a reason to downgrade or re-check, never a verdict.

The audit never edits a quote, never adds evidence and never chooses a label.
``verdicts.assess`` decides what a flag does (rule R10), according to the mode
(an unknown value falls back to the default):

* ``off``      not computed; the card says entailment was not checked
* ``flag``     (default) computed and shown on the card; the label is unchanged
* ``enforce``  a flagged supported / refuted / disputed label is downgraded to
               ``insufficient_evidence`` (``citation_entailment_flagged``)

Mode comes from ``FACTTHREAD_CITATION_AUDIT_L2``; callers pass it explicitly so
``assess`` stays pure.
"""

from __future__ import annotations

import os
import re
import unicodedata
from typing import Any, Iterable, Mapping

AUDIT_VERSION = "citation-audit-l2-1"
METHOD = "lexical anchors: numbers, names, content words (stdlib; no model)"
MODES = ("off", "flag", "enforce")
ENV = "FACTTHREAD_CITATION_AUDIT_L2"
DEFAULT_MODE = "flag"  # display-only since 2026-11-27; enforce stays opt-in

BEARS_ON_CONTENT = 0.25
SUPPORTED_NAMES = 2 / 3
SUPPORTED_CONTENT = 0.4
REFUTED_NAMES = 0.5
ASSERTING = {"supported": "supported", "refuted": "refuted", "disputed": "disputed", "conflicting_evidence": "disputed"}

_STOP = frozenset(
    """a about above after again against all also although am among an and any are as at be because been before
    being below between both but by can could did do does doing down during each either else ever every few for
    from further had has have having he her here hers him his how however i if in into is it its itself just
    least less like made make many may me might more most much must my near neither no nor of off on once one only
    or other our ours out over own per same she should since so some such than that the their theirs them then
    there these they this those through to too under until up upon us very via was we were what when where which
    while who whom whose why will with within without would yet you your according said says say stated states
    reported report reports""".split()
)
_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "dozen": 12,
}
_SCALE = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12, "k": 1e3, "m": 1e6, "bn": 1e9}
_NUM = re.compile(
    r"(?<![\w.])(\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:\s*(%|percent\b|per\s+cent\b))?"
    r"(?:\s*(thousand|million|billion|trillion|bn)\b)?(?:st|nd|rd|th)?",
    re.IGNORECASE,
)
_WORD = re.compile(r"[^\W_]+(?:['\u2019][^\W_]+)?")
_CAP = re.compile(r"[^\W\d_]")


def mode_from_env(env: Mapping[str, str] | None = None) -> str:
    value = str((os.environ if env is None else env).get(ENV) or DEFAULT_MODE).strip().lower()
    return value if value in MODES else DEFAULT_MODE


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _stem(token: str) -> str:
    token = token.lower().replace("\u2019", "'")
    if token.endswith("'s"):
        token = token[:-2]
    for suffix in ("ing", "ed", "es", "s"):
        if len(token) > len(suffix) + 3 and token.endswith(suffix) and not token.endswith("ss"):
            return token[: -len(suffix)]
    return token


def numbers(text: str) -> list[dict[str, Any]]:
    """Number mentions with every value they may stand for (40% -> {40, 0.4})."""
    out: list[dict[str, Any]] = []
    for match in _NUM.finditer(text):
        raw, percent, scale = match.group(1), match.group(2), match.group(3)
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        values = {value}
        if percent:
            values.add(value / 100)
        elif value < 1:
            values.add(value * 100)
        if scale:
            values.add(value * _SCALE[scale.lower()])
        out.append({"text": match.group(0).strip(), "values": values})
    for match in _WORD.finditer(text):
        word = match.group(0).lower()
        if word in _NUMBER_WORDS:
            out.append({"text": word, "values": {float(_NUMBER_WORDS[word])}})
    return out


def _value_set(text: str) -> set[float]:
    values: set[float] = set()
    for item in numbers(text):
        values |= item["values"]
    return values


def _numeric_mentions(text: str) -> list[dict[str, Any]]:
    """Claim numbers that must be matched. Number words like "one" are too common to require."""
    return [item for item in numbers(text) if any(ch.isdigit() for ch in item["text"])]


def names(text: str) -> list[str]:
    """Distinct folded name tokens: capitalised words, acronyms, mixed-case product names."""
    out: list[str] = []
    for match in _WORD.finditer(_fold(text)):
        word = match.group(0)
        letters = _CAP.findall(word)
        if not letters or not letters[0].isupper():
            continue
        stem = _stem(word)
        if stem in _STOP or stem in _NUMBER_WORDS or len(stem) < 2:
            continue
        if stem not in out:
            out.append(stem)
    return out


def content_words(text: str) -> list[str]:
    out: list[str] = []
    for match in _WORD.finditer(_fold(text)):
        word = match.group(0)
        if any(ch.isdigit() for ch in word):
            continue
        stem = _stem(word)
        if len(stem) < 3 or stem in _STOP or stem in _NUMBER_WORDS:
            continue
        if stem not in out:
            out.append(stem)
    return out


def _stems(text: str) -> set[str]:
    return {_stem(m.group(0)) for m in _WORD.finditer(_fold(text))}


def _share(wanted: Iterable[str], have: set[str]) -> tuple[float | None, list[str]]:
    wanted = list(wanted)
    if not wanted:
        return None, []
    missing = [item for item in wanted if item not in have]
    return (len(wanted) - len(missing)) / len(wanted), missing


def _matches(mention: dict[str, Any], values: set[float]) -> bool:
    return any(abs(a - b) <= 1e-9 * max(1.0, abs(a)) for a in mention["values"] for b in values)


def _ref_check(claim: str, quote: str) -> dict[str, Any]:
    have = _stems(quote)
    claim_names = names(claim)
    name_share, _ = _share(claim_names, have)
    content_share, _ = _share(content_words(claim), have)
    values = _value_set(quote)
    number_hits = sum(1 for m in _numeric_mentions(claim) if _matches(m, values))
    shares_name = not claim_names or (name_share or 0) > 0
    bears_on = shares_name and ((content_share or 0) >= BEARS_ON_CONTENT or number_hits > 0)
    return {
        "bears_on": bool(bears_on),
        "name_share": None if name_share is None else round(name_share, 3),
        "content_share": None if content_share is None else round(content_share, 3),
        "number_hits": number_hits,
    }


def audit(claim: str, verdict: str | None, refs: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Pure: the same claim, verdict and references always give the same result. Quotes are only read."""
    kind = ASSERTING.get(str(verdict or ""))
    base: dict[str, Any] = {"version": AUDIT_VERSION, "method": METHOD, "verdict_checked": verdict, "reasons": [],
                            "missing_numbers": [], "missing_names": [], "per_ref": []}
    quotes = [(ref.get("source_id"), str(ref.get("quote") or "")) for ref in refs or [] if str(ref.get("quote") or "").strip()]
    if kind is None:
        return {**base, "status": "not_applicable", "note": "Only supported / refuted / disputed verdicts assert something to check."}
    if not quotes:
        return {**base, "status": "flagged", "reasons": ["no_cited_text"]}
    claim = str(claim or "")
    per_ref = [{"source_id": sid, **_ref_check(claim, quote)} for sid, quote in quotes]
    joined = "\n".join(quote for _, quote in quotes)
    have = _stems(joined)
    name_share, missing_names = _share(names(claim), have)
    content_share, _ = _share(content_words(claim), have)
    values = _value_set(joined)
    missing_numbers = [m["text"] for m in _numeric_mentions(claim) if not _matches(m, values)]
    reasons: list[str] = []
    if not any(item["bears_on"] for item in per_ref):
        reasons.append("unrelated_citation")
    if kind == "supported":
        if missing_numbers:
            reasons.append("number_not_in_citation")
        if name_share is not None and name_share < SUPPORTED_NAMES:
            reasons.append("names_not_in_citation")
        if content_share is not None and content_share < SUPPORTED_CONTENT:
            reasons.append("low_content_overlap")
    elif name_share is not None and name_share < REFUTED_NAMES:
        reasons.append("names_not_in_citation")
    return {
        **base,
        "status": "flagged" if reasons else "passed",
        "reasons": reasons,
        "missing_numbers": missing_numbers if kind == "supported" else [],
        "missing_names": missing_names,
        "name_share": None if name_share is None else round(name_share, 3),
        "content_share": None if content_share is None else round(content_share, 3),
        "per_ref": per_ref,
    }


def for_record(record: dict[str, Any], candidate: dict[str, Any] | None = None) -> dict[str, Any]:
    claim = (candidate or {}).get("normalized_claim") or record.get("normalized_claim") or record.get("claim") or ""
    return audit(str(claim), record.get("verdict"), list(record.get("evidence_refs") or []))


# ---------------------------------------------------------------- layer 1 re-audit

L1_VERSION = "citation-audit-l1-2"
READ_OK = {"ok", "truncated"}
ASSERTING_LABELS = frozenset({"supported", "refuted", "conflicting_evidence", "partially_supported", "misleading", "outdated"})


def url_key(url: Any) -> str:
    """Host without www + path without trailing slash (same key as search_evidence._url_key)."""
    from urllib.parse import urlsplit

    parsed = urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower().removeprefix("www.")
    return f"{host}{parsed.path.rstrip('/') or '/'}" if host else ""


def _exact(body: str, quote: Any, start: Any, end: Any) -> bool:
    return (
        isinstance(body, str) and isinstance(quote, str) and isinstance(start, int) and isinstance(end, int)
        and not isinstance(start, bool) and 0 <= start <= end <= len(body) and body[start:end] == quote
    )


def layer1(record: dict[str, Any], bodies: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Independent re-audit of a finished record's citations, for every verdict type.

    Checks, per cited reference: the source id belongs to this run; the cited URL is that
    source's URL; that URL was actually read in this run (a fetch with status ok/truncated);
    the quote is a non-empty exact slice at its offsets -- of the page text when ``bodies``
    (content_sha256 -> body, hash-verified by the caller) has it, otherwise of a passage stored
    in the record for that source. Nothing is repaired: a failure is reported, and
    ``verdicts.assess`` applies R2. Records with no fetch log (evidence-given packets, saved
    before fetch logging) are ``not_run`` and keep their stored ``citation_passed``.
    """
    base: dict[str, Any] = {"version": L1_VERSION, "failures": [], "refs_checked": 0, "text_checked": 0}
    if (record.get("judge_status") or "") != "completed":
        return {**base, "status": "not_run", "note": "judgement not completed"}
    fetches = [f for f in record.get("fetches") or [] if isinstance(f, dict)]
    if not fetches:
        return {**base, "status": "not_run", "note": "no fetch log in this record"}
    refs = [r for r in record.get("evidence_refs") or [] if isinstance(r, dict)]
    verdict = str(record.get("verdict") or "")
    if not refs:
        if verdict in ASSERTING_LABELS:
            return {**base, "status": "failed", "failures": [{"ref": None, "code": "no_citation"}]}
        return {**base, "status": "passed", "note": "nothing cited"}
    read_ok = {}
    for f in fetches:
        if f.get("fetch_status") in READ_OK:
            for u in (f.get("final_url"), f.get("url")):
                if url_key(u):
                    read_ok[url_key(u)] = f
    source_url: dict[str, str] = {}
    for s in record.get("sources") or []:
        if s.get("source_id") and s.get("url"):
            source_url[str(s["source_id"])] = str(s["url"])
    stored: dict[str, list[dict[str, Any]]] = {}
    for p in [*(record.get("passages") or []), *[f.get("passage") for f in fetches if isinstance(f.get("passage"), dict)],
              *[p for f in fetches for p in (f.get("passages") or []) if isinstance(p, dict)]]:
        if isinstance(p, dict) and p.get("source_id"):
            stored.setdefault(str(p["source_id"]), []).append(p)
            if p.get("url"):
                source_url.setdefault(str(p["source_id"]), str(p["url"]))
    failures: list[dict[str, Any]] = []
    text_checked = 0
    for i, ref in enumerate(refs):
        sid = str(ref.get("source_id") or "")
        quote, start, end = ref.get("quote"), ref.get("start"), ref.get("end")
        if sid not in source_url:
            failures.append({"ref": i, "code": "unknown_source", "source_id": sid or None})
            continue
        cited = ref.get("url")
        if cited and url_key(cited) != url_key(source_url[sid]):
            failures.append({"ref": i, "code": "url_mismatch", "source_id": sid})
            continue
        fetch = read_ok.get(url_key(cited or source_url[sid]))
        if fetch is None:
            failures.append({"ref": i, "code": "url_not_fetched", "source_id": sid})
            continue
        if not isinstance(quote, str) or not quote.strip() or not isinstance(start, int) or not isinstance(end, int) or end - start != len(quote):
            failures.append({"ref": i, "code": "bad_offsets", "source_id": sid})
            continue
        body = (bodies or {}).get(str(fetch.get("content_sha256") or ""))
        if body is not None:
            ok = _exact(body, quote, start, end)
            code = "quote_not_in_page"
        else:
            ok = any(
                isinstance(p.get("start"), int) and _exact(str(p.get("quote") or ""), quote, start - p["start"], end - p["start"])
                for p in stored.get(sid, [])
            )
            code = "quote_not_in_stored_passage"
        if not ok:
            failures.append({"ref": i, "code": code, "source_id": sid})
            continue
        text_checked += 1
    return {**base, "status": "failed" if failures else "passed", "failures": failures,
            "refs_checked": len(refs), "text_checked": text_checked}


def page_bodies(record: dict[str, Any], cache_dir: Any = None) -> dict[str, str]:
    """content_sha256 -> body for this record's fetches, from the local page cache; a cached
    page whose hash no longer matches the fetch log is ignored (never trusted)."""
    import hashlib
    import json
    from pathlib import Path

    if cache_dir:
        folder = Path(cache_dir)
    else:   # the configured default page cache (FACTTHREAD_PAGE_CACHE_DIR), else the repository dev cache
        raw = os.environ.get("FACTTHREAD_PAGE_CACHE_DIR", "").strip()
        folder = Path(raw).expanduser() if raw else Path(__file__).resolve().parents[1] / "data" / "dev" / "url" / "cache"
    out: dict[str, str] = {}
    for f in record.get("fetches") or []:
        sha = f.get("content_sha256")
        if not sha or f.get("fetch_status") not in READ_OK:
            continue
        for u in {f.get("url"), f.get("final_url")} - {None}:
            path = folder / "pages" / f"{hashlib.sha256(str(u).encode('utf-8')).hexdigest()}.json"
            try:
                page = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            body = page.get("body")
            if isinstance(body, str) and hashlib.sha256(body.encode("utf-8")).hexdigest() == sha:
                out[sha] = body
                break
    return out
