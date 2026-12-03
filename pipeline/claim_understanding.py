"""Structured Claim Understanding V1 (experimental, behind ``FACTTHREAD_CLAIM_UNDERSTANDING``, default off).

Turns an extracted candidate (or a claim the user typed) into a grounded, typed representation:
exact source spans, atomic subclaims, entities/relations, temporal scope, quantities, quantifiers and
comparisons, negation, modality, analogy, attribution, context dependencies, logical structure, a
grounding status, fidelity warnings and a decomposition status. See docs/CLAIM_UNDERSTANDING_V1.md.

Split of work (method selection in the doc):

* deterministic code (this module) owns schema validation, span validation, claim identity,
  deduplication, provenance, cue detection, fidelity checks and logical aggregation;
* semantic understanding (decomposition, entity/relation typing, antecedent choice) comes from ONE
  optional model response in ``SEMANTIC_SCHEMA`` shape. This module never calls a model. The response
  can be synthetic, recorded, or (later) a block of the extraction reply itself, so extraction and
  understanding can share one request. Every semantic statement is validated against the source; what
  cannot be grounded is rejected or reported, never kept as fact.

Fields that cannot be established stay ``"unknown"``. Grounding status and fidelity warnings describe how
faithfully a claim represents its source; they are NOT fact-check verdicts. ``aggregate`` only maps
child verdicts to the existing labels in verdicts.py, and only for the logical forms where that is
valid. No verdict is produced or changed here.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Callable, Mapping

import extract_claims

VERSION = "claim-understanding-1"
SEMANTIC_SCHEMA = "claim-understanding-semantic-1"
ENV = "FACTTHREAD_CLAIM_UNDERSTANDING"
UNKNOWN = "unknown"
_ON = {"on", "1", "true", "yes"}

GROUNDING = ("directly_grounded", "context_resolved", "requires_context", "unsupported_normalization",
             "meaning_changing_normalization")
DECOMPOSITION = ("atomic", "decomposed_complete", "decomposed_incomplete", "possible_compound_not_decomposed",
                 "decomposition_rejected")
OPERATORS = ("atomic", "and", "or", "if", "because", "compare", UNKNOWN)
ROLES = ("whole", "conjunct", "disjunct", "condition", "consequent", "cause", "effect", "comparison", UNKNOWN)
ASSERTION_KINDS = ("factual", "normative", "opinion", "prediction", "intention", "definition", UNKNOWN)
# Severity decides the grounding status; it never decides truth.
_MEANING = "meaning_change"
_UNSUPPORTED = "unsupported"
_CONTEXT = "context"
_OMISSION = "omission"
_REVIEW = "review"


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return str((os.environ if env is None else env).get(ENV) or "off").strip().lower() in _ON


# Experimental same-call semantic generation (Article/PDF extraction only). Effective only when BOTH flags are on;
# then the extraction request uses the experimental prompt version and may carry a "claim_understanding" block.
SEMANTIC_ENV = "FACTTHREAD_CLAIM_UNDERSTANDING_SEMANTIC"


def semantic_generation_enabled(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return enabled(source) and str(source.get(SEMANTIC_ENV) or "off").strip().lower() in _ON


# Size limits of one semantic block (all attempts of one article together). A block over a limit is not
# truncated or partly used: it is set aside whole (status "oversized"); an entry over a per-entry limit is rejected.
SEMANTIC_LIMITS = {"max_chars": 16_000, "max_claims": 12, "max_subclaims": 4, "max_subclaim_chars": 300,
                   "max_context": 2, "max_entities": 6, "max_relations": 4}
# Statuses of the semantic response as a whole (result["semantic_response"]["status"]).
SEMANTIC_STATUSES = ("not_requested", "absent", "truncated", "malformed", "oversized", "rejected", "partial", "validated")
# Statuses of the understanding result as a whole. "failed" never carries claims, so it cannot look successful.
RESULT_STATUSES = ("ok", "partial", "failed")
# Fields a model may report about its own output. They are kept for comparison only and never used.
_SELF_REPORT_KEYS = frozenset({"grounding_status", "fidelity", "fidelity_status", "fidelity_warnings", "verified",
                               "independently_verifiable", "decomposition_status", "confidence", "status", "complete",
                               "is_grounded", "faithful"})
# What each field_provenance value means (deliverable: deterministic vs model-generated).
FIELD_ORIGINS = {
    "deterministic": "computed by code from the source text; reproducible",
    "deterministic_mentions_untyped": "capitalised mentions found by code; no entity type",
    "deterministic_cues_only": "logical cue words found by code; no structure asserted",
    "extraction": "model-generated in the extraction reply; its quote was checked as an exact source slice, "
                  "its wording was not verified (fidelity_warnings compare it to the quote)",
    "semantic_validated": "model-generated in the semantic block; its quotes, context spans and entities passed "
                          "the deterministic grounding checks; its meaning is NOT independently verified",
    "model_self_report": "the model's own statement about its output; kept for comparison, never used",
    UNKNOWN: "not established",
}


# --------------------------------------------------------------------------- lexical cues (general English only)
_WORD = re.compile(r"[A-Za-z0-9]+(?:[’'][A-Za-z]+)?")
_STOP = extract_claims._EN_STOP | frozenset(
    "also about after again all am any because before both but can could did do does doing during each few further "
    "here how just more most nor not now off once only other out over own same so some such than then there through "
    "too under until up very would should may might must shall s t".split())
_NEGATION = re.compile(r"\b(?:not|no|never|none|neither|nor|cannot|without)\b|n['’]t\b", re.IGNORECASE)
_MODAL = {
    "normative": re.compile(r"\b(?:must|should|ought to|need(?:s)? to|has to|have to|is required to|are required to)\b", re.I),
    "possibility": re.compile(r"\b(?:may|might|could|can|possibly|potentially)\b", re.I),
    "prediction": re.compile(r"\b(?:will|is expected to|are expected to|is projected to|forecast(?:s)? to|is set to)\b", re.I),
    "hedged": re.compile(r"\b(?:reportedly|allegedly|apparently|appears? to|seems? to|suggests?|likely|unlikely|"
                         r"probably|perhaps|believed to|thought to)\b", re.I),
}
_ANALOGY = re.compile(r"\b(?:like (?:having|being|getting|putting)|as if|as though|akin to|equivalent to|the equivalent of|"
                      r"comparable to|analogous to|the same as having)\b", re.I)
_ATTRIBUTION = [
    re.compile(r"\baccording to (?P<speaker>[^,.;:]+)", re.I),
    re.compile(r"(?P<speaker>\b[A-Z][\w.&-]*(?:\s+[A-Z][\w.&-]*)*)\s+(?:said|says|stated|states|reported|reports|"
               r"announced|announces|claimed|claims|estimated|estimates|wrote|told)\b"),
    re.compile(r"\b(?:said|says|stated|reported|announced|claimed|wrote)\s+(?P<speaker>[A-Z][\w.&-]*(?:\s+[A-Z][\w.&-]*)*)"),
]
_QUANTIFIER = re.compile(r"\b(?:only|all|every|each|none|no one|nobody|some|most|many|few|several|any|both|"
                         r"(?:hundreds|thousands|millions|billions|dozens) of)\b", re.I)
_SUPERLATIVE = re.compile(r"\b(?:most|least|largest|smallest|biggest|highest|lowest|fastest|slowest|longest|shortest|"
                          r"oldest|newest|best|worst|first|last|earliest|latest|greatest|farthest|furthest)\b", re.I)
_COMPARATIVE = re.compile(r"\b(?:more|less|fewer|greater|higher|lower|larger|smaller|bigger|slower|faster|older|newer|"
                          r"earlier|later|longer|shorter|farther|further|cheaper|better|worse)\b(?!\s+than\s+\d)", re.I)
_THAN = re.compile(r"\b(?:than|compared (?:with|to)|relative to|versus|vs\.?)\s+(?P<baseline>[^,.;:]+)", re.I)
_CONDITIONAL = re.compile(r"\b(?:if|unless|provided that|only if|in case)\b", re.I)
_CAUSAL = re.compile(r"\b(?:because|due to|as a result(?: of)?|caused|causes|cause|led to|leads to|results? in|resulted in|"
                     r"therefore|thus|so that|thanks to)\b", re.I)
_AMBIG_CONNECTIVE = re.compile(r"\b(?:since|when|as)\b", re.I)   # temporal or causal/conditional: never decided here
_DISJUNCTION = re.compile(r"\b(?:or|either)\b", re.I)
_ING_PREPOSITIONS = frozenset("during including according regarding concerning following excluding notwithstanding "
                               "pending considering involving".split())
_IRREGULAR_PAST = frozenset("became began made took went came gave won lost rose fell grew saw found held led left met paid "
                            "ran sent set sold spent stood told wrote built brought bought caught fought taught thought kept "
                            "got hit cut put shut".split())
_AUX = frozenset("is are was were be been being has have had does do did can could will would may might must shall "
                 "should".split())
_PRONOUN = re.compile(r"\b(?:it|its|they|their|them|he|him|his|she|her)\b", re.I)
_DEMONSTRATIVE = re.compile(r"\b(?:this|these|those|such)\s+[a-z]\w+", re.I)
_DEFINITE_REF = re.compile(r"\b(?:the|its|their) (?:spacecraft|company|agency|telescope|mission|government|organization|"
                           r"organisation|study|report|program|programme|country|city|team|group|firm|project|twin|"
                           r"device|product|system|model|plan|law|bill|policy)\b", re.I)
_DEICTIC_TIME = re.compile(r"\b(?:now|currently|today|(?:this|last|next) (?:year|month|week|winter|summer|spring|autumn|fall|"
                           r"season|quarter|decade)|recently|at the time|so far|to date)\b", re.I)
_CALENDAR_WORDS = frozenset("jan january feb february mar march apr april may jun june jul july aug august sep sept "
                            "september oct october nov november dec december monday tuesday wednesday thursday friday "
                            "saturday sunday".split())
_MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|"
          r"Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?")
_DATE = re.compile(rf"\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b|\b{_MONTH}\s+(?:of\s+)?\d{{4}}\b|"
                   r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b")
_YEAR = re.compile(r"\b(?:1[5-9]\d\d|20\d\d)s?\b")
_RANGE_TIME = re.compile(r"\b(?:between|from)\s+(?:1[5-9]\d\d|20\d\d)\s+(?:and|to)\s+(?:1[5-9]\d\d|20\d\d)\b|"
                         r"\b(?:since|until|by|before|after)\s+(?:1[5-9]\d\d|20\d\d)\b", re.I)
_SCALE = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
_WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10, "eleven": 11, "twelve": 12, "half": 0.5, "dozen": 12}
_UNITS = frozenset(
    "miles mile kilometers kilometres kilometer kilometre km meters metres meter metre m feet foot ft inches inch "
    "years year months month weeks week days day hours hour minutes minute seconds second percent % people persons "
    "countries states layers layer light-day light-days light-year light-years degrees tons tonnes kg kilograms "
    "pounds dollars euros usd eur litres liters gallons hectares acres buses trees visitors rooms reserves times galaxies stars planets astronomers users employees members".split())
_QTY = re.compile(
    r"(?P<qual>\b(?:more than|over|about|approximately|around|nearly|almost|at least|at most|up to|less than|under|"
    r"roughly|some)\s+)?(?P<cur>[$€£])?(?P<num>\d[\d,]*(?:\.\d+)?)(?P<ord>st|nd|rd|th)?(?P<plus>\+)?"
    r"(?:\s*(?P<scale>thousand|million|billion|trillion)\b)?(?:(?:-|\s+)(?P<unit>%|[A-Za-z][A-Za-z-]*))?", re.I)
_QTY_WORD = re.compile(r"\b(?P<num>one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|half|dozen)"
                       r"(?:-|\s+)(?P<unit>[a-z][a-z-]*)\b", re.I)
_QUAL_CANON = {"more than": "more_than", "over": "more_than", "+": "more_than", "at least": "at_least", "about": "about",
               "approximately": "about", "around": "about", "roughly": "about", "some": "about", "nearly": "less_than",
               "almost": "less_than", "less than": "less_than", "under": "less_than", "up to": "at_most",
               "at most": "at_most"}
_ENTITY = re.compile(r"(?<![\w’'])(?:[A-Z][A-Za-z0-9’'.&-]*|\d+(?:\.\d+)?)(?:\s+(?:[A-Z][A-Za-z0-9’'.&-]*|\d+(?:\.\d+)?|of))*"
                     r"(?:\s+[A-Z][A-Za-z0-9’'.&-]*)?")
_SENTENCE_STARTERS = frozenset("the a an it its this these those they he she his her on in at for by as and but or if "
                               "when while after before since during thousands hundreds millions now to so then there "
                               "here what how why we our you your i".split())


def _stem(word: str) -> str:
    w = word.lower().replace("’", "'")
    if w.endswith("'s"):
        w = w[:-2]
    for suffix in ("ies", "ing", "ed", "es", "s", "ly"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 4:
            w = w[: -len(suffix)]
            break
    return w[:6]


def _content(text: str) -> list[str]:
    words = (re.sub(r"[’'](?:s|re|ve|ll|d|t)$", "", w, flags=re.I) for w in _WORD.findall(text or ""))
    return [w for w in words if w.lower() not in _STOP and not w.isdigit() and len(w) > 1]


def _finite(segment: str) -> bool:
    """A finite verb (auxiliary, modal, -ed form or common irregular past) in lower-case words of the segment."""
    for w in re.findall(r"\b[a-z][a-z’']*\b", segment or ""):
        if w in _AUX or w in _IRREGULAR_PAST or (w.endswith("ed") and len(w) > 4):
            return True
    return False


def clause_boundaries(text: str) -> list[dict[str, Any]]:
    """Places where the quote joins a second proposition (general English cues only)."""
    out = []
    for m in re.finditer(r";", text):
        out.append({"text": ";", "start": m.start(), "end": m.end(), "kind": "semicolon"})
    for m in re.finditer(r",\s+(and|but|while|whereas)\s+([^,;]*)", text, re.I):
        follow = m.group(2)
        if _finite(follow) or re.match(r"(?:it|they|he|she|this|these|we)\b", follow, re.I):
            out.append({"text": m.group(0)[:20], "start": m.start(), "end": m.start(2), "kind": "coordination"})
    for m in re.finditer(r",\s+(it|they|he|she)\s+\w+", text, re.I):
        if _finite(text[: m.start()]):
            out.append({"text": m.group(0), "start": m.start(), "end": m.end(), "kind": "comma_splice"})
    for m in re.finditer(r",\s+(which|who)\s+", text, re.I):
        if _finite(text[: m.start()]):
            out.append({"text": m.group(0), "start": m.start(), "end": m.end(), "kind": "nonrestrictive_relative"})
    for m in re.finditer(r",\s+([a-z]+ing)\s+", text):
        if m.group(1) not in _ING_PREPOSITIONS:
            out.append({"text": m.group(0), "start": m.start(), "end": m.end(), "kind": "participial"})
    for m in re.finditer(r"\(\s*[^)]*\d[^)]*\)", text):
        out.append({"text": m.group(0), "start": m.start(), "end": m.end(), "kind": "numeric_parenthetical"})
    for m in re.finditer(r"([a-z]{3,}),\s+(?:the|a|an)\s+[a-z]+\s+[a-z]+", text):
        out.append({"text": m.group(0), "start": m.start(), "end": m.end(), "kind": "appositive"})
    return sorted(out, key=lambda b: b["start"])


def _stems(text: str) -> set[str]:
    return {_stem(w) for w in _content(text)}


def _number_value(num: str, scale: str | None, ordinal: bool = False) -> float:
    value = float(num.replace(",", ""))
    return value * _SCALE.get((scale or "").lower(), 1.0)


def quantities(text: str) -> list[dict[str, Any]]:
    """Numbers with qualifier, scale and unit (unit 'unknown' when the following word is not a unit)."""
    out: list[dict[str, Any]] = []
    for m in _QTY.finditer(text or ""):
        if m.start("num") > 0 and (text[m.start("num") - 1].isalnum() or text[m.start("num") - 1] == "."):
            continue
        before = text[max(0, m.start("num") - 30): m.start("num")]
        named = re.search(r"\b([A-Z][A-Za-z]+|[A-Z]{2,})\s$", before)
        if named and named.group(1).lower() not in _CALENDAR_WORDS and not (m.group("scale") or m.group("qual")):
            continue       # part of a name ("Voyager 1", "CSF 2.0"), not a measured quantity
        unit = (m.group("unit") or "").lower()
        unit_known = unit if unit in _UNITS or unit.rstrip("s") in _UNITS else None
        qual = (m.group("qual") or "").strip().lower() or ("+" if m.group("plus") else "")
        end = m.end("unit") if unit_known else max(m.end("num"), m.end("plus") or 0, m.end("scale") or 0, m.end("ord") or 0)
        out.append({"text": text[m.start():end].strip(), "start": m.start(), "end": end,
                    "value": _number_value(m.group("num"), m.group("scale")),
                    "qualifier": _QUAL_CANON.get(qual, qual or None), "ordinal": bool(m.group("ord")),
                    "unit": (m.group("cur") or unit_known or UNKNOWN), "method": "deterministic"})
    for m in _QTY_WORD.finditer(text or ""):
        unit = m.group("unit").lower()
        if unit in _UNITS or unit.rstrip("s") in _UNITS:
            out.append({"text": m.group(0), "start": m.start(), "end": m.end(), "value": float(_WORDNUM[m.group("num").lower()]),
                        "qualifier": None, "ordinal": False, "unit": unit, "method": "deterministic"})
    return sorted(out, key=lambda q: q["start"])


def temporal_scope(text: str) -> dict[str, Any]:
    expressions = []
    taken: list[tuple[int, int]] = []
    for kind, pattern in (("range", _RANGE_TIME), ("date", _DATE), ("year", _YEAR), ("relative", _DEICTIC_TIME)):
        for m in pattern.finditer(text or ""):
            if any(a <= m.start() < b for a, b in taken):
                continue
            taken.append((m.start(), m.end()))
            expressions.append({"text": m.group(0), "start": m.start(), "end": m.end(), "kind": kind})
    for q in quantities(text):
        if q["unit"] in {"years", "year", "months", "month", "days", "day", "weeks", "week", "hours", "hour"}:
            expressions.append({"text": q["text"], "start": q["start"], "end": q["end"], "kind": "duration"})
    expressions.sort(key=lambda e: e["start"])
    kinds = {e["kind"] for e in expressions}
    if not expressions:
        status = UNKNOWN            # no explicit time: the scope is not established (not "timeless")
    elif kinds <= {"relative"}:
        status = "relative_unanchored"
    else:
        status = "explicit"
    return {"status": status, "expressions": expressions}


def _cues(pattern: re.Pattern[str], text: str) -> list[dict[str, Any]]:
    return [{"text": m.group(0), "start": m.start(), "end": m.end()} for m in pattern.finditer(text or "")]


def _embedded(text: str, start: int) -> bool:
    clause = re.split(r"[,;:.]", text[:start])[-1]
    return bool(re.search(r"\b(?:how|what|whether|where|why)\b", clause, re.I))


def modality(text: str) -> dict[str, Any]:
    """Main-clause modality; a modal inside an embedded wh-clause ("how X should be done") is not the claim's own."""
    found = {kind: [c for c in _cues(p, text) if not _embedded(text, c["start"])] for kind, p in _MODAL.items()}
    kinds = [k for k, v in found.items() if v]
    return {"kinds": kinds or ["assertive"], "cues": [dict(c, kind=k) for k, v in found.items() for c in v]}


