"""Adaptive Evidence Reading live judge pilot (``adaptive-pilot-1``). DEVELOPMENT DIAGNOSTIC on consumed sets.

    .venv/bin/python scripts/adaptive_pilot.py freeze                # no model call: sample + manifest + protocol
    .venv/bin/python scripts/adaptive_pilot.py run   --run <dir>     # real judge calls, capped, one per claim per arm
    .venv/bin/python scripts/adaptive_pilot.py score --run <dir>     # no model call: metrics + report

Lives in ``scripts/`` (not ``pipeline/``) because it imports the experimental ``evidence_ids``, ``adaptive_reading``
and ``document_reading`` modules, whose isolation tests require that nothing under ``pipeline/`` or ``web/`` imports
them. No production module imports this file.

Arms (same claims, cached pages, model, provider, verdict rules):
  A  shipped single-passage packet (adaptive_reading mode single) + shipped judge (judge_evidence.judge_one, prompt
     config/prompts/judge_evidence.md, exact-slice validation) + search_evidence citation binding + verdicts.assess.
  B  adaptive_reading D (complementary, full pages <= 6,000 chars, global 12,000 chars, 3 passages/page) + same judge.
  C  same packet as B + evidence_ids.judge_with_ids (Evidence-ID prompt delta, IDs -> exact spans) + same binding/assess.
Runner-only overrides (process-local, no file edited): ``judge_evidence.MAX_REPAIRS = 0`` (no citation repair; the
Evidence-ID arm gets ``max_repairs=0``); network search / fetch entry points replaced by functions that raise.
Outputs only under ``~/.factthread_local/adaptive_pilot/<UTC timestamp>/``; never under the repo ``data/``.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import statistics
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
for sub in ("pipeline", "scripts"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

VERSION = "adaptive-pilot-1"
SEED = "adaptive-pilot-1"
OUT_ROOT = Path.home() / ".factthread_local" / "adaptive_pilot"
ARMS = ("A", "B", "C")
DECISIVE = ("supported", "refuted")
CLASSES = ("supported", "refuted", "insufficient_evidence")
CAP = 72
PACE_S = 4.0
CONFIG = {
    "A": {"mode": "single", "full_short": False},
    "B": {"mode": "complementary", "full_short": True, "short_page_chars": 6000, "k": 3},
}
CONFIG["C"] = dict(CONFIG["B"])
TARGETS = {  # bucket -> gold -> count (8 per bucket, 8 per class overall)
    "never_reached_judge": {"supported": 3, "refuted": 3, "insufficient_evidence": 2},
    "insufficient_coverage": {"supported": 3, "refuted": 2, "insufficient_evidence": 3},
    "originally_correct": {"supported": 2, "refuted": 3, "insufficient_evidence": 3},
}
LABEL_FILES = {s: f"data/dev/eval/fresh_set_{s}/labels_frozen.json" for s in ("v1", "v2", "v3", "v4")}
REQUIRED_ENV = {"FACTTHREAD_ALLOW_PAID": "false", "FACTTHREAD_OPENROUTER_FALLBACK": "false", "FACTTHREAD_PROVIDER": "cerebras"}
_STRIP = ("verdict", "judge_status", "validation_status", "citation_passed", "evidence_refs", "explanation", "limitations",
          "judge_requests", "call_usage", "document_scope", "attribution_check", "content_check", "retrieval_rounds",
          "compound", "adjudication", "sufficient_evidence_found", "relevant_passage_found", "evidence_found",
          "passages", "sources", "passages_per_page", "retry_at", "provider", "model", "check_scope", "checks")


class PilotStop(RuntimeError):
    """Stop the whole run (rate limit, provider mismatch, cap, operational error, ...)."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def guard_out(path: Path) -> Path:
    path = Path(path).expanduser().resolve()
    data = (ROOT / "data").resolve()
    if path == data or data in path.parents or path == ROOT.resolve() or ROOT.resolve() in path.parents:
        raise SystemExit(f"refusing to write inside the repository: {path}")
    return path


# ------------------------------------------------------------------ environment

def prepare_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Process-local env: required values set, every other FACTTHREAD_* variable removed (all experimental flags off)."""
    target = os.environ if env is None else env
    for key in [k for k in target if k.startswith("FACTTHREAD_") and k not in REQUIRED_ENV]:
        del target[key]
    target.update(REQUIRED_ENV)
    return target


def block_network() -> None:
    """Runner-only: search and fetch entry points raise, so retrieval stays fixed to the cache."""
    import acquire_url
    import safe_fetch
    import search_evidence

    def _refuse(*_a: Any, **_k: Any) -> Any:
        raise PilotStop("a search or fetch was attempted")

    search_evidence.configured_search = _refuse
    for name in dir(safe_fetch):
        if name.startswith("fetch") and callable(getattr(safe_fetch, name)):
            setattr(safe_fetch, name, _refuse)
    acquire_url._cached_page = _refuse


def preflight() -> dict[str, Any]:
    """No model call. Provider chain, model, base URL host, key presence (status only), paid/fallback switches."""
    from urllib.parse import urlparse

    import llm_client
    import recovery
    import verdicts

    prepare_env()
    llm_client.configure_providers(allow_openrouter_fallback=False, allow_paid=False)
    chain = llm_client.provider_chain(llm_client.GROQ_MODEL)
    report = {
        "requested_model": llm_client.GROQ_MODEL,
        "chain": [{"provider": t["provider"], "model": t["model"], "base_url_host": urlparse(t["base_url"]).netloc,
                   "route_reason": t.get("route_reason")} for t in chain],
        "key_status": {t["key_name"]: llm_client.lookup_key(t["key_name"])[1] for t in chain},
        "allow_paid": llm_client.ALLOW_PAID, "allow_openrouter_fallback": llm_client.ALLOW_OPENROUTER_FALLBACK,
        "confirmed_free": llm_client.confirmed_free("cerebras", llm_client.CEREBRAS_MODEL),
        "factthread_env": {k: v for k, v in os.environ.items() if k.startswith("FACTTHREAD_")},
        "flags_off": {"citation_subspan": not recovery.subspan_enabled(), "passage_fallback": not recovery.fallback_enabled(),
                      "passage_coverage": not recovery.coverage_enabled(), "no_relevant_passage_r11": not verdicts.no_passage_enabled()},
        "client_max_retries": 0,
        "quota_visible_before_call": "no: the client exposes rate-limit headers only on a response",
    }
    ok = (len(chain) == 1 and chain[0]["provider"] == "cerebras" and chain[0]["model"] == "gpt-oss-120b"
          and report["key_status"].get("CEREBRAS_API_KEY") == "ok" and not report["allow_paid"]
          and not report["allow_openrouter_fallback"] and all(report["flags_off"].values()))
    report["ok"] = ok
    return report


# ------------------------------------------------------------------ data

def load_gold(root: Path = ROOT) -> dict[tuple[str, str], str]:
    out = {}
    for s, rel in LABEL_FILES.items():
        labels = json.loads((root / rel).read_text(encoding="utf-8"))["labels"]
        for cid, label in labels.items():
            out[(s, cid)] = label if isinstance(label, str) else (label.get("label") or label.get("human_label"))
    return out


def readable_pages(record: dict[str, Any], cache: Path | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    import document_reading as dr
    import eval_document_reading as edr

    pages = edr.record_pages(record, cache or edr.CACHE)
    return [p for p in pages if not dr._failure(p)], pages


def original_published(record: dict[str, Any]) -> dict[str, Any]:
    import citation_audit
    import verdicts

    out = verdicts.assess(copy.deepcopy(record), citation_l2=citation_audit.mode_from_env(), bodies=citation_audit.page_bodies(record))
    return {"label": out.get("label"), "rule": out.get("rule")}


def judge_ran(record: dict[str, Any]) -> bool:
    return bool(record.get("judge_requests"))


def missed_terms(record: dict[str, Any], readable: list[dict[str, Any]]) -> list[str]:
    import failure_modes as fm

    terms = fm.key_terms(record["claim"])
    avail = set().union(*(fm.hits(terms, p["body"]) for p in readable)) if readable else set()
    stored = fm.hits(terms, " ".join(str(p.get("quote") or "") for p in record.get("passages") or []))
    return sorted(avail - stored)


def bucket_of(record: dict[str, Any], gold: str, published: str | None, readable: list[dict[str, Any]]) -> str | None:
    if not readable:
        return None
    if not judge_ran(record) and not record.get("passages"):
        return "never_reached_judge"
    if judge_ran(record) and missed_terms(record, readable) and (published != gold or published == "insufficient_evidence"):
        return "insufficient_coverage"
    if judge_ran(record) and published == gold:
        return "originally_correct"
    return None


def _order(s: str, cid: str) -> str:
    return sha256_bytes(f"{SEED}|{s}|{cid}".encode())


def select_sample(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """candidates: {set, id, bucket, gold}. Deterministic: per bucket, per gold class, sha256(seed|set|id) order;
    a short class is filled from the bucket's remaining claims in the same hash order (logged)."""
    chosen: list[dict[str, Any]] = []
    notes: list[str] = []
    for bucket, targets in TARGETS.items():
        pool = sorted([c for c in candidates if c["bucket"] == bucket], key=lambda c: _order(c["set"], c["id"]))
        picked: list[dict[str, Any]] = []
        for gold, n in targets.items():
            got = [c for c in pool if c["gold"] == gold][:n]
            if len(got) < n:
                notes.append(f"{bucket}: only {len(got)} {gold} available for target {n}")
            picked += got
        need = sum(targets.values()) - len(picked)
        if need > 0:
            rest = [c for c in pool if c not in picked][:need]
            notes.append(f"{bucket}: filled {len(rest)} slot(s) from other classes in hash order: "
                         + ", ".join(f"{c['set']}/{c['id']}({c['gold']})" for c in rest))
            picked += rest
        if len(picked) < sum(targets.values()):
            notes.append(f"{bucket}: only {len(picked)} claims available in total")
        chosen += picked
    return chosen, notes


