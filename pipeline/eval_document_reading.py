"""Offline diagnostic for the document-reading strategies (``document_reading.py``). DEVELOPMENT EVIDENCE ONLY.

    .venv/bin/python pipeline/eval_document_reading.py [--out ~/.factthread_local/document_reading_diag]

No model, search or network call. Reads the saved iterative records of v1-v4 (v4 without the unsettled fs17 / fs38) and
the local page cache, both read-only. v1-v4 are consumed sets: nothing here is a held-out score, and nothing here
measures judge quality, post-judge citation validity or live latency. Term coverage uses the key-term definition of
``failure_modes.key_terms`` / ``present`` (numbers and capitalised names): a LEXICAL PROXY, not semantic proof that a
packet supports or refutes a claim. Token counts use the ``iterative.estimate_tokens`` convention (an estimate).
Packet build time is an offline microbenchmark on this machine. Outputs never include page text and are refused inside
the repository's ``data/`` folder.
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import document_reading as dr  # noqa: E402
import failure_modes as fm  # noqa: E402
import passages as ranked  # noqa: E402

RUNS = {
    "v1": "data/dev/eval/20261128T062855Z/fresh_set_v1/pipeline_iterative.json",
    "v2": "data/dev/eval/20261128T090235Z/fresh_set_v2/pipeline_iterative.json",
    "v3": "data/dev/eval/20261128T224608Z/pipeline_iterative.json",
    "v4": "data/dev/eval/20261129T054246Z/pipeline_iterative.json",
}
EXCLUDE = {("v4", "fs17"), ("v4", "fs38")}  # v4 is paused; these two are never completed or probed
CACHE = ROOT / "data" / "dev" / "url" / "cache"
DEFAULT_OUT = Path.home() / ".factthread_local" / "document_reading_diag"
ARMS = ("passage_stored", "passage_replay", "full_document", "full_document_refuse", "chunked", "chunked_4k")
DECISIVE = ("supported", "refuted")


def guard_out(path: Path) -> Path:
    path = Path(path).expanduser().resolve()
    forbidden = (ROOT / "data").resolve()
    if path == forbidden or forbidden in path.parents:
        raise SystemExit(f"refusing to write inside {forbidden}")
    return path


def load_records(root: Path = ROOT) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for name, rel in RUNS.items():
        data = json.loads((root / rel).read_text(encoding="utf-8"))
        out += [(name, r) for r in data["claims"] if (name, r["id"]) not in EXCLUDE]
    return out


def record_pages(record: dict[str, Any], cache: Path = CACHE) -> list[dict[str, Any]]:
    """One page per distinct fetch: the cached page (hash-verified) or an operational-failure stub."""
    pages, seen = [], set()
    for f in record.get("fetches") or []:
        key = f.get("final_url") or f.get("url")
        if key in seen:
            continue
        seen.add(key)
        if f.get("fetch_status") in dr.READ_OK:
            page = dr.load_cached_page(f, cache)
            pages.append(page if page else {**f, "fetch_status": "cache_missing", "body": None})
        else:
            pages.append({**f, "body": None})
    return pages


def _arm(name: str, claim: str, pages: list[dict[str, Any]], passages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if name == "passage_stored":
        return [dr.read_stored_passages(p, passages) for p in pages]
    if name == "passage_replay":
        return [dr.read_passages(claim, p) for p in pages]
    if name == "full_document":
        return [dr.read_full_document(p) for p in pages]
    if name == "full_document_refuse":
        return [dr.read_full_document(p, on_overflow="refuse") for p in pages]
    if name == "chunked":
        return [dr.read_chunked(p) for p in pages]
    if name == "chunked_4k":
        return [dr.read_chunked(p, chunk_chars=4000) for p in pages]
    raise ValueError(name)


def _locate(term: str, body: str, claim: str, selected: list[tuple[int, int]]) -> str:
    """Where a claim number that the passages lack sits on the page, by the shipped selector's own unit rules."""
    best = "only_outside_selector_units"  # headings, link rows, tables / low-letter lines, short lines
    for unit in ranked.units(body):
        if not fm.present(term, fm.fold(unit["text"])):
            continue
        if any(unit["start"] < e and s < unit["end"] for s, e in selected):
            continue
        if ranked.passes_gate(claim, unit["text"]):
            return "in_gate_passing_unit_not_selected"
        best = "in_unit_failing_token_share_gate"
    return best


