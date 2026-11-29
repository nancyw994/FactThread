"""Offline failure-mode analysis of the shipped (flags-off) iterative arm on the held-out sets v2 and v3.

    .venv/bin/python pipeline/failure_modes.py [--table out.csv] [--md out.md] [--json out.json]

No model, search or network call. Reads the saved ``pipeline_iterative.json`` of each run, Nancy's labels (the
labelling sheet), and the local page cache (to see what the fetched pages contain; page text is never written out).

Every claim that is wrong or has no verdict is put in exactly ONE bucket, by the first stage of the pipeline at which it
failed (final published state after the optional second retrieval round):

1. ``search``        no relevant source was found: no candidate/selected page on a suggested domain or with the claim's
                     key terms, or only the wrong article of the right domain;
2. ``fetch``         the relevant source was found but could not be read (fetch_failed / empty_body / truncated);
3. ``passage``       a relevant page was read, but the selected passages do not carry its relevant text (or none was
                     selected). Sub-type ``ie_label_no_passage``: gold is insufficient_evidence, so no text was missed,
                     but the pipeline publishes nothing instead of ``insufficient_evidence``;
4. ``citation``      the judge answered but the citation/validation layer blocked the verdict;
5. ``judge``         the passages were adequate and the judge's verdict still differs from the label;
6. ``ambiguity``     the judge's verdict is defensible: Nancy's label differs from the independent drafter's reading, or a
                     recorded manual call.

Heuristics (all deterministic): *key terms* of a claim are its numbers and its capitalised names/words (not at the start
of the sentence, minus a small stopword list), matched case- and accent-insensitively; a page is *relevant* when it
holds at least half of them (and at least 3), sits on a suggested domain and holds at least 35%, or yielded a
selected passage; selected passages
are *adequate* when they cover at least half of the key terms the relevant pages cover. A first run of these rules
(``strict=False``) put 16 claims in ``judge`` although the passages visibly lacked the claim's figures, so a second,
stricter pass (``strict=True``, the default; both are reported) adds two number rules: (a) if a majority of the claim's
*specific* numbers (two or more digits) appear on no relevant page, the relevant article was not found (``search``,
``relevant_page_lacks_claim_numbers``); (b) on a decisive label, passages must also contain every specific number the
relevant pages hold, else the claim is a ``passage`` miss (``passages_miss_numbers``). Where these cannot decide
(page text missing from the cache), the claim goes to ``MANUAL`` with the evidence written down; every call records its
``method`` (``heuristic`` or ``manual``) and ``evidence`` so the table can be audited. Thresholds were fixed before the
table was read. Nothing here changes a pipeline default.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

BUCKETS = ("search", "fetch", "passage", "citation", "judge", "ambiguity")
RUNS = {
    "v2": ("data/dev/eval/20261128T090235Z/fresh_set_v2/pipeline_iterative.json", "data/dev/eval/fresh_set_v2"),
    "v3": ("data/dev/eval/20261128T224608Z/pipeline_iterative.json", "data/dev/eval/fresh_set_v3"),
}
DECISIVE = ("supported", "refuted")
PAGE_FRACTION, PAGE_MIN_HITS, SUGGESTED_FRACTION, PASSAGE_RATIO = 0.5, 3, 0.35, 0.5
READ_OK = {"ok"}
STOP = {"the", "a", "an", "on", "in", "at", "it", "its", "he", "she", "his", "her", "they", "their", "this", "that",
        "these", "those", "after", "before", "during", "while", "but", "and", "or", "of", "for", "by", "with", "as",
        "from", "to", "is", "was", "were", "has", "had", "have", "not", "no", "both", "also", "only", "all", "one",
        "two", "when", "where", "which", "who", "whose", "than", "then", "there", "however", "since", "although"}

# (set, id) -> (bucket, sub-type, evidence). Only for claims the key-term heuristics cannot decide because the missing
# fact is a lower-case phrase or a date form; each call was verified by a regex over the cached page text (counts below).
MANUAL: dict[tuple[str, str], tuple[str, str, str]] = {
    ("v2", "fs10"): ("search", "fetched_pages_lack_claim_figure",
                     "'0.13' (cooler than 2024) appears on none of the 3 fetched Copernicus/EU pages (they give 0.01 C "
                     "below 2023); the passages hold 1.47 and 1850-1900; the judge's insufficient_evidence follows"),
    ("v2", "fs36"): ("search", "fetched_page_lacks_claim_fact",
                     "only one page (oracle.com) was read; 'long-term support' / 'LTS' occurs 0 times on it; the passage "
                     "gives the 16 September 2025 date only"),
    ("v3", "fs12"): ("search", "fetched_pages_lack_claim_fact",
                     "'9 July' / 'July 9' occurs on no fetched page (CNBC, brimco give $5T on 29 Oct and 79 trading "
                     "days only); the passages hold no 9 July date"),
    ("v3", "fs08"): ("passage", "passages_miss_content_words",
                     "'seventh' / 'eighth' / 'youngest' occur on the fetched pages (wikipedia 6, espn 3, ausopen-report "
                     "7 hits) but in none of the 2 selected passages"),
    ("v3", "fs21"): ("passage", "passages_miss_content_words",
                     "'seventh' / 'youngest' occur on the fetched pages (wikipedia 6, ausopen 3 and 1) but in none of the "
                     "2 selected passages"),
}


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"(?<=\d),(?=\d)", "", text.replace("’", "'")).lower()


def key_terms(claim: str) -> list[str]:
    """Numbers and capitalised words (not sentence-initial, not stopwords), folded and de-duplicated, in claim order."""
    terms: list[str] = []
    text = unicodedata.normalize("NFKD", claim or "").encode("ascii", "ignore").decode("ascii").replace("’", "'")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    for m in re.finditer(r"\d+(?:\.\d+)?|[A-Z][A-Za-z'\-]+", text):
        tok = m.group(0)
        if tok[0].isdigit():
            term = tok
        else:
            if m.start() == 0:
                continue
            term = re.sub(r"'s$", "", tok).lower()
            if term in STOP or len(term) < 3:
                continue
        term = term.lower()
        if term not in terms:
            terms.append(term)
    return terms


def present(term: str, text: str) -> bool:
    suffix = r"(?:st|nd|rd|th|s|%)?" if term[:1].isdigit() else ""   # 98 matches "98th", 5 matches "5%"
    return re.search(rf"(?<![a-z0-9]){re.escape(term)}{suffix}(?![a-z0-9])", text) is not None


def hits(terms: list[str], text: str) -> set[str]:
    folded = fold(text)
    return {t for t in terms if present(t, folded)}


def reg_domain(url: str) -> str:
    host = (urlparse(str(url)).netloc or "").lower().split(":")[0]
    parts = [p for p in host.split(".") if p and p != "www"]
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in {"co", "com", "org", "gov", "ac"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def suggested_domains(sheet_row: dict[str, str]) -> set[str]:
    return {reg_domain(u) for u in re.findall(r"https?://\S+", sheet_row.get("suggested_sources", ""))}


def _is_relevant_page(terms: list[str], text: str, on_suggested: bool) -> bool:
    n = len(hits(terms, text))
    if not terms:
        return False
    frac = n / len(terms)
    return (frac >= PAGE_FRACTION and n >= PAGE_MIN_HITS) or (on_suggested and frac >= SUGGESTED_FRACTION and n >= 2)


def round2_urls(record: dict[str, Any]) -> list[str]:
    return list(((record.get("retrieval_rounds") or {}).get("round2") or {}).get("new_urls") or [])


def classify(record: dict[str, Any], sheet_row: dict[str, str], bodies: dict[str, str],
             drafter_label: str | None = None, manual: dict[tuple[str, str], tuple[str, str, str]] | None = None,
             set_name: str = "", strict: bool = True) -> dict[str, Any] | None:
    """One bucket for a wrong / no-verdict claim; None when the claim is correct."""
    gold, verdict = sheet_row["human_label"], record.get("verdict")
    if verdict == gold:
        return None
    terms = key_terms(record["claim"])
    sug = suggested_domains(sheet_row)
    ev: list[str] = [f"gold={gold} published={verdict or 'none'}", f"{len(terms)} key terms"]
    base = {"set": set_name, "id": record["id"], "gold": gold, "verdict": verdict or "none",
            "search_status": record.get("search_status"), "fetch_status": record.get("fetch_status"),
            "judge_status": record.get("judge_status"), "validation_status": record.get("validation_status"),
            "round2": (record.get("retrieval_rounds") or {}).get("status"), "n_terms": len(terms),
            "suggested_domains": sorted(sug)}

    def done(bucket: str, sub: str, why: str, method: str = "heuristic") -> dict[str, Any]:
        return {**base, "bucket": bucket, "subtype": sub, "method": method, "evidence": "; ".join(ev + [why])}

    override = (manual or MANUAL).get((set_name, record["id"]))
    if override:
        return done(override[0], override[1], override[2], "manual")

    fetches = record.get("fetches") or []
    cands = record.get("candidates") or []
    selected = [s.get("url") for s in record.get("selected") or []] + round2_urls(record)
    page_info = []
    for f in fetches:
        body = bodies.get(f.get("content_sha256") or "") if f.get("fetch_status") in READ_OK else None
        page_info.append({"url": f.get("final_url") or f.get("url"), "status": f.get("fetch_status"), "body": body,
                          "suggested": reg_domain(f.get("final_url") or f.get("url") or "") in sug})
    ok_pages = [p for p in page_info if p["status"] in READ_OK]
    missing = [p for p in ok_pages if p["body"] is None]
    passage_urls = {str(q.get("url")) for q in record.get("passages") or []}
    rel_pages = [p for p in ok_pages if p["body"] is not None
                 and (_is_relevant_page(terms, p["body"], p["suggested"]) or p["url"] in passage_urls)]
    rel_failed = [p for p in page_info if p["status"] not in READ_OK and p["suggested"]]
    sugg_seen = [u for u in [c.get("url") for c in cands] + selected if reg_domain(str(u)) in sug]
    ev.append(f"{len(fetches)} fetches ({len(ok_pages)} ok, {len(missing)} ok without cached text), "
              f"suggested domains {sorted(sug)} seen in {len(sugg_seen)} candidate/selected urls")

    if record.get("search_status") not in (None, "ok"):
        return done("search", "search_unavailable", f"search_status={record.get('search_status')}")
    if not rel_pages and missing:
        return done("passage", "unverifiable_no_cached_text", "ok page text not in cache; heuristics cannot decide",
                    "heuristic")
    if not rel_pages:
        if rel_failed or (record.get("fetch_status") == "fetch_failed" and sugg_seen):
            bad = Counter(p["status"] for p in rel_failed)
            return done("fetch", "relevant_source_unreadable",
                        f"suggested-domain pages not readable {dict(bad)}; no readable relevant page")
        if not sugg_seen and not ok_pages:
            return done("fetch" if record.get("fetch_status") == "fetch_failed" else "search", "no_candidate",
                        "no readable page and no suggested-domain candidate")
        sub = "suggested_domain_wrong_article" if sugg_seen else "no_suggested_domain_candidate"
        best = max((len(hits(terms, p["body"])) for p in ok_pages if p["body"]), default=0)
        return done("search", sub, f"no fetched page reaches the relevance bar (best page holds {best}/{len(terms)} terms)")

    page_terms = set().union(*(hits(terms, p["body"]) for p in rel_pages))
    spec = [t for t in terms if t[0].isdigit() and len(re.sub(r"\D", "", t)) >= 2]
    if strict and spec and sum(1 for t in spec if t in page_terms) * 2 < len(spec):
        miss = [t for t in spec if t not in page_terms]
        return done("search", "relevant_page_lacks_claim_numbers", f"the claim's specific numbers {miss} appear on no "
                    f"relevant page ({len(spec) - len(miss)} of {len(spec)} found): the right article was not retrieved")
    passages = record.get("passages") or []
    ptext = " ".join(str(p.get("quote") or "") for p in passages)
    pass_terms = hits(terms, ptext) & page_terms
    ratio = (len(pass_terms) / len(page_terms)) if page_terms else 0.0
    ev.append(f"relevant pages {len(rel_pages)} hold {len(page_terms)} terms; {len(passages)} passage(s) cover "
              f"{len(pass_terms)} (ratio {ratio:.2f})")
    if not passages:
        if gold == "insufficient_evidence":
            return done("passage", "ie_label_no_passage", "gold is insufficient_evidence; no passage was selected, so "
                        "the pipeline published nothing instead of insufficient_evidence")
        return done("passage", "no_passage_selected", "relevant page read but no passage was selected")
    if ratio < PASSAGE_RATIO and gold in DECISIVE:
        return done("passage", "passages_miss_key_terms", f"selected passages cover under {PASSAGE_RATIO:.0%} of the "
                    "page's relevant terms")
    lost = [t for t in spec if t in page_terms and t not in pass_terms]
    if strict and lost and gold in DECISIVE:
        return done("passage", "passages_miss_numbers", f"the page holds the claim's numbers {lost} but no selected "
                    "passage does")
    if record.get("judge_status") == "validation_failed" or record.get("citation_passed") is False:
        return done("citation", "validation_failed", f"validation_status={record.get('validation_status')}")
    if record.get("judge_status") not in ("completed", None):
        return done("citation", f"judge_status_{record.get('judge_status')}", "judge did not complete")
    if drafter_label and drafter_label != gold:
        return done("ambiguity", "drafter_vs_human_label", f"independent drafter read the claim as {drafter_label}, "
                    f"Nancy as {gold}; published verdict is defensible")
    sub = "decisive_on_ie_label" if gold == "insufficient_evidence" else (
        "ie_despite_adequate_passages" if verdict == "insufficient_evidence" else "wrong_decisive_verdict")
    return done("judge", sub, "passages adequate, judge completed and validated, verdict differs from the label")


def _read_sheet(set_dir: Path) -> dict[str, dict[str, str]]:
    with open(set_dir / "labelling_sheet.csv", encoding="utf-8-sig", newline="") as f:
        return {r["id"]: r for r in csv.DictReader(f)}


def _drafter(set_dir: Path) -> dict[str, str]:
    data = json.loads((set_dir / "candidates.json").read_text(encoding="utf-8"))
    return {c["id"]: (c.get("drafter_suggestion") or {}).get("label") for c in data["cases"]}


def analyse(root: Path = ROOT, runs: dict[str, tuple[str, str]] = RUNS, strict: bool = True) -> dict[str, Any]:
    from citation_audit import page_bodies

    rows: list[dict[str, Any]] = []
    totals: dict[str, dict[str, int]] = {}
    for name, (run_rel, set_rel) in runs.items():
        data = json.loads((root / run_rel).read_text(encoding="utf-8"))
        sheet, drafter = _read_sheet(root / set_rel), _drafter(root / set_rel)
        n_wrong = 0
        for rec in data["claims"]:
            bodies = page_bodies(rec, root / "data/dev/url/cache")
            row = classify(rec, sheet[rec["id"]], bodies, drafter.get(rec["id"]), set_name=name,
                           strict=strict)
            if row:
                rows.append(row)
                n_wrong += 1
        totals[name] = {"claims": len(data["claims"]), "failed": n_wrong}
    return {"rows": rows, "totals": totals, "counts": counts(rows)}


def counts(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for key in sorted({r["set"] for r in rows}) + ["combined"]:
        sel = [r for r in rows if key == "combined" or r["set"] == key]
        c = Counter(r["bucket"] for r in sel)
        out[key] = {b: c.get(b, 0) for b in BUCKETS} | {"total": len(sel)}
    return out


def render_md(result: dict[str, Any]) -> str:
    c = result["counts"]
    lines = ["| bucket | v2 | v3 | combined |", "|---|---|---|---|"]
    for b in BUCKETS + ("total",):
        lines.append(f"| {b} | {c.get('v2', {}).get(b, 0)} | {c.get('v3', {}).get(b, 0)} | {c['combined'][b]} |")
    subs = Counter((r["bucket"], r["subtype"]) for r in result["rows"])
    lines += ["", "Sub-types: " + "; ".join(f"{b}/{s} {n}" for (b, s), n in sorted(subs.items()))]
    for key in sorted(c):
        if key == "combined":
            continue
        t = result["totals"][key]
        lines.append(f"- {key}: {t['failed']} of {t['claims']} claims wrong or without a verdict")
    return "\n".join(lines)


TABLE_FIELDS = ["set", "id", "gold", "verdict", "bucket", "subtype", "method", "search_status", "fetch_status",
                "judge_status", "validation_status", "round2", "n_terms", "suggested_domains", "evidence"]


def write_table(rows: list[dict[str, Any]], path: Path) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TABLE_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({**r, "suggested_domains": " ".join(r["suggested_domains"])})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--table", help="per-claim CSV (domains, statuses, counts only; no page text)")
    ap.add_argument("--md", help="write the summary table as markdown")
    ap.add_argument("--json", dest="json_out")
    args = ap.parse_args(argv)
    result = analyse()
    first = analyse(strict=False)
    md = render_md(result) + "\n\nFirst pass (strict=False, no number rules): " + json.dumps(first["counts"]["combined"])
    print(md)
    if args.table:
        write_table(result["rows"], Path(args.table))
    if args.md:
        Path(args.md).write_text(md + "\n", encoding="utf-8")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
