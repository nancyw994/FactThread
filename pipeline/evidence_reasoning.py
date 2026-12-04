"""Evidence Intelligence & bounded investigation (``evidence-reasoning-2``). EXPERIMENTAL, isolated, default OFF.

Flag ``FACTTHREAD_EVIDENCE_REASONING`` = off (default) | offline. Nothing in the shipped path imports this module.
``offline`` uses only already-acquired pages, recorded searches and recorded judge replies: no network, no model call.

The ORIGINAL CLAIM is the verification target. A Claim Intelligence plan is guidance only (ignored if its
``original_claim`` differs); optional targets never search, never reach the packet, the gate or the verdict;
``no_known_blocker`` proves nothing; material unresolved plan issues block a decisive verdict.

1. reading       adaptive_reading.packet_if_enabled (shipped D6k ``PRODUCT``), flag passed in a private mapping;
2. identity      evidence_ids.build_spans (immutable ``ev_`` IDs bound to page hashes);
3. semantics     evidence_ids.judge_with_ids = the existing Evidence-ID LLM judge (packet scope, exact-slice gate,
                 attribution/omission checks, repair budget) with an injected ``complete``; offline a RecordedJudge
                 that answers only byte-identical recorded prompts. With ``FACTTHREAD_EVIDENCE_UNITS`` on, the SAME call
                 is asked for material verification units (evidence_ids.UNITS_DELTA); ``parse_units`` validates them.
                 A reply without units is reported as such; units are never derived from prose;
4. mapping       claim_evidence_map.build: judge units (or the complete claim as one subclaim) with judge-cited IDs;
5. sources       claim-specific assessment: authority / directness / independence / sufficiency, separately for the
                 attribution proposition and the underlying fact. Domain tiers (config/source_tiers.yaml, unchanged)
                 are an authority hint only and never veto a verdict;
6. gate          decisive only with a valid semantic judgment, agreement with the existing adjudication, passing judge
                 checks, valid units (when present), no material plan issue, and sufficient evidence for the claim kind;
7. investigation bounded loop (``budgets()``): evidence gaps -> iterative.round_queries + unverified units + T0 plan
                 questions -> search adapter -> search_evidence.select_pages -> fetch adapter -> 1-6 again; explicit
                 STOPS. Offline the adapters are RecordedSearch / CachedFetch / RecordedJudge.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

import yaml

import hashlib
import json

import adaptive_reading
import claim_evidence_map
import evidence_ids
import iterative
import judge_evidence
import search_evidence

VERSION = "evidence-reasoning-2"
ENV = "FACTTHREAD_EVIDENCE_REASONING"
MODES = ("off", "offline")
DECISIVE = ("supported", "refuted", "disputed")
POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "source_tiers.yaml"


def mode(env: Mapping[str, str] | None = None) -> str:
    v = str((os.environ if env is None else env).get(ENV) or "off").strip().lower()
    return v if v in MODES else "off"


# ------------------------------------------------------------------------------------------------ source policy
def _policy() -> dict[str, Any]:
    return yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8")) or {}


def _host(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def _reg_host(url: str | None) -> str:
    h = _host(url).split(".")
    return ".".join(h[-3:]) if len(h) > 2 and len(h[-1]) == 2 and h[-2] in ("co", "gov", "ac", "com", "org") else ".".join(h[-2:])


def classify_tier(url: str | None, policy: Mapping[str, Any]) -> tuple[int, bool, str]:
    """Same matching rule as source_verification.SourcePolicy.classify (that module needs ``requests``)."""
    host = _host(url)
    tiers = {int(k): v for k, v in (policy.get("tiers") or {}).items()}
    for tier, d in sorted(tiers.items()):
        for pat in (d.get("match") or {}).get("hosts") or []:
            pat = str(pat).lower()
            if host and ((pat.startswith(".") and host.endswith(pat)) or host == pat or host.endswith("." + pat)):
                return tier, bool(d.get("can_support")), str(d.get("name") or "unknown")
    d = tiers.get(5, {})
    return 5, bool(d.get("can_support", False)), str(d.get("name") or "other")


# ------------------------------------------------------------------------------------------------ 1. search plan
def search_plan(claim: str, plan: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Verification-task-aware tasks (proposed searches; offline they are listed, not executed). S0 is always the
    original claim and is the only task that shapes the evidence packet; optional tasks never affect the verdict."""
    tasks = [{"id": "S0", "origin": "original_claim", "target_id": "T0", "question_id": None, "affects_verdict": True,
              "queries": search_evidence.build_queries(claim), "seek": ["primary", "independent", "supporting", "counter"],
              "named_sources": search_evidence.named_sources(claim), "primary_hints": [], "counter_hints": []}]
    for q in (plan or {}).get("questions") or []:
        ev = q.get("evidence") or {}
        if q.get("role") == "context":
            continue
        tasks.append({"id": f"S_{q['id']}", "origin": q.get("origin") or "plan", "target_id": q.get("target_id"),
                      "question_id": q["id"], "affects_verdict": bool(q.get("affects_verdict")),
                      "queries": search_evidence.build_queries(q["question"], limit=1),
                      "seek": ["primary", "counter"] if ev.get("counter") else ["primary"],
                      "primary_hints": list(ev.get("primary") or []), "counter_hints": list(ev.get("counter") or [])})
    return tasks