def analyse_claim(set_name: str, record: dict[str, Any], cache: Path = CACHE) -> dict[str, Any]:
    claim = record["claim"]
    pages = record_pages(record, cache)
    stored = [p for p in record.get("passages") or [] if isinstance(p, dict)]
    terms = fm.key_terms(claim)
    spec = [t for t in terms if t[0].isdigit() and len("".join(c for c in t if c.isdigit())) >= 2]
    ok = [p for p in pages if not dr._failure(p)]
    passage_sids = {p.get("source_id") for p in stored}
    relevant = [p for p in ok if fm._is_relevant_page(terms, p["body"], False) or p.get("source_id") in passage_sids]
    page_terms = set().union(*(fm.hits(terms, p["body"]) for p in relevant)) if relevant else set()
    row: dict[str, Any] = {
        "set": set_name, "id": record["id"], "gold": record.get("human_label"), "verdict": record.get("verdict"),
        "pages": len(pages), "pages_read": len(ok), "pages_relevant": len(relevant),
        "operational": dict(Counter(dr._failure(p) for p in pages if dr._failure(p))),
        "fetch_truncated_pages": sum(1 for p in ok if p.get("truncated")),
        "doc_chars": sum(len(p["body"]) for p in ok), "n_terms": len(terms), "n_spec": len(spec),
        "page_terms": len(page_terms), "page_spec": sum(1 for t in spec if t in page_terms),
        "stored_passages": len(stored), "arms": {},
    }
    for arm in ARMS:
        t0 = time.perf_counter()
        readings = _arm(arm, claim, pages, stored)
        for reading, page in zip(readings, pages):
            dr.verify_reading(reading, page["body"] or "")
        plan = dr.plan_packets(claim, [r for r in readings if r["status"] == "ready"])
        ms = (time.perf_counter() - t0) * 1000
        text = dr.packet_text(plan)
        got = fm.hits(terms, text) & page_terms if page_terms else set()
        cov = [r["coverage"] for r in readings if r.get("coverage") and r["status"] != "operational_failure"]
        row["arms"][arm] = {
            "segments": sum(len(r["segments"]) for r in readings),
            "segments_verified": sum(len(r["segments"]) for r in readings),  # verify_reading raised otherwise
            "included_chars": sum(c["included_chars"] for c in cov),
            "unread_text_chars": sum(c["unread_text_chars"] for c in cov),
            "docs_whole_body_read": sum(1 for c in cov if c["read_whole_stored_body"]),
            "docs_over_budget_refused": sum(1 for r in readings if r["status"] == "over_budget"),
            "docs_escalated_to_chunks": sum(1 for r in readings if r.get("escalated_from")),
            "docs_no_passage": sum(1 for r in readings if r["status"] == "no_passage"),
            "hard_cuts": sum(r.get("hard_cuts", 0) for r in readings),
            "judge_calls": plan["judge_calls"],
            "est_tokens_total": plan["estimated_tokens_total"],
            "est_tokens_max_packet": max(plan["estimated_tokens"], default=0),
            "packets_over_token_cap": plan["over_token_cap"],
            "page_terms_in_packet": len(got),
            "page_spec_lost": sorted(t for t in spec if t in page_terms and t not in got),
            "build_ms": round(ms, 2),
        }
    stored_keys = sorted((p.get("source_id"), p.get("start"), p.get("end")) for p in stored)
    replay_keys = sorted((r["document"]["source_id"], s["start"], s["end"])
                         for r in _arm("passage_replay", claim, pages, stored) for s in r["segments"])
    row["passage_replay_matches_stored"] = stored_keys == replay_keys
    row["max_doc_chars"] = max((len(p["body"]) for p in ok), default=0)
    lost = row["arms"]["passage_stored"]["page_spec_lost"]
    if stored and lost and row["gold"] in DECISIVE:
        sel = {}
        for p in stored:
            sel.setdefault(p.get("source_id"), []).append((p["start"], p["end"]))
        where = {}
        for t in lost:
            places = [_locate(t, p["body"], claim, sel.get(p.get("source_id"), [])) for p in relevant
                      if fm.present(t, fm.fold(p["body"]))]
            order = ("in_gate_passing_unit_not_selected", "in_unit_failing_token_share_gate", "only_outside_selector_units")
            where[t] = next((o for o in order if o in places), "not_located")
            where[t + "@page_with_passage"] = any(p.get("source_id") in sel and fm.present(t, fm.fold(p["body"])) for p in relevant)
        row["passage_miss_location"] = where
    if not stored and relevant:
        row["no_passage_gate_unit_exists"] = any(
            ranked.passes_gate(claim, u["text"]) for p in relevant for u in ranked.units(p["body"]))
    return row


