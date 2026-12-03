"""File snapshots, so reverting a turn also reverts what it did to the disk.

Revert used to remove messages and leave the files alone, which is the half of
undo nobody needs. Every file tool now calls `record()` before it writes. The
first call for a path in a turn stores the bytes as they were (or that the file
did not exist); later writes in the same turn store nothing, because the state
worth going back to is the one before the turn started.

`restore(session, since_turn)` walks every path touched from that turn onward
and puts back the oldest stored state. A file the turn created is deleted.

What is not covered: changes made by `shell.run` (a command can touch anything,
and diffing the whole tree before every command is too slow for a home-sized
root). The restore result says so when the turn ran commands.
"""

from __future__ import annotations

import difflib
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

MAX_SNAPSHOT_BYTES = 20_000_000
MAX_DIFF_LINES = 400

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    turn INTEGER NOT NULL,
    path TEXT NOT NULL,
    existed INTEGER NOT NULL,
    content BLOB,
    created_at REAL NOT NULL,
    UNIQUE(session_id, turn, path)
);
CREATE INDEX IF NOT EXISTS snapshots_by_session ON snapshots(session_id, turn);
"""


class SnapshotError(RuntimeError):
    pass


class ChangeTracker:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._db() as db:
            db.executescript(_SCHEMA)
            db.execute("PRAGMA journal_mode=WAL")

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def record(self, session_id: str, turn: int, path: Path) -> None:
        """Store `path` as it is now, unless this turn already stored it.

        Raises SnapshotError when the file is too big to keep, so the write is
        refused instead of becoming a change that cannot be undone.
        """
        target = Path(path)
        existed = target.is_file()
        content = None
        if existed:
            size = target.stat().st_size
            if size > MAX_SNAPSHOT_BYTES:
                raise SnapshotError(
                    f"{target.name} is too large to snapshot ({size} bytes); "
                    "edit it by hand or with a command"
                )
            content = target.read_bytes()
        with self._lock, self._db() as db:
            db.execute(
                """INSERT OR IGNORE INTO snapshots
                       (session_id, turn, path, existed, content, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (session_id, int(turn), str(target), int(existed), content, time.time()),
            )

    def _earliest(self, session_id: str, since_turn: int) -> list[sqlite3.Row]:
        """One row per path: the oldest state at or after `since_turn`."""
        with self._db() as db:
            rows = db.execute(
                """SELECT * FROM snapshots
                    WHERE session_id=? AND turn>=?
                    ORDER BY turn, id""",
                (session_id, int(since_turn)),
            ).fetchall()
        seen: dict[str, sqlite3.Row] = {}
        for row in rows:
            seen.setdefault(row["path"], row)
        return list(seen.values())

    def changes(self, session_id: str, since_turn: int = 0, diffs: bool = True) -> list[dict]:
        """What changed on disk since `since_turn`, with a unified diff each."""
        out = []
        for row in self._earliest(session_id, since_turn):
            path = Path(row["path"])
            before = row["content"] if row["existed"] else None
            try:
                after = path.read_bytes() if path.is_file() else None
            except OSError:
                after = None
            if before == after:
                continue
            if before is None:
                kind = "created"
            elif after is None:
                kind = "deleted"
            else:
                kind = "modified"
            item = {"path": str(path), "kind": kind, "turn": row["turn"]}
            if diffs:
                item.update(_diff(path, before, after))
            out.append(item)
        return out

    def restore(self, session_id: str, since_turn: int) -> dict:
        """Put every touched file back to its state before `since_turn`."""
        restored: list[str] = []
        removed: list[str] = []
        failed: list[dict] = []
        for row in self._earliest(session_id, since_turn):
            path = Path(row["path"])
            try:
                if row["existed"]:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    current = path.read_bytes() if path.is_file() else None
                    if current != row["content"]:
                        path.write_bytes(row["content"] or b"")
                        restored.append(str(path))
                elif path.is_file():
                    path.unlink()
                    removed.append(str(path))
            except OSError as exc:
                failed.append({"path": str(path), "error": str(exc)})
        self.forget(session_id, since_turn)
        return {"restored": restored, "removed": removed, "failed": failed}

    def forget(self, session_id: str, since_turn: int = 0) -> None:
        with self._lock, self._db() as db:
            db.execute(
                "DELETE FROM snapshots WHERE session_id=? AND turn>=?",
                (session_id, int(since_turn)),
            )

    def turns(self, session_id: str) -> list[int]:
        with self._db() as db:
            rows = db.execute(
                "SELECT DISTINCT turn FROM snapshots WHERE session_id=? ORDER BY turn",
                (session_id,),
            ).fetchall()
        return [row["turn"] for row in rows]


def _text(raw: bytes | None) -> list[str] | None:
    if raw is None:
        return []
    if b"\x00" in raw[:8192]:
        return None
    return raw.decode("utf-8", errors="replace").splitlines(keepends=True)


def _diff(path: Path, before: bytes | None, after: bytes | None) -> dict:
    old = _text(before)
    new = _text(after)
    if old is None or new is None:
        return {"diff": "(binary file)", "added": 0, "removed": 0}
    lines = list(
        difflib.unified_diff(old, new, fromfile=f"a/{path.name}", tofile=f"b/{path.name}")
    )
    added = sum(1 for line in lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in lines if line.startswith("-") and not line.startswith("---"))
    if len(lines) > MAX_DIFF_LINES:
        hidden = len(lines) - MAX_DIFF_LINES
        lines = lines[:MAX_DIFF_LINES] + [f"... {hidden} more diff lines\n"]
    text = "".join(line if line.endswith("\n") else line + "\n" for line in lines)
    return {"diff": text, "added": added, "removed": removed}


__all__ = ["ChangeTracker", "SnapshotError"]
