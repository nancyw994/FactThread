"""Slice 8: provenance / syndication clustering (stdlib only).

Group pages that come from the same origin so the claim card counts independent
origins, not raw URLs. Signals, all deterministic:

  * canonical URL (scheme/host normalized, tracking query dropped, ``www`` / trailing
    slash / ``.html``/``.txt`` stripped when comparing paths on the same publisher)
  * word-shingle Jaccard on boilerplate-stripped text
  * named wire or press-release bylines (AP, Reuters, AFP, PA, PR Newswire, Business Wire)
  * "according to X" only when X matches another page's publisher or named origin AND
    the texts also overlap
  * same registrable publisher plus high text overlap

It does **not** invent an upstream: a cluster's ``origin`` is a name taken from a byline
or a known official-document identity, or the publisher domain, or ``None`` (unknown).
A passing mention ("AP Photo", "Reuters" in a related-links module, a Reuters data
credit) is not a byline and does not name the origin.

Clustering is computed whenever page text is available and is shown on the card
(independence uses origin clusters). Changing a verdict or a skeptic corroboration
state is behind ``FACTTHREAD_PROVENANCE_VERDICTS`` (default off).
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

VERSION = "provenance-1"
ENV = "FACTTHREAD_PROVENANCE_VERDICTS"
SHINGLE_N = 5
# A priori thresholds, fixed before the labelled set was scored (docs/evaluation.md §3A.10).
MIN_SHINGLES = 16
MIN_CONTENT_WORDS = 24
SAME_TEXT_JACCARD = 0.50
SAME_TEXT_INTER = 30
SAME_PUBLISHER_JACCARD = 0.45
SAME_PUBLISHER_INTER = 30
WIRE_JACCARD = 0.18
WIRE_INTER = 15
# A page shorter than this (after stripping) is not compared by shingles; URL/path may still merge.
SHORT_WORDS = 24

TRACKING = frozenset({
    "fbclid", "gclid", "gclsrc", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "ott",
    "ref", "sref", "icid", "ncid", "ncid_source", "ocid", "sr_share", "share",
})
_NAV = re.compile(
    r"\b(skip to|sign in|log in|subscribe|cookie|newsletter|accept cookies|table of contents|"
    r"share this|advertisement|sign up|create an account|privacy policy|terms of (?:use|service))\b",
    re.I,
)
_WORD = re.compile(r"[^\W_]+(?:[-'\u2019][^\W_]+)*", re.UNICODE)
# Bylines in the lead (title + start of the body). "AP Photo" / a mid-article mention is not enough.
_WIRE = (
    (re.compile(r"\b(?:by\s+(?:the\s+)?)?associated press\b|\bby\s+ap news\b|\(ap\)", re.I), "associated_press"),
    (re.compile(r"\bby\s+reuters\b|\(reuters\)", re.I), "reuters"),
    (re.compile(r"\bagence france-presse\b|\bby\s+afp\b|\(afp\)", re.I), "afp"),
    (re.compile(r"\bpress association\b|\bpa media\b|\bby\s+pa\b", re.I), "press_association"),
    (re.compile(r"\bpr newswire\b", re.I), "pr_newswire"),
    (re.compile(r"\bbusiness wire\b", re.I), "business_wire"),
)
_ACCORDING = re.compile(
    r"\baccording to\s+(?:the\s+)?([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4})",
    re.I,
)
_PHOTO_ONLY = re.compile(r"\b(?:AP|Reuters|AFP)\s+Photo\b", re.I)


def verdicts_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Opt-in: allow provenance to adjust corroboration / published labels. Default off."""
    return str((os.environ if env is None else env).get(ENV) or "off").strip().lower() in {"on", "1", "true", "yes"}


# ------------------------------------------------------------------ URL / publisher

