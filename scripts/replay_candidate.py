"""Post-hoc OFFLINE replay of saved Integrated-verification records through a verifier module's deterministic layer.

    .venv/bin/python scripts/replay_candidate.py RECORDS_DIR [--out OUT.json]

For each ``I_*.json`` record (a saved ``verify()`` output, e.g. t240u/real_run2/records) the saved raw judge replies
(``initial.semantic.prompts[-1].raw_reply`` and, after a follow-up round, ``semantic.prompts[-1].raw_reply``) and the
saved evidence spans are re-parsed and re-adjudicated by BOTH the frozen 1.1 module and the candidate module. The 1.1
replay must reproduce the recorded 1.1 label (harness check). Nothing is searched, fetched or sent to a model.

Limits (reported per claim): page bodies are not saved, so a source's declared original is taken from the saved 1.1
classification row; the final evidence packet stands in for the round-1 packet; a candidate change to SOURCE SELECTION
(which pages get opened) cannot be replayed without new fetches and is reported as ``not_replayable`` with the page the
candidate would have preferred among the saved candidate URLs. This is a development-set replay, NOT a benchmark."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "pipeline")]

import evidence_reasoning as er  # noqa: E402
import integrated_verification as frozen  # noqa: E402
import integrated_verification_candidate as candidate  # noqa: E402


def _rd(module: Any, rec: Mapping[str, Any]) -> dict[str, Any]:
    policy = er._policy()
    spans = [dict(s) for s in rec.get("evidence") or []]
    saved = {r["source_id"]: r for r in (rec.get("verification") or {}).get("sources") or []}
    input_url = (rec.get("round1") or {}).get("selected", [None])[0] if (rec.get("round1") or {}).get("input_seeded") else None
    sources, pages = [], {}
    for sid in dict.fromkeys(s["source_id"] for s in spans):
        url = next(s["url"] for s in spans if s["source_id"] == sid)
        row = saved.get(sid) or {}
        is_input = bool(row.get("is_input")) or (input_url is not None and url == input_url)
        pg = {"source_id": sid, "url": url, "title": "", "provenance": "input_document" if is_input else "round1"}
        sources.append(module._source_row(pg, policy))
        declared = row.get("declared_source")
        pages[sid] = {"body": f"Source: {declared}\n" if declared else "", "title": "", "fetched_at": None, "document_kind": None}
    return {"spans": spans, "sources": sources, "pages": pages}


def _sem(module: Any, recorded: Mapping[str, Any], spans: list[dict[str, Any]]) -> dict[str, Any]:
    sem = dict(recorded)
    raw = ((recorded.get("prompts") or [{}])[-1] or {}).get("raw_reply")
    if sem.get("status") == "judged":
        sem["units"] = module.parse_units(raw, spans, sem.get("verdict"))
    return sem


def replay(module: Any, rec: Mapping[str, Any]) -> dict[str, Any]:
    claim = rec["original_claim"]
    rd = _rd(module, rec)
    state = module.VerificationState(claim, None)
    ledger = state.ledger
    rounds = [rec["initial"]["semantic"]]
    if (rec.get("accounting") or {}).get("followup_judge"):
        rounds.append(rec["semantic"])
    adj, sem, prov = None, None, {"sources": [], "unit_sufficiency": {}}
    for n, recorded in enumerate(rounds, 1):
        sem = _sem(module, recorded, rd["spans"])
        if sem.get("status") == "judged" and (sem.get("units") or {}).get("status") == "valid":
            ledger.merge(sem["units"]["units"], rd["spans"], n)
        prov = module.assess(claim, None, rd, ledger) if rd["sources"] else prov
        state.update(ledger, prov["unit_sufficiency"], n)
        adj = module.adjudicate(claim, None, state, ledger, sem, prov)
        state.record(prov, adj)
    return {"label": adj["label"], "raw_verdict": adj["latest_judge_verdict"], "withheld": adj["withheld"],
            "reasons": adj["reasons"], "units_status": (sem.get("units") or {}).get("status"),
            "recoverable": (sem.get("units") or {}).get("recoverable") or [],
            "unit_sufficiency": {u: {k: v.get(k) for k in ("proposition", "sufficient", "basis")} for u, v in prov["unit_sufficiency"].items()},
            "sources": [{k: r.get(k) for k in ("reg_host", "class", "tier_hint", "group", "copies_official_source")} for r in prov["sources"]]}


def selection_note(rec: Mapping[str, Any]) -> dict[str, Any]:
    """Which saved candidate URLs the candidate's host-based priority would move ahead (snippets are not saved, so the
    relevance half of the rule cannot be checked: reported, never scored)."""
    r1 = rec.get("round1") or {}
    cands = [c for c in r1.get("candidates") or [] if c]
    budget = len(r1.get("selected") or [])
    policy = er._policy()
    named = candidate.claim_org_keys(rec["original_claim"])
    flags = [{"url": u, "official": candidate.authority_hint(u, policy)["official"],
              "named_org_own": bool(candidate.host_labels(u) & named), "low_text": candidate.low_text_host(u)} for u in cands]
    strong = [f["url"] for f in flags if (f["official"] or f["named_org_own"]) and f["url"] not in (r1.get("selected") or [])]
    low = [f["url"] for f in flags if f["low_text"] and f["url"] in (r1.get("selected") or [])]
    changed = bool(strong) or bool(low)
    return {"budget_pages": budget, "selected": r1.get("selected") or [], "would_prefer_if_relevant": strong,
            "would_demote": low, "status": "not_replayable" if changed else "unchanged_by_host_rule"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("records")
    ap.add_argument("--out")
    args = ap.parse_args()
    os.environ[frozen.ENV] = "on"
    rows = []
    for f in sorted(Path(args.records).glob("I_*.json")):
        rec = json.loads(f.read_text(encoding="utf-8"))
        a = replay(frozen, rec)
        b = replay(candidate, rec)
        rows.append({"claim_id": rec["claim_id"], "claim": rec["original_claim"], "recorded_1_1": rec["label"],
                     "raw_verdict": a["raw_verdict"], "replay_1_1": a, "replay_candidate": b,
                     "harness_reproduces_1_1": a["label"] == rec["label"], "selection": selection_note(rec)})
    out = {"kind": "post-hoc offline replay on the development set (NOT an independent benchmark)",
           "frozen_version": frozen.VERSION, "candidate_version": candidate.VERSION, "claims": rows}
    text = json.dumps(out, indent=1, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    for r in rows:
        print(r["claim_id"], "raw", r["raw_verdict"], "| 1.1 rec", r["recorded_1_1"], "replay", r["replay_1_1"]["label"],
              "| cand", r["replay_candidate"]["label"], "| harness ok" if r["harness_reproduces_1_1"] else "| HARNESS MISMATCH",
              "|", r["selection"]["status"])
    return 0 if all(r["harness_reproduces_1_1"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
