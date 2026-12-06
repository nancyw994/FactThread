"""Load SAVED FactThread artifacts into uniform evaluation records.

Offline only: this module reads files in the repository. It never calls a
model, search engine or the network, and it never edits a label. Each loader
returns plain dicts so the harness (eval_run.py) can score them.

Dataset shape::

    {"id", "kind": "verdict" | "extraction" | "passages", "role", "note",
     "artifacts": [{"path", "sha256"}],
     "systems": {name: {"era", "replay", "records": [...], "usage": {...}}}}

``era`` records which provider produced the saved outputs, so OpenRouter-era
artifacts (which predate the no-OpenRouter policy and cannot be reproduced
under today's routing) are never pooled with Groq-era ones:

``groq`` | ``openrouter`` | ``local-model`` | ``no-model`` (fixed rules) | ``unknown``
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

import private_artifacts  # noqa: E402  (pipeline/ is on sys.path for every caller)
DECISIVE = {"supported", "refuted", "disputed", "misleading", "partially_supported", "outdated", "not_verifiable"}
LEGACY = {"contradicted": "refuted", "unverifiable": "insufficient_evidence", "opinion": "not_verifiable"}


# ---------------------------------------------------------------- helpers

def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def artifact(root: Path, rel: str) -> dict[str, str]:
    # A private frozen artifact keeps its original path; the hash is checked against the frozen registry on load.
    return {"path": rel, "sha256": sha256_file(private_artifacts.resolve(root, rel))}


def era_of(served_models: list[str] | None, *, fallback: str = "unknown") -> str:
    """Provider era from ``provider/model`` strings recorded in an artifact's usage block."""
    names = [str(item).lower() for item in served_models or []]
    if any(name.startswith("openrouter") for name in names):
        return "openrouter"
    if any(name.startswith("groq") for name in names):
        return "groq"
    if any(name.startswith("cerebras") for name in names):
        return "cerebras"
    return fallback


def publish(pred: str | None, validation: str | None) -> str | None:
    """Mirror taxonomy rule R2: a decisive verdict whose citation audit did not pass is not published as such."""
    if pred in ("supported", "refuted") and validation not in (None, "passed"):
        return "insufficient_evidence"
    return pred


def verbatim(body: str | None, ref: dict[str, Any]) -> bool | None:
    """Independent recheck: is the cited quote exactly body[start:end]? None when the page text is not saved."""
    if body is None or ref.get("quote") in (None, ""):
        return None
    start, end = ref.get("start"), ref.get("end")
    if isinstance(start, int) and isinstance(end, int):
        return body[start:end] == ref["quote"]
    return ref["quote"] in body


def _cache_pages(root: Path) -> dict[str, str]:
    """content_sha256 -> saved page body, from the URL page cache."""
    pages: dict[str, str] = {}
    folder = root / "data" / "dev" / "url" / "cache" / "pages"
    for path in sorted(folder.glob("*.json")) if folder.exists() else []:
        try:
            page = read_json(path)
        except ValueError:
            continue
        if page.get("content_sha256") and isinstance(page.get("body"), str):
            pages[page["content_sha256"]] = page["body"]
    return pages


def _tokens_of(usage: dict[str, Any] | None) -> int | None:
    usage = usage or {}
    if usage.get("prompt_tokens") is None and usage.get("completion_tokens") is None:
        return None
    return int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)


def _usage_record(usage: dict[str, Any] | None) -> dict[str, Any]:
    usage = usage or {}
    return {
        "calls": usage.get("calls"),
        "elapsed_s": usage.get("elapsed_s"),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "served_models": usage.get("served_models") or [],
    }


# ---------------------------------------------------------- judge packets