def attribution(text: str) -> dict[str, Any]:
    for pattern in _ATTRIBUTION:
        m = pattern.search(text or "")
        if m and m.group("speaker").strip().lower() not in _SENTENCE_STARTERS:
            return {"status": "attributed", "speaker": m.group("speaker").strip(), "cue": m.group(0),
                    "start": m.start(), "end": m.end(), "method": "deterministic"}
    return {"status": "none_detected", "speaker": None, "cue": None}


def comparisons(text: str) -> list[dict[str, Any]]:
    out = []
    for m in _SUPERLATIVE.finditer(text or ""):
        out.append({"type": "superlative", "text": m.group(0), "start": m.start(), "end": m.end(), "scope": UNKNOWN})
    for m in _COMPARATIVE.finditer(text or ""):
        rest = text[m.end(): m.end() + 120]
        if re.match(r"\s+than\s+\d", rest) or re.match(r"\s*\d", rest):
            continue          # "more than 16 billion" is a numeric qualifier, not a comparison
        than = _THAN.search(text, m.start())
        baseline = than.group("baseline").strip() if than and than.start() - m.end() < 80 else UNKNOWN
        out.append({"type": "comparative", "text": m.group(0), "start": m.start(), "end": m.end(), "baseline": baseline})
    return sorted(out, key=lambda c: c["start"])


