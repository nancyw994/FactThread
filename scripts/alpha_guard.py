"""Private Alpha (Alpha 0) configuration guard. Active only with ``FACTTHREAD_ALPHA=1``; without it nothing changes.

``errors(env, port=None, root=None)`` lists every reason the configuration may not run. The check server refuses to
start when the list is not empty (``check_server.main``), and ``llm_client.call_with_fallback`` re-checks it before
every provider attempt, so a real model call is impossible when, for example, the scheduler is disabled.

Offline (``FACTTHREAD_OFFLINE=1``) alpha runs (preflight, rehearsal) need their own dry-run ledger
(``FACTTHREAD_DRY_RUN_SCHED_STATE_DIR``) that is not the real alpha ledger (``FACTTHREAD_SCHED_STATE_DIR``).
Real runs need: scheduler on, provider ``cerebras`` only, no OpenRouter or paid fallback, a persistent real ledger,
request/token budgets with a total cap of at most 100 requests, an explicit output cap per request, an explicit phase (1-3), unadopted experiments off
(adaptive only in phase 2 with its own authorization flag), and token auth.

Phase 2 sub-phases: phase 2 needs ``FACTTHREAD_ALPHA_SUBPHASE``. ``2A`` is baseline only: adaptive reading and its
authorization flag, P4, CEM, E1 and every other unadopted experiment flag must be unset, and the cumulative caps
``MAX_REQUESTS`` <= 23 and ``MAX_TOKENS`` <= 178785 (reservation-based) must be set. Any other sub-phase is refused
unless it is exactly ``2B-authorized`` (cumulative caps 35 requests / 178785 tokens; adaptive then still needs
``FACTTHREAD_ALPHA_ADAPTIVE_AUTHORIZED``). A provider 5xx / timeout stop may not be switched off
(``FACTTHREAD_SCHED_ON_SERVER_ERROR``, if set, must be ``stop``).

Evidence isolation (Phase 1 remediation P0): real runs also need ``FACTTHREAD_EVIDENCE_MODE=live`` and their own page
cache ``FACTTHREAD_PAGE_CACHE_DIR`` (absolute, outside the repository, outside production, not an offline cache, and
either new or already marked ``live``), so the real alpha can never read the repository's dev/test/offline copies.
Offline runs may not claim live evidence.
"""

from __future__ import annotations

import os
import json
from pathlib import Path
from typing import Mapping

ENV = "FACTTHREAD_ALPHA"
MAX_TOTAL_REQUESTS = 100
PROJECT_MAX_CUMULATIVE_REQUESTS = 161
CURRENT_LOCKED_CAP = 109
AUTHORIZED_CAP_ENV = "FACTTHREAD_ALPHA_AUTHORIZED_CUMULATIVE_CAP"
AUTHORIZATION_FILE_ENV = "FACTTHREAD_ALPHA_AUTHORIZATION_FILE"
DEFAULT_PORT = 8220
FORBIDDEN_PORTS = (8000, 8124)
# not adopted: must stay off in every phase (adaptive: phase 2 only, separately authorized)
EXPERIMENTS_OFF = ("FACTTHREAD_PASSAGE_FALLBACK", "FACTTHREAD_CITATION_SUBSPAN", "FACTTHREAD_CLAIM_EVIDENCE_MAP",
                   "FACTTHREAD_CITATION_PROMPT_EXPERIMENT", "FACTTHREAD_PASSAGE_COVERAGE",
                   "FACTTHREAD_NO_RELEVANT_PASSAGE", "FACTTHREAD_COMPOUND_POLICY", "FACTTHREAD_PROVENANCE_VERDICTS")