# ------------------------------------------------------------------ packets / rows

def arm_packet(arm: str, claim: str, pages: list[dict[str, Any]]) -> dict[str, Any]:
    import adaptive_reading as ar

    return ar.build_packet(claim, pages, **CONFIG[arm])


def packet_digest(packet: dict[str, Any]) -> str:
    return sha256_bytes(json.dumps([s["segment_id"] for p in packet["plan"]["packets"] for s in p]).encode())


def shipped_row(record: dict[str, Any], packet: dict[str, Any], pages: list[dict[str, Any]]):
    """The combined row ``search_evidence._judge_record`` builds, from the packet's pieces."""
    import adaptive_reading as ar

    passages = ar.judge_passages(packet)
    if not passages:
        return None, {}, [], [], []
    by_sid = {p["source_id"]: p for p in pages if p.get("source_id")}  # failed-fetch stubs carry no source_id
    used = list(dict.fromkeys(p["source_id"] for p in passages))
    packet_pages = [by_sid[s] for s in used]
    sources = [{"source_id": s, "url": by_sid[s].get("final_url") or by_sid[s].get("original_url"),
                "title": by_sid[s].get("title") or "", "independent": True} for s in used]
    row = {
        "claim_id": record["id"], "normalized_claim": record["claim"], "fact_type": "checkable_fact",
        "verification_scope": "external_fact", "status": "ready",
        "source": {"source_id": sources[0]["source_id"], "document_type": "webpage", "document_ref": sources[0]["url"],
                   "is_complete": False},
        "sources": sources, "passages": passages, "document": None,
    }
    bodies = {p["source_id"]: p.get("body") or "" for p in packet_pages}
    return row, bodies, packet_pages, sources, passages


def finalize(base: dict[str, Any], judged: dict[str, Any] | None, packet_pages: list[dict[str, Any]],
             sources: list[dict[str, Any]], passages: list[dict[str, Any]]) -> dict[str, Any]:
    """The post-judge steps of ``search_evidence._judge_record`` (citation binding, citation_passed, independence,
    named attribution), reusing its helpers; no cache write, no cooldown write."""
    import search_evidence as se

    record = {k: v for k, v in copy.deepcopy(base).items() if k not in _STRIP}
    record["limitations"] = []
    record["passages"] = [{k: p.get(k) for k in ("source_id", "url", "start", "end", "quote")} for p in passages]
    record["sources"] = sources
    record["relevant_passage_found"] = bool(passages)
    record["evidence_found"] = bool(passages)
    if judged is None:
        record["judge_status"] = "not_run"
        record["verdict"] = None
        record["sufficient_evidence_found"] = None
        return record
    refs, mismatches = se._bind_citations(judged.get("evidence_refs") or [], packet_pages)
    flags = {item.get("source_id"): item for item in sources}
    for ref in refs:
        flag = flags.get(ref.get("source_id"), {})
        if "independent" in flag:
            ref["independent"] = flag["independent"]
    record["evidence_refs"] = refs
    record["explanation"] = judged.get("explanation")
    record["document_scope"] = judged.get("document_scope")
    record["limitations"] = list(judged.get("limitations") or [])
    record["validation_status"] = judged.get("validation_status")
    record["verdict"] = judged.get("verdict")
    record["judge_status"] = "not_run" if judged.get("judge_status") == "pending" else judged.get("judge_status")
    se._apply_named_attribution(record)
    if mismatches:
        record["verdict"] = None
        record["judge_status"] = "failed"
        record["validation_status"] = "failed"
        record["citation_passed"] = False
    elif record["validation_status"] in {"failed", "validation_failed"}:
        record["citation_passed"] = False
    elif record["validation_status"] == "passed" and record["verdict"] in se.VERDICTS:
        record["citation_passed"] = True
    else:
        record["citation_passed"] = None
    independent = [r for r in refs if r.get("independent") is not False and r.get("source_role") != "input_article"]
    if record["verdict"] in DECISIVE and not independent:
        record["verdict"] = "insufficient_evidence"
    se._record_direct_fetch(record)
    record["sufficient_evidence_found"] = record.get("verdict") in DECISIVE if record.get("judge_status") == "completed" else None
    return record


