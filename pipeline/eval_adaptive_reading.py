"""Offline diagnostic for adaptive evidence reading (``adaptive_reading.py``). DEVELOPMENT EVIDENCE ONLY.

    .venv/bin/python pipeline/eval_adaptive_reading.py [--out ~/.factthread_local/adaptive_evidence_reading]

No model, search or network call. Same 158 claims as ``eval_document_reading`` (v1-v4, v4 without fs17 / fs38), same
page cache, retrieval held fixed, all read-only. Not a held-out score; judge quality is not measured.

Term categories come from ``failure_modes.key_terms(claim)`` (lexical proxy, not semantic support):
  numeric  digit terms that are not years;  date  years 1000-2099, month and weekday names;  entity  other capitalised
  names. A term is *available* when ``failure_modes.hits`` finds it in at least one readable page body of the claim.
Coverage = available terms found in the packet text / available terms (summed over claims). Outputs hold no page text
and are refused inside the repository ``data/`` folder.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import adaptive_reading as ar  # noqa: E402
import document_reading as dr  # noqa: E402
import eval_document_reading as edr  # noqa: E402
import failure_modes as fm  # noqa: E402
import iterative  # noqa: E402
import passages as ranked  # noqa: E402

DEFAULT_OUT = Path.home() / ".factthread_local" / "adaptive_evidence_reading"
MONTHS = {"january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
          "december", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
CATS = ("numeric", "date", "entity")
THRESHOLDS = (6000, 12000, 24000)
guard_out = edr.guard_out


def category(term: str) -> str:
    if term in MONTHS or re.fullmatch(r"1\d{3}|20\d{2}", term):
        return "date"
    return "numeric" if term[0].isdigit() else "entity"


def runs() -> list[tuple[str, dict[str, Any]]]:
    out = [("A_single", {**ar.ARMS["A_single"]}), ("B_top3", {**ar.ARMS["B_top3"]})]
    for t in THRESHOLDS:
        out.append((f"C_full_short_top3@{t}", {**ar.ARMS["C_full_short_top3"], "short_page_chars": t}))
        out.append((f"D_full_short_complementary@{t}", {**ar.ARMS["D_full_short_complementary"], "short_page_chars": t}))
    return out


def _miss_reason(term: str, packet: dict[str, Any], pages: list[dict[str, Any]], claim: str) -> str:
    for o in packet["omitted"]:
        if fm.present(term, fm.fold(pages[o["page"]]["body"][o["start"]:o["end"]])):
            return "omitted_global_budget"
    places = []
    for p, r in zip(pages, packet["readings"]):
        if r["status"] == "operational_failure" or not fm.present(term, fm.fold(p["body"])):
            continue
        if r["status"] == "not_read_fetch_truncated":
            places.append("page_not_read_fetch_truncated")
            continue
        places.append(edr._locate(term, p["body"], claim, [(s["start"], s["end"]) for s in r["segments"]]))
    order = ("in_gate_passing_unit_not_selected", "in_unit_failing_token_share_gate", "only_outside_selector_units",
             "page_not_read_fetch_truncated")
    return next((o for o in order if o in places), "not_located")


def analyse_claim(set_name: str, record: dict[str, Any], cache: Path = edr.CACHE) -> dict[str, Any]:
    claim = record["claim"]
    pages = edr.record_pages(record, cache)
    ok = [p for p in pages if not dr._failure(p)]
    terms = fm.key_terms(claim)
    avail = set().union(*(fm.hits(terms, p["body"]) for p in ok)) if ok else set()
    stored_text = " ".join(str(p.get("quote") or "") for p in record.get("passages") or [])
    stored_terms = fm.hits(terms, stored_text) & avail
    row: dict[str, Any] = {"set": set_name, "id": record["id"], "gold": record.get("human_label"),
                           "pages": len(pages), "pages_read": len(ok),
                           "available": {c: sorted(t for t in avail if category(t) == c) for c in CATS},
                           "stored_terms": sorted(stored_terms), "arms": {}}
    a_terms: set[str] = set()
    for name, cfg in runs():
        t0 = time.perf_counter()
        packet = ar.build_packet(claim, pages, **cfg)
        ms = (time.perf_counter() - t0) * 1000
        pieces = [s for p in packet["plan"]["packets"] for s in p]
        got = fm.hits(terms, "\n".join(s["quote"] for s in pieces)) & avail
        if name == "A_single":
            a_terms = got
        toks = [set(ranked.tokenize(s["quote"])) for s in pieces]
        dup_pairs, dup_chars = 0, 0
        for j in range(len(pieces)):
            if any(ar._jaccard(toks[j], toks[i]) >= ar.NEAR_DUP for i in range(j)):
                dup_pairs += 1
                dup_chars += len(pieces[j]["quote"])
        rd = packet["readings"]
        cov = [r["coverage"] for r in rd if r["status"] not in ("operational_failure",) and r.get("coverage")]
        missing = sorted(avail - got)
        row["arms"][name] = {
            "judge_calls": packet["judge_calls"], "pieces": len(pieces), "evidence_chars": packet["evidence_chars"],
            "est_input_tokens": packet["estimated_tokens"] - iterative.COMPLETION_ALLOWANCE if packet["judge_calls"] else 0,
            "est_total_tokens": packet["estimated_tokens"],
            "covered": {c: sorted(t for t in got if category(t) == c) for c in CATS},
            "recovered_vs_A": sorted(got - a_terms), "recovered_vs_stored": sorted(got - stored_terms),
            "lost_vs_A": sorted(a_terms - got),
            "near_dup_pieces": dup_pairs, "near_dup_chars": dup_chars,
            "docs_full": sum(1 for r in rd if r["segments"] and r["segments"][0]["role"] == "full_document"),
            "docs_partial": sum(1 for r in rd if r["segments"] and r["segments"][0]["role"] != "full_document"),
            "docs_no_piece": sum(1 for r in rd if r["status"] in ("no_passage", "omitted_global_budget")),
            "docs_budget_omitted_any": len({o["page"] for o in packet["omitted"]}),
            "docs_operational_failure": sum(1 for r in rd if r["status"] == "operational_failure"),
            "docs_fetch_truncated": sum(1 for r in rd if r["status"] == "not_read_fetch_truncated"),
            "read_chars": sum(c["doc_chars"] for c in cov), "included_chars": sum(c["included_chars"] for c in cov),
            "unread_text_chars": sum(c["unread_text_chars"] for c in cov),
            "omitted_pieces": len(packet["omitted"]), "omitted_chars": sum(o["chars"] for o in packet["omitted"]),
            "missing": {t: _miss_reason(t, packet, pages, claim) for t in missing},
            "build_ms": round(ms, 2),
        }
    return row


def _q(values: list[float], q: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))] if values else 0


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    avail = {c: sum(len(r["available"][c]) for r in rows) for c in CATS}
    out: dict[str, Any] = {"claims": len(rows), "by_set": dict(Counter(r["set"] for r in rows)),
                           "available_terms": avail, "global_chars": ar.GLOBAL_CHARS, "token_budget": ar.TOKEN_BUDGET,
                           "k": ar.PASSAGES_PER_PAGE, "arms": {}}
    base_calls = sum(r["arms"]["A_single"]["judge_calls"] for r in rows)
    for name, _ in runs():
        a = [r["arms"][name] for r in rows]
        tok = [x["est_input_tokens"] for x in a if x["judge_calls"]]
        cov = {c: sum(len(x["covered"][c]) for x in a) for c in CATS}
        reasons = Counter(v for x in a for v in x["missing"].values())
        out["arms"][name] = {
            "coverage": {c: f"{cov[c]}/{avail[c]} ({cov[c] / avail[c]:.3f})" if avail[c] else "0/0" for c in CATS},
            "claims_all_available_covered": sum(1 for r in rows if not r["arms"][name]["missing"] and any(r["available"].values())),
            "recovered_vs_A_terms": sum(len(x["recovered_vs_A"]) for x in a),
            "claims_with_recovered_vs_A": sum(1 for x in a if x["recovered_vs_A"]),
            "recovered_vs_stored_terms": sum(len(x["recovered_vs_stored"]) for x in a),
            "lost_vs_A_terms": sum(len(x["lost_vs_A"]) for x in a),
            "near_dup_pieces": sum(x["near_dup_pieces"] for x in a),
            "near_dup_char_share": round(sum(x["near_dup_chars"] for x in a) / max(1, sum(x["evidence_chars"] for x in a)), 4),
            "pieces_mean": round(sum(x["pieces"] for x in a) / len(a), 2),
            "est_input_tokens_mean": round(sum(tok) / len(tok)) if tok else 0,
            "est_input_tokens_p50": _q(tok, 0.5), "est_input_tokens_p95": _q(tok, 0.95), "est_input_tokens_max": max(tok, default=0),
            "evidence_chars_total": sum(x["evidence_chars"] for x in a),
            "judge_calls_total": sum(x["judge_calls"] for x in a), "judge_calls_max_per_claim": max(x["judge_calls"] for x in a),
            "claims_using_a_call_A_does_not": sum(1 for r in rows if r["arms"][name]["judge_calls"] > r["arms"]["A_single"]["judge_calls"]),
            "docs_full": sum(x["docs_full"] for x in a), "docs_partial": sum(x["docs_partial"] for x in a),
            "docs_no_piece": sum(x["docs_no_piece"] for x in a), "docs_with_budget_omission": sum(x["docs_budget_omitted_any"] for x in a),
            "docs_operational_failure": sum(x["docs_operational_failure"] for x in a),
            "docs_fetch_truncated": sum(x["docs_fetch_truncated"] for x in a),
            "included_share_of_read_chars": round(sum(x["included_chars"] for x in a) / max(1, sum(x["read_chars"] for x in a)), 4),
            "unread_text_chars": sum(x["unread_text_chars"] for x in a),
            "omitted_pieces": sum(x["omitted_pieces"] for x in a), "omitted_chars": sum(x["omitted_chars"] for x in a),
            "missing_reasons": dict(reasons),
            "missing_by_category": dict(Counter(category(t) for x in a for t in x["missing"])),
            "build_ms_p50": _q([x["build_ms"] for x in a], 0.5),
        }
    out["baseline_judge_calls"] = base_calls
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args(argv)
    out = guard_out(Path(args.out))
    rows = [analyse_claim(s, r) for s, r in edr.load_records()]
    summary = summarise(rows)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    with open(out / "per_claim.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