# ------------------------------------------------------------------------------------------------ 2. reading + IDs
def _input_identity(item: Mapping[str, Any]) -> dict[str, str]:
    d = item.get("document") or {}
    return {k: str(d[k]).strip().lower() for k in ("url", "title", "source_id") if d.get(k)}


def _is_input(doc: Mapping[str, Any], ident: Mapping[str, str]) -> bool:
    if doc.get("provenance") == "input_document":
        return True
    return any(str(doc.get(k) or "").strip().lower() == v for k, v in ident.items())


def _page(d: Mapping[str, Any]) -> dict[str, Any]:
    """A cached page in the page-cache shape adaptive_reading / document_reading read (hash recomputed if absent)."""
    body = d.get("body") or ""
    return {**d, "source_id": d["source_id"], "body": body,
            "final_url": d.get("final_url") or d.get("url"), "original_url": d.get("original_url") or d.get("url"),
            "content_sha256": d.get("content_sha256") or evidence_ids.sha256_text(body),
            "fetch_status": d.get("fetch_status") or "ok", "truncated": bool(d.get("truncated"))}


def read_evidence(claim: str, corpus: Iterable[Mapping[str, Any]], item: Mapping[str, Any],
                  policy: Mapping[str, Any]) -> dict[str, Any]:
    """Adaptive Evidence Reading (shipped D6k config) over the cached pages, then Evidence IDs. Same packet the
    product builds in search_evidence._adaptive_packet; input documents are marked non-independent as there."""
    ident = _input_identity(item)
    pages = [_page(d) for d in corpus]
    by_id = {p["source_id"]: p for p in pages}
    packet = adaptive_reading.packet_if_enabled(claim, pages, env={adaptive_reading.ENV: "1"}) if pages else None
    passages = adaptive_reading.judge_passages(packet) if packet else []
    sources = []
    for sid in dict.fromkeys(x["source_id"] for x in passages):
        pg = by_id[sid]
        url = pg["final_url"]
        is_input = _is_input(pg, ident)
        tier, can_support, tname = classify_tier(url, policy)
        sources.append({"source_id": sid, "url": url, "title": pg.get("title") or "", "is_input": is_input,
                        **({"source_role": "input_article", "independent": False} if is_input else {"independent": True}),
                        "tier": tier, "tier_name": tname, "can_support": can_support,
                        "reg_host": _reg_host(url) or f"doc:{sid}"})
        if is_input:
            for x in passages:
                if x["source_id"] == sid:
                    x["source_role"], x["independent"] = "input_article", False
    bodies = {p["source_id"]: p["body"] for p in pages}
    meta = [{k: p.get(k) for k in ("source_id", "content_sha256", "final_url")} for p in pages]
    spans, rejected = evidence_ids.build_spans(passages, bodies, pages=meta)
    return {"packet": packet, "passages": passages, "sources": sources, "spans": spans, "rejected_spans": rejected,
            "bodies": bodies, "page_meta": meta, "pages_read": len(pages),
            "reading": None if not packet else {"version": packet["version"], "config": dict(adaptive_reading.PRODUCT),
                                                 "pieces": len(passages), "evidence_chars": packet["evidence_chars"],
                                                 "estimated_tokens": packet["estimated_tokens"], "omitted": len(packet["omitted"]),
                                                 "packet_digest": evidence_ids.packet_digest(spans) if spans else None}}


# ------------------------------------------------------------------------------------------------ 3. semantic judge
def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _NoReply(RuntimeError):
    pass


class RecordedJudge:
    """``complete(system, user)`` answered only from recorded replies of a real earlier run, in order. A request whose
    user prompt differs from the recorded one, or a request beyond the recording, gets no reply (never invented)."""

    def __init__(self, recorded: Mapping[str, Any] | None):
        self.claim = (recorded or {}).get("claim")
        self.calls = list((recorded or {}).get("calls") or [])
        self.source = (recorded or {}).get("source")
        self.used = 0
        self.checks: list[dict[str, Any]] = []

    def __call__(self, system: str, user: str) -> str:
        i = self.used
        if i >= len(self.calls):
            raise _NoReply(f"request {i + 1} has no recorded reply (offline)")
        rec = self.calls[i]
        self.checks.append({"request": i + 1, "user_prompt_identical": _sha(user) == _sha(rec["user"]),
                            "system_prompt_identical": _sha(system) == _sha(rec["system"]),
                            "user_sha256": _sha(user)[:16], "recorded_user_sha256": _sha(rec["user"])[:16]})
        self.used += 1
        if not self.checks[-1]["user_prompt_identical"]:
            raise _NoReply(f"request {i + 1}: replayed evidence packet differs from the recorded one")
        return rec["reply"]