def canonical_url(url: str) -> str:
    """Stable document URL: lowercase host, drop ``www``, tracking params, fragment, trailing slash.

    ``http`` and ``https`` compare equal (normalized to https). Invalid or empty input is "".
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower() if parsed.scheme else "https"
    if scheme not in {"http", "https"}:
        return raw.lower().rstrip("/")
    host = (parsed.hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("amp."):
        host = host[4:]
    if host.startswith("m.") and host.count(".") >= 2:
        host = host[2:]
    port = parsed.port
    netloc = host
    if port and not (scheme == "http" and port == 80) and not (scheme == "https" and port == 443):
        netloc = f"{host}:{port}"
    path = parsed.path or "/"
    path = re.sub(r"/amp(?=/|$)", "", path)
    path = re.sub(r"/+", "/", path)
    if path != "/":
        path = path.rstrip("/")
    query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING and not k.lower().startswith("utm_") and k.lower() != "outputtype"
    ]
    return urlunsplit(("https", netloc, path or "/", urlencode(sorted(query)), ""))


def canonical_path(url: str) -> str:
    """Publisher + path with trailing ``.html`` / ``.htm`` / ``.txt`` removed (RFC-style mirrors)."""
    key = canonical_url(url)
    if not key:
        return ""
    parsed = urlsplit(key)
    path = re.sub(r"\.(?:html?|txt)$", "", parsed.path, flags=re.I)
    return urlunsplit((parsed.scheme, parsed.netloc, path or "/", parsed.query, ""))


def publisher(url: str) -> str:
    """Registrable publisher domain; falls back to the host without ``www``."""
    host = (urlsplit(url or "").hostname or "").lower().removeprefix("www.")
    if not host:
        return ""
    try:
        import source_verification

        return source_verification.registered_host(url) or host
    except Exception:
        return host


# ------------------------------------------------------------------ text

def content_text(text: str, title: str = "") -> str:
    """Boilerplate-stripped readable text. PDF bytes and empty input become ''."""
    raw = text or ""
    if raw.startswith("%PDF"):
        return ""
    chunks = [title] if title else []
    for line in re.split(r"[\n\r]+|(?<=[.!?])\s+", raw):
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        words = _WORD.findall(line)
        if len(words) < 6:
            continue
        if _NAV.search(line) and len(words) < 16:
            continue
        chunks.append(line)
    return " ".join(chunks)


def shingles(text: str, n: int = SHINGLE_N) -> set[tuple[str, ...]]:
    words = [w.lower().replace("\u2019", "'") for w in _WORD.findall(text)]
    if len(words) < n:
        return set()
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def jaccard(a: set[tuple[str, ...]], b: set[tuple[str, ...]]) -> tuple[float, int]:
    if not a or not b:
        return 0.0, 0
    inter = len(a & b)
    return inter / len(a | b), inter


# ------------------------------------------------------------------ attribution (no invented names)

def _lead(title: str, text: str, limit: int = 1600) -> str:
    return f"{title or ''}\n{(text or '')[:limit]}"


def wire_origin(title: str, text: str) -> str | None:
    """Named wire/press-release in the lead, or None. Photo credits and passing mentions do not count."""
    lead = _lead(title, text)
    # If the only hit is a photo credit, ignore it.
    stripped = _PHOTO_ONLY.sub(" ", lead)
    for pattern, name in _WIRE:
        if pattern.search(stripped):
            return name
    return None


def according_to(title: str, text: str) -> list[str]:
    """Surface forms after 'according to' in the lead, folded, with no guessed identity."""
    lead = _lead(title, text)
    out: list[str] = []
    for match in _ACCORDING.finditer(lead):
        name = re.sub(r"\s+", " ", match.group(1)).strip().lower().rstrip(".,;:")
        if name and name not in out and name not in {"him", "her", "them", "it", "this", "that", "the"}:
            out.append(name)
    return out


def _name_matches(mentioned: str, pub: str, origin: str | None) -> bool:
    mentioned = mentioned.lower()
    tokens = {mentioned, mentioned.replace(" ", "")}
    if origin and (origin.replace("_", " ") in mentioned or mentioned in origin.replace("_", " ")):
        return True
    host = (pub or "").lower()
    if not host:
        return False
    head = host.split(".")[0]
    return head in mentioned or mentioned in host or any(t and t in host for t in tokens)


# ------------------------------------------------------------------ documents / union-find

def _words(text: str) -> int:
    return len(_WORD.findall(text))


def document(url: str, *, final_url: str | None = None, title: str = "", text: str = "",
             quote: str = "", role: str = "auxiliary", source_id: str | None = None) -> dict[str, Any]:
    """One page (or citation) ready to cluster. Missing text is allowed; origin stays unknown."""
    raw = " ".join(p for p in (quote, text) if p)
    content = content_text(raw, title=title)
    origin = wire_origin(title, raw)  # bylines sit in the unstripped lead, so use raw+title
    return {
        "url": url,
        "final_url": final_url or url,
        "canonical": canonical_url(final_url or url) or canonical_url(url),
        "path_key": canonical_path(final_url or url) or canonical_path(url),
        "publisher": publisher(final_url or url) or publisher(url),
        "title": title,
        "role": role,
        "source_id": source_id,
        "content": content,
        "n_words": _words(content),
        "shingles": shingles(content),
        "wire": origin,
        "according_to": according_to(title, raw),
        "comparable": _words(content) >= SHORT_WORDS and len(shingles(content)) >= MIN_SHINGLES,
    }


def _reasons(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    """Why these two documents are the same origin, or empty (not a guess)."""
    reasons: list[str] = []
    if a["canonical"] and a["canonical"] == b["canonical"]:
        reasons.append("canonical_url")
    if a["path_key"] and a["path_key"] == b["path_key"]:
        reasons.append("canonical_path")
    jac, inter = jaccard(a["shingles"], b["shingles"])
    same_pub = bool(a["publisher"] and a["publisher"] == b["publisher"])
    if a["comparable"] and b["comparable"]:
        if jac >= SAME_TEXT_JACCARD and inter >= SAME_TEXT_INTER:
            reasons.append("near_duplicate_text")
        elif same_pub and jac >= SAME_PUBLISHER_JACCARD and inter >= SAME_PUBLISHER_INTER:
            reasons.append("same_publisher_reprint")
        wire = a["wire"] if a["wire"] and a["wire"] == b["wire"] else None
        if wire and jac >= WIRE_JACCARD and inter >= WIRE_INTER:
            reasons.append(f"shared_wire:{wire}")
        # according-to links a reprint to the named publisher/origin, not two loose mentions
        if jac >= WIRE_JACCARD and inter >= WIRE_INTER:
            for name in a["according_to"]:
                if _name_matches(name, b["publisher"], b["wire"]):
                    reasons.append("according_to")
                    break
            else:
                for name in b["according_to"]:
                    if _name_matches(name, a["publisher"], a["wire"]):
                        reasons.append("according_to")
                        break
    return reasons


def cluster(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """Union-find clustering. Returns clusters plus a per-url assignment. Pure."""
    n = len(docs)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    pair_reasons: dict[tuple[int, int], list[str]] = {}
    for i in range(n):
        for j in range(i + 1, n):
            why = _reasons(docs[i], docs[j])
            if why:
                union(i, j)
                pair_reasons[(i, j)] = why

    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)

    clusters: list[dict[str, Any]] = []
    assignment: dict[str, str] = {}
    for idx, members in enumerate(sorted(groups.values(), key=lambda m: docs[m[0]]["canonical"] or docs[m[0]]["url"]), start=1):
        cid = f"origin_{idx}"
        wires = [docs[i]["wire"] for i in members if docs[i]["wire"]]
        # A named origin is used only if at least one member actually carries that byline
        # (never inferred from similarity alone).
        origin = wires[0] if wires and all(w == wires[0] for w in wires) else (wires[0] if len(set(wires)) == 1 else None)
        if origin is None and len(members) > 1:
            # Official-document / exact-URL clusters: origin stays unknown unless a byline exists.
            pubs = {docs[i]["publisher"] for i in members if docs[i]["publisher"]}
            origin_kind = "unknown"
            origin = None
            if len(pubs) == 1 and all(not docs[i]["wire"] for i in members):
                # same publisher, no wire: we know the publisher, not a hidden upstream
                origin_kind = "publisher"
                origin = next(iter(pubs))
        elif origin:
            origin_kind = "wire"
        else:
            pubs = {docs[i]["publisher"] for i in members if docs[i]["publisher"]}
            origin_kind = "publisher" if len(pubs) == 1 else "unknown"
            origin = next(iter(pubs)) if origin_kind == "publisher" else None
        why = sorted({r for (i, j), rs in pair_reasons.items() if find(i) == find(members[0]) and find(j) == find(members[0]) for r in rs})
        urls = []
        for i in members:
            u = docs[i]["final_url"] or docs[i]["url"]
            if u and u not in urls:
                urls.append(u)
            if docs[i]["url"]:
                assignment[docs[i]["url"]] = cid
            if docs[i]["final_url"]:
                assignment[docs[i]["final_url"]] = cid
        # Trusted only when every member had enough text, or a hard URL signal merged them.
        url_merged = any(r in {"canonical_url", "canonical_path"} for r in why)
        trusted = all(docs[i]["comparable"] for i in members) or (url_merged and len(members) > 1)
        clusters.append({
            "id": cid,
            "origin": origin,
            "origin_kind": origin_kind,
            "origin_status": "attributed" if origin_kind == "wire" else ("publisher" if origin_kind == "publisher" else "unknown"),
            "reasons": why,
            "urls": urls,
            "members": len(urls),
            "trusted": trusted,
        })
    return {"version": VERSION, "clusters": clusters, "assignment": assignment, "n_documents": n}


# ------------------------------------------------------------------ record / card

def _bodies(record: dict[str, Any], bodies: Mapping[str, str] | None = None) -> dict[str, str]:
    found: dict[str, str] = {}
    if bodies:
        found.update({k: v for k, v in bodies.items() if v})
    try:
        import citation_audit

        found.update({k: v for k, v in (citation_audit.page_bodies(record) or {}).items() if v})
    except Exception:
        pass
    for fetched in record.get("fetches") or []:
        for key in (fetched.get("url"), fetched.get("final_url"), fetched.get("content_sha256")):
            if key and fetched.get("body") and key not in found:
                found[str(key)] = str(fetched["body"])
    return found


def documents_for(record: dict[str, Any], bodies: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """One document per fetched or cited URL (fetches first, citations fill gaps)."""
    text = _bodies(record, bodies)
    docs: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(url: str, **kwargs: Any) -> None:
        key = canonical_url(url) or url
        if not url or key in seen:
            return
        seen.add(key)
        docs.append(document(url, **kwargs))

    for fetched in record.get("fetches") or []:
        url = fetched.get("final_url") or fetched.get("url") or ""
        body = ""
        for key in (fetched.get("content_sha256"), fetched.get("url"), fetched.get("final_url"), url):
            if key and text.get(str(key)):
                body = text[str(key)]
                break
        quote = str((fetched.get("passage") or {}).get("quote") or "")
        add(url, final_url=fetched.get("final_url") or url, title=str(fetched.get("title") or ""),
            text=body, quote=quote, source_id=fetched.get("source_id"))
    return docs


def for_record(record: dict[str, Any], bodies: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Cluster the record's pages. Safe to call with missing bodies (origins stay unknown)."""
    docs = documents_for(record, bodies)
    result = cluster(docs) if docs else {"version": VERSION, "clusters": [], "assignment": {}, "n_documents": 0}
    result["cited"] = _cited_view(record, result)
    return result