def calibration(records: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """Estimator vs provider-reported prompt tokens, single-call round-1 judges with stored passages only."""
    ratios = []
    for _, r in records:
        usage = r.get("call_usage") or {}
        reqs = r.get("judge_requests") or []
        if usage.get("calls") != 1 or len(reqs) != 1 or not isinstance(usage.get("prompt_tokens"), int):
            continue
        if (r.get("retrieval_rounds") or {}).get("rounds_run", 1) != 1 or not r.get("passages"):
            continue
        est = dr.estimate_tokens(r["claim"], r["passages"]) - dr.iterative.COMPLETION_ALLOWANCE
        ratios.append(est / usage["prompt_tokens"])
    if not ratios:
        return {"n": 0}
    return {"n": len(ratios), "median_estimate_over_reported": round(statistics.median(ratios), 3),
            "min": round(min(ratios), 3), "max": round(max(ratios), 3)}


def _q(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def summarise(rows: list[dict[str, Any]], calib: dict[str, Any]) -> dict[str, Any]:
    arms = {}
    with_terms = [r for r in rows if r["page_terms"]]
    for arm in ARMS:
        a = [r["arms"][arm] for r in rows]
        tok = [x["est_tokens_total"] for x in a if x["judge_calls"]]
        calls = [x["judge_calls"] for x in a]
        ms = [x["build_ms"] for x in a]
        arms[arm] = {
            "claims_with_packet": sum(1 for x in a if x["judge_calls"]),
            "judge_calls_total": sum(calls), "judge_calls_mean": round(sum(calls) / len(a), 2), "judge_calls_max": max(calls),
            "judge_calls_p50": _q(calls, 0.5), "judge_calls_p95": _q(calls, 0.95),
            "claims_needing_more_than_one_call": sum(1 for c in calls if c > 1),
            "est_tokens_per_claim_mean": round(sum(tok) / len(tok)) if tok else 0,
            "est_tokens_per_claim_p50": _q(tok, 0.5), "est_tokens_per_claim_p95": _q(tok, 0.95),
            "packets_over_token_cap": sum(x["packets_over_token_cap"] for x in a),
            "included_chars": sum(x["included_chars"] for x in a),
            "unread_text_chars": sum(x["unread_text_chars"] for x in a),
            "docs_whole_body_read": sum(x["docs_whole_body_read"] for x in a),
            "docs_over_budget_refused": sum(x["docs_over_budget_refused"] for x in a),
            "docs_escalated_to_chunks": sum(x["docs_escalated_to_chunks"] for x in a),
            "docs_no_passage": sum(x["docs_no_passage"] for x in a),
            "hard_cuts": sum(x["hard_cuts"] for x in a),
            "segments_exact_slice_and_hash_verified": f"{sum(x['segments_verified'] for x in a)}/{sum(x['segments'] for x in a)}",
            "lexical_term_coverage_mean": round(statistics.mean(
                r["arms"][arm]["page_terms_in_packet"] / r["page_terms"] for r in with_terms), 3) if with_terms else None,
            "claims_all_page_terms_in_packet": sum(1 for r in with_terms if r["arms"][arm]["page_terms_in_packet"] == r["page_terms"]),
            "claims_losing_a_page_number": sum(1 for x in a if x["page_spec_lost"]),
            "decisive_claims_losing_a_page_number": sum(1 for r in rows if r["gold"] in DECISIVE and r["arms"][arm]["page_spec_lost"]),
            "build_ms_p50": round(_q(ms, 0.5), 2), "build_ms_p95": round(_q(ms, 0.95), 2),
        }
    miss = [r for r in rows if r.get("passage_miss_location")]
    loc = Counter(v for r in miss for k, v in r["passage_miss_location"].items() if "@" not in k)
    same_page = Counter(v for r in miss for k, v in r["passage_miss_location"].items() if "@" in k)
    nop = [r for r in rows if "no_passage_gate_unit_exists" in r]
    doc_chars = [r["doc_chars"] for r in rows if r["pages_read"]]
    return {
        "version": dr.VERSION, "claims": len(rows), "by_set": dict(Counter(r["set"] for r in rows)),
        "budget_chars": dr.BUDGET_CHARS, "token_cap": dr.iterative.TOKEN_CAP,
        "claims_with_a_read_page": len(doc_chars), "claims_with_a_relevant_page": len(with_terms),
        "read_chars_per_claim_p50": _q(doc_chars, 0.5), "read_chars_per_claim_p95": _q(doc_chars, 0.95),
        "operational_failures_pages": dict(sum((Counter(r["operational"]) for r in rows), Counter())),
        "fetch_truncated_pages": sum(r["fetch_truncated_pages"] for r in rows),
        "max_doc_chars": max(r["max_doc_chars"] for r in rows),
        "docs_read": sum(r["pages_read"] for r in rows),
        "passage_replay_matches_stored_claims": sum(1 for r in rows if r["passage_replay_matches_stored"]),
        "arms": arms,
        "passage_miss": {"decisive_claims": len(miss), "lost_number_locations": dict(loc),
                         "lost_number_on_page_that_gave_a_passage": dict((str(k), v) for k, v in same_page.items())},
        "no_passage": {"claims_no_stored_passage_with_relevant_page": len(nop),
                       "of_which_some_unit_passes_the_gate": sum(1 for r in nop if r["no_passage_gate_unit_exists"]),
                       "by_gold": dict(Counter(r["gold"] for r in nop))},
        "estimator_calibration": calib,
        "caveats": ["development evidence on consumed sets v1-v4, not a held-out score",
                    "term coverage is a lexical proxy (failure_modes.key_terms), not semantic support",
                    "tokens are estimates (chars // 4 + completion allowance), not provider counts",
                    "build_ms is an offline microbenchmark, not live latency",
                    "no judge quality, post-judge citation validity or live latency is measured here"],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args(argv)
    out = guard_out(Path(args.out))
    records = load_records()
    rows = [analyse_claim(s, r) for s, r in records]
    summary = summarise(rows, calibration(records))
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    with open(out / "per_claim.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