def _row(claim_id: str, claim: str, rd: Mapping[str, Any]) -> dict[str, Any]:
    """The judge row search_evidence._judge_record builds for an adaptive packet (fields copied, not reinterpreted)."""
    src = [{k: s[k] for k in ("source_id", "url", "title")} | ({"source_role": s["source_role"]} if s.get("source_role") else {})
           | {"independent": s["independent"]} for s in rd["sources"]]
    return {"claim_id": claim_id, "normalized_claim": claim, "fact_type": "checkable_fact",
            "verification_scope": "external_fact", "status": "ready",
            "source": {"source_id": src[0]["source_id"], "document_type": "webpage", "document_ref": src[0]["url"], "is_complete": False},
            "sources": src, "passages": rd["passages"], "document": None, "evidence_packet": adaptive_reading.VERSION}


def semantic_judgment(claim_id: str, claim: str, rd: Mapping[str, Any], complete: Any) -> dict[str, Any]:
    """The existing Evidence-ID LLM judge (evidence_ids.judge_with_ids) with an injected ``complete``. Offline that is a
    RecordedJudge; no reply -> not_available (no semantic judgment is invented)."""
    if not rd["spans"]:
        return {"status": "not_available", "reason": "no evidence packet (nothing readable)"}
    if complete is None:
        return {"status": "not_available", "reason": "no recorded LLM judge output for this claim; no semantic judgment invented"}
    if isinstance(complete, RecordedJudge) and complete.claim != claim:
        return {"status": "not_available", "reason": "recorded judge output is for a different claim text"}
    before = len(getattr(complete, "checks", []))
    try:
        judged = evidence_ids.judge_with_ids(_row(claim_id, claim, rd), dict(rd["bodies"]), complete=complete, pages=rd["page_meta"])
    except _NoReply as exc:
        return {"status": "not_available", "reason": f"{exc}; no semantic judgment invented",
                "replay_checks": getattr(complete, "checks", [])[before:]}
    refs = judged.get("evidence_refs") or []
    requests = list(judged.get("judge_requests") or [])
    accepted = requests[-1]["raw_reply"] if requests and not requests[-1].get("validation_errors") else None
    return {"status": "replayed" if judged.get("validation_status") == "passed" else "validation_failed",
            "source": getattr(complete, "source", None), "replay_checks": getattr(complete, "checks", [])[before:],
            "requests": [{"purpose": r.get("purpose"), "validation_errors": r.get("validation_errors")} for r in requests],
            "verdict": judged.get("verdict"), "validation_status": judged.get("validation_status"),
            "attribution_check": judged.get("attribution_check"), "content_check": judged.get("content_check"),
            "explanation": judged.get("explanation"), "limitations": list(judged.get("limitations") or []),
            "document_scope": judged.get("document_scope"),
            "cited_evidence_ids": [r.get("evidence_id") for r in refs], "cited_sources": list(dict.fromkeys(r["source_id"] for r in refs)),
            "units": parse_units(accepted, rd["spans"], judged.get("verdict")) if accepted is not None else
            {"status": "absent", "reason": "no accepted reply"}}


# ------------------------------------------------------------------------------------------------ 4. units + mapping
UNIT_RELATIONS = ("supported", "contradicted", "unverified")
MAX_UNITS = 12


def parse_units(raw: str, spans: list[dict[str, Any]], verdict: str | None) -> dict[str, Any]:
    """Material verification units from the SAME judge reply (evidence_ids.UNITS_DELTA). Absent in a reply -> 'absent'
    (nothing derived from prose). Every unit evidence_id must be a supplied evidence ID; units must agree with the verdict."""
    try:
        parsed = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
    except (ValueError, TypeError):
        return {"status": "absent", "reason": "reply is not a JSON object"}
    units = parsed.get("verification_units") if isinstance(parsed, dict) else None
    if units is None:
        return {"status": "absent", "reason": "the judge reply has no verification_units field"}
    known = {s["evidence_id"] for s in spans}
    errors, out = [], []
    if not isinstance(units, list) or not units or len(units) > MAX_UNITS:
        return {"status": "invalid", "errors": ["verification_units must be a non-empty list of at most 12 units"], "units": []}
    for i, u in enumerate(units):
        if not isinstance(u, dict) or not str(u.get("text") or "").strip():
            errors.append(f"unit {i} has no text")
            continue
        rel, ids = u.get("relation"), u.get("evidence_ids") or []
        if rel not in UNIT_RELATIONS:
            errors.append(f"unit {i} relation {rel!r} is not supported/contradicted/unverified")
        if not isinstance(ids, list) or any(x not in known for x in ids):
            errors.append(f"unit {i} cites an evidence_id that was not supplied")
        if rel in ("supported", "contradicted") and not ids:
            errors.append(f"unit {i} is {rel} without an evidence_id")
        out.append({"id": str(u.get("id") or f"U{i + 1}"), "text": str(u["text"]).strip(), "material": u.get("material", True) is not False,
                    "relation": rel, "evidence_ids": [x for x in ids if isinstance(x, str)]})
    material = [u for u in out if u["material"]]
    if verdict == "supported" and any(u["relation"] != "supported" for u in material):
        errors.append("verdict supported but a material unit is not supported")
    if verdict == "refuted" and not any(u["relation"] == "contradicted" for u in material):
        errors.append("verdict refuted but no material unit is contradicted")
    return {"status": "invalid" if errors else "valid", "errors": errors, "units": out,
            "summary": {r: [u["id"] for u in material if u["relation"] == r] for r in UNIT_RELATIONS},
            "covers_complete_claim": "asserted by the judge, not verified by code"}


