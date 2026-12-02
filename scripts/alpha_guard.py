"""Private Alpha (Alpha 0) configuration guard. Active only with ``FACTTHREAD_ALPHA=1``; without it nothing changes.

``errors(env, port=None, root=None)`` lists every reason the configuration may not run. The check server refuses to
start when the list is not empty (``check_server.main``), and ``llm_client.call_with_fallback`` re-checks it before
every provider attempt, so a real model call is impossible when, for example, the scheduler is disabled.

Offline (``FACTTHREAD_OFFLINE=1``) alpha runs (preflight, rehearsal) need their own dry-run ledger
(``FACTTHREAD_DRY_RUN_SCHED_STATE_DIR``) that is not the real alpha ledger (``FACTTHREAD_SCHED_STATE_DIR``).
Real runs need: scheduler on, provider ``cerebras`` only, no OpenRouter or paid fallback, a persistent real ledger,
request/token budgets with a total cap of at most 100 requests, an explicit output cap per request, an explicit phase (1-3), unadopted experiments off
(adaptive only in phase 2 with its own authorization flag), and token auth.

Evidence isolation (Phase 1 remediation P0): real runs also need ``FACTTHREAD_EVIDENCE_MODE=live`` and their own page
cache ``FACTTHREAD_PAGE_CACHE_DIR`` (absolute, outside the repository, outside production, not an offline cache, and
either new or already marked ``live``), so the real alpha can never read the repository's dev/test/offline copies.
Offline runs may not claim live evidence.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

ENV = "FACTTHREAD_ALPHA"
MAX_TOTAL_REQUESTS = 100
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
EVIDENCE_MODE_ENV = "FACTTHREAD_EVIDENCE_MODE"
PAGE_CACHE_DIR_ENV = "FACTTHREAD_PAGE_CACHE_DIR"
CACHE_MARKER = "EVIDENCE_CACHE.json"   # same name as pipeline/acquire_url.CACHE_MARKER


def _on(env: Mapping[str, str], name: str) -> bool:
    return str(env.get(name) or "").strip().lower() in {"1", "on", "true", "yes"}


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
            out.append(f"FACTTHREAD_SCHED_CEREBRAS_MAX_REQUESTS may not exceed {MAX_TOTAL_REQUESTS}")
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
    if max_tokens > 0 and phase in PHASE_MAX_TOKENS and max_tokens > PHASE_MAX_TOKENS[phase]:
        out.append(f"FACTTHREAD_SCHED_CEREBRAS_MAX_TOKENS may not exceed {PHASE_MAX_TOKENS[phase]} in phase {phase}")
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