ADAPTIVE = "FACTTHREAD_ADAPTIVE_READING"
ADAPTIVE_AUTH = "FACTTHREAD_ALPHA_ADAPTIVE_AUTHORIZED"
BUDGET_KEYS = ("RPM", "TPM", "RPD", "TPD", "MAX_REQUESTS", "MAX_TOKENS")
# cumulative token admission limit per phase (reservation-based, not an absolute cap) (MAX_TOKENS is persisted in the ledger; TPD is only a refilling bucket)
PHASE_MAX_TOKENS = {"1": 100_000}
SUBPHASE_ENV = "FACTTHREAD_ALPHA_SUBPHASE"
# phase 2 sub-phase -> (cumulative MAX_REQUESTS cap, cumulative reservation-based MAX_TOKENS cap)
SUBPHASE_CAPS = {"2A": (23, 178_785), "2B-authorized": (35, 178_785), "extraction-smoke": (33, 178_785)}
# extraction-smoke (Nancy t161u): Article/PDF claim extraction only (the guard checks the configuration and, per request,
# the purpose label; the frozen documents and "no search / fetch / post-extraction fact check" are enforced by the runner).
EXTRACTION_SMOKE = "extraction-smoke"
EXTRACTION_PURPOSES = ("extraction", "extraction_repair")
EXTRACTION_MAX_COMPLETION = 4096
EXTRACTION_RATE_CAPS = {"RPM": 4, "TPM": 24_000, "RPD": 40, "TPD": 200_000}   # the existing rate limits, never loosened
EXTRACTION_EFFORTS = ("", "low", "medium", "high")   # as configured in articles.py; the smoke only uses medium and low
SERVER_ERROR_ENV = "FACTTHREAD_SCHED_ON_SERVER_ERROR"
EVIDENCE_MODE_ENV = "FACTTHREAD_EVIDENCE_MODE"
PAGE_CACHE_DIR_ENV = "FACTTHREAD_PAGE_CACHE_DIR"
CACHE_MARKER = "EVIDENCE_CACHE.json"   # same name as pipeline/acquire_url.CACHE_MARKER


def _on(env: Mapping[str, str], name: str) -> bool:
    return str(env.get(name) or "").strip().lower() in {"1", "on", "true", "yes"}


def _set(env: Mapping[str, str], name: str) -> bool:
    """The variable is present with a value other than an explicit off (stricter than ``_on`` for baseline-only runs)."""
    return str(env.get(name) or "").strip().lower() not in {"", "0", "off", "false", "no"}


def subphase_errors(env: Mapping[str, str], phase: str, max_requests: float, max_tokens: float) -> list[str]:
    """Phase 2 sub-phase rules (see the module docstring)."""
    out: list[str] = []
    if phase != "2":
        return out
    sub = str(env.get(SUBPHASE_ENV) or "").strip()
    if sub not in SUBPHASE_CAPS:
        out.append(f"{SUBPHASE_ENV} must be 2A (baseline), 2B-authorized or extraction-smoke under phase 2 (got {sub!r}); an unknown sub-phase is refused")
        return out
    cap_requests, cap_tokens = SUBPHASE_CAPS[sub]
    if not 0 < max_requests <= cap_requests:
        out.append(f"FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS must be set and at most {cap_requests} (cumulative) in sub-phase {sub}")
    if not 0 < max_tokens <= cap_tokens:
        out.append(f"FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS must be set and at most {cap_tokens} (cumulative, reservation-based) in sub-phase {sub}")
    if sub in ("2A", EXTRACTION_SMOKE):
        what = "baseline only" if sub == "2A" else "extraction only"
        for name in (ADAPTIVE, ADAPTIVE_AUTH, *EXPERIMENTS_OFF):
            if _set(env, name):
                out.append(f"{name} must be unset in sub-phase {sub} ({what})")
        for name in sorted(env):
            if name.startswith("FACTTHREAD_") and "EXPERIMENT" in name and name not in EXPERIMENTS_OFF and _set(env, name):
                out.append(f"{name} is an experiment flag and must be unset in sub-phase {sub} ({what})")
    if sub == EXTRACTION_SMOKE:
        raw = str(env.get("FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS") or "").strip()
        if raw and raw != str(EXTRACTION_MAX_COMPLETION):   # unset means the 4096 default of web/articles.py
            out.append(f"FACTTHREAD_ARTICLE_MAX_COMPLETION_TOKENS must be unset or exactly {EXTRACTION_MAX_COMPLETION} in sub-phase {sub}")
        effort = str(env.get("FACTTHREAD_ARTICLE_REASONING_EFFORT") or "").strip().lower()
        if effort not in EXTRACTION_EFFORTS:
            out.append(f"FACTTHREAD_ARTICLE_REASONING_EFFORT must be unset, low, medium or high in sub-phase {sub} (got {effort!r})")
        for key, cap in EXTRACTION_RATE_CAPS.items():
            try:
                value = float(str(env.get(f"FACTTHREAD_SCHED_CEREBRAS_{key}") or "").strip())
            except ValueError:
                value = 0.0
            if not 0 < value <= cap:
                out.append(f"FACTTHREAD_SCHED_CEREBRAS_{key} must be set and at most {cap} (the existing rate limit) in sub-phase {sub}")
    return out


