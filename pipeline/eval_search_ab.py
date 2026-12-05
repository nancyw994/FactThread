"""A vs I evaluation on the frozen initial-12 labels with ONE shared Tavily search backend. EXPERIMENTAL; default is a DRY RUN.

    A = the shipped baseline (``search_evidence.investigate``, citation repair ``judge_evidence.MAX_REPAIRS = 1`` untouched)
    I = Integrated Verification 1.1 (``integrated_verification.verify``, imported unchanged)

Both arms get the same search backend (``external_search.ExternalSearch``: identical queries share one answer, so the arms see
the same results and a repeated query costs no credit), the same page getter (local copies of the frozen input documents, live
fetch for every other URL, one shared memo) and the same model adapter (Cerebras gpt-oss-120b through the shipped scheduler).
Neither arm sees the gold label.

    python pipeline/eval_search_ab.py                              # dry run: mocks only, prints the planned call counts
    python pipeline/eval_search_ab.py --real --i-have-go           # the real evaluation (needs TAVILY_API_KEY and the Cerebras key file)

Hard limits (all checked before anything is sent): at most ``--max-model-requests`` (default 100) model requests in total across both
arms, counted here before every call; the Cerebras scheduler ledger cap is raised by configuration only, to (requests already
sent + that budget), and its counts are never reset, edited or written by this script; at most ``--tavily-max-calls`` (default 200)
Tavily HTTP calls through the Tavily ledger. Outcomes stay separate: completed (with its label), no_evidence_acquired,
execution_failure, clarification_required (1.1 only; the baseline cannot produce it), and not_run (stopped by a cap or a provider
stop). Only ``completed`` rows are scored as right or wrong; the others are never folded into a label.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "pipeline", ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

RETRIEVAL = Path.home() / ".factthread_local" / "alpha" / "evidence_retrieval"
LABELS = RETRIEVAL / "t234u" / "LABELS_initial12_FROZEN_t234u.csv"
DOCUMENTS = RETRIEVAL / "t234u" / "documents"
OUT_ROOT = RETRIEVAL / "t237u"
DATA = Path.home() / "FactThread-alpha-data"
CEREBRAS_STATE_DIR = DATA / "real_ledger"
CEREBRAS_KEY_FILE = DATA / "secrets" / "cerebras_key"
MAX_MODEL_REQUESTS = 100
MAX_NEW_TOKENS = 500_000            # cumulative token cap = tokens already charged + this (the 61 requests so far averaged ~4.9k each)
EXPECTED_CLAIMS = 12
GOLD = ("supported", "refuted", "insufficient_evidence")
CATEGORIES = ("completed", "no_evidence_acquired", "execution_failure", "clarification_required", "not_run")
ARMS = ("A", "I")
ARM_NAMES = {"A": "shipped baseline (search_evidence.investigate)", "I": "Integrated Verification 1.1 (verify)"}
# environment of the real run's Cerebras scheduler (the Phase 2A values for RPM/TPM; RPD/TPD buckets off: the cumulative request and
# token caps below are the budget, and a restored one-day bucket would stall a 100-request run)
SCHED_FIXED = {"FACTTHREAD_PROVIDER": "cerebras", "FACTTHREAD_OPENROUTER_FALLBACK": "0", "FACTTHREAD_SCHEDULER": "1",
               "FACTTHREAD_SCHED_CEREBRAS_RPM": "4", "FACTTHREAD_SCHED_CEREBRAS_TPM": "24000", "FACTTHREAD_SCHED_CEREBRAS_RPD": "off",
               "FACTTHREAD_SCHED_CEREBRAS_TPD": "off", "FACTTHREAD_SCHED_CEREBRAS_SAFETY": "1.0",
               "FACTTHREAD_SCHED_CEREBRAS_SHARED_RPM": "4", "FACTTHREAD_SCHED_CEREBRAS_SHARED_TPM": "24000",
               "FACTTHREAD_SCHED_ON_RATE_LIMIT": "stop", "FACTTHREAD_SCHED_ON_SERVER_ERROR": "stop",
               "FACTTHREAD_JUDGE_CONCURRENCY": "1", "FACTTHREAD_RETRIEVAL_CONCURRENCY": "1"}
FORBIDDEN_ENV = ("FACTTHREAD_ADAPTIVE_READING", "FACTTHREAD_ALLOW_PAID", "FACTTHREAD_PASSAGE_FALLBACK", "FACTTHREAD_CITATION_SUBSPAN",
                 "FACTTHREAD_CLAIM_EVIDENCE_MAP", "FACTTHREAD_PASSAGE_COVERAGE",
                 "FACTTHREAD_NO_RELEVANT_PASSAGE", "FACTTHREAD_COMPOUND_POLICY", "FACTTHREAD_PROVENANCE_VERDICTS")


MAX_CONSECUTIVE_EXECUTION_FAILURES = 2


def cause_chain(exc: BaseException) -> str:
    """Exception types along __cause__/__context__ (names only), so a wrapped failure shows its root."""
    names: list[str] = []
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen and len(names) < 8:
        seen.add(id(cur))
        names.append(type(cur).__name__)
        cur = cur.__cause__ or cur.__context__
    return " <- ".join(names)


class EvalBudgetExceeded(RuntimeError):
    """The evaluation's own cap on model requests is used up; nothing was sent."""