RELATION = {"supported": "supported", "refuted": "contradicted"}


def map_claim(claim: str, rd: Mapping[str, Any], sem: Mapping[str, Any]) -> dict[str, Any]:
    """Valid judge units -> one subclaim per unit with the judge's per-unit evidence IDs; otherwise the complete original
    claim as one subclaim with the judge's whole-claim citations. The original claim text is always kept."""
    by_id = {s["evidence_id"]: s for s in rd["spans"]}
    units = (sem.get("units") or {})
    if units.get("status") == "valid":
        subclaims = [{"id": u["id"], "text": u["text"], "material": u["material"]} for u in units["units"]]
        pairs = [(u["id"], eid, u["relation"]) for u in units["units"] for eid in u["evidence_ids"]]
        granularity = "judge_units"
    else:
        subclaims = [{"id": "C1", "text": claim, "material": True}]
        rel = RELATION.get(str(sem.get("verdict")), "unverified")
        pairs = [("C1", eid, rel) for eid in sem.get("cited_evidence_ids") or []]
        granularity = "whole_claim"
    edges = []
    for sid, eid, rel in pairs:
        span = by_id.get(eid)
        if span is None:
            continue
        edges.append({"subclaim_id": sid, "evidence_id": eid, "relation": rel, "mismatch_types": [],
                      "explanation": (sem.get("explanation") or "LLM judge")[:500],
                      **({"evidence_quote": span["quote"], "quote_start": 0} if rel != "unverified" else {})})
    mapping = {"logical_structure": "conjunction" if granularity == "judge_units" else "unknown",
               "decomposition_completeness": "complete", "subclaims": subclaims, "edges": edges}
    out = claim_evidence_map.build(claim, mapping, rd["spans"])
    out["granularity"] = granularity
    out["original_claim"] = claim
    return out


# ------------------------------------------------------------------------------------------------ 5. source intelligence
ATTRIBUTION_TYPES = ("quotation", "source_statement")


def claim_kind(claim: str, plan: Mapping[str, Any] | None) -> str:
    """attribution (someone said/reported X) or fact. From the plan's object type (guidance) or an attributed source
    named in the claim (search_evidence.named_sources)."""
    ot = ((plan or {}).get("primary") or {}).get("object_type")
    if ot in ATTRIBUTION_TYPES or any(s.get("attributed") for s in search_evidence.named_sources(claim)):
        return "attribution"
    return "fact"


