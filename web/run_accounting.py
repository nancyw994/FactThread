"""Request accounting and run annotations (Private Alpha, Phase 1 remediation).

The scheduler ledger is the authority for how many model requests a run made. Each ledger entry written while a run
is active carries that run's ``run_id`` and the request's purpose (``initial`` / ``repair``; ``round`` 2 for the
iterative-retrieval judge), its reservation (``reserved_tokens``), the usage the provider reported
(``usage_reported``, None when the answer never came back) and ``charge_basis`` (``actual_usage`` / ``reservation``
/ ``none``). ``summarize`` lists a run's ledger entries next to the request ids its product record names, so the
record, the export and the ledger can be checked against each other.

Annotations (``FACTTHREAD_RUN_ANNOTATIONS``, a JSON file outside the repository) mark historical runs, for example
``retrieval_contaminated``, without changing the stored record, verdict or citations. Reading only; nothing here sends
a request or writes a ledger.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

ANNOTATIONS_ENV = "FACTTHREAD_RUN_ANNOTATIONS"
LEDGER_DIR_ENVS = ("FACTTHREAD_SCHED_STATE_DIR", "FACTTHREAD_DRY_RUN_SCHED_STATE_DIR")
SENT = {"ok", "rate_limited", "timeout", "error", "in_flight", "unknown"}


def _sent(entry: dict[str, Any]) -> bool:
    status = entry.get("status")
    if status == "cancelled":
        return "before send" not in str(entry.get("detail") or "")
    return status in SENT


def ledger_entries(schedulers: Iterable[Any] = (), env: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """request_id -> entry, from the ledger files (read only) and the schedulers alive in this process (newer)."""
    env = os.environ if env is None else env
    out: dict[str, dict[str, Any]] = {}
    for name in LEDGER_DIR_ENVS:
        folder = str(env.get(name) or "").strip()
        if not folder or not Path(folder).is_dir():
            continue
        for path in sorted(Path(folder).glob("*.json")):
            if path.name.startswith("pool__"):
                continue   # shared-quota pools hold totals, not requests
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for rid, entry in (state.get("ledger") or {}).items():
                out[rid] = {**entry, "provider": state.get("provider"), "model": state.get("model"), "ledger": path.name}
    for sched in schedulers:
        lock = getattr(sched, "_lock", None)
        if lock is None:
            continue
        with lock:
            items = [(rid, dict(entry)) for rid, entry in sched.ledger.items()]
        for rid, entry in items:
            out[rid] = {**entry, "provider": sched.provider, "model": sched.model,
                        "ledger": (out.get(rid) or {}).get("ledger")}
    return out


def record_request_ids(record: dict[str, Any] | None) -> list[str]:
    ids: list[str] = []
    for row in (record or {}).get("judge_requests") or []:
        ids += [str(i) for i in row.get("scheduler_request_ids") or []]
    for row in ((record or {}).get("call_usage") or {}).get("requests") or []:
        if row.get("scheduler_request_id"):
            ids.append(str(row["scheduler_request_id"]))
    return list(dict.fromkeys(ids))


def summarize(run_id: str, entries: dict[str, dict[str, Any]], record: dict[str, Any] | None = None,
              extra_ids: Iterable[str] = (), source_note: str | None = None) -> dict[str, Any] | None:
    """This run's requests as the ledger saw them. None when the ledger names none (e.g. scheduler off)."""
    wanted = set(extra_ids)
    rows = [e for rid, e in entries.items() if e.get("run_id") == run_id or rid in wanted]
    if not rows:
        return None
    rows.sort(key=lambda e: (e.get("dispatched_at") or 0, e.get("request_id") or ""))
    requests = []
    for e in rows:
        row = {
            "request_id": e.get("request_id"), "provider": e.get("provider"), "model": e.get("model"),
            "purpose": e.get("purpose"), "round": e.get("round"), "status": e.get("status"), "sent": _sent(e),
            "detail": e.get("detail") or "", "tokens_charged": int(e.get("tokens_charged") or 0),
            "reserved_tokens": e.get("reserved_tokens"), "usage_reported": e.get("usage_reported"),
            "charge_basis": e.get("charge_basis"),
        }
        if row["charge_basis"] is None and e.get("run_id") is None:
            # entry written before ledger labels existed: the basis follows from how the scheduler settles a request
            # (an answered request is settled on the usage the provider reported; one that never returned an answer
            # keeps its reservation; one never sent is not charged). Marked as inferred.
            row["charge_basis"] = ("actual_usage" if row["status"] == "ok" else "reservation" if row["sent"] and row["tokens_charged"]
                                   else "none")
            row["charge_basis_inferred"] = True
        requests.append(row)
    by_status: dict[str, int] = {}
    for r in requests:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    actual = sum(r["tokens_charged"] for r in requests if r["charge_basis"] == "actual_usage")
    reserved = sum(r["tokens_charged"] for r in requests if r["charge_basis"] == "reservation")
    record_ids = record_request_ids(record)
    ledger_ids = [r["request_id"] for r in requests]
    sent_ok = [r["request_id"] for r in requests if r["status"] == "ok"]
    out = {
        "source": "scheduler_ledger",
        "requests_sent": sum(1 for r in requests if r["sent"]),
        "requests_not_sent": sum(1 for r in requests if not r["sent"]),
        "by_status": by_status,
        "tokens_charged": sum(r["tokens_charged"] for r in requests),
        "tokens_actual_usage": actual,
        "tokens_reservation_only": reserved,
        "requests": requests,
        "record_request_ids": record_ids,
        "reconciled": (set(record_ids) <= set(ledger_ids) and set(sent_ok) <= set(record_ids)) if record is not None
        else None,
    }
    legacy = all(r.get("charge_basis_inferred") for r in requests)
    if record is not None and legacy and not record_ids:
        # a record written before it named its scheduler request ids: no id-level check is possible; show what the
        # record itself counted next to the ledger instead (the ledger stays the authority)
        usage = record.get("call_usage") or {}
        out["reconciled"] = None
        out["legacy_record"] = {
            "request_attempts": usage.get("request_attempts"),
            "tokens": (int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)) if usage else None,
        }
        out["legacy_record"]["matches_ledger"] = (out["legacy_record"]["request_attempts"] == out["requests_sent"]
                                                  and out["legacy_record"]["tokens"] == out["tokens_charged"])
    if source_note:
        out["note"] = source_note
    return out


def load_annotations(env: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    env = os.environ if env is None else env
    raw = str(env.get(ANNOTATIONS_ENV) or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(Path(raw).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    runs = data.get("runs") if isinstance(data, dict) else None
    return {str(k): v for k, v in (runs or {}).items() if isinstance(v, dict)}


def public_annotation(note: dict[str, Any]) -> dict[str, Any]:
    """What the page may show (no local paths)."""
    keep = ("retrieval_contaminated", "label", "summary", "contaminated_urls", "verdict_unchanged", "recorded_at", "phase")
    return {k: note[k] for k in keep if k in note}