def purpose_errors(env: Mapping[str, str], labels: Mapping[str, object] | None) -> list[str]:
    """Per-request check: in extraction-smoke only Article/PDF extraction requests may be sent (a judge, follow-up or any
    unlabelled request is refused before a provider is called). Other sub-phases: nothing to check."""
    if not active(env) or str(env.get("FACTTHREAD_ALPHA_PHASE") or "").strip() != "2":
        return []
    if str(env.get(SUBPHASE_ENV) or "").strip() != EXTRACTION_SMOKE:
        return []
    purpose = (labels or {}).get("purpose")
    if purpose in EXTRACTION_PURPOSES:
        return []
    return [f"sub-phase {EXTRACTION_SMOKE} allows Article/PDF extraction requests only (purpose {purpose!r} refused)"]


def active(env: Mapping[str, str] | None = None) -> bool:
    return _on(os.environ if env is None else env, ENV)


def _same_dir(a: str, b: str) -> bool:
    try:
        return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()
    except OSError:
        return a == b


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def cache_errors(env: Mapping[str, str], root: Path | None = None) -> list[str]:
    """Real alpha evidence cache rules (startup guard; acquire_url re-checks every read)."""
    import json

    out: list[str] = []
    if str(env.get(EVIDENCE_MODE_ENV) or "").strip().lower() != "live":
        out.append(f"{EVIDENCE_MODE_ENV} must be live (only confirmed live evidence may be reused)")
    raw = str(env.get(PAGE_CACHE_DIR_ENV) or "").strip()
    if not raw:
        out.append(f"{PAGE_CACHE_DIR_ENV} (the real alpha page cache, outside the repository) must be set")
        return out
    cache = Path(raw).expanduser()
    if not cache.is_absolute():
        out.append(f"{PAGE_CACHE_DIR_ENV} must be an absolute path")
        return out
    if root is not None and _inside(cache, Path(root)):
        out.append(f"{PAGE_CACHE_DIR_ENV} may not be inside the repository {root} (shared with tests, offline and dev runs)")
    for forbidden in [p for p in str(env.get("FACTTHREAD_ALPHA_FORBIDDEN_ROOTS") or "").split(os.pathsep) if p]:
        if _inside(cache, Path(forbidden)):
            out.append(f"{PAGE_CACHE_DIR_ENV} may not be inside {forbidden} (production)")
    if "offline" in {part.lower() for part in cache.parts}:
        out.append(f"{PAGE_CACHE_DIR_ENV} may not be an offline cache")
    marker = cache / CACHE_MARKER
    if marker.is_file():
        try:
            mode = json.loads(marker.read_text(encoding="utf-8")).get("evidence_mode")
        except (OSError, ValueError, AttributeError):
            mode = None
        if mode != "live":
            out.append(f"{PAGE_CACHE_DIR_ENV} is marked for evidence mode {mode!r}, not live")
    elif (cache / "pages").is_dir() and any((cache / "pages").glob("*.json")):
        out.append(f"{PAGE_CACHE_DIR_ENV} holds unmarked page copies of unknown provenance; use a new directory")
    return out


def scheduler_ledger_errors(directory: str) -> list[str]:
    """Reject damaged existing model ledgers before the frozen scheduler can restore them."""
    path = Path(directory).expanduser() / "cerebras__gpt-oss-120b.json"
    if not path.exists():
        return []
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or state.get("version") != "call-scheduler-1" or state.get("provider") != "cerebras" or state.get("model") != "gpt-oss-120b":
            raise ValueError("invalid identity")
        if any(type(state.get(k)) is not int or state[k] < 0 for k in ("requests_sent", "tokens_charged")) or not isinstance(state.get("ledger"), dict):
            raise ValueError("invalid counters")
        if len(state["ledger"]) < state["requests_sent"] or any(not isinstance(v, dict) for v in state["ledger"].values()):
            raise ValueError("ledger entries do not support request count")
    except (OSError, ValueError, TypeError):
        return ["scheduler ledger is unreadable or invalid; refusing to reset usage"]
    return []