def assess_sources(claim: str, plan: Mapping[str, Any] | None, rd: Mapping[str, Any], sem: Mapping[str, Any]) -> dict[str, Any]:
    """Claim-specific source assessment with four separate dimensions; no domain tier vetoes anything.
    authority     who the source is FOR THIS CLAIM: the original/named source of an attributed statement, an official
                  publisher (domain tier 1-2 used as a hint only), or a secondary source;
    directness    from the judge, not from keywords: cited for the decisive relation (direct), cited without settling
                  the claim, not cited, or unknown (no judge output);
    independence  the input document is never independent of itself; sources on one registrable host count once;
    sufficiency   per proposition: the ATTRIBUTION (that the source said it) vs the UNDERLYING FACT (that it is true)."""
    kind = claim_kind(claim, plan)
    named = {_reg_host(s.get("url")) for s in search_evidence.named_sources(claim) if s.get("url")}
    verdict = sem.get("verdict") if sem.get("status") == "replayed" else None
    cited = set(sem.get("cited_sources") or [])
    units = (sem.get("units") or {})
    unit_src: dict[str, set] = {}
    if units.get("status") == "valid":
        by_id = {s["evidence_id"]: s["source_id"] for s in rd["spans"]}
        for u in units["units"]:
            for eid in u["evidence_ids"]:
                unit_src.setdefault(by_id.get(eid), set()).add(u["relation"])
    rows = []
    for s in rd["sources"]:
        original = (s["is_input"] and kind == "attribution") or s["reg_host"] in named
        authority = ("original_source" if original else "official_publisher_hint" if s["tier"] <= 2 else "secondary")
        if verdict is None:
            direct = "unknown_no_judgment"
        elif s["source_id"] in cited and verdict in DECISIVE:
            direct = "direct"
        elif s["source_id"] in cited:
            direct = "cited_not_settling"
        else:
            direct = "not_cited"
        rows.append({"source_id": s["source_id"], "url": s["url"], "reg_host": s["reg_host"], "authority": authority,
                     "domain_tier_hint": s["tier"], "directness": direct, "unit_relations": sorted(unit_src.get(s["source_id"], [])),
                     "independent": not s["is_input"], "is_input": s["is_input"]})
    direct = [r for r in rows if r["directness"] == "direct"]
    hosts = list(dict.fromkeys(r["reg_host"] for r in direct if r["independent"]))
    strong = [r for r in direct if r["independent"] and r["authority"] in ("original_source", "official_publisher_hint")]
    attribution = ("sufficient" if any(r["authority"] == "original_source" for r in direct) else
                   "not_applicable" if kind == "fact" else "insufficient")
    if verdict == "supported":
        fact = "sufficient" if strong or len(hosts) >= 2 else "insufficient"
        fact_why = ("direct original/official source" if strong else f"{len(hosts)} independent direct host(s)")
    elif verdict == "refuted":
        fact = "sufficient" if hosts else "insufficient"
        fact_why = "direct contradicting statement from a non-input source" if hosts else "contradiction only in the input document"
    else:
        fact, fact_why = "insufficient", ("no semantic judgment" if verdict is None else "the judge found the evidence does not settle the claim")
    decides = attribution if kind == "attribution" else fact
    return {"claim_kind": kind, "sources": rows, "attribution_proposition": attribution,
            "underlying_fact_proposition": fact, "underlying_fact_basis": fact_why,
            "sufficiency_for_original_claim": decides if verdict in DECISIVE else "insufficient",
            "independent_direct_hosts": hosts,
            "note": "domain tiers are an authority hint only; they never veto a verdict"}


# ------------------------------------------------------------------------------------------------ 6. gate + integration
def adjudicate(claim: str, plan: Mapping[str, Any] | None, sem: Mapping[str, Any], src: Mapping[str, Any],
               existing: Mapping[str, Any] | None) -> dict[str, Any]:
    semantic = sem.get("verdict") if sem.get("status") == "replayed" else None
    ex = (existing or {}).get("label")
    base = ex if ex is not None else (semantic or "insufficient_evidence")
    reasons = []
    material = [u["code"] for u in (plan or {}).get("unresolved_issues") or [] if u.get("material")]
    if material:
        reasons.append(f"material_plan_issues:{material}")
    if semantic is None:
        reasons.append(f"no_semantic_judgment({sem.get('reason') or sem.get('status')})")
    elif ex is not None and ex != semantic:
        reasons.append(f"existing_adjudication_disagrees_with_semantic_judgment({ex} vs {semantic})")
    if semantic and (sem.get("attribution_check") == "failed" or (sem.get("content_check") not in (None, semantic, "not_applicable"))):
        reasons.append(f"judge_checks(attribution={sem.get('attribution_check')}, content={sem.get('content_check')})")
    if (sem.get("units") or {}).get("status") == "invalid":
        reasons.append(f"verification_units_invalid:{sem['units']['errors']}")
    if semantic in DECISIVE and src["sufficiency_for_original_claim"] != "sufficient":
        reasons.append(f"evidence_not_sufficient(kind={src['claim_kind']}, attribution={src['attribution_proposition']}, "
                       f"underlying_fact={src['underlying_fact_proposition']}: {src['underlying_fact_basis']})")
    withheld = base in DECISIVE and bool(reasons)
    label = "insufficient_evidence" if withheld else (base or "insufficient_evidence")
    return {"base_label": base, "base_source": "recorded_existing_pipeline_assessment" if ex is not None else
            ("llm_judge" if semantic else "none"),
            "semantic_relation": {"supported": "support", "refuted": "contradict"}.get(str(semantic), "insufficient" if semantic else "not_available"),
            "label": label, "decisive": label in DECISIVE, "withheld": withheld,
            "withheld_reasons": reasons if withheld else [], "gate_reasons": reasons}