_LEXICON: dict[int, frozenset[str]] = {}


def name_lexicon(text: str) -> frozenset[str]:
    """Words the document capitalises in mid-sentence position: evidence that a sentence-initial word is a name."""
    key = hash(text)
    if key not in _LEXICON:
        names = set()
        for m in re.finditer(r"(?<=[a-z,;]\s)([A-Z][A-Za-z0-9-]+)", text or ""):
            names.add(m.group(1).lower())
        if len(_LEXICON) > 64:
            _LEXICON.clear()
        _LEXICON[key] = frozenset(names - _STOP)
    return _LEXICON[key]


def entity_mentions(text: str, lexicon: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    out = []
    for m in _ENTITY.finditer(text or ""):
        mention = m.group(0).strip()
        mention = re.sub(r"\s+of$", "", mention)
        words = mention.split()
        while words and words[0].lower() in _SENTENCE_STARTERS:
            words.pop(0)
        if not words or all(re.fullmatch(r"\d+(?:\.\d+)?", w) for w in words):
            continue
        while words and words[-1].lower().rstrip(".") in _CALENDAR_WORDS | {"of"}:
            words.pop()
        words = [w for w in words] if not words or words[0].lower().rstrip(".") not in _CALENDAR_WORDS else []
        if not words:
            continue
        mention = " ".join(words).rstrip(".")
        start = text.find(mention, m.start())
        sentence_initial = start == 0 or bool(re.search(r"(?:[.!?:]\s+|\n\s*|—\s*)$", text[:start]))
        if len(words) == 1 and sentence_initial and not re.search(r"[A-Z]{2,}|\d", mention) and \
                re.sub(r"[’']s$", "", mention).lower() not in lexicon:
            continue          # a capitalised first word of a sentence is not evidence of a name
        out.append({"text": mention, "start": start, "end": start + len(mention), "type": UNKNOWN, "method": "deterministic"})
    return out


def _internal_antecedent(text: str, dep: dict[str, Any], lexicon: frozenset[str] = frozenset(), prefix: str = "") -> bool:
    """The reference is settled inside the quote itself (a name or matching noun earlier in the same quote, or,
    for a subclaim, earlier in its parent claim's quote)."""
    before = prefix + " " + text[: dep["start"]] if prefix else text[: dep["start"]]
    if dep["kind"] == "demonstrative":
        noun = dep["text"].split()[-1]
        return _stem(noun) in _stems(before)
    word = dep["text"].lower()
    if word in {"it", "its"} and re.search(r"\b(?:[Tt]he|[Aa]n?)\s+[a-z]{3,}", before):
        return True
    if word in {"they", "their", "them"}:
        return bool(re.search(r"\b[a-z]{3,}s\b|\band\b", before)) or len(entity_mentions(before, lexicon)) > 1
    return bool(entity_mentions(before, lexicon))


def context_dependencies(text: str, lexicon: frozenset[str] = frozenset(), prefix: str = "") -> list[dict[str, Any]]:
    """References and anchors the quote needs from outside itself. Settled-in-quote references are kept as
    ``internal`` (not a dependency on context) so they never block grounding."""
    deps = []
    for kind, pattern in (("temporal_anchor", _DEICTIC_TIME), ("pronoun", _PRONOUN), ("demonstrative", _DEMONSTRATIVE),
                          ("definite_reference", _DEFINITE_REF)):
        for m in pattern.finditer(text or ""):
            if any(d["start"] <= m.start() < d["end"] for d in deps):
                continue
            dep = {"kind": kind, "text": m.group(0), "start": m.start(), "end": m.end(),
                   "resolution": {"status": "unresolved", "resolved_to": None, "context_spans": [], "candidates": []}}
            if kind != "temporal_anchor" and _internal_antecedent(text, dep, lexicon, prefix):
                dep["resolution"]["status"] = "internal"
            deps.append(dep)
    if _fragment(text):
        head = text.split(",")[0]
        deps.append({"kind": "fragment", "text": head, "start": 0, "end": len(head),
                     "resolution": {"status": "unresolved", "resolved_to": None, "context_spans": [], "candidates": []}})
    for c in comparisons(text):
        if c["type"] == "comparative" and c["baseline"] == UNKNOWN:
            deps.append({"kind": "comparison_baseline", "text": c["text"], "start": c["start"], "end": c["end"],
                         "resolution": {"status": "unresolved", "resolved_to": None, "context_spans": [], "candidates": []}})
    return sorted(deps, key=lambda d: d["start"])


def _fragment(text: str) -> bool:
    """A noun phrase followed by a relative clause ("X, which ...") with no main verb before it."""
    m = re.match(r"^\W*([^,;]{1,90}),\s+(?:the\s[^,]{1,60},\s+)?(?:which|who|that)\b", text or "")
    if not m:
        return False
    lower = re.findall(r"\b[a-z][a-z’']*\b", m.group(1))
    return bool(lower) is False or all(w in {"the", "a", "an", "of", "and", "for", "in", "on", "to"} for w in lower)


def logical_cues(text: str) -> dict[str, list[dict[str, Any]]]:
    return {"conditional": _cues(_CONDITIONAL, text), "causal": _cues(_CAUSAL, text),
            "ambiguous_connective": _cues(_AMBIG_CONNECTIVE, text), "disjunction": _cues(_DISJUNCTION, text),
            "clause_boundaries": clause_boundaries(text)}


# --------------------------------------------------------------------------- identity, spans, provenance
def canonical(text: str) -> str:
    return " ".join(_WORD.findall((text or "").lower().replace("’", "'")))


def identity_key(claim: Mapping[str, Any]) -> tuple:
    """Claim identity: what is claimed (canonical proposition text, role, polarity and modality) at which spans.
    Two different propositions on the same span have different identities (span is not identity)."""
    spans = tuple((s["start"], s["end"]) for s in claim.get("source_spans") or [])
    modal = tuple(sorted((claim.get("modality") or {}).get("kinds") or []))
    negated = bool((claim.get("negation") or {}).get("cues"))
    return (claim.get("parent_claim_id"), canonical(claim.get("normalized_claim") or claim.get("text") or ""),
            claim.get("role"), negated, modal, spans)


def make_id(prefix: str, key: tuple) -> str:
    return prefix + hashlib.sha256(repr(key).encode("utf-8")).hexdigest()[:12]


def dedupe(claims: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop only exact identity duplicates; record which claim each duplicate was merged into."""
    kept: list[dict[str, Any]] = []
    seen: dict[tuple, dict[str, Any]] = {}
    merged = []
    for claim in claims:
        key = identity_key(claim)
        if key in seen:
            target = seen[key]
            target.setdefault("merged_provenance", []).append(claim.get("source"))
            merged.append({"duplicate": claim.get("claim_id"), "kept": target.get("claim_id")})
            continue
        seen[key] = claim
        kept.append(claim)
    return kept, merged


def span(text: str, start: int, end: int, role: str, document: dict | None = None,
         locate: Callable[..., Any] | None = None) -> dict[str, Any]:
    if not (0 <= start < end <= len(text)):
        raise ValueError(f"span {start}:{end} outside the source")
    out = {"start": start, "end": end, "text": text[start:end], "role": role}
    if document is not None and locate is not None:
        located = locate(document, text, [[start, end]]) or {}
        out["pages"] = [p.get("page") for p in located.get("pages") or []]
        out["located"] = located.get("located")
    return out


def _resolve(text: str, quote: str) -> tuple[list[int] | None, str | None]:
    located = extract_claims.locate_quote(text, quote)
    if isinstance(located, str):
        return None, located
    return list(located), None


def _inside(inner: list[int], outer: list[list[int]]) -> bool:
    return any(a <= inner[0] and inner[1] <= b for a, b in outer)


def _sentence_of(text: str, start: int, end: int) -> tuple[int, int]:
    for a, b in extract_claims.sentence_spans(text):
        if a <= start < b:
            return a, max(b, end)
    return start, end


# --------------------------------------------------------------------------- fidelity
def _warn(code: str, severity: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "severity": severity, "detail": detail, **extra}


def _values(text: str) -> dict[float, set]:
    out: dict[float, set] = {}
    for q in quantities(text):
        out.setdefault(q["value"], set()).add(q["qualifier"])
    return out


def _added_words(source: str, normalized: str, context_texts: list[str]) -> list[str]:
    allowed = _stems(source)
    for c in context_texts:
        allowed |= _stems(c)
    return list(dict.fromkeys(w for w in _content(normalized) if _stem(w) not in allowed))


def _is_name(word: str, normalized: str, lexicon: frozenset[str] = frozenset()) -> bool:
    """An acronym, a word the document capitalises mid-sentence, a capitalised word followed by a number or
    another capitalised word, or capitalised mid-sentence in the normalized claim: an added name."""
    if re.fullmatch(r"[A-Z]{2,}\w*", word) or (word[:1].isupper() and word.lower() in lexicon):
        return True
    if re.search(rf"(?<![\w’']){re.escape(word)}\s+(?:\d|[A-Z])", normalized) and word[:1].isupper():
        return True
    for m in re.finditer(rf"(?<![\w’']){re.escape(word)}(?![\w’'])", normalized):
        if word[:1].isupper() and not re.search(r"(?:^|[.!?:]\s+)$", normalized[: m.start()]):
            return True
    return False


def _cue_severity(pattern: re.Pattern[str], source: str, normalized: str) -> list[tuple[str, str]]:
    """Scope words lost from the normalized claim: meaning change if the word they govern survived, else omission."""
    norm_cues = {m.group(0).lower() for m in pattern.finditer(normalized)}
    norm_stems = _stems(normalized)
    out = []
    for m in pattern.finditer(source):
        if m.group(0).lower() in norm_cues:
            continue
        head = next(iter(_content(source[m.end(): m.end() + 60])), "")
        out.append((m.group(0).lower(), _MEANING if head and _stem(head) in norm_stems else _OMISSION))
    return out


def fidelity(source: str, normalized: str, context_texts: list[str] | None = None,
             nearby_text: str = "", check_omission: bool = True, lexicon: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """Compare a normalized claim with the source text it must represent (plus validated context).

    ``nearby_text`` is unvalidated surrounding text: a name found there is a context candidate that still needs a
    check (``requires_context``), not grounding."""
    warnings: list[dict[str, Any]] = []
    context_texts = context_texts or []
    added = _added_words(source, normalized, context_texts)
    names = [w for w in added if _is_name(w, normalized, lexicon)]
    nearby = _stems(nearby_text)
    near_names = [w for w in names if _stem(w) in nearby]
    far_names = [w for w in names if _stem(w) not in nearby]
    other = [w for w in added if w not in names]
    if far_names:
        warnings.append(_warn("unsupported_addition", _UNSUPPORTED,
                              "the normalized claim names something found neither in the quote nor in validated or nearby context",
                              words=far_names))
    if near_names:
        warnings.append(_warn("addition_needs_context_check", _CONTEXT,
                              "the normalized claim adds a name that appears nearby but is not validated as the referent",
                              words=near_names))
    if other:
        warnings.append(_warn("paraphrase_words", _REVIEW, "wording not in the source (paraphrase or added detail)",
                              words=other))
    src_values, norm_values = _values(source), _values(normalized)
    ctx_values: set = set()
    for c in context_texts:
        ctx_values |= set(_values(c))
    for value in norm_values:
        if value not in src_values and value not in ctx_values:
            warnings.append(_warn("number_added", _UNSUPPORTED, "a number in the normalized claim is not in the source", value=value))
    if check_omission:
        for value, quals in src_values.items():
            if value not in norm_values:
                warnings.append(_warn("number_omitted", _OMISSION, "a number in the source is missing from the normalized claim",
                                      value=value))
    for value, quals in src_values.items():
        if value in norm_values and {q for q in quals if q} != {q for q in norm_values[value] if q}:
            warnings.append(_warn("numeric_qualifier_changed", _MEANING,
                                  "the qualifier on a number (more than / about / at least ...) changed",
                                  value=value, source=sorted(q for q in quals if q),
                                  normalized=sorted(q for q in norm_values[value] if q)))
    neg_src, neg_norm = _cues(_NEGATION, source), _cues(_NEGATION, normalized)
    # for a part (subclaim) the negation counts when the negated words themselves are in the part's text
    neg_scoped = any(_stems(source[c["end"]:c["end"] + 40]) & _stems(normalized) for c in neg_src)
    if len(neg_src) != len(neg_norm) and (check_omission or neg_norm or neg_scoped):
        warnings.append(_warn("negation_changed", _MEANING, "negation differs between source and normalized claim",
                              source=[c["text"] for c in _cues(_NEGATION, source)],
                              normalized=[c["text"] for c in _cues(_NEGATION, normalized)]))
    src_modal, norm_modal = modality(source)["kinds"], modality(normalized)["kinds"]
    for kind in src_modal:
        if kind != "assertive" and kind not in norm_modal and check_omission:
            warnings.append(_warn(f"{kind}_modality_dropped", _MEANING, f"the source is {kind} but the normalized claim is not"))
    for kind in norm_modal:
        if kind != "assertive" and kind not in src_modal:
            warnings.append(_warn(f"{kind}_modality_added", _MEANING, f"the normalized claim adds {kind} language"))
    analogy = _ANALOGY.search(source)
    norm_analogy = _ANALOGY.search(normalized)
    if analogy and norm_analogy and canonical(analogy.group(0)) != canonical(norm_analogy.group(0)):
        warnings.append(_warn("analogy_marker_changed", _REVIEW,
                              "the source's analogy marker was replaced by a different one; check the analogy is still an analogy",
                              source=analogy.group(0), normalized=norm_analogy.group(0)))
    if analogy and not norm_analogy and (check_omission or _stems(source[analogy.end():]) & _stems(normalized)):
        warnings.append(_warn("analogy_literalized", _MEANING,
                              "the source states an analogy ('like having ...'); the normalized claim states it literally",
                              cue=analogy.group(0)))
    src_cmp = [c for c in comparisons(source) if c["type"] == "comparative" and c["baseline"] != UNKNOWN]
    norm_cmp = [c for c in comparisons(normalized) if c["type"] == "comparative"]
    for c in src_cmp:
        same = [n for n in norm_cmp if n["text"].lower() == c["text"].lower()]
        if same and all(n["baseline"] == UNKNOWN for n in same):
            warnings.append(_warn("comparison_baseline_dropped", _MEANING,
                                  "the source compares against a baseline that the normalized claim leaves out",
                                  baseline=c["baseline"]))
        elif not same:
            before = re.findall(r"[A-Za-z]+", source[:c["start"]])[-1:]
            if check_omission or (_stems(" ".join(before + [c["text"]])) & _stems(normalized)):
                warnings.append(_warn("comparison_dropped", _MEANING,
                                      "the source states a comparison; the normalized claim states it without one",
                                      comparison=c["text"], baseline=c["baseline"]))
    src_attr = attribution(source)
    if src_attr["status"] == "attributed" and attribution(normalized)["status"] != "attributed" and check_omission:
        warnings.append(_warn("attribution_dropped", _MEANING, "the source attributes the statement; the normalized claim does not",
                              speaker=src_attr["speaker"]))
    for pattern, code in ((_QUANTIFIER, "quantifier"), (_SUPERLATIVE, "superlative")):
        if not check_omission:
            break          # a subclaim may leave a scope word to its sibling; checked on the union of subclaims
        for word, severity in _cue_severity(pattern, source, normalized):
            if severity == _OMISSION and not check_omission:
                continue
            warnings.append(_warn(f"{code}_dropped" if severity == _MEANING else f"{code}_omitted_with_its_content", severity,
                                  "a scope word of the source is missing from the normalized claim", words=[word]))
    if check_omission:
        norm_tokens = set(canonical(normalized).split())
        missing_t = [e["text"] for e in temporal_scope(source)["expressions"] if e["kind"] != "duration"
                     and not {t for t in canonical(e["text"]).split() if t not in _STOP} <= norm_tokens]
        if missing_t:
            warnings.append(_warn("temporal_qualifier_omitted", _OMISSION, "a time expression of the source is missing",
                                  expressions=missing_t))
        src_words = _content(source)
        norm_stems = _stems(normalized)
        missing = list(dict.fromkeys(w for w in src_words if _stem(w) not in norm_stems))
        distinct = set(map(_stem, src_words))
        if len(missing) >= 3 and distinct and len(missing) / len(distinct) > 0.25:
            warnings.append(_warn("content_omitted", _OMISSION,
                                  "a substantial part of the source content is not represented", words=missing))
    if _fragment(source) and not _fragment(normalized):
        warnings.append(_warn("fragment_promoted_to_assertion", _CONTEXT,
                              "the source is a noun phrase with a relative clause (often a list item); the normalized "
                              "claim states it as a standalone assertion"))
    return warnings


def _grounding(warnings: list[dict[str, Any]], deps: list[dict[str, Any]], resolved_any: bool) -> str:
    severities = {w["severity"] for w in warnings}
    if _MEANING in severities:
        return "meaning_changing_normalization"
    if _UNSUPPORTED in severities:
        return "unsupported_normalization"
    if _CONTEXT in severities or any(d["resolution"]["status"] not in {"resolved", "internal", "kept_verbatim"} for d in deps
                                     if d["kind"] in {"pronoun", "demonstrative", "definite_reference", "fragment",
                                                      "temporal_anchor", "comparison_baseline"}):
        return "requires_context"
    return "context_resolved" if resolved_any else "directly_grounded"


# --------------------------------------------------------------------------- deterministic context candidates
def _antecedent_candidates(text: str, start: int, window_sentences: int = 2,
                           lexicon: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """Names in the same sentence before ``start`` and in the preceding sentences (nearest first)."""
    spans = extract_claims.sentence_spans(text)
    idx = next((i for i, (a, b) in enumerate(spans) if a <= start < b), None)
    if idx is None:
        return []
    out: list[dict[str, Any]] = []
    for a, b in reversed(spans[max(0, idx - window_sentences): idx + 1]):
        b = min(b, start)
        for e in reversed(entity_mentions(text[a:b], lexicon)):
            out.append({"text": e["text"], "start": a + e["start"], "end": a + e["end"]})
    distinct: list[dict[str, Any]] = []
    for c in out:
        key = canonical(c["text"])
        if any(canonical(d["text"]) == key for d in distinct):
            continue
        distinct.append(c)
    # a bare word that only starts a longer candidate ("Voyager" vs "Voyager 1") is not a separate referent
    keys = [canonical(d["text"]) for d in distinct]
    distinct = [d for d, k in zip(distinct, keys) if not any(o != k and o.startswith(k + " ") for o in keys)]
    return distinct


def _window(text: str, start: int, end: int, sentences: int = 2) -> tuple[int, int]:
    spans = extract_claims.sentence_spans(text)
    idx = next((i for i, (a, b) in enumerate(spans) if a <= start < b), None)
    if idx is None:
        return start, end
    return spans[max(0, idx - sentences)][0], max(end, spans[idx][1])


def _resolve_dependencies(text: str, quote_spans: list[list[int]], quote: str, normalized: str,
                          deps: list[dict[str, Any]], lexicon: frozenset[str] = frozenset()) -> list[str]:
    """Deterministic resolution only where the source settles it; otherwise keep candidates and the ambiguity.

    * words the normalized claim restores from the SAME sentence (an omitted subject of a mid-sentence quote)
      are grounded by that sentence;
    * a reference the normalized claim replaced is resolved only if exactly one candidate name precedes it in
      the window and the normalized claim uses that name; several candidates -> ambiguous (kept, not guessed);
    * a reference the normalized claim kept verbatim stays unresolved."""
    context_texts: list[str] = []
    if not quote_spans:
        return context_texts
    q_start, q_end = quote_spans[0]
    s_start, s_end = _sentence_of(text, q_start, q_end)
    added = _added_words(quote, normalized, [])
    sentence_rest = text[s_start:q_start] + " " + text[q_end:s_end]
    if [w for w in added if _stem(w) in _stems(sentence_rest)] and (s_start, s_end) != (q_start, q_end):
        context_texts.append(text[s_start:s_end])
    norm_words = [w.lower() for w in _WORD.findall(normalized)]
    quote_words = [w.lower() for w in _WORD.findall(quote)]
    seen: dict[str, int] = {}
    for dep in deps:
        if dep["kind"] not in {"pronoun", "demonstrative", "definite_reference"}:
            continue
        word = dep["text"].lower()
        seen[word] = seen.get(word, 0) + 1
        if dep["resolution"]["status"] == "internal":
            continue
        if dep["kind"] == "pronoun" and seen[word] > quote_words.count(word) - norm_words.count(word):
            continue           # this occurrence is kept as a pronoun in the normalized claim: still unresolved
        if dep["kind"] == "definite_reference" and canonical(dep["text"]) in canonical(normalized):
            dep["resolution"]["status"] = "kept_verbatim"   # as self-contained as the source sentence; not rewritten
            continue
        candidates = _antecedent_candidates(text, q_start + dep["start"], lexicon=lexicon)
        dep["resolution"]["candidates"] = [c["text"] for c in candidates]
        used = [c for c in candidates if canonical(c["text"]) and re.search(rf"\b{re.escape(canonical(c['text']))}\b", canonical(normalized))]
        if len(used) == 1 and len(candidates) == 1:
            sa, sb = _sentence_of(text, used[0]["start"], used[0]["end"])
            dep["resolution"].update(status="resolved", resolved_to=used[0]["text"], method="single_antecedent",
                                     context_spans=[span(text, sa, sb, "context")])
            context_texts.append(text[sa:sb])
        elif len(candidates) > 1:
            dep["resolution"].update(status="ambiguous", resolved_to=used[0]["text"] if used else None)
    return context_texts


# --------------------------------------------------------------------------- semantic response validation
_SEMANTIC_CLAIM_KEYS = {"candidate_id", "ref", "source_quote", "assertion_kind", "logical_operator", "subclaims", "attribution", "notes"}
_SEMANTIC_SUB_KEYS = {"text", "source_quotes", "role", "asserted", "entities", "relations", "context", "ambiguities"}


def _parent_by_quote(text: str, parents: Mapping[str, list[list[int]]], quote: Any) -> str | None:
    """The one extracted claim whose exact source text equals ``quote`` (None if none or several)."""
    if not isinstance(quote, str) or not quote.strip():
        return None
    hits = [k for k, ranges in parents.items() if ranges and " ".join(text[a:b] for a, b in ranges) == quote]
    return hits[0] if len(hits) == 1 else None


def validate_semantic(response: Any, text: str, parents: Mapping[str, list[list[int]]], *,
                      link_by_quote: bool = False, limits: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Validate a semantic response against the source. Returns {claims: {ref: block}, errors: [...]}.

    A claim block with a hard error (unlocatable/ambiguous quote, quote outside its parent claim, bad shape)
    is rejected as a whole; soft problems (ungrounded entity, relation on unknown entity) drop that item."""
    result: dict[str, Any] = {"claims": {}, "errors": []}
    limits = dict(SEMANTIC_LIMITS, **(limits or {}))
    if not isinstance(response, dict) or response.get("schema") != SEMANTIC_SCHEMA:
        result["errors"].append(f"semantic response must be an object with schema={SEMANTIC_SCHEMA!r}")
        return result
    if not isinstance(response.get("claims"), list):
        result["errors"].append("semantic response has no claims list")
        return result
    for raw in response["claims"]:
        if not isinstance(raw, dict):
            result["errors"].append("semantic claim is not an object")
            continue
        ref = str(raw.get("candidate_id") if raw.get("candidate_id") is not None else raw.get("ref"))
        errors, notes = [], []
        quote_ref = _parent_by_quote(text, parents, raw.get("source_quote"))
        if link_by_quote:
            # model-side ids can differ from stored ids (extraction renumbers accepted claims): link by exact quote
            if quote_ref is None:
                result["errors"].append("semantic claim has no source_quote matching exactly one extracted claim")
                continue
            if raw.get("candidate_id") is not None and str(raw["candidate_id"]) != quote_ref:
                notes.append(f"candidate_id {raw['candidate_id']!r} ignored; linked by source_quote to {quote_ref!r}")
            ref = quote_ref
        elif ref not in parents and quote_ref is not None:
            ref = quote_ref
        elif ref in parents and quote_ref is not None and quote_ref != ref:
            result["errors"].append(f"semantic claim {ref!r}: candidate_id and source_quote name different claims")
            continue
        if ref not in parents:
            result["errors"].append(f"semantic claim refers to unknown claim {ref!r}")
            continue
        if ref in result["claims"]:
            result["errors"].append(f"semantic claim {ref!r} appears more than once; the first entry is kept")
            continue
        self_report = {k: raw[k] for k in raw if k in _SELF_REPORT_KEYS}
        if self_report:
            notes.append("model self-report kept for comparison only; it is not used: " + ", ".join(sorted(self_report)))
        for key in set(raw) - _SEMANTIC_CLAIM_KEYS - _SELF_REPORT_KEYS:
            notes.append(f"ignored unknown field {key!r}")
        operator = raw.get("logical_operator", UNKNOWN)
        if operator not in OPERATORS:
            errors.append(f"logical_operator {operator!r} is not one of {OPERATORS}")
        kind = raw.get("assertion_kind", UNKNOWN)
        if kind not in ASSERTION_KINDS:
            notes.append(f"assertion_kind {kind!r} is not allowed; kept unknown")
            kind = UNKNOWN
        subs_out = []
        subs = raw.get("subclaims")
        if not isinstance(subs, list) or not subs:
            errors.append("subclaims must be a non-empty list")
            subs = []
        if len(subs) > limits["max_subclaims"]:
            errors.append(f"over_limit: {len(subs)} subclaims (max {limits['max_subclaims']})")
            subs = []
        for i, sub in enumerate(subs):
            if not isinstance(sub, dict) or not str(sub.get("text") or "").strip():
                errors.append(f"subclaim {i} has no text")
                continue
            if len(str(sub["text"])) > limits["max_subclaim_chars"]:
                errors.append(f"over_limit: subclaim {i} text longer than {limits['max_subclaim_chars']} characters")
                continue
            if any(len(sub.get(k) or []) > limits[m] for k, m in (("context", "max_context"), ("entities", "max_entities"),
                                                                    ("relations", "max_relations"))
                   if isinstance(sub.get(k), list)):
                errors.append(f"over_limit: subclaim {i} has too many context, entity or relation items")
                continue
            sub_report = {k: sub[k] for k in sub if k in _SELF_REPORT_KEYS}
            if sub_report:
                self_report.setdefault("subclaims", {})[str(i)] = sub_report
                notes.append(f"subclaim {i}: model self-report kept for comparison only; not used")
            for key in set(sub) - _SEMANTIC_SUB_KEYS - _SELF_REPORT_KEYS:
                notes.append(f"subclaim {i}: ignored unknown field {key!r}")
            quotes = sub.get("source_quotes")
            if not isinstance(quotes, list) or not quotes:
                errors.append(f"subclaim {i} cites no source quote")
                continue
            ranges = []
            for quote in quotes:
                hits = extract_claims.find_quote_ranges(text, str(quote or "")) if str(quote or "").strip() else []
                inside = [h for h in hits if _inside(h, parents[ref])]
                if not hits:
                    errors.append(f"subclaim {i}: source_quote is not in the article")
                elif not inside:
                    errors.append(f"subclaim {i}: source quote lies outside the parent claim's source span")
                elif len(inside) > 1:
                    errors.append(f"subclaim {i}: source quote is ambiguous inside the parent claim")
                else:
                    ranges.append(inside[0])
            role = sub.get("role", UNKNOWN)
            if role not in ROLES:
                notes.append(f"subclaim {i}: role {role!r} not allowed; kept unknown")
                role = UNKNOWN
            grounded_texts = [text[a:b] for a, b in ranges]
            contexts = []
            for c in sub.get("context") or []:
                if not isinstance(c, dict):
                    continue
                located, error = _resolve(text, str(c.get("quote") or ""))
                if error:
                    notes.append(f"subclaim {i}: context quote rejected ({error})")
                    continue
                target = str(c.get("resolved_to") or "")
                in_context = bool(target) and canonical(target) in canonical(text[located[0]:located[1]])
                contexts.append({"range": located, "resolves": c.get("resolves"), "resolved_to": target or None,
                                 "supported": in_context})
                if in_context:
                    grounded_texts.append(text[located[0]:located[1]])
                else:
                    notes.append(f"subclaim {i}: resolution {target!r} does not appear in its context quote")
            entities, relations = [], []
            sub_text = str(sub["text"])
            for e in sub.get("entities") or []:
                etext = str((e or {}).get("text") or "") if isinstance(e, dict) else ""
                if etext and canonical(etext) in canonical(sub_text) and any(canonical(etext) in canonical(g) for g in grounded_texts):
                    entities.append({"text": etext, "type": str(e.get("type") or UNKNOWN), "method": "semantic"})
                else:
                    notes.append(f"subclaim {i}: entity {etext!r} not grounded in its quote or context; dropped")
            names = {canonical(e["text"]) for e in entities}
            for r in sub.get("relations") or []:
                if not isinstance(r, dict):
                    continue
                subj, obj = canonical(str(r.get("subject") or "")), canonical(str(r.get("object") or ""))
                if subj and subj in names and (not obj or obj in names or obj in canonical(sub_text)):
                    relations.append({"subject": r.get("subject"), "predicate": r.get("predicate") or UNKNOWN,
                                      "object": r.get("object"), "method": "semantic"})
                else:
                    notes.append(f"subclaim {i}: relation {r!r} does not connect grounded entities; dropped")
            ambiguities = [a for a in sub.get("ambiguities") or [] if isinstance(a, dict)]
            subs_out.append({"text": sub_text.strip(), "ranges": ranges, "role": role,
                             "asserted": sub.get("asserted") if isinstance(sub.get("asserted"), bool) else None,
                             "entities": entities, "relations": relations, "context": contexts,
                             "ambiguities": ambiguities})
        att = raw.get("attribution") if isinstance(raw.get("attribution"), dict) else None
        block = {"assertion_kind": kind, "logical_operator": operator if operator in OPERATORS else UNKNOWN,
                 "subclaims": subs_out, "attribution": att, "errors": errors, "notes": notes,
                 "model_self_report": self_report or None,
                 "status": "rejected" if errors else "validated"}
        result["claims"][ref] = block
    return result


# --------------------------------------------------------------------------- assembly
def _assertion_kind(quote: str, existing: str | None, semantic_kind: str | None) -> tuple[str, str]:
    if semantic_kind and semantic_kind != UNKNOWN:
        return semantic_kind, "semantic"
    kinds = modality(quote)["kinds"]
    if "normative" in kinds:
        return "normative", "deterministic"
    if "prediction" in kinds:
        return "prediction", "deterministic"
    return UNKNOWN, UNKNOWN


def _structure_unit(text: str, ranges: list[list[int]], normalized: str, *, parent_id: str | None, role: str,
                    prefix: str, document: dict | None, locate: Callable | None,
                    semantic_context: list[dict[str, Any]] | None = None,
                    ambiguities: list[dict[str, Any]] | None = None, check_omission: bool = True,
                    parent_start: int | None = None, parent_ranges: list[list[int]] | None = None) -> dict[str, Any]:
    quote = " ".join(text[a:b] for a, b in ranges)
    lexicon = name_lexicon(text)
    sibling = text[parent_start:ranges[0][0]] if parent_start is not None and ranges and parent_start < ranges[0][0] else ""
    deps = context_dependencies(quote, lexicon, sibling)
    context_texts: list[str] = []
    resolved_any = False
    if semantic_context is not None:
        for c in semantic_context:
            if c["supported"]:
                context_texts.append(text[c["range"][0]:c["range"][1]])
        for dep in deps:
            match = next((c for c in semantic_context if c.get("resolves") and canonical(str(c["resolves"])) == canonical(dep["text"])), None)
            amb = next((a for a in ambiguities or [] if canonical(str(a.get("text") or "")) == canonical(dep["text"])), None)
            if amb:
                dep["resolution"].update(status="ambiguous", candidates=list(amb.get("candidates") or []), method="semantic")
            elif match and match["supported"]:
                rivals = [c["text"] for c in _antecedent_candidates(text, ranges[0][0] + dep["start"], lexicon=lexicon)
                          if canonical(c["text"]) != canonical(match["resolved_to"])] if ranges else []
                ctx = text[match["range"][0]:match["range"][1]]
                competing = [r for r in rivals if canonical(r) in canonical(ctx)]
                if competing:
                    dep["resolution"].update(status="ambiguous", resolved_to=match["resolved_to"], method="semantic_context",
                                             candidates=[match["resolved_to"]] + competing)
                else:
                    dep["resolution"].update(status="resolved", resolved_to=match["resolved_to"], method="semantic_context",
                                             context_spans=[span(text, *match["range"], "context", document, locate)])
            elif match:
                dep["resolution"].update(status="unsupported_resolution", resolved_to=match["resolved_to"], method="semantic")
        # additions restored from the same sentence are still allowed deterministically
        sentence_texts = _resolve_dependencies(text, ranges, quote, normalized,
                                               [d for d in deps if d["resolution"]["status"] == "unresolved"], lexicon)
    else:
        sentence_texts = _resolve_dependencies(text, ranges, quote, normalized, deps, lexicon)
    context_texts += sentence_texts
    dep_resolved = any(d["resolution"]["status"] == "resolved" for d in deps)
    # A subclaim whose added words all come from its own parent claim's quote (e.g. "The likelihood ... rose by"
    # restored for "about 30% in months when ...") has not resolved any context: the parent claim already says it.
    # Those words still support the fidelity check, but the unit is not labelled context_resolved and gets no span.
    within_parent = False
    if parent_ranges and sentence_texts and not dep_resolved:
        parent_quote = " ".join(text[a:b] for a, b in parent_ranges)
        added = _added_words(quote, normalized, [])
        within_parent = bool(added) and all(_stem(w) in _stems(parent_quote) for w in added)
    semantic_context_used = any(c["supported"] for c in semantic_context or [])
    resolved_any = dep_resolved or semantic_context_used or (bool(sentence_texts) and not within_parent)
    nearby = ""
    if ranges:
        wa, wb = _window(text, ranges[0][0], ranges[-1][1])
        nearby = text[wa:wb]
    warnings = fidelity(quote, normalized, context_texts, nearby_text=nearby, check_omission=check_omission, lexicon=lexicon)
    for dep in deps:
        if dep["resolution"]["status"] == "ambiguous":
            warnings.append(_warn("ambiguous_reference", _CONTEXT, f"'{dep['text']}' has more than one possible antecedent",
                                  candidates=dep["resolution"]["candidates"]))
        elif dep["resolution"]["status"] == "unsupported_resolution":
            warnings.append(_warn("resolution_not_in_context", _UNSUPPORTED,
                                  f"'{dep['text']}' was resolved to something its cited context does not mention"))
    same_sentence_only = bool(context_texts) and not dep_resolved and not within_parent
    unit = {
        "claim_id": None,
        "parent_claim_id": parent_id,
        "role": role,
        "text": normalized,
        "normalized_claim": normalized,
        "source_text": quote,
        "source_spans": [span(text, a, b, "claim", document, locate) for a, b in ranges],
        "context_spans": [s for d in deps for s in d["resolution"]["context_spans"]],
        "entities": [dict(e, start=ranges[0][0] + e["start"], end=ranges[0][0] + e["end"])
                     for e in entity_mentions(text[ranges[0][0]:ranges[0][1]], lexicon)] if ranges else [],
        "relations": UNKNOWN,
        "temporal_scope": temporal_scope(quote),
        "quantities": quantities(quote),
        "quantifiers": _cues(_QUANTIFIER, quote),
        "comparisons": comparisons(quote),
        "negation": {"cues": _cues(_NEGATION, quote)},
        "modality": modality(quote),
        "analogy": {"cues": _cues(_ANALOGY, quote)},
        "attribution": attribution(quote),
        "context_dependencies": deps,
        "grounding_status": _grounding(warnings, deps, resolved_any),
        "fidelity_warnings": warnings,
    }
    if same_sentence_only and unit["grounding_status"] == "context_resolved":
        unit["context_spans"].append(span(text, *_sentence_of(text, ranges[0][0], ranges[0][1]), "context", document, locate))
    unit["claim_id"] = make_id(prefix, identity_key(unit))
    return unit


_RANK = {g: i for i, g in enumerate(GROUNDING)}
# meaning-changing losses that the union of subclaims must not show (decomposition dropped a qualifier)
_DROPS = frozenset({"quantifier_dropped", "superlative_dropped", "attribution_dropped", "analogy_literalized",
                    "normative_modality_dropped", "possibility_modality_dropped", "prediction_modality_dropped",
                    "hedged_modality_dropped", "comparison_baseline_dropped", "numeric_qualifier_changed",
                    "comparison_dropped", "negation_changed"})


def _carry_resolutions(whole: dict[str, Any], ranges: list[list[int]], subclaims: list[dict[str, Any]]) -> None:
    """A reference the whole claim could not resolve but a validated subclaim resolved (same reference, same
    source position) is recorded as resolved on the whole claim too, with the subclaim's context spans, so the
    record does not contradict itself. Nothing is resolved here that a subclaim did not already ground."""
    if len(ranges) != 1:
        return
    base = ranges[0][0]
    found: dict[tuple, dict[str, Any]] = {}
    for sub in subclaims:
        spans = sub.get("source_spans") or []
        if len(spans) != 1:
            continue
        for dep in sub["context_dependencies"]:
            if dep["resolution"]["status"] == "resolved":
                found[(dep["kind"], dep["text"].lower(), spans[0]["start"] + dep["start"])] = dep["resolution"]
    carried = set()
    for dep in whole["context_dependencies"]:
        if dep["resolution"]["status"] in {"resolved", "internal", "kept_verbatim"}:
            continue
        res = found.get((dep["kind"], dep["text"].lower(), base + dep["start"]))
        if res is None:
            continue
        dep["resolution"] = dict(res, method="via_subclaim", previous_status=dep["resolution"]["status"])
        carried.add(dep["text"])
        for span in res.get("context_spans", []):
            if span not in whole["context_spans"]:
                whole["context_spans"].append(span)
    if carried:
        whole["fidelity_warnings"] = [w for w in whole["fidelity_warnings"]
                                      if not (w["code"] == "ambiguous_reference" and
                                              any(f"'{t}'" in w["detail"] for t in carried))]


def understand(text: str, claim: Mapping[str, Any], *, semantic: Mapping[str, Any] | None = None,
               source_kind: str = "article", document: dict | None = None,
               locate: Callable | None = None) -> dict[str, Any]:
    """One candidate (``source_quote``/``source_ranges``/``normalized_claim``/``fact_type``) -> structured claim."""
    ranges = [list(r) for r in claim.get("source_ranges") or []]
    if not ranges:
        located, error = _resolve(text, str(claim.get("source_quote") or ""))
        if error:
            raise ValueError(error)
        ranges = [located]
    for a, b in ranges:
        if text[a:b] != (claim.get("source_quote") if len(ranges) == 1 else text[a:b]):
            raise ValueError("source_ranges do not match source_quote")
    normalized = str(claim.get("normalized_claim") or claim.get("source_quote") or "").strip()
    quote = " ".join(text[a:b] for a, b in ranges)
    whole = _structure_unit(text, ranges, normalized, parent_id=None, role="whole", prefix="cu-",
                            document=document, locate=locate)
    cues = logical_cues(quote)
    provenance = {"normalized_claim": "extraction", "source_spans": "deterministic", "quantities": "deterministic",
                  "temporal_scope": "deterministic", "negation": "deterministic", "modality": "deterministic",
                  "attribution": "deterministic", "entities": "deterministic_mentions_untyped", "relations": UNKNOWN,
                  "atomic_subclaims": UNKNOWN, "logical_structure": "deterministic_cues_only",
                  "assertion_kind": UNKNOWN}
    semantic_state = {"status": "absent", "errors": [], "notes": []}
    subclaims: list[dict[str, Any]] = []
    operator = UNKNOWN if any(cues[k] for k in ("conditional", "causal", "disjunction", "ambiguous_connective")) else "atomic"
    if not cues["clause_boundaries"] and operator == "atomic":
        operator = "atomic"
    elif operator == "atomic" and cues["clause_boundaries"]:
        operator = UNKNOWN
    structure_warnings: list[dict[str, Any]] = []
    sem_kind = None
    if semantic is not None:
        semantic_state = {"status": semantic["status"], "errors": list(semantic["errors"]), "notes": list(semantic["notes"])}
    if semantic is not None and semantic["status"] == "validated":
        sem_kind = semantic["assertion_kind"]
        operator = semantic["logical_operator"]
        provenance.update(atomic_subclaims="semantic_validated", logical_structure="semantic_validated",
                          relations="semantic_validated", entities="semantic_validated")
        for sub in semantic["subclaims"]:
            unit = _structure_unit(text, sub["ranges"], sub["text"], parent_id=whole["claim_id"], role=sub["role"],
                                   prefix="cus-", document=document, locate=locate, semantic_context=sub["context"],
                                   ambiguities=sub["ambiguities"], check_omission=False, parent_start=ranges[0][0],
                                   parent_ranges=ranges)
            unit["entities"] = sub["entities"]
            unit["relations"] = sub["relations"]
            asserted = sub["asserted"]
            if operator in {"or", "if"} or sub["role"] in {"disjunct", "condition", "consequent"}:
                if asserted:
                    structure_warnings.append(_warn("split_changes_assertion", _MEANING,
                                                    "a disjunct or conditional part was marked as asserted on its own",
                                                    subclaim=sub["text"]))
                asserted = False
            unit["asserted"] = True if asserted is None and operator in {"atomic", "and", "because"} else bool(asserted)
            unit["independently_verifiable"] = unit["asserted"] and unit["grounding_status"] in {"directly_grounded", "context_resolved"}
            subclaims.append(unit)
        subclaims, merged = dedupe(subclaims)
        if merged:
            semantic_state["notes"].append(f"{len(merged)} duplicate subclaim(s) merged by identity")
        _carry_resolutions(whole, ranges, subclaims)
    # logical consistency between the semantic operator and the cues in the source
    if semantic is not None and semantic["status"] == "validated":
        if cues["conditional"] and operator not in {"if", UNKNOWN}:
            structure_warnings.append(_warn("logical_cue_unaccounted", _REVIEW,
                                            "the source contains a conditional cue but the decomposition is not conditional",
                                            cues=[c["text"] for c in cues["conditional"]]))
        if cues["causal"] and operator not in {"because", UNKNOWN}:
            structure_warnings.append(_warn("logical_cue_unaccounted", _REVIEW,
                                            "the source contains a causal cue but the decomposition is not causal",
                                            cues=[c["text"] for c in cues["causal"]]))
        if operator == "if" and not cues["conditional"] and not cues["ambiguous_connective"]:
            structure_warnings.append(_warn("operator_without_cue", _UNSUPPORTED, "conditional structure without a conditional cue"))
        if operator == "because" and not cues["causal"] and not cues["ambiguous_connective"]:
            structure_warnings.append(_warn("operator_without_cue", _UNSUPPORTED, "causal structure without a causal cue"))
    # decomposition completeness: material facts of the quote must survive in the subclaims (or the normalized claim)
    if subclaims:
        union = " ".join(s["text"] for s in subclaims)
        coverage = [w for w in fidelity(quote, union, [t["text"] for s in subclaims for t in s["context_spans"]])
                    if w["severity"] == _OMISSION or w["code"] in _DROPS]
        if len(subclaims) > 1 and operator in {"atomic"}:
            structure_warnings.append(_warn("operator_inconsistent", _REVIEW, "several subclaims under an atomic operator"))
        status = "decomposed_incomplete" if coverage else ("atomic" if len(subclaims) == 1 else "decomposed_complete")
        structure_warnings += [dict(w, code="decomposition_" + w["code"]) for w in coverage]
        if any(w["code"] == "split_changes_assertion" for w in structure_warnings):
            status = "decomposition_rejected"
    elif semantic is not None and semantic["status"] == "rejected":
        status = "decomposition_rejected"
    elif cues["clause_boundaries"] or len(_clauses(quote)) > 1:
        status = "possible_compound_not_decomposed"
    else:
        status = "atomic"
    kind, kind_source = _assertion_kind(quote, claim.get("fact_type"), sem_kind)
    provenance["assertion_kind"] = kind_source
    existing = claim.get("fact_type") or claim.get("category")
    if existing == "opinion" and "normative" in whole["modality"]["kinds"]:
        structure_warnings.append(_warn("type_modality_mismatch", _REVIEW,
                                        "labelled opinion, but the source uses normative language (must/should); "
                                        "a normative statement is not the same as an opinion"))
    att = whole["attribution"]
    if semantic is not None and semantic["status"] == "validated" and semantic.get("attribution"):
        sem_att = semantic["attribution"]
        speaker = str(sem_att.get("speaker") or "")
        if speaker and canonical(speaker) in canonical(quote):
            att = {"status": "attributed", "speaker": speaker, "cue": sem_att.get("cue"), "method": "semantic"}
        elif speaker:
            structure_warnings.append(_warn("attribution_not_grounded", _UNSUPPORTED, "speaker not in the source quote"))
    grounding = whole["grounding_status"]
    if subclaims:
        # the validated subclaims are the claim's representation: their reference resolution supersedes the
        # whole-claim dependency check; whole-claim fidelity problems of the extraction wording still count
        grounding = _grounding([w for w in whole["fidelity_warnings"] if w["severity"] != _CONTEXT], [], False)
    for s in subclaims:
        if _RANK[s["grounding_status"]] > _RANK[grounding]:
            grounding = s["grounding_status"]
    for w in structure_warnings:
        if w["severity"] == _MEANING and _RANK[grounding] < _RANK["meaning_changing_normalization"]:
            grounding = "meaning_changing_normalization"
        elif w["severity"] == _UNSUPPORTED and _RANK[grounding] < _RANK["unsupported_normalization"]:
            grounding = "unsupported_normalization"
    return {
        "schema_version": VERSION,
        "claim_id": whole["claim_id"],
        "parent_claim_id": None,
        "source": {"kind": source_kind, "candidate_id": claim.get("id"), "extraction_attempt": claim.get("extraction_attempt"),
                   "document_kind": (document or {}).get("kind")},
        "source_text": quote,
        "source_spans": whole["source_spans"],
        "normalized_claim": normalized,
        "existing_fact_type": existing,           # unchanged label from extraction
        "assertion_kind": kind,
        "atomic_subclaims": subclaims,
        "entities": whole["entities"],
        "relations": UNKNOWN if not subclaims else [r for s in subclaims for r in s["relations"]],
        "temporal_scope": whole["temporal_scope"],
        "quantities": whole["quantities"],
        "quantifiers": whole["quantifiers"],
        "comparisons": whole["comparisons"],
        "negation": whole["negation"],
        "modality": whole["modality"],
        "analogy": whole["analogy"],
        "attribution": att,
        "context_dependencies": whole["context_dependencies"],
        "context_spans": whole["context_spans"],
        "logical_structure": {"operator": operator, "children": [s["claim_id"] for s in subclaims],
                              "cues": {k: [c["text"] for c in v] for k, v in cues.items() if v}},
        "grounding_status": grounding,
        "fidelity_warnings": whole["fidelity_warnings"] + structure_warnings,
        "decomposition_status": status,
        "semantic": semantic_state,
        "model_self_report": _compare_self_report(semantic, grounding, status, subclaims),
        "field_provenance": provenance,
    }


def _compare_self_report(semantic: Mapping[str, Any] | None, grounding: str, decomposition: str,
                         subclaims: list[dict[str, Any]]) -> dict[str, Any] | None:
    """What the model said about its own output next to what the deterministic checks found. The record's
    statuses are always the deterministic ones; a disagreement is reported, never resolved in the model's favour."""
    report = (semantic or {}).get("model_self_report") if semantic else None
    if not report:
        return None
    disagreements = []
    said = report.get("grounding_status")
    if said is not None and said != grounding:
        disagreements.append({"field": "grounding_status", "model": said, "deterministic": grounding})
    said = report.get("decomposition_status")
    if said is not None and said != decomposition:
        disagreements.append({"field": "decomposition_status", "model": said, "deterministic": decomposition})
    for key in ("verified", "independently_verifiable", "is_grounded", "faithful"):
        if report.get(key) is True and grounding not in {"directly_grounded", "context_resolved"}:
            disagreements.append({"field": key, "model": True, "deterministic": grounding})
    for index, sub_report in (report.get("subclaims") or {}).items():
        i = int(index)
        if i < len(subclaims) and sub_report.get("grounding_status") not in (None, subclaims[i]["grounding_status"]):
            disagreements.append({"field": f"subclaims[{i}].grounding_status", "model": sub_report["grounding_status"],
                                  "deterministic": subclaims[i]["grounding_status"]})
    return {"reported": report, "used": False, "disagreements": disagreements, "origin": "model_self_report"}


def _clauses(quote: str) -> list[str]:
    return [p for p in re.split(r";|,\s+(?:and|but)\s+(?=[A-Z]|it\b|they\b)", quote) if p.strip()]


def intake_semantic(block: Any, *, attempt: str | None = None, outcome_status: str | None = None,
                    finish_reason: str | None = None, limits: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Classify the semantic block carried (or not) by ONE extraction reply, before any validation.

    absent    : the reply has no block (deterministic understanding only)
    truncated : the reply hit the output limit; nothing from it is used (the extraction already refuses it)
    malformed : not an object of SEMANTIC_SCHEMA with a claims list
    oversized : over SEMANTIC_LIMITS; set aside whole, never cut down to a part
    accepted  : passed on to validate_semantic (which can still reject every entry)"""
    import json as _json

    limits = dict(SEMANTIC_LIMITS, **(limits or {}))
    row: dict[str, Any] = {"attempt": attempt, "status": "accepted", "reason": None, "chars": None}
    if outcome_status == "output_truncated" or finish_reason == "length":
        row.update(status="truncated", reason="extraction reply truncated (finish_reason=length); nothing from it is used")
        return row
    if block is None:
        row.update(status="absent", reason="the reply carries no claim_understanding block")
        return row
    try:
        size = len(_json.dumps(block, ensure_ascii=False))
    except (TypeError, ValueError):
        row.update(status="malformed", reason="block is not JSON-serialisable")
        return row
    row["chars"] = size
    if not isinstance(block, dict) or block.get("schema") != SEMANTIC_SCHEMA or not isinstance(block.get("claims"), list):
        row.update(status="malformed", reason=f"block must be an object with schema={SEMANTIC_SCHEMA!r} and a claims list")
        return row
    if size > limits["max_chars"] or len(block["claims"]) > limits["max_claims"]:
        row.update(status="oversized", reason=(f"{size} characters / {len(block['claims'])} claims over the limit "
                                               f"({limits['max_chars']} / {limits['max_claims']}); set aside whole"))
        return row
    row["block"] = block
    return row


def combine_intakes(intakes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """One semantic response from the accepted blocks of all attempts (initial, repair). The first entry for a
    claim wins; validate_semantic reports later duplicates."""
    accepted = [r["block"] for r in intakes if r.get("status") == "accepted" and r.get("block") is not None]
    if not accepted:
        return None
    return {"schema": SEMANTIC_SCHEMA, "claims": [c for b in accepted for c in b["claims"]]}


def failed_result(error: str, *, source_kind: str = "article") -> dict[str, Any]:
    """The understanding layer itself failed. Carries no claims, so it can never look like a successful result;
    candidates, verdicts and everything else stay exactly as they were."""
    return {"schema_version": VERSION, "status": "failed", "source_kind": source_kind, "claims": [],
            "errors": [{"candidate_id": None, "error": error}], "merged_duplicates": [], "uncovered_material_facts": [],
            "semantic_response": {"status": "absent", "model_calls_added": 0}, "field_origins": FIELD_ORIGINS,
            "note": "not a verdict; understanding failed and nothing was changed"}


def understand_candidates(text: str, candidates: list[Mapping[str, Any]], *, semantic_response: Any = None,
                          document: dict | None = None, locate: Callable | None = None,
                          source_kind: str = "article", semantic_intake: list[dict[str, Any]] | None = None,
                          link_by_quote: bool = False, semantic_requested: bool | None = None) -> dict[str, Any]:
    """All candidates of one article. A semantic response is optional; without one the result is deterministic-only.

    ``semantic_intake`` (from intake_semantic, one row per extraction reply) replaces ``semantic_response`` when
    given. ``link_by_quote`` links semantic entries to claims by exact source quote (model-side ids are ignored)."""
    intake_rows = None
    if semantic_intake is not None:
        intake_rows = [{k: v for k, v in r.items() if k != "block"} for r in semantic_intake]
        semantic_response = combine_intakes(semantic_intake)
    parents = {}
    for c in candidates:
        ranges = [list(r) for r in c.get("source_ranges") or []]
        if not ranges and c.get("source_quote"):
            located, error = _resolve(text, str(c["source_quote"]))
            ranges = [] if error else [located]      # unlocatable quote: understand() reports it as an error
        parents[str(c.get("id"))] = ranges
    validated = (validate_semantic(semantic_response, text, parents, link_by_quote=link_by_quote)
                 if semantic_response is not None else None)
    claims, errors = [], []
    for c in candidates:
        block = (validated or {}).get("claims", {}).get(str(c.get("id"))) if validated else None
        try:
            claims.append(understand(text, c, semantic=block, source_kind=source_kind, document=document, locate=locate))
        except ValueError as exc:
            errors.append({"candidate_id": c.get("id"), "error": str(exc)})
    claims, merged = dedupe(claims)
    summary: dict[str, Any] = {"model_calls_added": 0}
    if validated is None:
        if intake_rows:
            worst = [r["status"] for r in intake_rows if r["status"] != "absent"]
            summary["status"] = worst[-1] if worst else "absent"
        else:
            summary["status"] = "not_requested" if semantic_requested is False else "absent"
    else:
        ok = sum(1 for b in validated["claims"].values() if b["status"] == "validated")
        bad = sum(1 for b in validated["claims"].values() if b["status"] == "rejected")
        set_aside = [r for r in intake_rows or [] if r["status"] in {"truncated", "malformed", "oversized"}]
        summary.update(errors=validated["errors"], claims_validated=ok, claims_rejected=bad,
                       status=("rejected" if ok == 0 else
                               "partial" if bad or validated["errors"] or set_aside else "validated"))
    summary["claims_with_validated_semantics"] = sum(1 for c in claims if c["semantic"]["status"] == "validated")
    summary["claims_total"] = len(claims)
    if intake_rows is not None:
        summary["intake"] = intake_rows
    return {"schema_version": VERSION, "status": "partial" if errors else "ok", "source_kind": source_kind,
            "claims": claims, "errors": errors, "merged_duplicates": merged,
            "uncovered_material_facts": uncovered_material_facts(text, candidates) if source_kind != "user_claim" else [],
            "semantic_response": summary, "field_origins": FIELD_ORIGINS,
            "note": "grounding and fidelity describe faithfulness to the source; they are not verdicts"}


def uncovered_material_facts(text: str, candidates: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Sentences that state a measured quantity (scale, unit or qualifier) but overlap no extracted claim.
    Reported for review (an extraction omission), never turned into claims here."""
    ranges = [list(r) for c in candidates for r in c.get("source_ranges") or []]
    out = []
    for a, b in extract_claims.sentence_spans(text):
        if any(x < b and a < y for x, y in ranges):
            continue
        measured = [q for q in quantities(text[a:b]) if q["unit"] != UNKNOWN or q["qualifier"] or q["value"] >= 1e3]
        measured = [q for q in measured if not (q["unit"] == UNKNOWN and not q["qualifier"] and 1500 <= q["value"] <= 2099
                                                and float(q["value"]).is_integer())]   # a bare year is not a measure
        if measured:
            out.append({"start": a, "end": b, "quantities": [q["text"] for q in measured]})
    return out


def understand_user_claim(claim_text: str, *, semantic_response: Any = None) -> dict[str, Any]:
    """A claim typed by the user. There is no article: the typed text itself is the only source, spans are
    offsets into that text (``span_basis: typed_text``), never into an article, and there are no pages.

    No model is called. ``semantic_response`` is accepted only from a caller that already has one (a recorded
    or synthetic response, or a future block of a request the check already makes); the product path passes
    none, so typed claims get deterministic understanding only and ``model_calls_added`` is 0. A reference
    the text leaves open ("it", "the company") stays requires_context: there is no context to resolve it."""
    stripped = (claim_text or "").strip()
    if not stripped:
        raise ValueError("empty claim")
    candidate = {"id": "u1", "source_quote": stripped, "source_ranges": [[0, len(stripped)]], "normalized_claim": stripped,
                 "fact_type": None}
    result = understand_candidates(stripped, [candidate], semantic_response=semantic_response, source_kind="user_claim",
                                   semantic_requested=semantic_response is not None)
    result["span_basis"] = "typed_text"
    for claim in result["claims"]:
        claim["source"]["span_basis"] = "typed_text"
        for sub in claim["atomic_subclaims"]:
            sub.setdefault("source", {"kind": "user_claim", "span_basis": "typed_text"})
    return result


# --------------------------------------------------------------------------- supported logical aggregation
_AGG_LABELS = frozenset({"supported", "refuted", "insufficient_evidence", "disputed", "not_verifiable"})


def aggregate(operator: str, child_labels: list[str], relation_label: str | None = None) -> dict[str, Any]:
    """Combine existing verdict labels of independently verified subclaims, only where logic allows it.

    and     : any refuted -> refuted; all supported -> supported; any disputed -> disputed; else insufficient_evidence
    because : as 'and' over the parts PLUS the causal link itself (relation_label); no link label -> insufficient_evidence
    or / if / compare / unknown : not aggregatable (the whole claim must be verified as one unit)
    The result is advisory input for a future planner; nothing here publishes a verdict."""
    if any(label not in _AGG_LABELS for label in child_labels + ([relation_label] if relation_label else [])):
        raise ValueError("labels must be existing verdict labels")
    if operator not in {"and", "because"} or not child_labels:
        return {"aggregatable": False, "label": None, "reason": f"operator {operator!r} needs whole-claim verification"}
    labels = list(child_labels)
    if operator == "because":
        labels.append(relation_label or "insufficient_evidence")
    if "refuted" in labels:
        label = "refuted"
    elif all(label == "supported" for label in labels):
        label = "supported"
    elif "disputed" in labels:
        label = "disputed"
    else:
        label = "insufficient_evidence"
    return {"aggregatable": True, "label": label, "reason": f"{operator} over {len(labels)} part(s)"}
