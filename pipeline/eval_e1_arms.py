"""E1 offline arms (docs/NEXT_EXPERIMENT_PROTOCOL.md, E1 prerequisite (c)). No model, search or fetch call.

    .venv/bin/python pipeline/eval_e1_arms.py BASELINE/pipeline_iterative.json \
        [--labels data/dev/eval/fresh_set_vN/labels_frozen.json] [--exclude fs17,fs38] [--out DIR]

Reads ONE baseline record file (the shape of ``pipeline_iterative.json``) and derives, by post-processing only:

* ``baseline``  the stored records scored exactly as the eval harness scores them (``eval_hard.pipeline_records``:
                the stored ``verdict``, published only with passed validation; R8 counts as insufficient_evidence).
* ``arm_b``     ADR M1: ``verdicts.assess(..., no_relevant_passage=True)``; a claim whose assessment is R11
                (pages read, no qualifying passage in either round, second round final) is scored
                ``insufficient_evidence``; every other claim keeps its baseline prediction.
* ``arm_c``     ADR M2: every round-1 ``validation_failed`` claim's STORED initial and repair replies are replayed
                through the shipped post-processing (``search_evidence._judge_record``) with
                ``FACTTHREAD_CITATION_SUBSPAN`` on, retrieval held fixed (same pages from a private copy of the page
                cache, same passages, no round 2). Every other claim keeps its baseline prediction: the sub-span path
                runs only after the repair budget is spent with failures, so a reply that passed is never touched.
* ``arm_bc``    both (disjoint by construction: B needs a judge that never ran, C a judge that ran).

Fail-closed rules: replies come only from ``judge_requests[*].raw_reply`` (a call past the stored replies raises,
nothing is reused or invented); the page getter raises; sockets, ``urllib`` and the LLM client are patched to raise
during a replay; the page cache is copied to a temporary directory (the real cache is never written; page TTL off);
a replay with the flag OFF must reproduce the stored judge_status / verdict / validation_status / evidence_refs and
the stored passages exactly, otherwise the run stops (the packet was not held fixed). A round-1 ``validation_failed``
claim without its stored replies stops the run. Round-2 judgements whose replies were not stored are reported as
not replayable and left unchanged.

Every re-anchored ref is re-checked as ``body[start:end] == quote`` against the page text.

Outputs go only to ``--out`` (default ``~/.factthread_local/e1_offline/<run>_<file>``, outside the repository;
a path inside ``data/dev/eval`` or the baseline's own directory is refused). Labels are read, never written.
NOTE: numbers from any file other than the live fresh_set_v5 baseline run are development evidence, not E1 results.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import shutil
import socket
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
sys.path.insert(0, str(ROOT / "scripts"))

import acquire_url  # noqa: E402
import eval_hard  # noqa: E402
import eval_metrics as m  # noqa: E402
import judge_evidence  # noqa: E402
import recovery  # noqa: E402
import search_evidence  # noqa: E402
import verdicts  # noqa: E402

VERSION = "e1-offline-arms-1"
DECISIVE = ("supported", "refuted")
RESET = ("evidence_refs", "explanation", "verdict", "judge_status", "validation_status", "citation_passed",
         "judge_requests", "limitations")
REPLAY_FIELDS = ("judge_status", "verdict", "validation_status", "citation_passed", "evidence_refs")
DEFAULT_OUT = Path.home() / ".factthread_local" / "e1_offline"
NOTE = ("Offline post-processing of one baseline file, 0 model / search / fetch calls. These numbers are an E1 result "
        "only when the baseline is the live fresh_set_v5 run; on any other file they are development evidence.")


class ReplayError(RuntimeError):
    """The offline replay could not be held fixed (missing replies, drifted packet, an attempted call)."""


# ------------------------------------------------------------------ offline guard

def _blocked(*_a: Any, **_k: Any) -> Any:
    raise ReplayError("offline E1 scorer attempted a network or model call")


class _OfflineClient:
    """Stands in for scripts/llm_client: provider configuration is a no-op, everything else raises."""

    def configure_providers(self, **_kwargs: Any) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        raise ReplayError(f"offline E1 scorer attempted to use the LLM client ({name})")


@contextlib.contextmanager
def offline() -> Iterator[None]:
    """Sockets, urllib, page fetches and live model calls all raise inside this block."""
    with mock.patch.object(socket.socket, "connect", _blocked), \
            mock.patch.object(socket, "create_connection", _blocked), \
            mock.patch.object(urllib.request, "urlopen", _blocked), \
            mock.patch.object(acquire_url, "_http_get", _blocked), \
            mock.patch.object(judge_evidence, "_llm_client", lambda: _OfflineClient()), \
            mock.patch.object(judge_evidence, "_live_complete", _blocked):
        yield


@contextlib.contextmanager
def _env(values: dict[str, str]) -> Iterator[None]:
    before = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in before.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _no_network(url: str) -> dict[str, Any]:
    raise ReplayError(f"offline replay tried to fetch {url}")


# ------------------------------------------------------------------ arm C replay

def stored_replies(record: dict[str, Any]) -> list[str]:
    requests = list(record.get("judge_requests") or [])
    replies = [r.get("raw_reply") for r in requests]
    if not replies or not all(isinstance(r, str) and r.strip() for r in replies):
        raise ReplayError(f"{record.get('id')}: stored judge replies are missing; arm C cannot be computed")
    return list(replies)


def private_cache(records: list[dict[str, Any]], source: Path, dest: Path) -> Path:
    """Copy the saved pages the records read into ``dest`` (read-only use of the real cache)."""
    (dest / "pages").mkdir(parents=True, exist_ok=True)
    for rec in records:
        for fetched in rec.get("fetches") or []:
            url = fetched.get("url")
            if not url:
                continue
            src = acquire_url._page_cache_path(source, url)
            if src.is_file():
                shutil.copyfile(src, acquire_url._page_cache_path(dest, url))
    return dest


def replay(record: dict[str, Any], *, subspan: bool, cache_dir: Path) -> dict[str, Any]:
    """Re-run the shipped judge post-processing on the stored replies. Raises ReplayError instead of calling anything."""
    replies = stored_replies(record)
    queue = list(replies)

    def complete(system: str, user: str) -> str:
        if not queue:
            raise ReplayError(f"{record.get('id')}: replay asked for more replies than were stored")
        return queue.pop(0)

    row = copy.deepcopy(record)
    for key in RESET:
        row.pop(key, None)
    flags = {recovery.SUBSPAN_ENV: "on" if subspan else "off", recovery.FALLBACK_ENV: "off",
             recovery.COVERAGE_ENV: "off", acquire_url.PAGE_TTL_ENV: "off"}
    with _env(flags), offline():
        search_evidence._judge_record(
            row, getter=_no_network, judge="llm", model="gpt-oss-120b", allow_openrouter_fallback=False,
            allow_paid=False, cache_dir=cache_dir, complete=complete, sleeper=lambda _s: None, rng=lambda: 0.5,
        )
    if queue:
        raise ReplayError(f"{record.get('id')}: {len(queue)} stored replies were not consumed; the replay diverged")
    for fetched in row.get("fetches") or []:
        if fetched.get("passage") and fetched.get("page_cache") != "hit":
            raise ReplayError(f"{record.get('id')}: page {fetched.get('url')} was not in the saved cache")
    if _packet(row) != _packet(record):
        raise ReplayError(f"{record.get('id')}: re-selected passages differ from the stored ones; retrieval not held fixed")
    return row


def _packet(record: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [(p.get("source_id"), p.get("start"), p.get("end"), p.get("quote")) for p in record.get("passages") or []]


def _bodies(cache_dir: Path, record: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for fetched in record.get("fetches") or []:
        path = acquire_url._page_cache_path(cache_dir, fetched.get("url") or "")
        if path.is_file():
            page = json.loads(path.read_text(encoding="utf-8"))
            if page.get("source_id") and isinstance(page.get("body"), str):
                out[page["source_id"]] = page["body"]
    return out


def exact_slice(body: str | None, ref: dict[str, Any]) -> bool:
    start, end, quote = ref.get("start"), ref.get("end"), ref.get("quote")
    return (isinstance(body, str) and isinstance(start, int) and isinstance(end, int) and isinstance(quote, str)
            and bool(quote) and 0 <= start < end <= len(body) and body[start:end] == quote)


def round2_unreplayable(record: dict[str, Any]) -> bool:
    second = (record.get("retrieval_rounds") or {}).get("round2") or {}
    return bool(second.get("judge_calls")) and second.get("judge_status") == "validation_failed"


def arm_c(claims: list[dict[str, Any]], cache_source: Path) -> dict[str, Any]:
    rows = [copy.deepcopy(c) for c in claims]
    replayed: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="e1_cache_") as tmp:
        cache = private_cache(claims, cache_source, Path(tmp))
        for index, rec in enumerate(claims):
            if rec.get("judge_status") != "validation_failed":
                continue
            if (rec.get("retrieval_rounds") or {}).get("status") == "adopted":
                raise ReplayError(f"{rec['id']}: validation_failed record with an adopted round 2; not replayable")
            off = replay(rec, subspan=False, cache_dir=cache)
            mismatch = [k for k in REPLAY_FIELDS if off.get(k) != rec.get(k)]
            if mismatch:
                raise ReplayError(f"{rec['id']}: flag-off replay does not reproduce the stored record ({mismatch})")
            on = replay(rec, subspan=True, cache_dir=cache)
            bodies = _bodies(cache, rec)
            moved = [r for r in on.get("evidence_refs") or [] if isinstance(r, dict) and r.get("anchor_repair")]
            checks = [{"source_id": r.get("source_id"), "start": r.get("start"), "end": r.get("end"),
                       "cited": r["anchor_repair"].get("cited"), "exact_slice": exact_slice(bodies.get(r.get("source_id")), r),
                       "quote": r.get("quote")} for r in moved]
            accepted = [j.get("purpose") for j in on.get("judge_requests") or [] if j.get("accepted_by") == recovery.SUBSPAN_VERSION]
            if on.get("judge_status") == "completed":
                bad = [r for r in on.get("evidence_refs") or [] if not exact_slice(bodies.get(r.get("source_id")), r)]
                if bad:
                    raise ReplayError(f"{rec['id']}: a published ref is not an exact slice after re-anchoring")
            rows[index] = on
            replayed.append({"id": rec["id"], "gold": rec.get("human_label"), "judge_status": on.get("judge_status"),
                             "verdict": on.get("verdict"), "citation_passed": on.get("citation_passed"),
                             "accepted_reply": accepted[0] if accepted else None,
                             "refs": len(on.get("evidence_refs") or []), "reanchored": checks})
    skipped = [c["id"] for c in claims if round2_unreplayable(c)]
    return {"rows": rows, "replayed": replayed, "round2_not_replayable": skipped}


# ------------------------------------------------------------------ arm B

def arm_b(claims: list[dict[str, Any]], cards: bool = True) -> dict[str, Any]:
    converted: list[dict[str, Any]] = []
    for rec in claims:
        off = verdicts.assess(copy.deepcopy(rec), no_relevant_passage=False)
        on = verdicts.assess(copy.deepcopy(rec), no_relevant_passage=True)
        if on["rule"] != "R11":
            if on != off:
                raise ReplayError(f"{rec['id']}: the R11 flag changed a non-R11 assessment")
            continue
        item = {"id": rec["id"], "gold": rec.get("human_label"), "before": [off["rule"], off["workflow_state"], off["label"]],
                "reason_code": on["reason_code"], "round2": (rec.get("retrieval_rounds") or {}).get("status")}
        if cards:
            item["pages"] = _card_pages(rec)
        converted.append(item)
    return {"converted": converted}


def _card_pages(rec: dict[str, Any]) -> list[dict[str, Any]]:
    sys.path.insert(0, str(ROOT / "web"))
    import check_server  # noqa: E402  (pure view; no server is started)

    with _env({verdicts.NO_PASSAGE_ENV: "on"}), offline():
        view = check_server.public_view(copy.deepcopy(rec))
    card = view["card"]
    if card["assessment"].get("reason_code") != "no_relevant_passage":
        raise ReplayError(f"{rec['id']}: card does not carry no_relevant_passage")
    return [{k: p.get(k) for k in ("url", "status", "outcome", "http_status", "round", "detail")}
            for p in card["q2_evidence"]["pages_read"]]


# ------------------------------------------------------------------ scoring

def _preds(claims: list[dict[str, Any]], cases: list[dict[str, Any]]) -> dict[str, Any]:
    return {r["id"]: r["pred"] for r in eval_hard.pipeline_records({"claims": claims}, cases)}


def metrics(ids: list[str], gold: dict[str, str], pred: dict[str, Any], opts: dict[str, Any]) -> dict[str, Any]:
    acc = [1.0 if pred[i] == gold[i] else 0.0 for i in ids]
    non_sup = [i for i in ids if gold[i] != "supported"]
    sup = [i for i in ids if gold[i] == "supported"]
    dec = [i for i in ids if gold[i] in DECISIVE]
    fs = sum(1 for i in non_sup if pred[i] == "supported")
    return {
        "n": len(ids),
        "accuracy_k": int(sum(acc)),
        "accuracy_ci": m.bootstrap_ci(acc, lambda s: sum(s) / len(s), n_boot=opts["n_boot"], seed=opts["seed"]) if ids else None,
        "false_supported_k": fs, "false_supported_n": len(non_sup), "false_supported_wilson": m.wilson_ci(fs, len(non_sup)),
        "decisive_wrong": sum(1 for i in ids if pred[i] in DECISIVE and pred[i] != gold[i]),
        "no_verdict": sum(1 for i in ids if pred[i] is None),
        "supported_recall_k": sum(1 for i in sup if pred[i] == "supported"), "supported_recall_n": len(sup),
        "decisive_recall_k": sum(1 for i in dec if pred[i] == gold[i]), "decisive_recall_n": len(dec),
    }


def compare(ids: list[str], gold: dict[str, str], arm: dict[str, Any], base: dict[str, Any], opts: dict[str, Any]) -> dict[str, Any]:
    ca = [1.0 if arm[i] == gold[i] else 0.0 for i in ids]
    cb = [1.0 if base[i] == gold[i] else 0.0 for i in ids]
    return {
        "arm": metrics(ids, gold, arm, opts),
        "accuracy_diff": m.paired_diff_ci(ca, cb, n_boot=opts["n_boot"], seed=opts["seed"]),
        "verdicts_lost": [i for i in ids if base[i] is not None and arm[i] is None],
        "labels_changed_from_decisive": [i for i in ids if base[i] in DECISIVE and arm[i] != base[i]],
        "diffs": [{"id": i, "gold": gold[i], "base": base[i], "arm": arm[i], "base_correct": base[i] == gold[i],
                   "arm_correct": arm[i] == gold[i]} for i in ids if arm[i] != base[i]],
    }


def score(data: dict[str, Any], *, labels: dict[str, str] | None = None, exclude: set[str] | None = None,
          cache_source: Path | None = None, opts: dict[str, Any] | None = None, cards: bool = True) -> dict[str, Any]:
    opts = {"n_boot": m.DEFAULT_BOOT, "seed": m.DEFAULT_SEED, **(opts or {})}
    claims = [copy.deepcopy(c) for c in data["claims"] if c.get("id") not in (exclude or set())]
    gold: dict[str, str] = {}
    for c in claims:
        g = (labels or {}).get(c["id"]) if labels is not None else c.get("human_label")
        if labels is not None and c.get("human_label") not in (None, g):
            raise ReplayError(f"{c['id']}: record human_label {c.get('human_label')!r} != labels file {g!r}")
        if not g:
            raise ReplayError(f"{c['id']}: no gold label")
        gold[c["id"]] = g
    ids = [c["id"] for c in claims]
    cases = [{"id": i, "gold": gold[i]} for i in ids]
    base = _preds(claims, cases)

    b = arm_b(claims, cards=cards)
    b_ids = {x["id"] for x in b["converted"]}
    pred_b = {i: ("insufficient_evidence" if i in b_ids else base[i]) for i in ids}

    c = arm_c(claims, cache_source or acquire_url.CACHE)
    c_ids = {x["id"] for x in c["replayed"]}
    c_pred_all = _preds(c["rows"], cases)
    pred_c = {i: (c_pred_all[i] if i in c_ids else base[i]) for i in ids}
    pred_bc = {i: (pred_c[i] if i in c_ids else pred_b[i]) for i in ids}

    kept = [i for i in ids if i not in b_ids]
    out: dict[str, Any] = {
        "version": VERSION, "note": NOTE, "n": len(ids), "excluded": sorted(exclude or []),
        "calls": {"model": 0, "search": 0, "fetch": 0},
        "baseline": metrics(ids, gold, base, opts),
        "arm_b": {**compare(ids, gold, pred_b, base, opts), "converted": b["converted"],
                  "converted_gold_ie": sorted(i for i in b_ids if gold[i] == "insufficient_evidence"),
                  "converted_gold_decisive": sorted(i for i in b_ids if gold[i] in DECISIVE),
                  "accuracy_excluding_converted": {"base": metrics(kept, gold, base, opts), "arm": metrics(kept, gold, pred_b, opts)}},
        "arm_c": {**compare(ids, gold, pred_c, base, opts), "replayed": c["replayed"],
                  "round2_not_replayable": c["round2_not_replayable"],
                  "reanchored_refs": sum(len(x["reanchored"]) for x in c["replayed"]),
                  "reanchored_all_exact": all(r["exact_slice"] for x in c["replayed"] for r in x["reanchored"])},
        "arm_bc": compare(ids, gold, pred_bc, base, opts),
        "per_claim": [{"id": i, "gold": gold[i], "baseline": base[i], "arm_b": pred_b[i], "arm_c": pred_c[i], "arm_bc": pred_bc[i]} for i in ids],
    }
    out["acceptance"] = acceptance(out, ids, gold, base, pred_b, pred_c)
    return out


def acceptance(out: dict[str, Any], ids: list[str], gold: dict[str, str], base: dict[str, Any],
               pred_b: dict[str, Any], pred_c: dict[str, Any]) -> dict[str, Any]:
    bm, b, c, cm = out["baseline"], out["arm_b"], out["arm_c"], out["arm_c"]["arm"]
    b_checks = {
        "B1_false_supported_unchanged": b["arm"]["false_supported_k"] == bm["false_supported_k"],
        "B2_decisive_wrong_unchanged": b["arm"]["decisive_wrong"] == bm["decisive_wrong"],
        "B3_no_label_lost": not b["verdicts_lost"] and not b["labels_changed_from_decisive"],
        "B4_reason_and_pages_on_every_B_label": (all(x["reason_code"] == "no_relevant_passage" and bool(x["pages"])
                                                     for x in b["converted"]) if all("pages" in x for x in b["converted"]) else None),
        "B5_card_wording_approved_by_nancy": None,
    }
    changed = [x for x in c["replayed"] if x["reanchored"]]
    c_checks = {
        "C1_every_reanchored_ref_exact": c["reanchored_all_exact"],
        "C2_false_supported_not_above_baseline": cm["false_supported_k"] <= bm["false_supported_k"],
        "C3_decisive_wrong_up_at_most_one": cm["decisive_wrong"] - bm["decisive_wrong"] <= 1,
        "C4_no_verdict_lost": not c["verdicts_lost"],
        "C5_paired_accuracy_diff_ge_0": (c["accuracy_diff"].get("point") or 0) >= 0,
    }
    return {
        "B": {"checks": b_checks, "passes_automatic": all(v for v in b_checks.values() if v is not None),
              "note": "B5 is a manual decision and is never checked here."},
        "C": {"checks": c_checks, "eligible_claims": len(changed),
              "status": "inconclusive (no eligible claim)" if not changed else ("passes" if all(c_checks.values()) else "fails")},
    }


# ------------------------------------------------------------------ report

def render(out: dict[str, Any], source: str) -> str:
    def row(name: str, s: dict[str, Any]) -> str:
        return (f"| {name} | {s['accuracy_k']}/{s['n']} {m.fmt_ci(s['accuracy_ci']) if s.get('accuracy_ci') else ''} | "
                f"{s['false_supported_k']}/{s['false_supported_n']} | {s['decisive_wrong']} | {s['no_verdict']} | "
                f"{s['supported_recall_k']}/{s['supported_recall_n']} | {s['decisive_recall_k']}/{s['decisive_recall_n']} |")
    L = [f"# E1 offline arms ({out['version']})", "", f"Source: `{source}`", "", f"**{out['note']}**", "",
         f"n = {out['n']}; excluded: {', '.join(out['excluded']) or 'none'}; calls: {out['calls']}", "",
         "| system | accuracy [95% bootstrap] | false-supported | decisive-wrong | no verdict | supported recall | decisive recall |",
         "|---|---|---|---|---|---|---|",
         row("baseline", out["baseline"]), row("arm B", out["arm_b"]["arm"]), row("arm C", out["arm_c"]["arm"]),
         row("arm B+C", out["arm_bc"]["arm"]), ""]
    b = out["arm_b"]
    L += [f"## Arm B: {len(b['converted'])} conversions (gold IE {len(b['converted_gold_ie'])}, gold decisive {len(b['converted_gold_decisive'])})", "",
          f"Gold-IE: {', '.join(b['converted_gold_ie']) or '-'}", f"Gold-decisive: {', '.join(b['converted_gold_decisive']) or '-'}", "",
          f"Accuracy excluding converted claims: baseline {b['accuracy_excluding_converted']['base']['accuracy_k']}/{b['accuracy_excluding_converted']['base']['n']}, "
          f"arm {b['accuracy_excluding_converted']['arm']['accuracy_k']}/{b['accuracy_excluding_converted']['arm']['n']}", ""]
    c = out["arm_c"]
    L += [f"## Arm C: {len(c['replayed'])} validation_failed claims replayed; {c['reanchored_refs']} refs re-anchored; all exact: {c['reanchored_all_exact']}", "",
          "| id | gold | replay judge_status | verdict | accepted reply | refs | re-anchored (exact) |", "|---|---|---|---|---|---|---|"]
    for x in c["replayed"]:
        L.append(f"| {x['id']} | {x['gold']} | {x['judge_status']} | {x['verdict']} | {x['accepted_reply']} | {x['refs']} | "
                 f"{len(x['reanchored'])} ({sum(1 for r in x['reanchored'] if r['exact_slice'])}) |")
    L += ["", f"Round-2 judgements not replayable (replies not stored; unchanged): {', '.join(c['round2_not_replayable']) or 'none'}", ""]
    L += ["## Acceptance (automatic checks only)", "", "```", json.dumps(out["acceptance"], indent=2), "```", "", "## Per-claim diffs", ""]
    for name in ("arm_b", "arm_c", "arm_bc"):
        diffs = out[name]["diffs"]
        L.append(f"- {name}: " + ("; ".join(f"{d['id']} {d['base']}→{d['arm']} (gold {d['gold']})" for d in diffs) or "none"))
    return "\n".join(L) + "\n"


def _safe_out(out: Path, baseline: Path) -> Path:
    out = out.expanduser().resolve()
    eval_dir = (ROOT / "data" / "dev" / "eval").resolve()
    for forbidden in (eval_dir, baseline.resolve().parent):
        if out == forbidden or forbidden in out.parents:
            raise SystemExit(f"refusing to write into {forbidden} (historical run data)")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--labels", type=Path, help="labels_frozen.json (its 'labels' map is the gold); default: record human_label")
    parser.add_argument("--exclude", default="", help="comma-separated claim ids to leave out (e.g. unfinished claims)")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--n-boot", type=int, default=m.DEFAULT_BOOT)
    parser.add_argument("--seed", type=int, default=m.DEFAULT_SEED)
    args = parser.parse_args(argv)
    data = json.loads(args.baseline.read_text(encoding="utf-8"))
    labels = None
    if args.labels:
        raw = json.loads(args.labels.read_text(encoding="utf-8"))
        labels = dict(raw.get("labels") or raw)
    out_dir = _safe_out(args.out or DEFAULT_OUT / f"{args.baseline.parent.name}_{args.baseline.stem}", args.baseline)
    result = score(data, labels=labels, exclude=set(filter(None, args.exclude.split(","))),
                   opts={"n_boot": args.n_boot, "seed": args.seed})
    out_dir.mkdir(parents=True, exist_ok=True)
    local = {x["id"]: x["reanchored"] for x in result["arm_c"]["replayed"]}
    (out_dir / "reanchored_local.json").write_text(json.dumps(local, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for x in result["arm_c"]["replayed"]:
        for r in x["reanchored"]:
            r.pop("quote", None)  # third-party text stays in the local file only
    (out_dir / "results.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "report.md").write_text(render(result, str(args.baseline)), encoding="utf-8")
    print(f"wrote {out_dir}")
    print(json.dumps({k: result[k]["arm"]["accuracy_k"] if k != "baseline" else result[k]["accuracy_k"]
                      for k in ("baseline", "arm_b", "arm_c", "arm_bc")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
