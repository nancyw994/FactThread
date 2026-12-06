"""SQLite store for conversations, messages, verification runs, run events and feedback (Slice 12).

Stdlib ``sqlite3`` only. One file under ``data/web/`` (gitignored). The store keeps what the
page showed and what the pipeline saved; it never keeps API keys, provider headers or human
labels (the server strips those before writing).

Entities follow Spec §8: Conversation, Message, VerificationRun (``runs``), AgentTrace
(``events``: sanitised operational events such as "stage=fetch", never model reasoning) and
UserFeedback (``feedback``).
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2  # 2: owners table (Slice 14); additive, created on open
TERMINAL = frozenset({"done", "error", "cancelled", "interrupted"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    run_id TEXT,
    meta_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON messages(conversation_id, created_at);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
    kind TEXT NOT NULL,
    claim TEXT NOT NULL,
    status TEXT NOT NULL,
    parent_run_id TEXT,
    followup_type TEXT,
    upload_id TEXT,
    idempotency_key TEXT UNIQUE,
    error TEXT,
    pipeline_json TEXT,
    view_json TEXT,
    meta_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS runs_by_conversation ON runs(conversation_id, created_at);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    type TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_run ON events(run_id, seq);
CREATE TABLE IF NOT EXISTS owners (
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    owner TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (kind, id)
);
CREATE INDEX IF NOT EXISTS owners_by_owner ON owners(owner, kind);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    rating TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dump(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _load(value: str | None) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return None


class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        os.chmod(self.path, 0o600)
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.executescript(_SCHEMA)
            self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, args)

    def _rows(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._db.execute(sql, args).fetchall()]

    # ------------------------------------------------------------ conversations
    def create_conversation(self, conversation_id: str, title: str = "") -> dict[str, Any]:
        stamp = now()
        self._exec(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conversation_id, title[:200], stamp, stamp),
        )
        return self.get_conversation(conversation_id) or {}

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        rows = self._rows("SELECT * FROM conversations WHERE id = ?", (conversation_id,))
        return rows[0] if rows else None

    def list_conversations(self, limit: int = 50, offset: int = 0, owner: str | None = None) -> list[dict[str, Any]]:
        bounds = (max(1, min(limit, 200)), max(0, offset))
        if owner is None:
            return self._rows("SELECT * FROM conversations ORDER BY updated_at DESC LIMIT ? OFFSET ?", bounds)
        return self._rows(
            "SELECT c.* FROM conversations c JOIN owners o ON o.kind = 'conversation' AND o.id = c.id "
            "WHERE o.owner = ? ORDER BY c.updated_at DESC LIMIT ? OFFSET ?",
            (owner, *bounds),
        )

    # ------------------------------------------------------------ ownership (Slice 14)
    def set_owner(self, kind: str, object_id: str, owner: str) -> None:
        """First writer wins: an object never changes owner."""
        self._exec(
            "INSERT OR IGNORE INTO owners (kind, id, owner, created_at) VALUES (?, ?, ?, ?)",
            (kind, object_id, owner, now()),
        )

    def owner_of(self, kind: str, object_id: str) -> str | None:
        rows = self._rows("SELECT owner FROM owners WHERE kind = ? AND id = ?", (kind, object_id))
        return rows[0]["owner"] if rows else None

    def drop_owner(self, kind: str, object_id: str) -> None:
        self._exec("DELETE FROM owners WHERE kind = ? AND id = ?", (kind, object_id))

    def runs_older_than(self, cutoff_iso: str) -> list[dict[str, Any]]:
        return self._rows("SELECT id, conversation_id, upload_id, status, created_at FROM runs WHERE created_at < ?", (cutoff_iso,))

    def conversations_older_than(self, cutoff_iso: str) -> list[dict[str, Any]]:
        return self._rows("SELECT id, updated_at FROM conversations WHERE updated_at < ?", (cutoff_iso,))

    def touch_conversation(self, conversation_id: str, title: str | None = None) -> None:
        if title:
            self._exec(
                "UPDATE conversations SET updated_at = ?, title = CASE WHEN title = '' THEN ? ELSE title END WHERE id = ?",
                (now(), title[:200], conversation_id),
            )
        else:
            self._exec("UPDATE conversations SET updated_at = ? WHERE id = ?", (now(), conversation_id))

    def rename_conversation(self, conversation_id: str, title: str) -> None:
        self._exec("UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?", (title[:200], now(), conversation_id))

    def delete_conversation(self, conversation_id: str) -> list[dict[str, Any]]:
        """Delete the conversation, its messages and every run made in it. Returns the deleted runs."""
        with self._lock:
            runs = self._rows("SELECT id, upload_id FROM runs WHERE conversation_id = ?", (conversation_id,))
            self._db.execute("BEGIN")
            try:
                for run in runs:
                    self._db.execute("DELETE FROM runs WHERE id = ?", (run["id"],))
                self._db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        return runs

    # ------------------------------------------------------------ messages
    def add_message(
        self, message_id: str, conversation_id: str, role: str, kind: str, text: str = "",
        run_id: str | None = None, meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        stamp = now()
        self._exec(
            "INSERT INTO messages (id, conversation_id, role, kind, text, run_id, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (message_id, conversation_id, role, kind, text, run_id, _dump(meta), stamp),
        )
        self.touch_conversation(conversation_id, text if role == "user" else None)
        return {"id": message_id, "conversation_id": conversation_id, "role": role, "kind": kind, "text": text,
                "run_id": run_id, "meta": meta, "created_at": stamp}

    def messages(self, conversation_id: str) -> list[dict[str, Any]]:
        out = []
        for row in self._rows("SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at, rowid", (conversation_id,)):
            row["meta"] = _load(row.pop("meta_json"))
            out.append(row)
        return out

    def article_in_use(self, article_id: str) -> bool:
        for row in self._rows("SELECT meta_json FROM messages WHERE kind = 'article'"):
            meta = _load(row.get("meta_json"))
            if isinstance(meta, dict) and meta.get("article_id") == article_id:
                return True
        return False

    # ------------------------------------------------------------ runs
    def create_run(self, run_id: str, *, kind: str, claim: str, status: str = "running", **fields: Any) -> None:
        stamp = now()
        self._exec(
            "INSERT INTO runs (id, conversation_id, kind, claim, status, parent_run_id, followup_type, upload_id,"
            " idempotency_key, meta_json, view_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id, fields.get("conversation_id"), kind, claim, status, fields.get("parent_run_id"),
                fields.get("followup_type"), fields.get("upload_id"), fields.get("idempotency_key"),
                _dump(fields.get("meta")), _dump(fields.get("view")), stamp, stamp,
            ),
        )

    def update_run(self, run_id: str, **fields: Any) -> None:
        columns: list[str] = []
        args: list[Any] = []
        for key in ("status", "error", "conversation_id"):
            if key in fields:
                columns.append(f"{key} = ?")
                args.append(fields[key])
        for key in ("pipeline", "view", "meta"):
            if key in fields:
                columns.append(f"{key}_json = ?")
                args.append(_dump(fields[key]))
        stamp = now()
        columns.append("updated_at = ?")
        args.append(stamp)
        if fields.get("status") in TERMINAL:
            columns.append("finished_at = ?")
            args.append(stamp)
        args.append(run_id)
        self._exec(f"UPDATE runs SET {', '.join(columns)} WHERE id = ?", tuple(args))

    def _run_row(self, row: dict[str, Any]) -> dict[str, Any]:
        for key in ("pipeline", "view", "meta"):
            row[key] = _load(row.pop(f"{key}_json"))
        return row

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        rows = self._rows("SELECT * FROM runs WHERE id = ?", (run_id,))
        return self._run_row(rows[0]) if rows else None

    def run_by_key(self, key: str) -> dict[str, Any] | None:
        rows = self._rows("SELECT * FROM runs WHERE idempotency_key = ?", (key,))
        return self._run_row(rows[0]) if rows else None

    def all_runs(self) -> list[dict[str, Any]]:
        return [self._run_row(row) for row in self._rows("SELECT * FROM runs ORDER BY created_at")]

    def runs_for(self, conversation_id: str) -> list[dict[str, Any]]:
        return [self._run_row(row) for row in self._rows(
            "SELECT * FROM runs WHERE conversation_id = ? ORDER BY created_at", (conversation_id,))]

    def delete_run(self, run_id: str) -> None:
        self._exec("DELETE FROM runs WHERE id = ?", (run_id,))
        self._exec("UPDATE messages SET run_id = NULL WHERE run_id = ?", (run_id,))

    def upload_in_use(self, upload_id: str) -> bool:
        return bool(self._rows("SELECT 1 FROM runs WHERE upload_id = ? LIMIT 1", (upload_id,)))

    # ------------------------------------------------------------ events (AgentTrace)
    def add_event(self, run_id: str, event_type: str, data: dict[str, Any]) -> int:
        cursor = self._exec(
            "INSERT INTO events (run_id, type, data_json, created_at) VALUES (?, ?, ?, ?)",
            (run_id, event_type, _dump(data) or "{}", now()),
        )
        return int(cursor.lastrowid)

    def events(self, run_id: str, after: int = 0) -> list[dict[str, Any]]:
        out = []
        for row in self._rows("SELECT * FROM events WHERE run_id = ? AND seq > ? ORDER BY seq", (run_id, after)):
            row["data"] = _load(row.pop("data_json")) or {}
            out.append(row)
        return out

    # ------------------------------------------------------------ feedback
    def add_feedback(self, run_id: str, rating: str, note: str = "") -> dict[str, Any]:
        stamp = now()
        cursor = self._exec(
            "INSERT INTO feedback (run_id, rating, note, created_at) VALUES (?, ?, ?, ?)", (run_id, rating, note[:2000], stamp)
        )
        return {"id": cursor.lastrowid, "run_id": run_id, "rating": rating, "note": note[:2000], "created_at": stamp}

    def feedback(self, run_id: str) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM feedback WHERE run_id = ? ORDER BY id", (run_id,))