def _packet_records(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records = []
    for case in cases:
        raw = case.get("actual")
        validation = case.get("validation_status")
        records.append(
            {
                "id": case["id"],
                "group": case.get("group"),
                "gold": case["expected"],
                "pred": publish(raw, validation),
                "pred_raw": raw,
                "citation_saved_passed": (validation == "passed") if raw in ("supported", "refuted") else None,
                "citation_recheck": None,  # the packet's evidence IS the whole body; there is no separate quote to recheck
                "score": None,
            }
        )
    return records


def load_judge_packets(root: Path = ROOT) -> list[dict[str, Any]]:
    """Synthetic evidence packets with human expected verdicts (data/dev/judge/*)."""
    llm = read_json(root / "data/dev/extract/last_verdict_llm.json")
    compare = read_json(root / "data/dev/extract/last_verdict_compare.json")
    spec = [
        ("judge_packets_dev", "data/dev/judge/eval_expected.json", "dev"),
        ("judge_packets_regression", "data/dev/judge/eval_heldout.json", "heldout"),
        ("judge_packets_final", "data/dev/judge/eval_final.json", "final"),
    ]
    out = []
    for dataset_id, rel, key in spec:
        meta = read_json(root / rel)
        if key == "dev":
            llm_block = {"cases": llm["evaluation"]["cases"], "usage": (llm.get("usage") or {}).get("evaluation")}
            fixed_cases = compare["fixed_rules"]["cases"]
            extra = {"llm_judge_run2": {"cases": compare["llm"]["cases"], "usage": compare["llm"].get("usage")}}
            files = [rel, "data/dev/extract/last_verdict_llm.json", "data/dev/extract/last_verdict_compare.json"]
        else:
            block = llm[key]
            llm_block = {"cases": block["llm"]["cases"], "usage": block["llm"].get("usage")}
            fixed_cases = block["fixed_rules"]["cases"]
            extra = {}
            files = [rel, "data/dev/extract/last_verdict_llm.json"]
        systems: dict[str, Any] = {
            "llm_judge": {
                "era": era_of((llm_block["usage"] or {}).get("served_models")),
                "replay": False,
                "records": _packet_records(llm_block["cases"]),
                "usage": _usage_record(llm_block["usage"]),
            },
            "fixed_rules": {"era": "no-model", "replay": False, "records": _packet_records(fixed_cases), "usage": {}},
        }
        for name, block2 in extra.items():
            systems[name] = {
                "era": era_of((block2["usage"] or {}).get("served_models")),
                "replay": False,
                "records": _packet_records(block2["cases"]),
                "usage": _usage_record(block2["usage"]),
            }
        out.append(
            {
                "id": dataset_id,
                "kind": "verdict",
                "role": meta.get("role") or "unknown",
                "note": meta.get("note", ""),
                "artifacts": [artifact(root, item) for item in files],
                "systems": systems,
            }
        )
    return out


# ------------------------------------------------------------ web cases

def _web_records(
    claims: list[dict[str, Any]],
    labels: dict[str, str],
    bodies_by_source: dict[str, str | None],
    *,
    search_shape: bool,
) -> list[dict[str, Any]]:
    records = []
    for row in claims:
        cid = row.get("id") if search_shape else row.get("claim_id")
        raw = row.get("verdict") if row.get("verdict") in ("supported", "refuted", "insufficient_evidence") else None
        validation = row.get("validation_status")
        refs = row.get("evidence_refs") or []
        rechecks = [verbatim(bodies_by_source.get(ref.get("source_id")), ref) for ref in refs]
        known = [item for item in rechecks if item is not None]
        records.append(
            {
                "id": cid,
                "gold": labels[cid],
                "pred": publish(raw, validation),
                "pred_raw": raw,
                "citation_saved_passed": (validation == "passed") if raw in ("supported", "refuted") else None,
                "citation_recheck": (all(known) if known else None) if raw in ("supported", "refuted") else None,
                "score": None,
                "served_models": (row.get("call_usage") or {}).get("served_models") or [],
                "latency_s": (row.get("call_usage") or {}).get("elapsed_s"),
                "tokens": _tokens_of(row.get("call_usage")),
            }
        )
    return records


def _web_dataset(dataset_id: str, rel: str, root: Path, note: str, *, search_shape: bool, role: str = "smoke") -> dict[str, Any]:
    data = read_json(root / rel)
    cache = _cache_pages(root)
    if search_shape:
        claims = data["claims"]
        labels = {row["id"]: row["human_label"] for row in claims}
        bodies: dict[str, str | None] = {}
        for row in claims:
            for fetched in row.get("fetches") or []:
                passage = fetched.get("passage") or {}
                if passage.get("source_id"):
                    bodies[passage["source_id"]] = cache.get(fetched.get("content_sha256"))
        records = _web_records(claims, labels, bodies, search_shape=True)
    else:
        labels = {item["id"]: item["human_label"] for item in data["human_labels"]}
        bodies = {page["source_id"]: page.get("body") for page in data["acquired"]["pages"]}
        records = _web_records(data["verdicts"]["claims"], labels, bodies, search_shape=False)
    served = sorted({name for record in records for name in record.pop("served_models")})
    return {
        "id": dataset_id,
        "kind": "verdict",
        "role": role,
        "note": note,
        "artifacts": [artifact(root, rel)],
        "systems": {
            "pipeline_judge": {"era": era_of(served), "replay": False, "records": records, "usage": {"served_models": served}}
        },
    }


def load_web_cases(root: Path = ROOT) -> list[dict[str, Any]]:
    return [
        _web_dataset("web_search_cases", "data/dev/search/last_search.json", root,
                     "Live search -> fetch -> judge, human labels fixed before the run (cases.json). Saved run.", search_shape=True),
        _web_dataset("web_url_cases", "data/dev/url/last_url.json", root,
                     "One fetched page (example.com) with human labels; saved run (cache hits).", search_shape=False),
        _web_dataset("web_url_pages", "data/dev/url/last_url_pages.json", root,
                     "Three fetched pages with human labels; saved run.", search_shape=False),
    ]


# ------------------------------------------------------------ human gold

_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


def match_quote(gold_quote: str, candidates: list[tuple[str, str]], threshold: float = 0.9) -> str | None:
    """Id of the candidate whose quote overlaps the gold quote (token containment >= threshold of the shorter)."""
    gold_tokens = _tokens(gold_quote)
    best, best_score = None, 0.0
    for cid, quote in candidates:
        other = _tokens(quote)
        small = min(len(gold_tokens), len(other))
        if not small:
            continue
        score = len(gold_tokens & other) / small
        if score >= threshold and score > best_score:
            best, best_score = cid, score
    return best


def load_human_gold(root: Path = ROOT, run: str = "data/runs/2026-09-18-qwen25-3b") -> dict[str, Any]:
    """First-generation essay demo: human gold (written before the run) vs the documented agent run.

    Only gold claims the old extractor actually reached can be scored; the rest are
    extraction misses and are reported as ``unmatched``. Legacy labels are mapped
    with the same table as ``verdicts.from_legacy``; ``misleading`` is kept.
    """
    gold = read_json(root / "verify/human_gold.json")
    verdicts = read_json(root / run / "verdicts.json")
    candidates = [(row["id"], row["quote"]) for row in verdicts["claims"]]
    by_id = {row["id"]: row for row in verdicts["claims"]}
    records, unmatched = [], []
    for item in gold["claims"]:
        cid = match_quote(item["quote"], candidates)
        if cid is None:
            unmatched.append(item["id"])
            continue
        row = by_id[cid]
        label = row.get("verdict")
        records.append(
            {
                "id": f"{item['id']}~{cid}",
                "gold": LEGACY.get(item["verdict"], item["verdict"]),
                "pred": LEGACY.get(label, label),
                "pred_raw": label,
                "citation_saved_passed": None,
                "citation_recheck": None,
                "score": row.get("confidence"),
            }
        )
    return {
        "id": "human_gold_essay_demo",
        "kind": "verdict",
        "role": "historical",
        "note": (
            "First-generation pipeline (local qwen2.5:3b), not the current request path. Gold written before the run. "
            f"{len(unmatched)} of {len(gold['claims'])} gold claims were never extracted by that run and are excluded "
            f"({', '.join(unmatched)}); labels mapped from the legacy vocabulary."
        ),
        "artifacts": [artifact(root, "verify/human_gold.json"), artifact(root, run + "/verdicts.json")],
        "systems": {"legacy_qwen2.5-3b": {"era": "local-model", "replay": False, "records": records, "usage": {}, "unmatched_gold": unmatched}},
    }


# ------------------------------------------------------------- extraction

def _status(text: str) -> str | None:
    text = text.strip().lower()
    for prefix, label in (("covered_faithful", "faithful"), ("faithful", "faithful"), ("covered_partial", "partial"),
                          ("partial", "partial"), ("missing", "missing")):
        if text.startswith(prefix):
            return label
    return None


def _checkpoints(scores_path: Path) -> list[dict[str, Any]]:
    """Checkpoint statuses. A replay file has no ``scores``: it is the original file plus ``changed_vs_original``."""
    data = read_json(scores_path)
    if "scores" in data:
        scores = data["scores"]
    else:
        scores = dict(read_json(scores_path.with_name("checkpoint_scores.json"))["scores"])
        for cid, text in (data.get("changed_vs_original") or {}).items():
            moved = re.match(r"\s*(\w+)\s*->\s*(\w+)", str(text))
            if moved:
                scores[cid] = moved.group(2)
    out = []
    for cid, text in scores.items():
        status = _status(str(text))
        if status:  # "GOLD: 6/6 covered" is a reference-claim tally, not a checkpoint
            out.append({"id": cid, "status": status})
    return out


def _manifest_quote_counts(manifest_path: Path) -> list[dict[str, Any]]:
    manifest = read_json(manifest_path)
    return [
        {"article": row["article_id"], "accepted": int(row["accepted_items"]), "rejected": int(row["rejected_items"]),
         "elapsed_s": row.get("elapsed_seconds"), "usage": row.get("usage"), "model": row.get("served_model")}
        for row in manifest["results"] if row.get("status") == "completed"
    ]


def load_extraction(root: Path = ROOT) -> list[dict[str, Any]]:
    reg = "data/dev/article_mvp_regression/after/prompt-v2-16384/20261119T084848.429760Z"
    gen = "data/dev/article_generalization/runs/prompt-v2-16384/20261119T093811.469020Z"
    out = []
    for dataset_id, base, role, scores_name, replay, note in [
        ("extraction_regression_v2", reg, "regression", "checkpoint_scores.json", False,
         "Prompt article-claims-v2 on the regression articles; 7 frozen checkpoints scored by hand."),
        ("extraction_heldout_v2", gen, "held-out", "checkpoint_scores.json", False,
         "Prompt v2 on three new articles; 21 checkpoints frozen (SHA256-verified) before the run; scored by hand."),
        ("extraction_heldout_v2_replay", gen, "replay", "checkpoint_scores_replay_extraction4.json", True,
         "Same saved model outputs re-scored after deterministic rules written after reading their failures. "
         "NOT a new model result and not out-of-sample."),
    ]:
        manifest = read_json(private_artifacts.resolve(root, base + "/manifest.json"))
        files = [base + "/" + scores_name, base + "/manifest.json"]
        if replay:
            files.append(base + "/checkpoint_scores.json")
        out.append(
            {
                "id": dataset_id,
                "kind": "extraction",
                "role": role,
                "note": note,
                "artifacts": [artifact(root, item) for item in files],
                "systems": {
                    "extract_claims_v2": {
                        "era": era_of([f"{(manifest.get('provider') or {}).get('provider', '')}/{manifest.get('model', '')}"]),
                        "replay": replay,
                        "records": _checkpoints(root / base / scores_name),
                        "quote_counts": _manifest_quote_counts(private_artifacts.resolve(root, base + "/manifest.json")),
                        "usage": {"served_models": [f"{(manifest.get('provider') or {}).get('provider')}/{manifest.get('model')}"]},
                    }
                },
            }
        )
    return out


def load_chan_chan_review(root: Path = ROOT) -> dict[str, Any]:
    """Claim-level human review of the saved 29-claim Chan Chan extraction (markdown -> records)."""
    rel = "data/dev/article_mvp_regression/manual_review_chan_chan_29.md"
    text = (root / rel).read_text(encoding="utf-8")
    section = text.split("## Claim-level review notes", 1)[1].split("\n## ", 1)[0]
    records = []
    for match in re.finditer(r"^(\d+)\.\s+\*\*(.+?)\*\*", section, re.MULTILINE):
        number, lead = int(match.group(1)), match.group(2).strip().rstrip(".")
        lead_l = lead.lower()
        if lead_l in ("no issue", "no material issue"):
            status = "ok"
        elif lead_l.startswith("overlap with claim") and "not a full duplicate" in lead_l:
            status = "overlap_only"
        else:
            status = "fault"
        records.append({"id": f"claim{number}", "status": status, "lead": lead})
    return {
        "id": "chan_chan_claim_review",
        "kind": "extraction",
        "role": "regression",
        "note": "One reviewer, one article, baseline run (max 8192 tokens). 'fault' = attribution/relationship/qualifier loss "
                "(overlap-only claims are not faults). Parsed from the human review markdown; not edited.",
        "artifacts": [artifact(root, rel)],
        "systems": {"chan_chan_baseline_groq_8192": {"era": "groq", "replay": False, "records": records, "usage": {}}},
    }


def load_passage_gold(root: Path = ROOT) -> dict[str, Any] | None:
    """Frozen passage-selection fixture. Page text comes from the local page cache; a case whose page is
    absent or whose sha256 differs is skipped (and counted), never silently kept. None if no case is usable."""
    rel = "data/dev/eval/passage_gold.json"
    gold = read_json(root / rel)
    cache = _cache_pages(root)
    cases, skipped = [], []
    for case in gold["cases"]:
        body = cache.get(case["page_sha256"])
        if body is None or any(body[g["start"]:g["end"]] != g["quote"] for g in case["gold"]):
            skipped.append(case["id"])
            continue
        cases.append({**case, "body": body})
    if not cases:
        return None
    return {
        "id": "passage_selection_gold",
        "kind": "passages",
        "role": "regression",
        "note": gold["definition"] + " " + gold["claims"] + (f" SKIPPED (page missing/changed): {skipped}" if skipped else ""),
        "artifacts": [artifact(root, rel)],
        "cases": cases,
        "skipped": skipped,
        "systems": {},
    }


def load_all(root: Path = ROOT) -> list[dict[str, Any]]:
    out = [
        *load_judge_packets(root),
        *load_web_cases(root),
        load_human_gold(root),
        *load_extraction(root),
        load_chan_chan_review(root),
    ]
    passages = load_passage_gold(root)
    if passages:
        out.append(passages)
    return out