def authorized_cumulative_cap(env: Mapping[str, str], directory: str) -> int:
    """Read an explicit owner-only authorization bound to this ledger; absent means the locked 109 cap."""
    raw = str(env.get(AUTHORIZATION_FILE_ENV) or "").strip()
    if not raw:
        return CURRENT_LOCKED_CAP
    try:
        path = Path(raw).expanduser()
        st = path.stat()
        if st.st_uid != os.getuid() or st.st_mode & 0o077 or not path.is_file():
            raise ValueError("authorization must be owner-only")
        record = json.loads(path.read_text(encoding="utf-8"))
        ledger_path = (Path(directory).expanduser() / "cerebras__gpt-oss-120b.json").resolve()
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        cap = record.get("authorized_max_requests")
        baseline = record.get("baseline_requests_sent")
        if (record.get("version") != 1 or record.get("provider") != "cerebras" or record.get("model") != "gpt-oss-120b"
                or Path(record.get("ledger_path", "")).expanduser().resolve() != ledger_path
                or type(cap) is not int or not CURRENT_LOCKED_CAP <= cap <= PROJECT_MAX_CUMULATIVE_REQUESTS
                or type(baseline) is not int or baseline < CURRENT_LOCKED_CAP
                or type(ledger.get("requests_sent")) is not int or not baseline <= ledger["requests_sent"] <= cap):
            raise ValueError("authorization does not match ledger")
        return cap
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def errors(env: Mapping[str, str] | None = None, *, port: int | None = None, root: Path | None = None) -> list[str]:
    env = os.environ if env is None else env
    if not active(env):
        return []
    out: list[str] = []
    want_port = int(env.get("FACTTHREAD_ALPHA_PORT") or DEFAULT_PORT)
    if port is not None and (port != want_port or port in FORBIDDEN_PORTS):
        out.append(f"alpha must listen on 127.0.0.1:{want_port} (got {port}; 8000/8124 are production)")
    for forbidden in [p for p in str(env.get("FACTTHREAD_ALPHA_FORBIDDEN_ROOTS") or "").split(os.pathsep) if p]:
        if root is not None and _same_dir(str(root), forbidden):
            out.append(f"alpha may not run from {forbidden} (production checkout)")
    if str(env.get("FACTTHREAD_AUTH") or "").strip().lower() != "token" or not env.get("FACTTHREAD_AUTH_TOKENS_FILE"):
        out.append("alpha needs FACTTHREAD_AUTH=token and FACTTHREAD_AUTH_TOKENS_FILE")
    for name in EXPERIMENTS_OFF:
        if _on(env, name) or (name == "FACTTHREAD_CITATION_PROMPT_EXPERIMENT" and env.get(name)):
            out.append(f"{name} is an unadopted experiment and must be off in the alpha")
    real_ledger = str(env.get("FACTTHREAD_SCHED_STATE_DIR") or "").strip()
    if _on(env, "FACTTHREAD_OFFLINE"):
        if str(env.get(EVIDENCE_MODE_ENV) or "").strip().lower() == "live":
            out.append(f"offline alpha runs may not set {EVIDENCE_MODE_ENV}=live (offline evidence is synthetic)")
        dry = str(env.get("FACTTHREAD_DRY_RUN_SCHED_STATE_DIR") or "").strip()
        if not dry:
            out.append("offline alpha runs need FACTTHREAD_DRY_RUN_SCHED_STATE_DIR (a dry-run ledger)")
        elif real_ledger and _same_dir(dry, real_ledger):
            out.append("the dry-run ledger must not be the real alpha ledger (FACTTHREAD_SCHED_STATE_DIR)")
        return out
    # ---- real provider mode
    if not _on(env, "FACTTHREAD_SCHEDULER"):
        out.append("FACTTHREAD_SCHEDULER is off: real model calls are not allowed without the scheduler")
    if str(env.get("FACTTHREAD_PROVIDER") or "").strip().lower() != "cerebras":
        out.append("FACTTHREAD_PROVIDER must be cerebras (the only alpha provider)")
    if _on(env, "FACTTHREAD_OPENROUTER_FALLBACK"):
        out.append("FACTTHREAD_OPENROUTER_FALLBACK must be off")
    if _on(env, "FACTTHREAD_ALLOW_PAID"):
        out.append("FACTTHREAD_ALLOW_PAID must be off ($0 paid spend)")
    if not real_ledger:
        out.append("FACTTHREAD_SCHED_STATE_DIR (the persistent real ledger) must be set")
    else:
        out += scheduler_ledger_errors(real_ledger)
    out += cache_errors(env, root)
    for key in BUDGET_KEYS:
        raw = str(env.get(f"FACTTHREAD_SCHED_CEREBRAS_{key}") or "").strip()
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        if value <= 0:
            out.append(f"FACTTHREAD_SCHED_CEREBRAS_{key} must be set to a positive budget")
        elif key == "MAX_REQUESTS" and value > MAX_TOTAL_REQUESTS:
            authorized = str(env.get(AUTHORIZED_CAP_ENV) or "").strip()
            allowed = int(authorized) if authorized.isdecimal() else 0
            ceiling = authorized_cumulative_cap(env, real_ledger) if real_ledger else 0
            if not ceiling or allowed != ceiling or value > allowed:
                out.append(f"FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS above {MAX_TOTAL_REQUESTS} requires a matching explicit cumulative authorization")
            elif not real_ledger or not (Path(real_ledger).expanduser() / "cerebras__gpt-oss-120b.json").is_file():
                out.append("an existing scheduler ledger is required for a cumulative cap above 100")
    try:
        cap = int(str(env.get("FACTTHREAD_DEFAULT_MAX_COMPLETION_TOKENS") or "").strip())
    except ValueError:
        cap = 0
    if cap <= 0:   # the scheduler reserves input estimate + this cap per request; without it output is uncapped
        out.append("FACTTHREAD_DEFAULT_MAX_COMPLETION_TOKENS must be set to a positive output cap (the per-request output reservation)")
    phase = str(env.get("FACTTHREAD_ALPHA_PHASE") or "").strip()
    if phase not in {"1", "2", "3"}:
        out.append("FACTTHREAD_ALPHA_PHASE must name the authorized phase (1, 2 or 3)")
    try:
        max_tokens = float(str(env.get("FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS") or "").strip())
    except ValueError:
        max_tokens = 0.0
    try:
        request_cap = float(str(env.get("FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS") or "").strip())
    except ValueError:
        request_cap = 0.0
    if max_tokens > 0 and phase in PHASE_MAX_TOKENS and max_tokens > PHASE_MAX_TOKENS[phase]:
        out.append(f"FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS may not exceed {PHASE_MAX_TOKENS[phase]} in phase {phase}")
    out += subphase_errors(env, phase, request_cap, max_tokens)
    for name in (SERVER_ERROR_ENV, "FACTTHREAD_SCHED_CEREBRAS_ON_SERVER_ERROR"):
        if str(env.get(name) or "").strip().lower() not in {"", "stop"}:
            out.append(f"{name} must be stop (a provider 5xx or timeout always stops the alpha)")
    if _on(env, ADAPTIVE) and not (phase == "2" and _on(env, ADAPTIVE_AUTH)):
        out.append("adaptive reading is only allowed in phase 2 with FACTTHREAD_ALPHA_ADAPTIVE_AUTHORIZED=1")
    return out


def session_record(env: Mapping[str, str] | None = None, *, commit: str | None = None) -> dict:
    """What a run used: flags (no secrets), code version, provider, model and budget."""
    env = os.environ if env is None else env
    flags = {k: v for k, v in sorted(env.items())
             if k.startswith("FACTTHREAD_") and not any(s in k for s in ("KEY", "SECRET", "PASSWORD"))}
    return {
        "code_version": commit,
        "mode": "offline" if _on(env, "FACTTHREAD_OFFLINE") else "real",
        "phase": env.get("FACTTHREAD_ALPHA_PHASE"),
        "provider": "dry_run" if _on(env, "FACTTHREAD_OFFLINE") else (env.get("FACTTHREAD_PROVIDER") or "groq"),
        "model": "dry-run" if _on(env, "FACTTHREAD_OFFLINE") else "gpt-oss-120b",
        "budget": {k: env.get(f"FACTTHREAD_SCHED_CEREBRAS_{k}") for k in BUDGET_KEYS},
        "flags": flags,
    }
