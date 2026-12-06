"""Search provider for the conversational product (web/check_server.py). EXPERIMENTAL; the default is unchanged.

``FACTTHREAD_SEARCH_PROVIDER`` (the adapter's own switch, ``external_search.PROVIDER_ENV``):
* unset / off / ddgs / default -> the shipped search: nothing here is built, ``search_evidence.investigate`` and 1.1
  ``verify()`` use their own default search exactly as before.
* tavily + the provider key (``external_search.KEY_ENV``) present in the environment -> ONE ``external_search.ExternalSearch`` per server process
  (its call cap and bench are shared), a per-check ``scoped()`` view (so each record keeps only its own calls), and
  ``baseline_search`` for the shipped baseline.
* tavily without a key, or an unknown provider name -> a clean fallback to the shipped search, with a notice on the run.
  The key is only checked for presence (``external_search.resolve_api_key``); it is never printed, logged or stored.

An App with an injected ``search`` (tests, offline dev mode, uploads) always keeps it: the provider only replaces the default.

Product ledger: run id ``FACTTHREAD_TAVILY_RUN_ID`` or ``product_ui`` under ``FACTTHREAD_TAVILY_LEDGER_DIR`` (default
``~/FactThread-alpha-data/tavily_ledger``), cap ``FACTTHREAD_TAVILY_MAX_CALLS`` or ``PRODUCT_DEFAULT_MAX_CALLS``. The count is
cumulative over every server start (the ledger never resets itself). At the cap, or after a 401/403/429/432/433, the backend is
benched: the check shows "search unavailable" and nothing else is sent until a restart. A bench caused only by consecutive
transport failures (e.g. the laptop slept) is lifted at the start of the next check (one new attempt, never a retry loop).
"""

from __future__ import annotations

import os
import threading
from typing import Any, Mapping

import external_search

PROVIDER_ENV = external_search.PROVIDER_ENV
PRODUCT_RUN_ID = "product_ui"
PRODUCT_DEFAULT_MAX_CALLS = 20          # conservative: the user is preserving a free-tier budget; raise via env
TRANSIENT_BENCH = "consecutive_failures"

NOTICE_ZH = {
    "key_missing": "已选择 Tavily 搜索，但没有配置密钥；本次改用默认搜索。",
    "unknown_provider": "搜索服务配置无法识别；本次改用默认搜索。",
    "config_error": "Tavily 搜索配置有误；本次改用默认搜索。",
}

_lock = threading.Lock()


def _requested(env: Mapping[str, str]) -> str:
    return str(env.get(PROVIDER_ENV) or "").strip().lower()


def status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """What a new check would use. No network, no key material in the result."""
    env = os.environ if env is None else env
    name = _requested(env)
    if name in external_search.OFF_VALUES:
        return {"requested": "default", "used": "default", "fallback": None}
    if name not in external_search.PROVIDERS:
        return {"requested": name[:40], "used": "default", "fallback": "unknown_provider"}
    try:
        external_search.resolve_api_key(None if env is os.environ else env)
    except Exception:  # noqa: BLE001 - SearchConfigurationError: the variable is absent or empty
        return {"requested": name, "used": "default", "fallback": "key_missing"}
    return {"requested": name, "used": name, "fallback": None}


def _shared(app: Any, env: Mapping[str, str] | None) -> Any:
    with _lock:
        shared = getattr(app, "_product_search", None)
        if shared is None:
            source = os.environ if env is None else env
            ledger = external_search.TavilyLedger.from_env(
                source, run_id=str(source.get(external_search.RUN_ID_ENV) or "").strip() or PRODUCT_RUN_ID,
                max_calls=None if str(source.get(external_search.MAX_CALLS_ENV) or "").strip() else PRODUCT_DEFAULT_MAX_CALLS)
            http_post = getattr(app, "search_http_post", None)   # tests inject a fake transport; live uses urllib
            shared = external_search.search_from_env(None if env is None else env, http_post=http_post, ledger=ledger,
                                                     share_answers=False)
            app._product_search = shared
        return shared


def for_check(app: Any, plan: Mapping[str, Any] | None = None, env: Mapping[str, str] | None = None) -> tuple[Any, dict[str, Any]]:
    """``(scoped_search_or_None, info)`` for one check. ``None`` means: leave the search as it was (injected or default)."""
    plan = plan or {}
    if plan.get("search") is not None or getattr(app, "search", None) is not None:
        return None, {"requested": "injected", "used": "injected", "fallback": None}
    info = status(env)
    if info["used"] == "default":
        if str((os.environ if env is None else env).get("FACTTHREAD_ACCEPTANCE_FAIL_CLOSED") or "").lower() in {"1", "on", "true", "yes"}:
            raise RuntimeError("Acceptance requires Tavily; search fallback is disabled")
        if info["fallback"]:
            info["notice"] = NOTICE_ZH[info["fallback"]]
        return None, info
    try:
        shared = _shared(app, env)
    except Exception:  # noqa: BLE001 - a configuration problem falls back; the message may not be shown (no key in it anyway)
        if str((os.environ if env is None else env).get("FACTTHREAD_ACCEPTANCE_FAIL_CLOSED") or "").lower() in {"1", "on", "true", "yes"}:
            raise RuntimeError("Acceptance requires a valid Tavily configuration; fallback is disabled") from None
        info = {"requested": info["requested"], "used": "default", "fallback": "config_error", "notice": NOTICE_ZH["config_error"]}
        return None, info
    if shared is None:
        if str((os.environ if env is None else env).get("FACTTHREAD_ACCEPTANCE_FAIL_CLOSED") or "").lower() in {"1", "on", "true", "yes"}:
            raise RuntimeError("Acceptance requires Tavily; search fallback is disabled")
        return None, {"requested": "default", "used": "default", "fallback": None}
    with shared._lock:
        reason = shared.benched.get("tavily") or ""
        if reason.startswith(TRANSIENT_BENCH):   # a network blip benched it during an earlier check: one fresh attempt now
            shared.benched.pop("tavily", None)
            shared._failures = 0
    info["benched_at_start"] = dict(shared.benched)
    return shared.scoped(), info


def baseline(scoped: Any) -> Any:
    """The shipped baseline's adapter (a benched backend becomes an error string, not a crash)."""
    return external_search.baseline_search(scoped)


def summary(scoped: Any) -> dict[str, Any]:
    """Per-check search accounting for the record (no key, no response bodies)."""
    parent = getattr(scoped, "parent", None)
    if parent is None:
        return {}
    outs: dict[str, int] = {}
    for c in scoped.calls:
        outs[c["outcome"]] = outs.get(c["outcome"], 0) + 1
    return {"provider": parent.provider, "queries": len(scoped.calls), "http_calls": scoped.attempts,
            "cached_answers": sum(1 for c in scoped.calls if c["engines"][0].get("cached")), "outcomes": outs,
            "benched": dict(parent.benched), "ledger_calls_sent": parent.ledger.calls_sent, "ledger_max_calls": parent.ledger.max_calls}
