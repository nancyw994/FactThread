"""Offline check of the two no-verdict recovery flags (recovery.py) on saved runs. No model calls.

* Citation sub-span re-anchoring: every saved judge reply is replayed through the shipped
  post-processing (``search_evidence._judge_record``) with the flag off and on. The model output
  is identical by construction, so a change is the validator's effect, not a prompt effect.
* Passage fallback: for every saved claim, each fetched page is re-selected from the local page
  cache with the flag off and on. Claims with no passage under the shipped selector and >= 1
  under the fallback are listed; they need a fresh judge call to say anything about verdicts.

Writes ``report.md`` (ids, categories, counts) and ``passages_local.md`` (selected third-party
text, local only, never committed) to ``--out``.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import acquire_url  # noqa: E402
import recovery  # noqa: E402
import search_evidence  # noqa: E402

RESET = ("evidence_refs", "explanation", "verdict", "judge_status", "validation_status", "citation_passed", "judge_requests", "limitations")


def _no_network(url: str) -> dict[str, Any]:
    raise RuntimeError(f"offline replay tried to fetch {url}")


def _replies(record: dict[str, Any]) -> list[str]:
    return [str(r.get("raw_reply") or "") for r in record.get("judge_requests") or []]


def replay(record: dict[str, Any], subspan: bool) -> dict[str, Any]:
    replies = _replies(record)
    queue = list(replies)

    def complete(system: str, user: str) -> str:
        return queue.pop(0) if queue else replies[-1]

    row = copy.deepcopy(record)
    for key in RESET:
        row.pop(key, None)
    os.environ[recovery.SUBSPAN_ENV] = "on" if subspan else "off"
    try:
        search_evidence._judge_record(
            row, getter=_no_network, judge="llm", model="gpt-oss-120b", allow_openrouter_fallback=False,
            allow_paid=False, cache_dir=acquire_url.CACHE, complete=complete, sleeper=lambda s: None, rng=lambda: 0.5,
        )
    finally:
        os.environ.pop(recovery.SUBSPAN_ENV, None)
    return row


def _selection(claim: str, url: str, fallback: bool) -> tuple[str, dict[str, Any] | None]:
    path = acquire_url._page_cache_path(acquire_url.CACHE, url)
    if not path.is_file():
        return "not_cached", None
    page = json.loads(path.read_text(encoding="utf-8"))
    if page.get("fetch_status") not in {"ok", "truncated"} or not str(page.get("body") or "").strip():
        return "unreadable", None
    os.environ[recovery.FALLBACK_ENV] = "on" if fallback else "off"
    try:
        row = acquire_url.evidence_for_claim(claim, page, claim_id="x")
    finally:
        os.environ.pop(recovery.FALLBACK_ENV, None)
    passage = (row.get("passages") or [None])[0]
    return (row.get("status") or "?"), passage


def _urls(record: dict[str, Any]) -> list[str]:
    urls = [f.get("url") for f in record.get("fetches") or [] if f.get("url")]
    return list(dict.fromkeys(urls))


def run(paths: list[Path], out: Path) -> dict[str, Any]:
    lines = ["# No-verdict recovery, offline replay", ""]
    local = ["# Selected passages (LOCAL ONLY: third-party text; do not commit)", ""]
    summary: dict[str, Any] = {}
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        name = str(path)
        val_rows, sel_rows, regress = [], [], []
        replayed = changed_completed = skipped_adopted = 0
        for rec in data["claims"]:
            gold = rec.get("human_label")
            adopted = (rec.get("retrieval_rounds") or {}).get("status") == "adopted"
            if adopted:
                # The saved packet mixes round-1 replies with round-2 passages; a replay would not be faithful.
                skipped_adopted += 1
            if rec.get("judge_requests") and not adopted:
                off, on = replay(rec, False), replay(rec, True)
                replayed += 1
                if (off.get("judge_status"), off.get("verdict")) != (rec.get("judge_status"), rec.get("verdict")):
                    regress.append(f"{rec['id']}: replay-off {off.get('judge_status')}/{off.get('verdict')} != saved {rec.get('judge_status')}/{rec.get('verdict')}")
                if rec.get("judge_status") == "completed" and (on.get("judge_status"), on.get("verdict")) != ("completed", rec.get("verdict")):
                    changed_completed += 1
                    regress.append(f"{rec['id']}: completed verdict changed under subspan -> {on.get('judge_status')}/{on.get('verdict')}")
                if rec.get("judge_status") == "validation_failed":
                    repaired = sum(1 for r in on.get("evidence_refs") or [] if r.get("anchor_repair"))
                    val_rows.append((rec["id"], gold, on.get("judge_status"), on.get("verdict"), repaired, on.get("citation_passed")))
            if rec.get("fetch_status") == "passage_not_found" or not rec.get("passages"):
                found = []
                for url in _urls(rec):
                    s_off, p_off = _selection(rec["claim"], url, False)
                    s_on, p_on = _selection(rec["claim"], url, True)
                    if p_off is not None:
                        regress.append(f"{rec['id']}: shipped selector now finds a passage on {url[:60]} (cache drift)")
                    if p_on is not None:
                        found.append((url, p_on))
                sel_rows.append((rec["id"], gold, rec.get("fetch_status"), len(_urls(rec)), len(found)))
                for url, p in found:
                    local.append(f"## {path.parent.name}/{path.name} {rec['id']} ({gold})\n{rec['claim']}\n- {url}\n> {p['quote'][:900]}\n")
            # Fallback must not change any page where the shipped selector already found a passage.
            for f in rec.get("fetches") or []:
                if f.get("passage") and f.get("url"):
                    _, a = _selection(rec["claim"], f["url"], False)
                    _, b = _selection(rec["claim"], f["url"], True)
                    if a != b:
                        regress.append(f"{rec['id']}: fallback changed an existing passage on {f['url'][:60]}")
        lines += [f"## {name}", "", f"Replayed judge replies: {replayed} claims ({skipped_adopted} round-2-adopted claims not replayed); completed verdicts changed by sub-span flag: {changed_completed}.", ""]
        lines += ["### validation_failed under sub-span re-anchoring", "", "| id | gold | judge_status (on) | verdict (on) | refs re-anchored | correct |", "|---|---|---|---|---|---|"]
        for cid, gold, st, v, n, _ in val_rows:
            lines.append(f"| {cid} | {gold} | {st} | {v} | {n} | {'yes' if v == gold else 'no'} |")
        lines += ["", "### no passage under the shipped selector: fallback", "", "| id | gold | saved fetch_status | urls | pages with a fallback passage |", "|---|---|---|---|---|"]
        for row in sel_rows:
            lines.append("| " + " | ".join(str(x) for x in row) + " |")
        lines += ["", "### regressions / drift", ""] + ([f"- {r}" for r in regress] or ["- none"]) + [""]
        summary[name] = {
            "validation_failed": len(val_rows),
            "validation_recovered": sum(1 for r in val_rows if r[2] == "completed"),
            "validation_recovered_correct": sum(1 for r in val_rows if r[2] == "completed" and r[3] == r[1]),
            "no_passage_claims": len(sel_rows),
            "fallback_gives_passage": sum(1 for r in sel_rows if r[4] > 0),
            "completed_changed": changed_completed,
            "regressions": regress,
        }
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "passages_local.md").write_text("\n".join(local) + "\n", encoding="utf-8")
    (out / "results.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pipeline_files", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    summary = run(args.pipeline_files, args.out)
    print(json.dumps({k: {kk: (len(vv) if kk == "regressions" else vv) for kk, vv in v.items()} for k, v in summary.items()}, indent=2))


if __name__ == "__main__":
    main()