class EvalConfigError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ================================================================================================ frozen inputs
def load_claims(labels: Path, documents: Path, *, expected: int | None = EXPECTED_CLAIMS) -> list[dict[str, Any]]:
    """The frozen labelled claims plus the local copy (if any) of each input document. Verifies the recorded hashes of the saved
    pages; a mismatch or an unknown label is an error (a frozen input must not change)."""
    with open(labels, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if expected is not None and len(rows) != expected:
        raise EvalConfigError(f"{labels} has {len(rows)} rows, expected {expected}")
    tsv: dict[str, dict[str, str]] = {}
    urls = documents / "urls.tsv"
    if urls.exists():
        with open(urls, encoding="utf-8", newline="") as fh:
            tsv = {r["slot_id"]: r for r in csv.DictReader(fh, delimiter="\t")}
    out = []
    for r in rows:
        slot, label = r["slot_id"].strip(), (r.get("reviewer_label") or "").strip()
        if label not in GOLD:
            raise EvalConfigError(f"{slot}: label {label!r} is not one of {GOLD}")
        url = (r.get("input_document_url") or "").strip()
        local, sha, source = None, None, None
        if url:
            saved = tsv.get(slot)
            if saved and saved.get("local_file") not in (None, "", "-") and (documents / saved["local_file"]).is_file():
                local, source = documents / saved["local_file"], "urls.tsv"
                sha = sha256_file(local)
                if saved.get("sha256") and saved["sha256"] != "-" and sha != saved["sha256"]:
                    raise EvalConfigError(f"{local.name}: sha256 differs from urls.tsv ({sha} != {saved['sha256']})")
            else:
                md = sorted(documents.glob(f"N_{slot}_*webfetch.md"))
                if md:
                    local, source, sha = md[0], "webfetch_copy", sha256_file(md[0])
        out.append({"slot_id": slot, "input_type": r.get("input_type") or "", "claim": r["claim"].strip(), "gold": label,
                    "input_document_url": url or None, "local_copy": str(local) if local else None, "local_copy_source": source,
                    "local_copy_sha256": sha})
    if len({c["slot_id"] for c in out}) != len(out):
        raise EvalConfigError("duplicate slot_id in the labels file")
    return out


def _url_key(url: str) -> str:
    import search_evidence

    return search_evidence._url_key(url)


class EvalGetter:
    """One page getter for both arms: the local copy of a frozen input document, else ``fallback`` (live, or a mock in the dry
    run). It returns the shipped safe_fetch shape (``raw`` text plus ``raw_bytes``), answers a repeated URL from its first answer,
    and logs every request (no bodies)."""

    def __init__(self, claims: list[Mapping[str, Any]], fallback: Callable[[str], dict[str, Any]], fallback_kind: str):
        self.local = {_url_key(c["input_document_url"]): Path(c["local_copy"]) for c in claims if c.get("input_document_url") and c.get("local_copy")}
        self.fallback, self.fallback_kind = fallback, fallback_kind
        self.memo: dict[str, dict[str, Any]] = {}
        self.log: list[dict[str, Any]] = []

    def __call__(self, url: str) -> dict[str, Any]:
        key = _url_key(url)
        first = key not in self.memo
        if first:
            path = self.local.get(key)
            if path is not None:
                raw = path.read_bytes()
                kind = "local_copy"
                resp = {"http_status": 200, "final_url": url, "raw": raw.decode("utf-8", errors="replace"), "raw_bytes": raw,
                        "content_type": "application/pdf" if raw[:5] == b"%PDF-" else "text/html", "truncated": False, "error": None}
            else:
                kind = self.fallback_kind
                resp = dict(self.fallback(url))
            self.memo[key] = resp
            size = len(resp.get("raw_bytes") or b"") or len(resp.get("raw") or "")
            self.log.append({"url": url, "source": kind, "http_status": resp.get("http_status"), "bytes": size, "error": resp.get("error")})
        return dict(self.memo[key])


# ================================================================================================ model request counting
class CountedComplete:
    """The one model adapter both arms call. Every call is counted BEFORE it is made and refused at the cap, so the evaluation's
    own limit holds whatever the scheduler ledger says."""

    def __init__(self, inner: Callable[[str, str], str], cap: int):
        self.inner, self.cap = inner, int(cap)
        self.total = 0
        self.by_key: dict[str, int] = {}

    def bind(self, arm: str, slot: str) -> Callable[[str, str], str]:
        key = f"{arm}:{slot}"

        def complete(system: str, user: str) -> str:
            if self.total >= self.cap:
                raise EvalBudgetExceeded(f"evaluation cap of {self.cap} model requests reached; nothing was sent")
            self.total += 1
            self.by_key[key] = self.by_key.get(key, 0) + 1
            return self.inner(system, user)

        return complete

    def used(self, arm: str, slot: str) -> int:
        return self.by_key.get(f"{arm}:{slot}", 0)


# ================================================================================================ outcome classification and scoring
def classify_baseline(rec: Mapping[str, Any]) -> dict[str, Any]:
    """The shipped baseline's record -> one category (see the module docstring). It cannot produce clarification_required."""
    verdict, judge = rec.get("verdict"), rec.get("judge_status")
    if judge == "completed" and verdict in GOLD:
        return {"category": "completed", "label": verdict, "causes": []}
    notes = [str(n) for n in (rec.get("limitations") or [])][:3]
    if not rec.get("evidence_found"):
        causes = [f"search_status={rec.get('search_status')}", f"fetch_status={rec.get('fetch_status')}"] + notes
        return {"category": "no_evidence_acquired", "label": None, "causes": causes}
    causes = [f"judge_status={judge}", f"validation_status={rec.get('validation_status')}"] + notes
    if rec.get("budget_exhausted"):
        causes.append("budget_exhausted")
    return {"category": "execution_failure", "label": None, "causes": causes}


def classify_integrated(out: Mapping[str, Any]) -> dict[str, Any]:
    o = out.get("outcome") or {}
    status = o.get("status")
    if status not in CATEGORIES[:4]:
        return {"category": "execution_failure", "label": None, "causes": [f"unknown outcome {status!r}"]}
    return {"category": status, "label": o.get("label") if status == "completed" else None, "causes": list(o.get("causes") or [])}


def score(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Per-arm counts by category and, for ``completed`` rows only, right/wrong against the frozen labels."""
    out: dict[str, Any] = {}
    for arm in ARMS:
        mine = [r for r in rows if r["arm"] == arm]
        cats = {c: sum(1 for r in mine if r["category"] == c) for c in CATEGORIES}
        done = [r for r in mine if r["category"] == "completed"]
        right = [r for r in done if r["label"] == r["gold"]]
        wrong = [r for r in done if r["label"] != r["gold"]]
        decisive_flips = [r for r in wrong if {r["label"], r["gold"]} == {"supported", "refuted"}]
        confusion: dict[str, dict[str, int]] = {}
        for r in done:
            confusion.setdefault(r["gold"], {}).setdefault(str(r["label"]), 0)
            confusion[r["gold"]][str(r["label"])] += 1
        by_type: dict[str, dict[str, int]] = {}
        for r in mine:
            t = by_type.setdefault(r["input_type"], {"n": 0, "completed": 0, "correct": 0})
            t["n"] += 1
            t["completed"] += r["category"] == "completed"
            t["correct"] += r["category"] == "completed" and r["label"] == r["gold"]
        out[arm] = {"n": len(mine), "categories": cats, "completed": len(done), "correct": len(right), "wrong": len(wrong),
                    "supported_vs_refuted_flips": len(decisive_flips),
                    "accuracy_over_all": round(len(right) / len(mine), 3) if mine else None,
                    "accuracy_over_completed": round(len(right) / len(done), 3) if done else None,
                    "confusion_gold_to_label": confusion, "by_input_type": by_type}
    return out


# ================================================================================================ planned counts
def planned_counts(claims: list[Mapping[str, Any]], cap: int, tavily_cap: int) -> dict[str, Any]:
    """Upper and lower bounds computed from the shipped constants and the real query builder (no call is made)."""
    import integrated_verification as iv
    import judge_evidence
    import search_evidence

    q1 = [len(search_evidence.build_queries(c["claim"])[: iv.MAX_ROUND1_QUERIES]) for c in claims]
    qa = [len(search_evidence.build_queries(c["claim"], limit=search_evidence.MAX_QUERIES)) for c in claims]
    n = len(claims)
    model_a = 1 + judge_evidence.MAX_REPAIRS                      # judge + repair, only when a passage was found
    model_i = (1 + iv.DEFAULT_MAX_REPAIRS) * (1 + iv.MAX_INVESTIGATION_ROUNDS)
    extra_i = iv.MAX_INVESTIGATION_ROUNDS * iv.MAX_QUERIES_PER_ROUND
    tav_min, tav_max = sum(q1), sum(q1) + n * extra_i
    return {"claims": n, "by_input_type": {t: sum(1 for c in claims if c["input_type"] == t) for t in dict.fromkeys(c["input_type"] for c in claims)},
            "arm_A": {"queries_per_claim_max": search_evidence.MAX_QUERIES, "model_requests_per_claim_max": model_a,
                      "model_requests_max": n * model_a, "repair_cap": judge_evidence.MAX_REPAIRS},
            "arm_I": {"round1_queries_per_claim_max": iv.MAX_ROUND1_QUERIES, "investigation_queries_per_claim_max": extra_i,
                      "model_requests_per_claim_max": model_i, "model_requests_max": n * model_i, "repair_cap": iv.DEFAULT_MAX_REPAIRS},
            "model_requests_max_total": n * (model_a + model_i), "model_request_cap": cap,
            "model_cap_margin": cap - n * (model_a + model_i), "model_requests_min_total": 0,
            "tavily_round1_queries_shared": sum(q1), "tavily_http_calls_min": tav_min, "tavily_http_calls_max": tav_max,
            "tavily_http_calls_max_if_arms_did_not_share": sum(qa) + tav_max, "tavily_cap": tavily_cap,
            "tavily_credits_basic_depth_max": tav_max}


# ================================================================================================ arms
def run_arm_baseline(claim: Mapping[str, Any], *, search: Any, getter: Callable, complete: Callable, cache_dir: Path,
                     sleeper: Callable[[float], None] | None = None) -> dict[str, Any]:
    import external_search
    import search_evidence

    kwargs: dict[str, Any] = {"sleeper": sleeper} if sleeper is not None else {}
    result = search_evidence.investigate(
        [{"id": claim["slot_id"], "claim": claim["claim"]}], search=external_search.baseline_search(search), getter=getter, judge="llm",
        complete=complete, cache_dir=cache_dir, allow_paid=False, allow_openrouter_fallback=False, retry_validation_failed=False,
        input_source_url=claim.get("input_document_url"), **kwargs)
    rec = result["claims"][0]
    return {"record": rec, **classify_baseline(rec)}


def run_arm_integrated(claim: Mapping[str, Any], *, search: Any, getter: Callable, complete: Callable) -> dict[str, Any]:
    import integrated_verification as iv

    out = iv.verify({"claim_id": claim["slot_id"], "claim": claim["claim"]}, None, search=search, fetch=iv.IntegratedFetch(getter=getter),
                    complete=complete, input_source_url=claim.get("input_document_url"), env={iv.ENV: "on"})
    return {"record": out, **classify_integrated(out)}


def run_eval(claims: list[Mapping[str, Any]], *, shared: Any, getter: EvalGetter, counted: CountedComplete, work: Path,
             sleeper: Callable[[float], None] | None = None, stop_check: Callable[[], str | None] | None = None,
             progress: Callable[[str], None] = print) -> dict[str, Any]:
    """Both arms on every claim (A then I), sequentially. A cap or provider stop ends the run; the rest is recorded as not_run."""
    rows: list[dict[str, Any]] = []
    records: dict[str, Any] = {}
    halted: str | None = None
    failures = 0
    for claim in claims:
        for arm in ARMS:
            base = {"slot_id": claim["slot_id"], "arm": arm, "input_type": claim["input_type"], "gold": claim["gold"]}
            if halted:
                rows.append({**base, "category": "not_run", "label": None, "causes": [halted], "model_requests": 0,
                             "tavily_http_calls": 0, "tavily_cached": 0, "search_outcomes": {}})
                continue
            scope = shared.scoped()
            complete = counted.bind(arm, claim["slot_id"])
            started = time.monotonic()
            try:
                if arm == "A":
                    res = run_arm_baseline(claim, search=scope, getter=getter, complete=complete, cache_dir=work / "page_cache_A",
                                           sleeper=sleeper)
                else:
                    res = run_arm_integrated(claim, search=scope, getter=getter, complete=complete)
            except EvalBudgetExceeded as exc:
                halted = f"stopped: {exc}"
                res = {"record": None, "category": "not_run", "label": None, "causes": [halted]}
            except Exception as exc:  # noqa: BLE001 - one claim's crash is an execution_failure row, never a label
                res = {"record": None, "category": "execution_failure", "label": None,
                       "causes": [f"exception: {type(exc).__name__}: {str(exc)[:300]}", f"chain: {cause_chain(exc)}"]}
            outs: dict[str, int] = {}
            for c in scope.calls:
                outs[c["outcome"]] = outs.get(c["outcome"], 0) + 1
            row = {**base, "category": res["category"], "label": res["label"], "causes": res["causes"],
                   "model_requests": counted.used(arm, claim["slot_id"]), "tavily_http_calls": scope.attempts,
                   "tavily_cached": sum(1 for c in scope.calls if c["engines"][0].get("cached")), "search_outcomes": outs,
                   "elapsed_s": round(time.monotonic() - started, 2)}
            rows.append(row)
            records[f"{arm}:{claim['slot_id']}"] = res["record"]
            progress(f"  {claim['slot_id']:9s} {arm}  {row['category']:21s} label={row['label']!s:22s} gold={claim['gold']:21s} "
                     f"model={row['model_requests']} tavily={row['tavily_http_calls']}+{row['tavily_cached']} cached")
            stopped = stop_check() if stop_check else None
            if stopped and not halted:
                halted = f"stopped: {stopped}"
            if not halted and getattr(shared, "benched", None):
                halted = "stopped: the search backend is benched (" + "; ".join(f"{k}: {v}" for k, v in shared.benched.items()) + \
                         "); the comparison needs the same working search for both arms, so no more model requests are spent"
            failures = failures + 1 if row["category"] == "execution_failure" else 0
            if not halted and failures >= MAX_CONSECUTIVE_EXECUTION_FAILURES:
                halted = (f"stopped: {failures} execution failures in a row; a systemic fault (network, provider or code) is "
                          "more likely than bad claims, so no more model requests are spent")
    return {"rows": rows, "records": records, "scores": score(rows), "halted": halted, "model_requests_total": counted.total}


# ================================================================================================ dry-run mocks
class MockTavilyHttp:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def __call__(self, url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> tuple[int, str]:
        query = json.loads(body)["query"]
        self.requests.append({"url": url, "query": query})
        h = hashlib.sha1(query.encode("utf-8")).hexdigest()[:8]
        results = [{"title": f"Mock result {i}", "url": f"https://mock-{i}.example.org/{h}", "content": f"mock snippet {i}", "score": 0.9}
                   for i in (1, 2, 3)]
        return 200, json.dumps({"query": query, "results": results, "request_id": f"mock-{h}", "usage": {"credits": 1}})


def mock_fallback(claims: list[Mapping[str, Any]]) -> Callable[[str], dict[str, Any]]:
    page = "<html><title>Mock page</title><body>" + "".join(f"<p>{c['claim']}</p>" for c in claims) + "</body></html>"

    def fallback(url: str) -> dict[str, Any]:
        return {"http_status": 200, "final_url": url, "raw": page, "raw_bytes": page.encode("utf-8"), "content_type": "text/html",
                "truncated": False, "error": None}

    return fallback


class MockComplete:
    """A model stand-in that returns a well-formed 'supported' reply for either arm's packet (the dry run never calls a model)."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, system: str, user: str) -> str:
        import injection

        self.calls += 1
        try:
            spans = injection.packet_from_user(user)["supplied_spans"]
        except Exception:  # noqa: BLE001 - not a baseline packet: the 1.1 Evidence-ID packet
            spans = None
        if spans is not None:
            return json.dumps({"verdict": "supported", "explanation": "mock", "evidence_refs": spans, "limitations": []})
        ids = re.findall(r'"evidence_id": "(ev_[0-9a-f]+)"', user)[:1]
        unit = {"id": "u1", "text": "the claim", "material": True, "relation": "supported", "evidence_ids": ids}
        return json.dumps({"verdict": "supported", "attribution_check": "not_applicable", "content_check": "supported", "explanation": "mock",
                           "evidence_ids": ids, "limitations": [], "verification_units": [unit]})


# ================================================================================================ real-run setup (never called by the dry run)
def read_cerebras_state(state_dir: Path) -> dict[str, Any]:
    """Counts and stop state from the scheduler ledger, READ ONLY (the file is never written by this script)."""
    files = [f for f in sorted(state_dir.glob("*.json")) if not f.name.startswith("pool__")]
    if len(files) != 1:
        raise EvalConfigError(f"expected exactly one model ledger file in {state_dir}, found {len(files)}")
    s = json.loads(files[0].read_text(encoding="utf-8"))
    pending = [k for k, v in (s.get("ledger") or {}).items() if (v or {}).get("status") in ("in_flight", "unknown")]
    return {"file": files[0].name, "provider": s.get("provider"), "model": s.get("model"), "requests_sent": int(s.get("requests_sent") or 0),
            "tokens_charged": int(s.get("tokens_charged") or 0), "stopped": s.get("stopped"), "needs_resolution": len(pending),
            "max_requests_in_file": (s.get("limits") or {}).get("max_requests"), "max_tokens_in_file": (s.get("limits") or {}).get("max_tokens")}


def scheduler_env(state: Mapping[str, Any], *, model_cap: int, max_new_tokens: int, state_dir: Path) -> dict[str, str]:
    """The Cerebras scheduler configuration of the real run. The cumulative caps are (already used + this run's budget)."""
    env = dict(SCHED_FIXED)
    env["FACTTHREAD_SCHED_STATE_DIR"] = str(state_dir)
    env["FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS"] = str(state["requests_sent"] + model_cap)
    env["FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS"] = str(state["tokens_charged"] + max_new_tokens)
    return env


def load_cerebras_key(path: Path) -> str:
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.getuid():
        raise EvalConfigError("the Cerebras key file must be a regular file, mode 600, owned by you")
    key = path.read_text(encoding="utf-8").strip()
    if not key:
        raise EvalConfigError("the Cerebras key file is empty")
    return key


def build_live_complete() -> tuple[Callable[[str, str], str], Any]:
    """The shipped scheduler-backed Cerebras adapter (the same one web/integrated_product.py uses). Real mode only."""
    import judge_evidence

    client = judge_evidence._llm_client()
    client.configure_providers(allow_openrouter_fallback=False, allow_paid=False)
    bound, _model, meter = judge_evidence._bind_judge("llm", None, None, judge_evidence.CallMeter())
    return bound, meter


def redactor(secrets: list[str]) -> Callable[[str], str]:
    secrets = [s for s in secrets if s and len(s) >= 8]

    def clean(text: str) -> str:
        for s in secrets:
            text = text.replace(s, "[redacted]")
        return text

    return clean


# ================================================================================================ report
def render_report(res: Mapping[str, Any], header: Mapping[str, Any]) -> str:
    lines = [f"# A vs I on the frozen initial-12 ({header['mode']})", "", f"run: {header['run_id']}  ·  claims: {header['claims']}", ""]
    if header["mode"] == "dry-run":
        lines += ["**MOCK RUN: no Tavily or model request was made; labels below are mock output and say nothing about either arm.**", ""]
    for arm in ARMS:
        s = res["scores"][arm]
        lines += [f"## Arm {arm}: {ARM_NAMES[arm]}", "",
                  "categories: " + ", ".join(f"{k}={v}" for k, v in s["categories"].items()),
                  f"completed {s['completed']} · correct {s['correct']} · wrong {s['wrong']} · supported/refuted flips {s['supported_vs_refuted_flips']}",
                  f"accuracy over all {s['n']}: {s['accuracy_over_all']} · over completed: {s['accuracy_over_completed']}",
                  f"confusion (gold -> label, completed only): {json.dumps(s['confusion_gold_to_label'], sort_keys=True)}", ""]
    lines += ["## Per claim", "", "| slot | type | gold | A | A label | I | I label | model req A/I | tavily http A/I (cached) |", "|---|---|---|---|---|---|---|---|---|"]
    by = {(r["slot_id"], r["arm"]): r for r in res["rows"]}
    for slot in dict.fromkeys(r["slot_id"] for r in res["rows"]):
        a, i = by[(slot, "A")], by[(slot, "I")]
        lines.append(f"| {slot} | {a['input_type']} | {a['gold']} | {a['category']} | {a['label']} | {i['category']} | {i['label']} | "
                     f"{a['model_requests']}/{i['model_requests']} | {a['tavily_http_calls']}/{i['tavily_http_calls']} ({a['tavily_cached']}/{i['tavily_cached']}) |")
    lines += ["", f"model requests used: {res['model_requests_total']} of cap {header['model_request_cap']}",
              f"halted: {res['halted']}", ""]
    return "\n".join(lines)


# ================================================================================================ main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--real", action="store_true", help="the real evaluation (default: dry run with mocks)")
    ap.add_argument("--i-have-go", action="store_true", help="required with --real: real Tavily and model requests")
    ap.add_argument("--dry-run", action="store_true", help="mocks only (the default)")
    ap.add_argument("--search-provider", choices=("tavily",), default="tavily")
    ap.add_argument("--labels", type=Path, default=LABELS)
    ap.add_argument("--documents-dir", type=Path, default=DOCUMENTS)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--max-model-requests", type=int, default=MAX_MODEL_REQUESTS, help="hard cap on model requests, both arms together")
    ap.add_argument("--max-new-tokens", type=int, default=MAX_NEW_TOKENS, help="cumulative Cerebras token cap = tokens already charged + this")
    ap.add_argument("--tavily-max-calls", type=int, default=200)
    ap.add_argument("--tavily-ledger-dir", type=Path, default=None)
    ap.add_argument("--cerebras-state-dir", type=Path, default=CEREBRAS_STATE_DIR)
    ap.add_argument("--cerebras-key-file", type=Path, default=CEREBRAS_KEY_FILE)
    ap.add_argument("--expected-claims", type=int, default=EXPECTED_CLAIMS)
    args = ap.parse_args(argv)
    if args.real and args.dry_run:
        ap.error("--real and --dry-run exclude each other")
    if args.real and not args.i_have_go:
        print("REFUSED: --real sends real Tavily and model requests; add --i-have-go only after the key and the budget are approved.", file=sys.stderr)
        return 2
    if args.max_model_requests > 100:
        print("REFUSED: --max-model-requests above the approved 100", file=sys.stderr)
        return 2
    mode = "real" if args.real else "dry-run"
    run_id = f"ab_{mode.replace('-', '')}_{datetime.now().strftime('%Y%m%dT%H%M%S')}"
    out_dir = args.out_dir or (OUT_ROOT / run_id)
    claims = load_claims(args.labels, args.documents_dir, expected=args.expected_claims)
    plan = planned_counts(claims, args.max_model_requests, args.tavily_max_calls)
    missing = [c["slot_id"] for c in claims if c["input_document_url"] and not c["local_copy"]]
    try:
        cstate = read_cerebras_state(args.cerebras_state_dir)
    except (EvalConfigError, OSError, ValueError) as exc:
        if args.real:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
        cstate = None
    env_plan = scheduler_env(cstate, model_cap=args.max_model_requests, max_new_tokens=args.max_new_tokens,
                             state_dir=args.cerebras_state_dir) if cstate else None
    print(f"== {mode}: {run_id}\nclaims: {plan['claims']} {plan['by_input_type']}; input documents without a local copy: {missing or 'none'}")
    print(f"planned model requests: arm A <= {plan['arm_A']['model_requests_max']} ({plan['arm_A']['model_requests_per_claim_max']}/claim: judge + "
          f"{plan['arm_A']['repair_cap']} repair), arm I <= {plan['arm_I']['model_requests_max']} ({plan['arm_I']['model_requests_per_claim_max']}/claim: "
          f"initial + follow-up round, {plan['arm_I']['repair_cap']} repairs); total <= {plan['model_requests_max_total']} of cap {plan['model_request_cap']} "
          f"(margin {plan['model_cap_margin']}), expected fewer: no passage means no model request")
    print(f"planned Tavily HTTP calls (basic depth, 1 credit): {plan['tavily_http_calls_min']} (round-1 queries, shared by both arms) to "
          f"{plan['tavily_http_calls_max']} (plus <= {plan['arm_I']['investigation_queries_per_claim_max']} investigation queries per claim in arm I); "
          f"without sharing it would be up to {plan['tavily_http_calls_max_if_arms_did_not_share']}; cap {plan['tavily_cap']}")
    if cstate:
        print(f"Cerebras ledger (read only): {cstate['requests_sent']} requests / {cstate['tokens_charged']} tokens already used"
              f"{'; STOPPED' if cstate['stopped'] else ''}{'; ' + str(cstate['needs_resolution']) + ' need resolution' if cstate['needs_resolution'] else ''}; "
              f"config for this run: MAX_REQUESTS={env_plan['FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS']}, "
              f"MAX_TOKENS={env_plan['FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS']} (counts are not reset)")
    return _execute(args, mode, run_id, out_dir, claims, plan, cstate, env_plan)


def _execute(args: argparse.Namespace, mode: str, run_id: str, out_dir: Path, claims: list[dict[str, Any]], plan: dict[str, Any],
             cstate: Mapping[str, Any] | None, env_plan: Mapping[str, str] | None) -> int:
    import external_search as xs

    secrets: list[str] = []
    tmp: tempfile.TemporaryDirectory | None = None
    if not args.real:
        tmp = tempfile.TemporaryDirectory()
        work = Path(tmp.name)
        mock_http = MockTavilyHttp()
        ledger = xs.TavilyLedger(work / "tavily_dry_run.json", args.tavily_max_calls, run_id)       # throw-away: never the real ledger
        shared = xs.ExternalSearch("tavily", http_post=mock_http, api_key="dry-run-mock-key", ledger=ledger)
        getter = EvalGetter(claims, mock_fallback(claims), "mock")
        mock_model = MockComplete()
        counted = CountedComplete(mock_model, args.max_model_requests)
        stop_check = None
        meter = None
    else:
        problems = [n for n, v in os.environ.items() if n.startswith("FACTTHREAD_") and (n in FORBIDDEN_ENV or "EXPERIMENT" in n)
                    and str(v or "").strip().lower() not in ("", "0", "off", "false", "no")]
        if problems:
            print(f"REFUSED: experimental or paid flags are set in this environment: {problems}", file=sys.stderr)
            return 2
        if cstate["stopped"] or cstate["needs_resolution"]:
            print(f"REFUSED: the Cerebras ledger is stopped or has requests needing resolution ({cstate}); a person must clear it", file=sys.stderr)
            return 2
        if cstate["model"] != "gpt-oss-120b" or cstate["provider"] != "cerebras":
            print("REFUSED: the scheduler ledger is not cerebras/gpt-oss-120b", file=sys.stderr)
            return 2
        work = Path(tempfile.mkdtemp(prefix="ab_eval_work_"))
        # 1. the search key first: a missing key stops everything before any file is read or any request is made
        ledger = xs.TavilyLedger.from_env(run_id=run_id, directory=args.tavily_ledger_dir, max_calls=args.tavily_max_calls)
        try:
            shared = xs.ExternalSearch(args.search_provider, ledger=ledger)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ != "SearchConfigurationError":
                raise
            print(f"REFUSED: {exc}", file=sys.stderr)                              # TAVILY_API_KEY missing: nothing was sent or read
            return 2
        secrets.append(shared._key)
        # 1b. a name lookup for each host (no request is sent): an offline machine would burn model requests on failures
        import socket
        from urllib.parse import urlparse

        import llm_client
        for host in (urlparse(xs.ENDPOINT).hostname, urlparse(llm_client.CEREBRAS_BASE_URL).hostname):
            try:
                socket.getaddrinfo(host, 443)
            except OSError as exc:
                print(f"REFUSED: cannot resolve {host} ({exc}); the network is down, nothing was sent", file=sys.stderr)
                return 2
        # 2. the model: key file, scheduler configuration (caps raised by configuration only), shipped adapter
        key = load_cerebras_key(args.cerebras_key_file)
        secrets.append(key)
        os.environ["CEREBRAS_API_KEY"] = key
        os.environ.update(env_plan)
        import integrated_verification as iv

        getter = EvalGetter(claims, iv.safe_raw_get, "live")
        live, meter = build_live_complete()
        counted = CountedComplete(live, args.max_model_requests)
        ledger_file = args.cerebras_state_dir / cstate["file"]

        def stop_check() -> str | None:
            st = json.loads(ledger_file.read_text(encoding="utf-8"))
            return f"the Cerebras scheduler is stopped: {st.get('stopped')}" if st.get("stopped") else None

        mock_http = None
    clean = redactor(secrets)
    print(f"running {len(claims)} claims x 2 arms ...")
    res = run_eval(claims, shared=shared, getter=getter, counted=counted, work=work, stop_check=stop_check,
                   sleeper=(lambda s: None) if not args.real else None)
    header = {"mode": mode, "run_id": run_id, "claims": len(claims), "model_request_cap": args.max_model_requests}
    summary = {"header": header, "planned": plan, "scores": res["scores"], "rows": res["rows"], "halted": res["halted"],
               "model_requests_total": res["model_requests_total"], "search": shared.summary(), "getter_log": getter.log,
               "labels_file": str(args.labels), "labels_sha256": sha256_file(args.labels),
               "claims": [{k: c[k] for k in ("slot_id", "input_type", "gold", "input_document_url", "local_copy_source", "local_copy_sha256")} for c in claims],
               "cerebras_before": cstate,
               "model_usage": (meter.summary() if meter is not None else {"mock_calls": mock_model.calls}),
               "scheduler_config": ({k: v for k, v in (env_plan or {}).items()} if args.real else None)}
    if args.real:
        summary["cerebras_after"] = read_cerebras_state(args.cerebras_state_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "records").mkdir(exist_ok=True)
    (out_dir / "results.json").write_text(clean(json.dumps(summary, indent=1, default=str)), encoding="utf-8")
    for key, rec in res["records"].items():
        (out_dir / "records" / f"{key.replace(':', '_')}.json").write_text(clean(json.dumps(rec, indent=1, default=str)), encoding="utf-8")
    (out_dir / "report.md").write_text(clean(render_report(res, header)), encoding="utf-8")
    print(f"model requests used: {res['model_requests_total']} of cap {args.max_model_requests}; Tavily: {json.dumps(shared.summary()['ledger'])}")
    print(f"scores: " + json.dumps({a: {k: s[k] for k in ('categories', 'correct', 'wrong')} for a, s in res["scores"].items()}))
    print(f"wrote {out_dir}")
    if tmp is not None:
        tmp.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