def apply_to_assessment(assessment: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
    """Integration point with verdicts.assess output: returns a copy; the original assessment is kept unchanged."""
    out = dict(assessment)
    adj = result["adjudication"]
    if adj["withheld"]:
        out.update(label="insufficient_evidence", evidence_gate={"withheld_from": assessment.get("label"), "reasons": adj["withheld_reasons"]})
    elif adj["label"] != assessment.get("label"):
        out.update(label=adj["label"], evidence_gate={"withheld_from": None, "replaced_after_investigation": assessment.get("label"), "reasons": []})
    else:
        out["evidence_gate"] = {"withheld_from": None, "reasons": []}
    out["semantic_evidence"] = {"relation": adj["semantic_relation"], "source": adj["base_source"]}
    out["assessment_before_evidence_gate"] = dict(assessment)
    return out


# ------------------------------------------------------------------------------------------------ 7. investigation
# Explicit budgets per claim (beyond the initial retrieval + initial judge call). Defaults reuse iterative.py caps.
MAX_INVESTIGATION_ROUNDS = 2
MAX_QUERIES_PER_ROUND = iterative.MAX_QUERIES          # 2
MAX_SEARCH_REQUESTS = MAX_INVESTIGATION_ROUNDS * MAX_QUERIES_PER_ROUND
MAX_CANDIDATES_PER_ROUND = iterative.MAX_CANDIDATES    # 5
MAX_NEW_PAGES_PER_ROUND = iterative.MAX_NEW_PAGES      # 2
MAX_FOLLOWUP_JUDGE_CALLS = MAX_INVESTIGATION_ROUNDS     # one judge call per round
MAX_REPAIRS_PER_CALL = judge_evidence.MAX_REPAIRS     # 1
MAX_COMPLETION_TOKENS = 4096                           # scheduler reservation adds this per request
STOPS = ("settled", "no_evidence_gap", "no_new_queries", "search_unavailable", "no_new_pages", "pages_unreadable",
         "no_new_evidence", "search_budget", "judge_budget", "token_budget", "judge_unavailable", "judge_failed", "max_rounds")


def budgets(max_rounds: int = MAX_INVESTIGATION_ROUNDS) -> dict[str, int]:
    return {"max_rounds": max_rounds, "max_queries_per_round": MAX_QUERIES_PER_ROUND,
            "max_search_requests": max_rounds * MAX_QUERIES_PER_ROUND, "max_candidates_per_round": MAX_CANDIDATES_PER_ROUND,
            "max_new_pages_per_round": MAX_NEW_PAGES_PER_ROUND, "max_followup_judge_calls": max_rounds,
            "max_repairs_per_call": MAX_REPAIRS_PER_CALL, "max_completion_tokens": MAX_COMPLETION_TOKENS,
            "packet_token_budget": adaptive_reading.PRODUCT["token_budget"]}


def reservation(system_chars: int, user_chars: int, max_completion: int = MAX_COMPLETION_TOKENS) -> int:
    """Same formula as the scheduler reservation: ceil(chars / 4) + max_completion."""
    return -(-(system_chars + user_chars) // 4) + max_completion


def gaps_to_investigate(sem: Mapping[str, Any], src: Mapping[str, Any], adj: Mapping[str, Any],
                        plan: Mapping[str, Any] | None, rd: Mapping[str, Any]) -> list[str]:
    """Evidence gaps only (never infrastructure states): the loop runs for these, else it stops."""
    out = []
    if not rd["spans"]:
        out.append("no_readable_evidence")
    elif sem.get("status") == "validation_failed":
        return []   # citation failure is not an evidence gap (same rule as iterative.trigger)
    elif sem.get("status") == "replayed":
        if sem.get("verdict") == "insufficient_evidence":
            out.append("judged_insufficient")
        unv = (sem.get("units") or {}).get("summary", {}).get("unverified") or []
        if unv:
            out.append(f"unverified_material_units:{unv}")
        if sem.get("verdict") in DECISIVE and src["sufficiency_for_original_claim"] != "sufficient":
            out.append("decisive_but_evidence_not_sufficient")
    if not any(r["independent"] for r in src["sources"]):
        out.append("no_independent_evidence")
    if any(r.startswith("material_plan_issues") for r in adj["gate_reasons"]):
        out.append("material_plan_issue_needs_primary_source")
    return out


def investigation_queries(claim: str, plan: Mapping[str, Any] | None, sem: Mapping[str, Any], rd: Mapping[str, Any],
                          done: list[str]) -> list[str]:
    """iterative.round_queries (anchors missing from the read evidence) + unverified judge units + the plan's T0
    primary-source questions. Original claim first; optional plan targets never generate queries."""
    record = {"claim": claim, "queries": [{"query": q} for q in done], "compound": None}
    qs = list(iterative.round_queries(record, [s["quote"] for s in rd["spans"]]))
    for u in (sem.get("units") or {}).get("units") or []:
        if u["material"] and u["relation"] == "unverified":
            qs += search_evidence.build_queries(u["text"], limit=1)
    for q in (plan or {}).get("questions") or []:
        # the rule-plan "baseline" question only restates the claim (already searched as S0): no extra search for it
        if q.get("affects_verdict") and q.get("target_id") == "T0" and q.get("origin") != "baseline" and (q.get("evidence") or {}).get("primary"):
            qs += search_evidence.build_queries(q["question"], limit=1)
    seen = {x.strip().lower() for x in done}
    out = []
    for q in qs:
        q = " ".join(str(q).split())
        if len(q.split()) >= 2 and q.lower() not in seen and q not in out:
            out.append(q)
    return out[:MAX_QUERIES_PER_ROUND]


class RecordedSearch:
    """Offline search adapter: only queries recorded in an earlier run return results; anything else is unavailable."""

    def __init__(self, recorded: Mapping[str, list[dict[str, Any]]] | None):
        self.recorded = {k.strip().lower(): v for k, v in (recorded or {}).items()}
        self.calls: list[dict[str, Any]] = []

    def __call__(self, query: str, limit: int) -> tuple[list[dict[str, Any]], str | None]:
        hit = self.recorded.get(query.strip().lower())
        self.calls.append({"query": query, "recorded": hit is not None})
        if hit is None:
            return [], "query not recorded (offline: no live search)"
        return list(hit)[:limit], None


class CachedFetch:
    """Offline fetch adapter: only pages already in a page cache; a URL not cached is unreadable."""

    def __init__(self, pages: Iterable[Mapping[str, Any]]):
        self.by_url: dict[str, dict[str, Any]] = {}
        for p in pages:
            for u in (p.get("original_url"), p.get("final_url"), p.get("url")):
                if u:
                    self.by_url[search_evidence._url_key(u)] = dict(p)

    def __call__(self, url: str) -> dict[str, Any] | None:
        return self.by_url.get(search_evidence._url_key(url))


def investigate(item: Mapping[str, Any], plan: Mapping[str, Any] | None, corpus: list[dict[str, Any]], state: dict[str, Any],
                *, search: Any, fetch: Any, complete: Any, done_queries: list[str], policy: Mapping[str, Any],
                max_rounds: int = MAX_INVESTIGATION_ROUNDS) -> dict[str, Any]:
    """Bounded loop: gaps -> queries -> search -> select (search_evidence.select_pages) -> fetch -> adaptive reading ->
    Evidence IDs -> the same judge -> source assessment -> gate. Stops on the first STOPS condition."""
    claim, cid = item["claim"], str(item.get("claim_id") or "c")
    caps = budgets(max_rounds)
    used = {"search_requests": 0, "followup_judge_calls": 0, "repair_calls": 0, "token_reservation": 0}
    rounds, done, corpus = [], list(done_queries), list(corpus)
    seen = {search_evidence._url_key(d.get("url") or d.get("final_url") or "") for d in corpus}
    stop = "max_rounds"
    for r in range(1, max_rounds + 1):
        gaps = gaps_to_investigate(state["sem"], state["src"], state["adj"], plan, state["rd"])
        if state["adj"]["decisive"] and not state["adj"]["gate_reasons"]:
            stop = "settled"
            break
        if not gaps:
            stop = "no_evidence_gap"
            break
        step: dict[str, Any] = {"round": r, "gaps": gaps}
        rounds.append(step)
        room = caps["max_search_requests"] - used["search_requests"]
        if room <= 0:
            stop = "search_budget"
            break
        queries = investigation_queries(claim, plan, state["sem"], state["rd"], done)[:room]
        step["queries"] = queries
        if not queries:
            stop = "no_new_queries"
            break
        cands, errors = [], []
        for q in queries:
            res, err = search(q, MAX_CANDIDATES_PER_ROUND)
            used["search_requests"] += 1
            done.append(q)
            if err:
                errors.append(err)
            cands += [dict(c, query=q) for c in res if search_evidence._url_key(c.get("url") or "") not in seen]
        step["search_errors"] = errors
        if errors and len(errors) == len(queries):
            stop = "search_unavailable"
            break
        selected = search_evidence.select_pages(cands[:MAX_CANDIDATES_PER_ROUND], limit=MAX_NEW_PAGES_PER_ROUND)
        step["new_urls"] = [c["url"] for c in selected]
        if not selected:
            stop = "no_new_pages"
            break
        new = []
        for c in selected:
            seen.add(search_evidence._url_key(c["url"]))
            pg = fetch(c["url"])
            if pg and pg.get("body") and pg.get("source_id"):
                new.append({**pg, "url": pg.get("final_url") or c["url"], "provenance": "investigation"})
        step["fetched"] = len(new)
        if not new:
            stop = "pages_unreadable"
            break
        rd2 = read_evidence(claim, corpus + new, item, policy)
        if (rd2["reading"] or {}).get("packet_digest") == (state["rd"]["reading"] or {}).get("packet_digest"):
            corpus += new
            stop = "no_new_evidence"
            break
        if used["followup_judge_calls"] >= caps["max_followup_judge_calls"]:
            stop = "judge_budget"
            break
        sysc = len(evidence_ids.system_prompt())
        est = reservation(sysc, (rd2["reading"] or {}).get("evidence_chars", 0) + 2000)
        step["estimated_reservation"] = est
        sem2 = semantic_judgment(cid, claim, rd2, complete)
        if sem2["status"] == "not_available":
            step["judge"] = sem2.get("reason")
            corpus += new
            stop = "judge_unavailable"
            break
        used["followup_judge_calls"] += 1
        used["repair_calls"] += sum(1 for q in sem2.get("requests") or [] if q.get("purpose") == "repair")
        used["token_reservation"] += est * (1 + sum(1 for q in sem2.get("requests") or [] if q.get("purpose") == "repair"))
        if sem2["status"] != "replayed":
            stop = "judge_failed"
            break
        corpus += new
        src2 = assess_sources(claim, plan, rd2, sem2)
        state = {"rd": rd2, "sem": sem2, "src": src2, "adj": adjudicate(claim, plan, sem2, src2, None)}
        step["verdict"] = sem2["verdict"]
        step["label"] = state["adj"]["label"]
    return {"rounds": rounds, "stop": stop, "budgets": caps, "used": used, "state": state, "corpus": corpus}


# ------------------------------------------------------------------------------------------------ entry point
def run(item: Mapping[str, Any], plan: Mapping[str, Any] | None, corpus: Iterable[Mapping[str, Any]], *,
        recorded_assessment: Mapping[str, Any] | None = None, recorded_judge: Mapping[str, Any] | None = None,
        recorded_searches: Mapping[str, list[dict[str, Any]]] | None = None, cached_pages: Iterable[Mapping[str, Any]] = (),
        done_queries: Iterable[str] = (), max_rounds: int = MAX_INVESTIGATION_ROUNDS,
        env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Offline only: the judge, search and fetch adapters are the recorded/cached ones; nothing reaches a network."""
    if mode(env) != "offline":
        raise RuntimeError(f"{ENV} is not 'offline'; the experimental evidence path is off")
    claim = item["claim"]
    notes = []
    if plan is not None and plan.get("original_claim") != claim:
        notes.append("plan_ignored: its original_claim is not the application claim")
        plan = None
    policy = _policy()
    tasks = search_plan(claim, plan)
    corpus = list(corpus)
    judge = RecordedJudge(recorded_judge) if recorded_judge else None
    rd = read_evidence(claim, corpus, item, policy)
    sem = semantic_judgment(str(item.get("claim_id") or "c"), claim, rd, judge)
    src = assess_sources(claim, plan, rd, sem)
    initial = {"rd": rd, "sem": sem, "src": src, "adj": adjudicate(claim, plan, sem, src, recorded_assessment)}
    inv = investigate(item, plan, corpus, initial, search=RecordedSearch(recorded_searches),
                      fetch=CachedFetch(cached_pages), complete=judge, policy=policy,
                      done_queries=list(done_queries) or tasks[0]["queries"], max_rounds=max_rounds)
    final = inv["state"]
    initial_calls = sem.get("requests") or []
    account = {"initial_judge_calls": sum(1 for q in initial_calls if q.get("purpose") == "initial"),
               "followup_reasoning_calls": inv["used"]["followup_judge_calls"],
               "repair_calls": sum(1 for q in initial_calls if q.get("purpose") == "repair") + inv["used"]["repair_calls"],
               "search_requests_investigation": inv["used"]["search_requests"],
               "new_model_calls_made": 0, "network_requests": 0}
    fr = final["rd"]
    return {"version": VERSION, "claim_id": item.get("claim_id"), "original_claim": claim, "verification_target": "original_claim",
            "plan_used_as_guidance": bool(plan), "plan_gate": (plan or {}).get("verdict_gate"), "notes": notes,
            "search_plan": tasks, "reading": fr["reading"], "sources": fr["sources"],
            "evidence": [{k: s[k] for k in ("evidence_id", "source_id", "url", "start", "end", "quote") if k in s} for s in fr["spans"]],
            "rejected_spans": fr["rejected_spans"], "initial": {"semantic": sem, "source_assessment": src, "adjudication": initial["adj"]},
            "semantic": final["sem"], "source_assessment": final["src"], "mapping": map_claim(claim, fr, final["sem"]),
            "investigation": {k: inv[k] for k in ("rounds", "stop", "budgets", "used")},
            "optional_tasks": [{"task": t["id"], "question_id": t["question_id"], "affects_verdict": False,
                                "status": "listed_only_never_searched"} for t in tasks if not t["affects_verdict"]],
            "adjudication": final["adj"], "accounting": account, "network_requests": 0, "model_calls": 0}