def publish(record: dict[str, Any]) -> dict[str, Any]:
    import citation_audit
    import verdicts

    out = verdicts.assess(copy.deepcopy(record), citation_l2=citation_audit.mode_from_env(),
                          bodies=citation_audit.page_bodies(record), no_relevant_passage=False)
    return {"label": out.get("label"), "rule": out.get("rule"), "audit_status": out.get("audit_status"),
            "audit_l1": (out.get("audit_l1") or {}).get("status"), "audit_l2": (out.get("audit_l2") or {}).get("status"),
            "audit_l2_mode": (out.get("audit_l2") or {}).get("mode")}


# ------------------------------------------------------------------ gated model calls

class Gate:
    """Every model call goes through here: cap, one call per (claim, arm), pacing, provider/model checks, stop rules."""

    def __init__(self, factory: Callable[[Any], Callable[[str, str], str]], *, cap: int = CAP, pace_s: float = PACE_S,
                 sleeper: Callable[[float], None] = time.sleep, log: Callable[[dict[str, Any]], None] = lambda _r: None,
                 expect_provider: str = "cerebras", expect_model: str = "gpt-oss-120b", prior_count: int = 0,
                 prior_used: set[tuple[str, str, str]] | None = None,
                 pre_call: Callable[[tuple[str, str, str], "Gate"], float] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.factory, self.cap, self.pace_s, self.sleeper, self.log = factory, cap, pace_s, sleeper, log
        self.expect_provider, self.expect_model = expect_provider, expect_model
        self.count = prior_count  # requests already sent in this run, failed ones included
        self.session = 0  # requests sent by this process
        self.used: set[tuple[str, str, str]] = set(prior_used or ())
        self.last: dict[str, Any] | None = None
        self.pre_call, self.clock = pre_call, clock
        self.last_end: float | None = None

    def complete_for(self, key: tuple[str, str, str]) -> Callable[[str, str], str]:
        def complete(system: str, user: str) -> str:
            import judge_evidence

            if key in self.used:
                raise PilotStop(f"a second model call was requested for {key}")
            if self.count >= self.cap:
                raise PilotStop(f"call cap {self.cap} reached")
            planned = self.pre_call(key, self) if self.pre_call is not None else (self.pace_s if self.session else 0.0)
            self.used.add(key)
            if planned > 0:
                self.sleeper(planned)
            self.count += 1
            self.session += 1
            meter = judge_evidence.CallMeter()
            now = self.clock()
            gap = None if self.last_end is None else round(now - self.last_end, 3)
            started = time.perf_counter()
            entry: dict[str, Any] = {"key": list(key), "n": self.count, "started_utc": datetime.now(timezone.utc).isoformat(),
                                     "planned_gap_s": round(planned, 3), "gap_before_s": gap,
                                     "prompt_chars": {"system": len(system), "user": len(user)}}
            try:
                content = self.factory(meter)(system, user)
            except Exception as exc:  # noqa: BLE001
                import llm_client

                self.last_end = self.clock()
                entry.update(error=type(exc).__name__, rate_limited=bool(llm_client.is_rate_limit(exc)),
                             elapsed_s=round(time.perf_counter() - started, 3),
                             retry_after_s=llm_client.retry_after_seconds(exc),
                             attempts=[{k: a.get(k) for k in ("provider", "model", "error", "http_status", "error_type",
                                                              "error_code", "error_body", "rate_limit_headers")}
                                       for a in getattr(exc, "attempts", None) or []])
                self.last = entry
                self.log(entry)
                raise PilotStop(("rate_limit: " if entry["rate_limited"] else "operational: ") + type(exc).__name__) from exc
            self.last_end = self.clock()
            meta = meter.calls[-1] if meter.calls else {}
            attempts = meta.get("attempts") or []
            entry.update(
                elapsed_s=round(time.perf_counter() - started, 3), provider=meta.get("provider"),
                requested_model=meta.get("requested_model"), served_model=meta.get("model"),
                route_reason=meta.get("route_reason"), usage=meta.get("usage") or {}, finish_reason=meta.get("finish_reason"),
                rate_limit_headers=meta.get("rate_limit_headers") or {}, http_status=meta.get("http_status"),
                attempts=[{k: a.get(k) for k in ("provider", "model", "ok", "error")} for a in attempts],
                cost_usd=meta.get("cost_usd"), system_sha256=sha256_bytes(system.encode()), raw_reply=content,
            )
            self.last = entry
            self.log(entry)
            if meta.get("provider") != self.expect_provider or meta.get("requested_model") != self.expect_model \
                    or len(attempts) != 1 or any(a.get("provider") != self.expect_provider for a in attempts):
                raise PilotStop(f"provider/model mismatch: {meta.get('provider')}/{meta.get('requested_model')} attempts={len(attempts)}")
            return content

        return complete


def live_factory(meter: Any) -> Callable[[str, str], str]:
    import judge_evidence
    import llm_client

    return judge_evidence._live_complete(llm_client.GROQ_MODEL, meter)


def judge_claim_arm(arm: str, record: dict[str, Any], pages: list[dict[str, Any]], gate: Gate) -> dict[str, Any]:
    """One arm for one claim: at most one model call; result row (no page text beyond cited span offsets)."""
    import evidence_ids
    import judge_evidence

    packet = arm_packet(arm, record["claim"], pages)
    row, bodies, packet_pages, sources, passages = shipped_row(record, packet, pages)
    out: dict[str, Any] = {"arm": arm, "set": record["_set"], "id": record["id"], "packet_digest": packet_digest(packet),
                           "pieces": [{k: p[k] for k in ("source_id", "start", "end")} for p in passages],
                           "evidence_chars": packet["evidence_chars"], "est_tokens": packet["estimated_tokens"]}
    if row is None:
        rec = finalize(record, None, [], [], [])
        out.update(called=False, outcome="no_packet", raw_verdict=None, published=publish(rec), refs=[])
        return out
    key = (record["_set"], record["id"], arm)
    judge_evidence.MAX_REPAIRS = 0  # runner-only: no citation repair call
    if arm == "C":
        meta_pages = [{"source_id": p["source_id"], "content_sha256": p.get("content_sha256"), "final_url": p.get("final_url")}
                      for p in packet_pages]
        judged = evidence_ids.judge_with_ids(row, bodies, complete=gate.complete_for(key), pages=meta_pages, max_repairs=0)
    else:
        judged = judge_evidence.judge_one(row, bodies, judge="llm", complete=gate.complete_for(key),
                                          model="gpt-oss-120b", meter=None)
    # acquire_url.judge_acquired's status rule after a judge call that did not raise (its rate-limit retry is not used)
    if judged.get("verdict") in judge_evidence.VERDICTS:
        judged["judge_status"] = "completed"
    elif judged.get("judge_status") is None:
        judged["judge_status"] = judged.get("validation_status") or "model_error"
    raw = ((judged.get("judge_requests") or [{}])[0]).get("raw_reply") if judged.get("judge_requests") else None
    called = key in gate.used
    rec = finalize(record, judged, packet_pages, sources, passages)
    pub = publish(rec)
    raw_verdict = None
    if raw is not None:
        try:
            raw_verdict = judge_evidence._parse_object(raw).get("verdict")
        except Exception:  # noqa: BLE001
            raw_verdict = None
    out.update(
        called=called, requests=len(judged.get("judge_requests") or []), raw_verdict=raw_verdict,
        judge_status=rec.get("judge_status"), validation_status=rec.get("validation_status"),
        validation_errors=[e for r in judged.get("judge_requests") or [] for e in r.get("validation_errors") or []],
        citation_passed=rec.get("citation_passed"), published=pub,
        refs=[{k: r.get(k) for k in ("source_id", "start", "end", "evidence_id")} for r in rec.get("evidence_refs") or []],
        explanation=rec.get("explanation"), outcome="called" if called else "blocked_before_model",
    )
    return out


# ------------------------------------------------------------------ freeze

def build_candidates(root: Path = ROOT) -> tuple[list[dict[str, Any]], list[str], dict[tuple[str, str], dict[str, Any]]]:
    import eval_document_reading as edr

    gold = load_gold(root)
    notes, cands, records = [], [], {}
    for s, rec in edr.load_records(root):
        g = gold[(s, rec["id"])]
        if rec.get("human_label") != g:
            notes.append(f"{s}/{rec['id']}: record human_label {rec.get('human_label')} differs from frozen {g}; frozen used")
        readable, _ = readable_pages(rec)
        pub = original_published(rec)
        b = bucket_of(rec, g, pub["label"], readable)
        records[(s, rec["id"])] = rec
        if b:
            cands.append({"set": s, "id": rec["id"], "bucket": b, "gold": g, "original_verdict": rec.get("verdict"),
                          "original_published": pub["label"], "original_rule": pub["rule"],
                          "original_judge_status": rec.get("judge_status"), "readable_pages": len(readable),
                          "missed_terms": len(missed_terms(rec, readable)) if judge_ran(rec) else None})
    return cands, notes, records


def freeze(out_root: Path = OUT_ROOT) -> Path:
    import adaptive_reading as ar
    import judge_evidence

    cands, notes, records = build_candidates()
    sample, sel_notes = select_sample(cands)
    for c in sample:
        rec = records[(c["set"], c["id"])]
        readable, pages = readable_pages(rec)
        for arm in ("A", "B"):
            p = arm_packet(arm, rec["claim"], pages)
            c[f"packet_{arm}"] = {"digest": packet_digest(p), "pieces": sum(len(x) for x in p["plan"]["packets"]),
                                  "evidence_chars": p["evidence_chars"], "est_tokens": p["estimated_tokens"],
                                  "judge_calls": p["judge_calls"]}
    expected = {"A": sum(c["packet_A"]["judge_calls"] for c in sample), "B": sum(c["packet_B"]["judge_calls"] for c in sample)}
    expected["C"] = expected["B"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run = guard_out(out_root / stamp)
    run.mkdir(parents=True, exist_ok=False)
    files = ["pipeline/adaptive_reading.py", "pipeline/document_reading.py", "pipeline/evidence_ids.py",
             "pipeline/judge_evidence.py", "pipeline/verdicts.py", "pipeline/search_evidence.py",
             "config/prompts/judge_evidence.md", "scripts/adaptive_pilot.py", "scripts/llm_client.py"]
    manifest = {
        "version": VERSION, "frozen_at_utc": datetime.now(timezone.utc).isoformat(), "seed": SEED,
        "status": "development diagnostic pilot on consumed sets v1-v4; NOT held-out",
        "selection_rule": {
            "records": "eval_document_reading.RUNS (v1-v4 pipeline_iterative.json), v4 without fs17/fs38",
            "gold": "data/dev/eval/fresh_set_v*/labels_frozen.json",
            "readable": "at least one fetched page in the page cache with sha256(body) == logged content_sha256",
            "never_reached_judge": "no judge_requests and no stored passages",
            "insufficient_coverage": "judge ran; >=1 claim key term (failure_modes.key_terms) on a readable page is absent "
                                     "from the stored passages; original published label != gold or == insufficient_evidence",
            "originally_correct": "judge ran; original published label (verdicts.assess as shipped) == gold",
            "priority": "buckets exclusive in the order above",
            "order": "sha256(seed|set|id) ascending within bucket and gold class; targets per bucket in TARGETS; "
                     "short classes filled from the bucket's remaining claims in the same order",
            "targets": TARGETS,
        },
        "selection_notes": notes + sel_notes, "candidates_per_bucket": dict(Counter(c["bucket"] for c in cands)),
        "candidates_per_bucket_gold": {f"{b}|{g}": n for (b, g), n in Counter((c["bucket"], c["gold"]) for c in cands).items()},
        "claims": sample,
        "composition": {"bucket": dict(Counter(c["bucket"] for c in sample)), "gold": dict(Counter(c["gold"] for c in sample)),
                        "set": dict(Counter(c["set"] for c in sample))},
        "arms": {"A": "shipped single passage + shipped citation protocol", "B": "adaptive D@6k + shipped citation protocol",
                 "C": "adaptive D@6k + Evidence-ID citation protocol (evidence_ids.judge_with_ids)"},
        "config": {"A": CONFIG["A"], "B": CONFIG["B"], "C": CONFIG["C"], "global_chars": ar.GLOBAL_CHARS,
                   "token_budget": ar.TOKEN_BUDGET, "judge_evidence_char_limit": judge_evidence.EVIDENCE_CHAR_LIMIT,
                   "max_repairs": 0, "cap": CAP, "pace_s": PACE_S, "env": REQUIRED_ENV,
                   "model": "gpt-oss-120b", "provider": "cerebras", "temperature": 0.0},
        "expected_calls": expected,
        "code_sha256": {f: sha256_file(ROOT / f) for f in files},
    }
    (run / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    (run / "protocol.md").write_text(PROTOCOL, encoding="utf-8")
    frozen = {"manifest_sha256": sha256_file(run / "manifest.json"), "protocol_sha256": sha256_file(run / "protocol.md"),
              "frozen_at_utc": manifest["frozen_at_utc"]}
    (run / "FROZEN.json").write_text(json.dumps(frozen, indent=2), encoding="utf-8")
    return run


def verify_frozen(run: Path) -> dict[str, Any]:
    frozen = json.loads((run / "FROZEN.json").read_text(encoding="utf-8"))
    if sha256_file(run / "manifest.json") != frozen["manifest_sha256"] or sha256_file(run / "protocol.md") != frozen["protocol_sha256"]:
        raise PilotStop("manifest or protocol changed after freezing")
    return json.loads((run / "manifest.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ run

def run_pilot(run: Path, *, factory: Callable[[Any], Callable[[str, str], str]] = live_factory,
              sleeper: Callable[[float], None] = time.sleep, records: dict | None = None, check_env: bool = True,
              network_guard: bool = True) -> dict[str, Any]:
    import eval_document_reading as edr

    run = guard_out(run)
    manifest = verify_frozen(run)
    if check_env:
        pre = preflight()
        (run / "preflight.json").write_text(json.dumps(pre, indent=2), encoding="utf-8")
        if not pre["ok"]:
            raise PilotStop("preflight failed")
    if network_guard:
        block_network()
    if records is None:
        records = {(s, r["id"]): r for s, r in edr.load_records()}
    calls_log = open(run / "calls.jsonl", "a", encoding="utf-8")
    results_log = open(run / "results.jsonl", "a", encoding="utf-8")
    deviations: list[str] = []
    dev_file = run / "deviations.jsonl"
    if dev_file.exists():
        deviations += [json.loads(line)["deviation"] for line in dev_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    for path, digest in manifest.get("code_sha256", {}).items():
        now = sha256_file(ROOT / path)
        if now != digest:
            deviations.append(f"code changed after freezing: {path} {digest[:12]} -> {now[:12]}")

    def log(entry: dict[str, Any]) -> None:
        calls_log.write(json.dumps(entry) + "\n")
        calls_log.flush()

    gate = Gate(factory, cap=manifest["config"]["cap"], pace_s=manifest["config"]["pace_s"], sleeper=sleeper, log=log)
    stop = None
    try:
        for c in manifest["claims"]:
            rec = dict(records[(c["set"], c["id"])])
            rec["_set"] = c["set"]
            _, pages = readable_pages(rec)
            for arm in ARMS:
                digest = packet_digest(arm_packet(arm, rec["claim"], pages))
                if digest != c["packet_A" if arm == "A" else "packet_B"]["digest"]:
                    raise PilotStop(f"{c['set']}/{c['id']} arm {arm}: packet differs from the frozen manifest")
                try:
                    res = judge_claim_arm(arm, rec, pages, gate)
                except PilotStop as exc:
                    stop = {"reason": str(exc), "claim": f"{c['set']}/{c['id']}", "arm": arm, "calls_made": gate.count}
                    raise
                res.update(bucket=c["bucket"], gold=c["gold"], original_published=c["original_published"])
                results_log.write(json.dumps(res) + "\n")
                results_log.flush()
    except PilotStop as exc:
        stop = stop or {"reason": str(exc), "calls_made": gate.count}
    except Exception as exc:  # runner error: stop, never retry
        stop = {"reason": f"runner error {type(exc).__name__}: {exc}", "calls_made": gate.count}
    finally:
        calls_log.close()
        results_log.close()
    summary = {"calls_made": gate.count, "stop": stop, "deviations": deviations,
               "finished_utc": datetime.now(timezone.utc).isoformat()}
    (run / "run_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


# ------------------------------------------------------------------ resume (amendment 1, Nancy 2026-11-30)

RESEND_ALLOWED = {("v4", "fs21", "B")}  # refused with HTTP 429 in attempt 2; re-sent exactly once
MIN_GAP_S = 45.0  # free trial gpt-oss-120b: 5 RPM, 30K uncached TPM (refill 500 tok/s), 90K total TPM, 1M TPH, 1M TPD
DAY_MARGIN = 1.3  # projected remaining tokens x margin must fit in the reported day bucket


def capture_rate_headers() -> None:
    """Process-local: keep every x-ratelimit-* / retry-after / cerebras-* response header (Cerebras uses
    -minute/-hour/-day names that llm_client's OpenAI-style list misses). Logging only; the request is unchanged."""
    import llm_client

    def grab(headers: object) -> dict[str, str]:
        if headers is None or not hasattr(headers, "items"):
            return {}
        return {str(k).lower(): str(v) for k, v in headers.items()
                if str(k).lower().startswith(("x-ratelimit", "retry-after", "cerebras-"))}

    llm_client._rate_limit_headers = grab


def _hnum(headers: dict[str, Any], name: str) -> float | None:
    try:
        return float(headers[name])
    except (KeyError, TypeError, ValueError):
        return None


class RatePlanner:
    """Gap before each request: MIN_GAP_S, raised when the last response's headers show the minute buckets not yet
    refilled; stops before a request when the reported day/hour token bucket cannot cover the projected remainder."""

    def __init__(self, projection: dict[tuple[str, str, str], int], min_gap_s: float = MIN_GAP_S,
                 day_margin: float = DAY_MARGIN):
        self.projection, self.min_gap_s, self.day_margin = dict(projection), min_gap_s, day_margin
        self.done: set[tuple[str, str, str]] = set()

    def remaining_need(self) -> float:
        return sum(v for k, v in self.projection.items() if k not in self.done) * self.day_margin

    def __call__(self, key: tuple[str, str, str], gate: "Gate") -> float:
        headers = (gate.last or {}).get("rate_limit_headers") or {}
        need = self.remaining_need()
        for window in ("day", "hour"):
            left = _hnum(headers, f"x-ratelimit-remaining-tokens-{window}")
            if left is not None and left < need:
                raise PilotStop(f"{window} token bucket insufficient before {key}: remaining {int(left)} < projected "
                                f"{int(need)} (x{self.day_margin}); not sent")
        gap = self.min_gap_s if gate.last_end is not None else 0.0
        limit, left = _hnum(headers, "x-ratelimit-limit-tokens-minute"), _hnum(headers, "x-ratelimit-remaining-tokens-minute")
        if limit and left is not None:
            gap = max(gap, (limit - left) / (limit / 60.0) + 5.0)  # until the minute bucket is full again
        rlimit, rleft = _hnum(headers, "x-ratelimit-limit-requests-minute"), _hnum(headers, "x-ratelimit-remaining-requests-minute")
        if rlimit and rleft is not None:
            gap = max(gap, (rlimit - rleft) * 60.0 / rlimit + 5.0)
        if gate.last_end is not None:
            gap = max(0.0, gap - (gate.clock() - gate.last_end))
        self.done.add(key)
        return gap


def resume_plan(run: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """What the resumed run must still send, from calls.jsonl / results.jsonl; refuses anything outside the amendment."""
    calls = [json.loads(x) for x in (run / "calls.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()] \
        if (run / "calls.jsonl").exists() else []
    results = [json.loads(x) for x in (run / "results.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()] \
        if (run / "results.jsonl").exists() else []
    done = {(r["set"], r["id"], r["arm"]) for r in results}
    sent: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for c in calls:
        sent.setdefault(tuple(c["key"]), []).append(c)
    resend = set()
    for key, entries in sent.items():
        if key in done:
            continue
        if key in RESEND_ALLOWED and len(entries) == 1 and entries[0].get("rate_limited") and "raw_reply" not in entries[0]:
            resend.add(key)
        else:
            raise PilotStop(f"{key}: sent without a result and not an approved re-send")
    todo, projection = [], {}
    for c in manifest["claims"]:
        for arm in ARMS:
            key = (c["set"], c["id"], arm)
            if key in done:
                continue
            todo.append(key)
            p = c["packet_A" if arm == "A" else "packet_B"]
            if p["judge_calls"]:
                projection[key] = int(p["est_tokens"])
    need_calls = len(projection)
    budget = manifest["config"]["cap"] - len(calls)
    return {"calls_so_far": len(calls), "budget_left": budget, "calls_needed": need_calls, "todo": todo,
            "resend": sorted(resend), "used": set(sent) - resend, "projection": projection,
            "projected_tokens": sum(projection.values()), "fits": need_calls <= budget}


def resume_pilot(run: Path, *, factory: Callable[[Any], Callable[[str, str], str]] = live_factory,
                 sleeper: Callable[[float], None] = time.sleep, records: dict | None = None, check_env: bool = True,
                 network_guard: bool = True, min_gap_s: float = MIN_GAP_S,
                 clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    import eval_document_reading as edr

    run = guard_out(run)
    manifest = verify_frozen(run)
    plan = resume_plan(run, manifest)
    if not plan["fits"]:
        raise PilotStop(f"needs {plan['calls_needed']} requests, {plan['budget_left']} left under the cap")
    if check_env:
        pre = preflight()
        (run / "preflight_resume.json").write_text(json.dumps(pre, indent=2), encoding="utf-8")
        if not pre["ok"]:
            raise PilotStop("preflight failed")
    if network_guard:
        block_network()
    capture_rate_headers()
    if records is None:
        records = {(s, r["id"]): r for s, r in edr.load_records()}
    planner = RatePlanner(plan["projection"], min_gap_s=min_gap_s)
    calls_log = open(run / "calls.jsonl", "a", encoding="utf-8")
    results_log = open(run / "results.jsonl", "a", encoding="utf-8")

    def log(entry: dict[str, Any]) -> None:
        entry["session"] = "resume-1"
        calls_log.write(json.dumps(entry) + "\n")
        calls_log.flush()

    gate = Gate(factory, cap=manifest["config"]["cap"], sleeper=sleeper, log=log, prior_count=plan["calls_so_far"],
                prior_used=plan["used"], pre_call=planner, clock=clock)
    stop = None
    claims = {(c["set"], c["id"]): c for c in manifest["claims"]}
    try:
        for s_, id_, arm in plan["todo"]:
            c = claims[(s_, id_)]
            rec = dict(records[(s_, id_)])
            rec["_set"] = s_
            _, pages = readable_pages(rec)
            digest = packet_digest(arm_packet(arm, rec["claim"], pages))
            if digest != c["packet_A" if arm == "A" else "packet_B"]["digest"]:
                raise PilotStop(f"{s_}/{id_} arm {arm}: packet differs from the frozen manifest")
            try:
                res = judge_claim_arm(arm, rec, pages, gate)
            except PilotStop as exc:
                stop = {"reason": str(exc), "claim": f"{s_}/{id_}", "arm": arm, "calls_made": gate.count}
                raise
            res.update(bucket=c["bucket"], gold=c["gold"], original_published=c["original_published"],
                       resent=(s_, id_, arm) in plan["resend"])
            results_log.write(json.dumps(res) + "\n")
            results_log.flush()
    except PilotStop as exc:
        stop = stop or {"reason": str(exc), "calls_made": gate.count}
    except Exception as exc:  # runner error: stop, never retry
        stop = {"reason": f"runner error {type(exc).__name__}: {exc}", "calls_made": gate.count}
    finally:
        calls_log.close()
        results_log.close()
    summary = {"session": "resume-1", "requests_total": gate.count, "requests_this_session": gate.session,
               "planned_requests": plan["calls_needed"], "resend": [list(k) for k in plan["resend"]], "stop": stop,
               "finished_utc": datetime.now(timezone.utc).isoformat()}
    (run / "run_summary_resume.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


# ------------------------------------------------------------------ scoring

def _prf(rows: list[dict[str, Any]], arm: str) -> dict[str, Any]:
    sel = [r for r in rows if r["arm"] == arm]
    n = len(sel)
    pred = [r["published"]["label"] for r in sel]
    gold = [r["gold"] for r in sel]
    per = {}
    for c in CLASSES:
        tp = sum(1 for p, g in zip(pred, gold) if p == c and g == c)
        pp = sum(1 for p in pred if p == c)
        gp = sum(1 for g in gold if g == c)
        prec = tp / pp if pp else 0.0
        rec = tp / gp if gp else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per[c] = {"precision": round(prec, 3), "recall": round(rec, 3), "f1": round(f1, 3), "predicted": pp, "gold": gp, "tp": tp}
    correct = sum(1 for p, g in zip(pred, gold) if p == g)
    called = [r for r in sel if r.get("called")]
    return {
        "n": n, "correct": correct, "accuracy": round(correct / n, 3) if n else None,
        "macro_f1": round(sum(per[c]["f1"] for c in CLASSES) / 3, 3), "per_class": per,
        "false_supported": sum(1 for p, g in zip(pred, gold) if p == "supported" and g != "supported"),
        "false_refuted": sum(1 for p, g in zip(pred, gold) if p == "refuted" and g != "refuted"),
        "no_verdict": sum(1 for p in pred if p is None),
        "no_packet": sum(1 for r in sel if r["outcome"] == "no_packet"),
        "operational_failure": sum(1 for r in sel if r["outcome"] not in ("called", "no_packet")),
        "model_calls": len(called),
        "citation_validation_pass": sum(1 for r in called if r.get("citation_passed") is True and r["published"]["audit_l1"] != "failed"),
        "citation_validation_fail": sum(1 for r in called if r.get("citation_passed") is False or r["published"]["audit_l1"] == "failed"),
        "audit_l2": dict(Counter(str(r["published"]["audit_l2"]) for r in called)),
        "raw_vs_published": dict(Counter(f"{r.get('raw_verdict')}->{r['published']['label']}" for r in called)),
        "rules": dict(Counter(str(r["published"]["rule"]) for r in sel)),
        "raw_correct": sum(1 for r in sel if r.get("raw_verdict") is not None and r.get("raw_verdict") == r["gold"]),
        "raw_accuracy": round(sum(1 for r in sel if r.get("raw_verdict") == r["gold"]) / n, 3) if n else None,
        "raw_accuracy_called": round(sum(1 for r in called if r.get("raw_verdict") == r["gold"]) / len(called), 3) if called else None,
        "published_accuracy_called": round(sum(1 for r in called if r["published"]["label"] == r["gold"]) / len(called), 3) if called else None,
        "citation_pass_rate_called": round(sum(1 for r in called if r.get("citation_passed") is True and r["published"]["audit_l1"] != "failed")
                                           / len(called), 3) if called else None,
        "raw_false_supported": sum(1 for r in sel if r.get("raw_verdict") == "supported" and r["gold"] != "supported"),
        "raw_false_refuted": sum(1 for r in sel if r.get("raw_verdict") == "refuted" and r["gold"] != "refuted"),
    }


def _transitions(rows: list[dict[str, Any]], arm: str, ref: str) -> dict[str, int]:
    by = {(r["set"], r["id"]): r for r in rows if r["arm"] == arm}
    out = Counter()
    for r in rows:
        if r["arm"] != ref:
            continue
        o = by.get((r["set"], r["id"]))
        if o is None:
            continue
        a, b = r["published"]["label"] == r["gold"], o["published"]["label"] == o["gold"]
        out[{(True, True): "correct->correct", (True, False): "correct->incorrect", (False, True): "incorrect->correct",
             (False, False): "incorrect->incorrect"}[(a, b)]] += 1
    return dict(out)


def _vs_original(rows: list[dict[str, Any]], arm: str) -> dict[str, int]:
    out = Counter()
    for r in rows:
        if r["arm"] != arm:
            continue
        a, b = r["original_published"] == r["gold"], r["published"]["label"] == r["gold"]
        out[{(True, True): "correct->correct", (True, False): "correct->incorrect", (False, True): "incorrect->correct",
             (False, False): "incorrect->incorrect"}[(a, b)]] += 1
    return dict(out)


def evidence_use(rows: list[dict[str, Any]], records: dict, arm: str) -> list[dict[str, Any]]:
    """For each cited span of ``arm``: inside an A piece (old), disjoint from every A piece (new), or partly (mixed);
    and which claim key terms in the cited text are absent from A's packet (lexical proxy for 'new information')."""
    import failure_modes as fm

    a_rows = {(r["set"], r["id"]): r for r in rows if r["arm"] == "A"}
    out = []
    for r in rows:
        if r["arm"] != arm or not r.get("refs"):
            continue
        rec = records[(r["set"], r["id"])]
        readable, _ = readable_pages(rec)
        bodies = {p["source_id"]: p["body"] for p in readable}
        a = a_rows.get((r["set"], r["id"]))
        a_pieces = a["pieces"] if a else []
        a_text = " ".join(bodies[p["source_id"]][p["start"]:p["end"]] for p in a_pieces if p["source_id"] in bodies)
        terms = fm.key_terms(rec["claim"])
        a_terms = fm.hits(terms, a_text)
        cites = []
        for ref in r["refs"]:
            same = [p for p in a_pieces if p["source_id"] == ref["source_id"]]
            inside = any(p["start"] <= ref["start"] and ref["end"] <= p["end"] for p in same)
            overlap = any(p["start"] < ref["end"] and ref["start"] < p["end"] for p in same)
            text = bodies.get(ref["source_id"], "")[ref["start"]:ref["end"]]
            new_terms = sorted(fm.hits(terms, text) - a_terms)
            expl_new = sorted(fm.hits(new_terms, str(r.get("explanation") or "")))
            cites.append({**ref, "chars": ref["end"] - ref["start"], "relation_to_A": "old" if inside else ("mixed" if overlap else "new"),
                          "new_claim_terms_in_cited_text": new_terms, "new_terms_named_in_explanation": expl_new})
        out.append({"set": r["set"], "id": r["id"], "gold": r["gold"], "label": r["published"]["label"],
                    "A_label": a["published"]["label"] if a else None, "cites": cites})
    return out


def score(run: Path, records: dict | None = None) -> dict[str, Any]:
    import eval_document_reading as edr

    run = guard_out(run)
    manifest = verify_frozen(run)
    rows = [json.loads(l) for l in (run / "results.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    calls = [json.loads(l) for l in (run / "calls.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    if records is None:
        records = {(s, r["id"]): r for s, r in edr.load_records()}
    arms = sorted({r["arm"] for r in rows})
    complete_claims = {(r["set"], r["id"]) for r in rows if all(any(x["arm"] == a and (x["set"], x["id"]) == (r["set"], r["id"])
                                                                     for x in rows) for a in arms)}
    rows = [r for r in rows if (r["set"], r["id"]) in complete_claims]
    metrics = {a: _prf(rows, a) for a in arms}
    for a in arms:
        lat = [c["elapsed_s"] for c in calls if c["key"][2] == a and "error" not in c]
        metrics[a]["latency_s"] = {"n": len(lat), "p50": round(statistics.median(lat), 3) if lat else None,
                                   "p95": round(sorted(lat)[min(len(lat) - 1, round(0.95 * (len(lat) - 1)))], 3) if lat else None,
                                   "mean": round(statistics.mean(lat), 3) if lat else None}
        metrics[a]["tokens"] = {"prompt": sum(int((c.get("usage") or {}).get("prompt_tokens") or 0) for c in calls if c["key"][2] == a),
                                "completion": sum(int((c.get("usage") or {}).get("completion_tokens") or 0) for c in calls if c["key"][2] == a)}
        metrics[a]["finish_reasons"] = dict(Counter(str(c.get("finish_reason")) for c in calls if c["key"][2] == a))
        metrics[a]["vs_original"] = _vs_original(rows, a)
        if a != "A":
            metrics[a]["vs_A"] = _transitions(rows, a, "A")
    if "C" in arms:
        metrics["C"]["vs_B"] = _transitions(rows, "C", "B")
    decomposition = {}
    for a in [x for x in arms if x != "A"]:
        for part, sel in (("A_had_packet", lambda r: r["bucket"] != "never_reached_judge"),
                          ("A_no_packet", lambda r: r["bucket"] == "never_reached_judge")):
            ids = {(r["set"], r["id"]) for r in rows if r["arm"] == "A" and sel(r)}
            ca = sum(1 for r in rows if r["arm"] == "A" and (r["set"], r["id"]) in ids and r["published"]["label"] == r["gold"])
            cx = sum(1 for r in rows if r["arm"] == a and (r["set"], r["id"]) in ids and r["published"]["label"] == r["gold"])
            decomposition[f"{a}|{part}"] = {"n": len(ids), "A_correct": ca, f"{a}_correct": cx}
    if "C" in arms:
        ids = {(r["set"], r["id"]) for r in rows}
        decomposition["C_vs_B_citation_protocol"] = {
            "n": len(ids), "B_correct": sum(1 for r in rows if r["arm"] == "B" and r["published"]["label"] == r["gold"]),
            "C_correct": sum(1 for r in rows if r["arm"] == "C" and r["published"]["label"] == r["gold"]),
            "B_citation_fail": metrics["B"]["citation_validation_fail"], "C_citation_fail": metrics["C"]["citation_validation_fail"]}
    use = {a: evidence_use(rows, records, a) for a in arms if a != "A"}
    per_claim = []
    for c in manifest["claims"]:
        k = (c["set"], c["id"])
        if k not in complete_claims:
            continue
        item = {"set": c["set"], "id": c["id"], "bucket": c["bucket"], "gold": c["gold"], "original": c["original_published"]}
        for r in rows:
            if (r["set"], r["id"]) == k:
                item[r["arm"]] = {"raw": r.get("raw_verdict"), "published": r["published"]["label"], "rule": r["published"]["rule"],
                                  "outcome": r["outcome"], "citation_passed": r.get("citation_passed"),
                                  "errors": (r.get("validation_errors") or [])[:2]}
        per_claim.append(item)
    by_bucket = {}
    for b in sorted({r["bucket"] for r in rows}):
        by_bucket[b] = {a: {"n": sum(1 for r in rows if r["arm"] == a and r["bucket"] == b),
                            "published_correct": sum(1 for r in rows if r["arm"] == a and r["bucket"] == b and r["published"]["label"] == r["gold"]),
                            "raw_correct": sum(1 for r in rows if r["arm"] == a and r["bucket"] == b and r.get("raw_verdict") == r["gold"]),
                            "citation_fail": sum(1 for r in rows if r["arm"] == a and r["bucket"] == b and r.get("called")
                                                 and (r.get("citation_passed") is False or r["published"]["audit_l1"] == "failed"))}
                        for a in arms}
    decomposition["by_bucket"] = by_bucket
    est = {(r["set"], r["id"], r["arm"]): r for r in [json.loads(l) for l in (run / "results.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]}
    tok = []
    for c in calls:
        u = c.get("usage") or {}
        if not u:
            continue
        r = est.get(tuple(c["key"])) or {}
        pc = c.get("prompt_chars") or {}
        tok.append({"key": c["key"], "prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens"),
                    "reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                    "cached_tokens": (u.get("prompt_tokens_details") or {}).get("cached_tokens"),
                    "system_chars": pc.get("system"), "user_chars": pc.get("user"), "evidence_chars": r.get("evidence_chars"),
                    "offline_est_total": r.get("est_tokens"), "gap_before_s": c.get("gap_before_s"), "latency_s": c.get("elapsed_s"),
                    "remaining_tokens_minute_after": (c.get("rate_limit_headers") or {}).get("x-ratelimit-remaining-tokens-minute"),
                    "remaining_tokens_day_after": (c.get("rate_limit_headers") or {}).get("x-ratelimit-remaining-tokens-day")})
    out = {"n_claims": len(complete_claims), "metrics": metrics, "token_calls": tok, "decomposition": decomposition, "evidence_use": use,
           "per_claim": per_claim, "decision": decide(metrics), "manifest_sha256": json.loads((run / "FROZEN.json").read_text())["manifest_sha256"]}
    (run / "metrics.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def decide(m: dict[str, Any]) -> dict[str, Any]:
    """Pre-registered rule (protocol.md section 6)."""
    if "A" not in m or "B" not in m:
        return {"candidate": "INCOMPLETE"}
    a, b = m["A"], m["B"]
    d_acc = b["correct"] - a["correct"]
    d_fs, d_fr = b["false_supported"] - a["false_supported"], b["false_refuted"] - a["false_refuted"]
    d_cit = b["citation_validation_fail"] - a["citation_validation_fail"]
    if d_acc < 0 or d_cit >= 3 or (d_fs + d_fr) >= 3:
        cand = "STOP"
    elif d_acc >= 3 and d_fs <= 1 and d_fr <= 1 and d_cit <= 1:
        cand = "ADOPT"
    else:
        cand = "REVISE"
    out = {"candidate": cand, "B_minus_A": {"correct": d_acc, "false_supported": d_fs, "false_refuted": d_fr, "citation_fail": d_cit}}
    if "C" in m:
        c = m["C"]
        out["C_minus_B"] = {"correct": c["correct"] - b["correct"], "citation_fail": c["citation_validation_fail"] - b["citation_validation_fail"],
                            "false_supported": c["false_supported"] - b["false_supported"], "false_refuted": c["false_refuted"] - b["false_refuted"]}
        out["C_candidate"] = ("ADOPT" if out["C_minus_B"]["citation_fail"] <= -2 and out["C_minus_B"]["correct"] >= -1
                              and out["C_minus_B"]["false_supported"] <= 1 and out["C_minus_B"]["false_refuted"] <= 1
                              else "STOP" if out["C_minus_B"]["correct"] <= -3 else "REVISE")
    return out


PROTOCOL = """# Adaptive Evidence Reading live judge pilot (adaptive-pilot-1)

Status: DEVELOPMENT DIAGNOSTIC PILOT on consumed sets v1-v4. NOT held-out. Results cannot justify a production default.
Frozen before the first model call; any later change is logged as a deviation in run_summary.json, never edited here.

## 1. Sample
24 claims from the saved iterative records (eval_document_reading.RUNS; v4 without fs17 / fs38), frozen gold from
data/dev/eval/fresh_set_v*/labels_frozen.json. Buckets (exclusive, in this priority): never_reached_judge (no judge call,
no stored passage, >=1 readable cached page), insufficient_coverage (judge ran; a claim key term present on a readable page
is missing from the stored passages; original published label wrong or insufficient_evidence), originally_correct (judge
ran; original published label == gold). Per-bucket class targets and the deterministic order (sha256(seed|set|id)) are in
manifest.json; shortfalls are filled in the same order and logged. Retrieval is fixed: cached pages only (hash-verified),
no search, no fetch (entry points raise inside the runner).

## 2. Arms
A shipped single-passage packet + shipped judge prompt and exact-slice validation. B adaptive D (complementary; full page
<= 6,000 chars; global evidence <= 12,000 chars = judge_evidence.EVIDENCE_CHAR_LIMIT; <= 3 passages per page; token cap
iterative.TOKEN_CAP) + shipped judge. C same packet as B + Evidence-ID protocol (evidence_ids.judge_with_ids: in-memory
prompt delta, model cites evidence_id, code reconstructs exact spans with hash). All arms: Cerebras gpt-oss-120b,
temperature 0, paid off, OpenRouter fallback off, client max_retries 0, other FACTTHREAD_* unset (E1 R11, citation subspan,
passage fallback, coverage, compound all off), no citation repair (MAX_REPAIRS=0 in the runner), citation binding and
verdicts.assess (citation_audit L1, L2 in the shipped default mode) as shipped. An arm with no evidence packet makes no call.

## 3. Calls
At most 72 initial calls (one per claim per arm), paced ~4 s, interleaved A,B,C per claim. Raw replies logged.

## 4. Stop rules
Stop the run at once on: rate limit / 429, any provider error, served provider != cerebras or model != gpt-oss-120b or more
than one attempt, any search/fetch attempt, call cap reached, a second call for the same claim and arm, a packet that differs
from the frozen digest, preflight failure. Claims not completed in every arm are excluded from the comparison and reported.

## 5. Metrics (per arm, N = completed claims)
Published label = verdicts.assess label (None = no verdict, counted wrong). Accuracy; macro-F1 over the three classes;
per-class precision/recall; false-supported (published supported, gold not) and false-refuted; no-verdict, no-packet and
operational-failure counts; citation validation pass = citation_passed True and audit L1 not failed, among called claims;
audit L2 status counts; raw first-reply verdict vs published label; transitions vs A, vs the original stored result, and C vs
B; provider-reported prompt/completion tokens; latency per call p50/p95; model calls. Evidence use: each cited span is
classified old (inside an A piece), new (disjoint from A's pieces) or mixed, with the claim key terms in the cited text
that A's packet lacks and whether the explanation names them (lexical proxies; reasoning reliance is not proven).
Gain split: claims A could judge (buckets 2-3) vs claims A had no packet for (bucket 1); C vs B for the citation protocol.

## 6. Decision rule (B vs A on the same claims)
STOP if B has fewer correct, or >= 3 more citation failures, or false-supported + false-refuted up by >= 3.
ADOPT (candidate: prepare an independent blind test, do not start it) if B has >= 3 more correct and false-supported,
false-refuted and citation failures each rise by <= 1. Otherwise REVISE (analyse judge reasoning and citation failures; do
not add evidence blindly). C vs B: ADOPT candidate if C has >= 2 fewer citation failures, at most 1 fewer correct and
false-supported / false-refuted each up by <= 1; STOP if C has >= 3 fewer correct; else REVISE. With N = 24, differences of
1-2 claims are within noise. Production integration needs separate approval.
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("freeze")
    sub.add_parser("preflight")
    for name in ("run", "resume", "plan", "score"):
        p = sub.add_parser(name)
        p.add_argument("--run", required=True)
    args = ap.parse_args(argv)
    prepare_env()
    if args.cmd == "freeze":
        print(freeze())
    elif args.cmd == "preflight":
        print(json.dumps(preflight(), indent=2))
    elif args.cmd == "run":
        print(json.dumps(run_pilot(Path(args.run)), indent=2))
    elif args.cmd == "resume":
        print(json.dumps(resume_pilot(Path(args.run)), indent=2))
    elif args.cmd == "plan":
        run = guard_out(Path(args.run))
        plan = resume_plan(run, verify_frozen(run))
        print(json.dumps({k: (sorted(map(list, v)) if isinstance(v, set) else v) for k, v in plan.items()
                          if k not in ("todo", "projection")}, indent=2))
    else:
        out = score(Path(args.run))
        print(json.dumps({k: out[k] for k in ("n_claims", "metrics", "decomposition", "decision")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