def _cited_view(record: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    refs = list(record.get("evidence_refs") or [])
    assignment = result.get("assignment") or {}
    roles = {canonical_url(s.get("url") or ""): s.get("role") for s in record.get("sources") or []}
    cited_ids: list[str] = []
    analysed = 0
    unanalysed = 0
    by_id = {c["id"]: c for c in result.get("clusters") or []}
    for ref in refs:
        url = ref.get("url") or ""
        cid = assignment.get(url) or assignment.get(canonical_url(url))
        role = roles.get(canonical_url(url)) or ref.get("role")
        if role == "input_article":
            continue
        if not cid:
            unanalysed += 1
            continue
        if cid not in cited_ids:
            cited_ids.append(cid)
        cluster = by_id.get(cid) or {}
        if cluster.get("trusted"):
            analysed += 1
        else:
            unanalysed += 1
    # Bounds: an untrusted citation might still belong to one of the trusted clusters.
    trusted_ids = [cid for cid in cited_ids if (by_id.get(cid) or {}).get("trusted")]
    n_trusted, n_untrusted = len(trusted_ids), unanalysed
    min_origins, max_origins = n_trusted, n_trusted + n_untrusted
    if max_origins <= 1:
        level, independent = "low", max_origins
    elif min_origins >= 2:
        level, independent = "medium", n_trusted  # at least this many, even if untrusted ones merge
    else:
        level, independent = "unknown", None
    return {"cluster_ids": cited_ids, "n_clusters": len(cited_ids), "independent_origins": independent,
            "level": level, "unanalysed": unanalysed, "min_origins": min_origins, "max_origins": max_origins}


def independence(cited: dict[str, Any]) -> tuple[str, str]:
    """(level, Chinese note) for the card's independence dimension."""
    n = cited.get("independent_origins")
    level = cited.get("level") or "unknown"
    raw_ids = cited.get("cluster_ids") or []
    unanalysed = cited.get("unanalysed") or 0
    if level == "low":
        if not raw_ids and not unanalysed:
            return "low", "引用全部来自输入文章或同一站点。"
        return "low", "引用全部来自同一来源（已按转载、镜像或共同上游归并，不把重复链接算作独立来源）。"
    if level == "medium" and n:
        return "medium", f"来自 {n} 个相互独立的来源（已按转载和共同上游归并，不把同一原文的多个网址算作多个来源）。"
    return "unknown", "未能判定这些页面是否来自同一上游；未知来源保持未知，不把未核对的网址算作独立来源。"


# ------------------------------------------------------------------ optional verdict hook

def apply(record: dict[str, Any], *, bodies: Mapping[str, str] | None = None, affect_verdicts: bool | None = None) -> dict[str, Any]:
    """Write ``record['provenance']``. With the flag on, S1 corroboration is dropped when both arms cite one origin."""
    block = for_record(record, bodies)
    record["provenance"] = block
    if affect_verdicts is None:
        affect_verdicts = verdicts_enabled()
    if affect_verdicts:
        _adjust_adjudication(record, block)
    return block


def _adjust_adjudication(record: dict[str, Any], block: dict[str, Any]) -> None:
    """If skeptic S1 'corroborated' rests on the same origin, record it as not independent (S2).

    The published verdict is unchanged (the primary label stands). This only corrects the
    corroboration claim. Other verdict rules are not added here.
    """
    adj = record.get("adjudication") or {}
    if adj.get("rule") != "S1" or adj.get("state") != "corroborated":
        return
    assignment = block.get("assignment") or {}
    primary_urls = [r.get("url") for r in (record.get("primary_outcome") or {}).get("evidence_refs") or record.get("evidence_refs") or []]
    counter_urls = [r.get("url") for r in ((record.get("counter_search") or {}).get("evidence_refs") or [])]
    p = {assignment.get(u) or assignment.get(canonical_url(u or "")) for u in primary_urls if u}
    c = {assignment.get(u) or assignment.get(canonical_url(u or "")) for u in counter_urls if u}
    p.discard(None)
    c.discard(None)
    if p and c and p == c:
        adj = dict(adj)
        adj["rule"] = "S2"
        adj["state"] = "counter_same_origin"
        adj["provenance_note"] = "The counter arm cited the same origin cluster as the primary arm, so it is not counted as independent corroboration."
        record["adjudication"] = adj

