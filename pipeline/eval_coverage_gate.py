"""Offline gate for FACTTHREAD_PASSAGE_COVERAGE (docs/evaluation.md §3A.9f). No model, search or network call.

    .venv/bin/python pipeline/eval_coverage_gate.py snapshot-off --out data/dev/eval/coverage_gate/off_before.json
    .venv/bin/python pipeline/eval_coverage_gate.py gate --before data/dev/eval/coverage_gate/off_before.json \
        [--md out.md] [--json out.json]

Replays passage selection for every claim of the saved flags-off ``iterative`` runs on fresh_set_v2 and fresh_set_v3 from
the local page cache (pages whose content hash no longer matches the saved fetch log are ignored), with the flag off and
on, with the claim-level rule of the §3A.9f amendment (``passage-coverage-2``). The three pre-registered checks (thresholds
fixed in §3A.9f before any code existed, not tuned):

1. flag off: selections are byte-identical to those produced by the code before the flag existed (``snapshot-off`` was run
   on that code; only hashes of passage text are stored);
2. flag on: at least 24 of the 29 decisive-label passage failures of ``failure_modes`` are *fully covered* (the selected
   passages hold every specific number, two or more digits, that the claim's relevant pages hold);
3. flag on: claims whose flag-off passages already hold all of those numbers have byte-identical selections (exactly 0 change).

Also reported: passages and characters per claim, flag off vs on, because judge tokens matter for the later rule. The
packet budget of the real flow (primaries first, extras dropped when they would not fit ``CONTEXT_LIMIT - EXTRA_MARGIN``)
is applied. Gate output holds counts and ids only; no page text is written.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import os
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

FLAG = "FACTTHREAD_PASSAGE_COVERAGE"
OTHER_FLAGS = ("FACTTHREAD_PASSAGE_FALLBACK", "FACTTHREAD_CITATION_SUBSPAN")
MIN_FULLY_COVERED = 24     # of the 29 decisive passage failures (pre-registered)
DECISIVE_PASSAGE_SUBTYPES = ("no_passage_selected", "passages_miss_numbers", "passages_miss_key_terms",
                             "passages_miss_content_words")
CACHE = ROOT / "data/dev/url/cache"


@contextlib.contextmanager
def flags(coverage: bool):
    before = {k: os.environ.get(k) for k in (FLAG, *OTHER_FLAGS)}
    for k in OTHER_FLAGS:
        os.environ[k] = "off"
    os.environ[FLAG] = "on" if coverage else "off"
    try:
        yield
    finally:
        for k, v in before.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def load_page(fetch: dict[str, Any], cache: Path = CACHE) -> dict[str, Any] | None:
    sha = fetch.get("content_sha256")
    if not sha or fetch.get("fetch_status") != "ok":
        return None
    for u in (fetch.get("url"), fetch.get("final_url")):
        if not u:
            continue
        path = cache / "pages" / f"{hashlib.sha256(str(u).encode('utf-8')).hexdigest()}.json"
        try:
            page = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        body = page.get("body")
        if isinstance(body, str) and hashlib.sha256(body.encode("utf-8")).hexdigest() == sha:
            return page
    return None


def select_for_claim(record: dict[str, Any], cache: Path = CACHE) -> dict[str, Any]:
    """Replay the shipped per-page selection for one claim: [primary of each page], then extras that fit the packet."""
    import acquire_url
    import search_evidence

    primaries: list[dict[str, Any]] = []
    extras: list[dict[str, Any]] = []
    pages: list[dict[str, Any]] = []
    loaded: list[dict[str, Any]] = []
    for fetch in record.get("fetches") or []:
        page = load_page(fetch, cache)
        if page is None:
            continue
        loaded.append(page)
        row = acquire_url.evidence_for_claim(record["claim"], page, claim_id=record["id"])
        got = row.get("passages") or [] if row.get("status") == "ready" else []
        url = page.get("final_url") or fetch.get("url")
        pages.append({"url": url, "sha": fetch.get("content_sha256"), "n": len(got)})
        for i, p in enumerate(got):
            item = {"url": url, "start": p["start"], "end": p["end"], "quote": p["quote"],
                    "selector": p.get("selector")}
            (primaries if i == 0 else extras).append(item)
    import recovery

    if recovery.coverage_enabled():   # claim level (recovery.claim_coverage), exactly as search_evidence applies it
        cov = [{"url": pg["final_url"] if pg.get("final_url") else pg.get("url"), "source_id": pg.get("source_id"),
                "body": pg["body"]} for pg in loaded]
        room0 = acquire_url.CONTEXT_LIMIT - search_evidence.EXTRA_MARGIN - sum(len(p["quote"]) for p in primaries)
        for item in recovery.claim_coverage(record["claim"], cov, primaries, room0):
            item = {"url": item["url"], "start": item["start"], "end": item["end"], "quote": item["quote"],
                    "selector": item["selector"]}
            (extras if primaries else primaries).append(item)
    room = acquire_url.CONTEXT_LIMIT - search_evidence.EXTRA_MARGIN - sum(len(p["quote"]) for p in primaries)
    kept = list(primaries)
    for extra in extras:
        if len(extra["quote"]) <= room:
            kept.append(extra)
            room -= len(extra["quote"])
    return {"pages": pages, "passages": kept}


def digest(sel: dict[str, Any]) -> str:
    """Hash of the selection without storing any page text."""
    canon = [{"pages": sel["pages"], "passages": [(p["url"], p["start"], p["end"],
              hashlib.sha256(p["quote"].encode("utf-8")).hexdigest(), p.get("selector")) for p in sel["passages"]]}]
    return hashlib.sha256(json.dumps(canon, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def runs() -> dict[str, tuple[Path, Path]]:
    import failure_modes as fm
    return {k: (ROOT / run, ROOT / sd) for k, (run, sd) in fm.RUNS.items()}


def claims_of(name: str) -> list[dict[str, Any]]:
    run, _ = runs()[name]
    return json.loads(run.read_text(encoding="utf-8"))["claims"]


def snapshot_off() -> dict[str, str]:
    out: dict[str, str] = {}
    with flags(False):
        for name in runs():
            for rec in claims_of(name):
                out[f"{name}:{rec['id']}"] = digest(select_for_claim(rec))
    return out


def needed_numbers(record: dict[str, Any], cache: Path = CACHE) -> tuple[list[str], list[str]]:
    """(specific numbers of the claim that the relevant pages hold, the claim's specific numbers)."""
    import failure_modes as fm

    terms = fm.key_terms(record["claim"])
    spec = [t for t in terms if t[0].isdigit() and len(fm.re.sub(r"\D", "", t)) >= 2]
    passage_urls = {str(q.get("url")) for q in record.get("passages") or []}
    held: set[str] = set()
    for f in record.get("fetches") or []:
        page = load_page(f, cache)
        if page is None:
            continue
        url = page.get("final_url") or f.get("url")
        if fm._is_relevant_page(terms, page["body"], False) or str(url) in passage_urls:
            held |= fm.hits(terms, page["body"])
    return [t for t in spec if t in held], spec


def covered(record: dict[str, Any], sel: dict[str, Any], need: list[str]) -> bool:
    import failure_modes as fm

    text = " ".join(p["quote"] for p in sel["passages"])
    return set(need) <= fm.hits(need, text) if need else True


def decisive_failures() -> set[str]:
    path = ROOT / "data/dev/eval/failure_modes/per_claim.csv"
    with open(path, encoding="utf-8", newline="") as f:
        return {f"{r['set']}:{r['id']}" for r in csv.DictReader(f)
                if r["bucket"] == "passage" and r["subtype"] in DECISIVE_PASSAGE_SUBTYPES}


def size(sel: dict[str, Any]) -> tuple[int, int]:
    return len(sel["passages"]), sum(len(p["quote"]) for p in sel["passages"])


def gate(before: dict[str, str]) -> dict[str, Any]:
    targets = decisive_failures()
    per: dict[str, Any] = {}
    for name in runs():
        for rec in claims_of(name):
            key = f"{name}:{rec['id']}"
            with flags(False):
                off = select_for_claim(rec)
            with flags(True):
                on = select_for_claim(rec)
            need, spec = needed_numbers(rec)
            per[key] = {"off_digest": digest(off), "on_digest": digest(on), "need": need,
                        "complete_off": covered(rec, off, need), "covered_on": covered(rec, on, need),
                        "covered_off": covered(rec, off, need), "off": size(off), "on": size(on), "n_need": len(need)}
    off_identical = [k for k, v in per.items() if before.get(k) == v["off_digest"]]
    missing_before = sorted(set(per) - set(before))
    already = [k for k, v in per.items() if v["complete_off"]]
    changed_complete = [k for k in already if per[k]["on_digest"] != per[k]["off_digest"]]
    tgt = sorted(targets)
    tgt_cov_on = [k for k in tgt if per[k]["covered_on"]]
    tgt_cov_off = [k for k in tgt if per[k]["covered_off"]]

    def stats(keys: list[str], which: str) -> dict[str, Any]:
        n = [per[k][which][0] for k in keys]
        c = [per[k][which][1] for k in keys]
        return {"claims": len(keys), "passages_mean": round(statistics.mean(n), 2) if n else 0,
                "chars_mean": round(statistics.mean(c)) if c else 0, "chars_median": round(statistics.median(c)) if c else 0,
                "chars_max": max(c) if c else 0}
    allk = sorted(per)
    changed = [k for k in allk if per[k]["on_digest"] != per[k]["off_digest"]]
    out = {
        "check1_off_byte_identical": {"claims": len(per), "identical": len(off_identical), "missing_before": missing_before,
                                      "pass": len(off_identical) == len(per)},
        "check2_decisive_fully_covered": {"targets": len(tgt), "covered_on": len(tgt_cov_on), "covered_off": len(tgt_cov_off),
                                          "threshold": MIN_FULLY_COVERED, "not_covered_on": sorted(set(tgt) - set(tgt_cov_on)),
                                          "pass": len(tgt) == 29 and len(tgt_cov_on) >= MIN_FULLY_COVERED},
        "check3_complete_unchanged": {"already_complete": len(already), "changed": changed_complete,
                                      "pass": not changed_complete},
        "claims_changed_by_flag": changed,
        "growth_all_claims": {"off": stats(allk, "off"), "on": stats(allk, "on")},
        "growth_changed_claims": {"off": stats(changed, "off"), "on": stats(changed, "on")},
        "growth_decisive_targets": {"off": stats(tgt, "off"), "on": stats(tgt, "on")},
    }
    out["pass"] = all(out[k]["pass"] for k in ("check1_off_byte_identical", "check2_decisive_fully_covered",
                                               "check3_complete_unchanged"))
    return out


def render_md(g: dict[str, Any]) -> str:
    c1, c2, c3 = g["check1_off_byte_identical"], g["check2_decisive_fully_covered"], g["check3_complete_unchanged"]
    lines = [f"- check 1 (flag off byte-identical to pre-flag code): {c1['identical']}/{c1['claims']} claims — {'PASS' if c1['pass'] else 'FAIL'}",
             f"- check 2 (decisive passage failures fully covered with the flag on): {c2['covered_on']}/{c2['targets']} (threshold {c2['threshold']}; flag off {c2['covered_off']}) — {'PASS' if c2['pass'] else 'FAIL'}; not covered: {', '.join(c2['not_covered_on']) or 'none'}",
             f"- check 3 (already-complete claims unchanged): {c3['already_complete']} claims already complete, {len(c3['changed'])} changed — {'PASS' if c3['pass'] else 'FAIL'}",
             f"- claims whose selection the flag changes: {len(g['claims_changed_by_flag'])}",
             f"- **gate: {'PASS' if g['pass'] else 'FAIL'}**", "", "| group | off passages / chars (mean, median, max) | on passages / chars |", "|---|---|---|"]
    for label, key in (("all 80 claims", "growth_all_claims"), ("claims the flag changes", "growth_changed_claims"),
                       ("29 decisive targets", "growth_decisive_targets")):
        o, n = g[key]["off"], g[key]["on"]
        lines.append(f"| {label} (n={o['claims']}) | {o['passages_mean']} / {o['chars_mean']}, {o['chars_median']}, {o['chars_max']} | {n['passages_mean']} / {n['chars_mean']}, {n['chars_median']}, {n['chars_max']} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot-off")
    s.add_argument("--out", required=True)
    g = sub.add_parser("gate")
    g.add_argument("--before", required=True)
    g.add_argument("--md")
    g.add_argument("--json", dest="json_out")
    args = ap.parse_args(argv)
    if args.cmd == "snapshot-off":
        snap = snapshot_off()
        Path(args.out).write_text(json.dumps(snap, indent=1, sort_keys=True), encoding="utf-8")
        print(f"wrote {len(snap)} claim digests to {args.out}")
        return 0
    before = json.loads(Path(args.before).read_text(encoding="utf-8"))
    result = gate(before)
    md = render_md(result)
    print(md)
    if args.md:
        Path(args.md).write_text(md + "\n", encoding="utf-8")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(result, indent=1), encoding="utf-8")
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
