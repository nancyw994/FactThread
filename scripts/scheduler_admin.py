"""Minimal admin CLI for scheduler requests in an UNKNOWN state (Sprint 2).

A request the scheduler sent before a crash/restart has an unknown outcome (the provider may have processed and
billed it). It is never resent automatically; a person decides here. This tool edits only the JSON state files
written with FACTTHREAD_SCHED_STATE_DIR. It never sends anything and makes no network or model call.

    python scripts/scheduler_admin.py [--state-dir DIR] list
    python scripts/scheduler_admin.py [--state-dir DIR] resolve STATE_FILE REQUEST_ID completed|abandon|resend
                                                                [--process-stopped]

* completed  treat as done (e.g. the answer was found in logs); run_batch will skip it
* abandon    never send it; submit returns "abandoned"
* resend     forget the entry; the NEXT submit by the caller sends it again (and is charged again). Nothing is sent here.

Run it while the model-calling process is stopped: a running process keeps its own ledger in memory and would
overwrite the file. Entries still marked ``in_flight`` on disk mean the owner process is running or crashed; they
can be resolved only with ``--process-stopped`` (they are then treated as unknown).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import scheduler  # noqa: E402


def _files(state_dir: Path) -> list[Path]:
    return sorted(p for p in state_dir.glob("*.json") if not p.name.startswith("pool__"))


def cmd_list(state_dir: Path) -> int:
    rows = []
    for path in _files(state_dir):
        state = scheduler.load_state(path) or {}
        for rid, entry in sorted((state.get("ledger") or {}).items()):
            if entry.get("status") in ("unknown", "in_flight"):
                rows.append({"file": path.name, "provider": state.get("provider"), "model": state.get("model"),
                             "request_id": rid, "status": entry.get("status"),
                             "dispatched_at": entry.get("dispatched_at"), "tokens_charged": entry.get("tokens_charged")})
    print(json.dumps({"state_dir": str(state_dir), "needs_resolution": rows}, indent=2))
    return 0


def cmd_resolve(state_dir: Path, name: str, request_id: str, resolution: str, process_stopped: bool) -> int:
    path = Path(name) if os.sep in name else state_dir / name
    state = scheduler.load_state(path)
    if state is None:
        print(f"no state file {path}", file=sys.stderr)
        return 2
    if resolution not in scheduler.RESOLUTIONS:
        print(f"resolution must be one of {scheduler.RESOLUTIONS}", file=sys.stderr)
        return 2
    ledger = state.get("ledger") or {}
    entry = ledger.get(request_id)
    if entry is None:
        print(f"{request_id} is not in {path.name}", file=sys.stderr)
        return 2
    if entry.get("status") == "in_flight" and not process_stopped:
        print("entry is in_flight: its process may still be running; stop it first and pass --process-stopped",
              file=sys.stderr)
        return 3
    if entry.get("status") not in ("unknown", "in_flight"):
        print(f"{request_id} is {entry.get('status')!r}; only unknown requests are resolved here", file=sys.stderr)
        return 3
    if resolution == "resend":
        ledger.pop(request_id)
        note = "forgotten: the caller's next submit sends it again; nothing was sent by this tool"
    else:
        ledger[request_id] = dict(entry, status="ok" if resolution == "completed" else "abandoned",
                                  detail=f"resolved manually (scheduler_admin): {resolution}")
        note = ledger[request_id]["status"]
    state["ledger"] = ledger
    scheduler.save_state(path, state)
    print(json.dumps({"file": path.name, "request_id": request_id, "resolution": resolution, "result": note}))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", type=Path, default=os.environ.get("FACTTHREAD_SCHED_STATE_DIR") or None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("resolve")
    r.add_argument("state_file")
    r.add_argument("request_id")
    r.add_argument("resolution", choices=scheduler.RESOLUTIONS)
    r.add_argument("--process-stopped", action="store_true")
    args = parser.parse_args(argv)
    if not args.state_dir:
        parser.error("--state-dir (or FACTTHREAD_SCHED_STATE_DIR) is required")
    state_dir = Path(args.state_dir)
    if args.cmd == "list":
        return cmd_list(state_dir)
    return cmd_resolve(state_dir, args.state_file, args.request_id, args.resolution, args.process_stopped)


if __name__ == "__main__":
    raise SystemExit(main())
