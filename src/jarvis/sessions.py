"""Conversations that survive the process.

Memory is what Hive knows about the user. This is what was actually said, kept so the
window can be reopened tomorrow instead of starting from nothing. One SQLite
file, `data/sessions.db`, separate from `memory.db` so a memory wipe and a
session delete are different decisions.

Messages are stored as plain text, one row each. A tool call is not a message
here: only what the user said and what the assistant answered, which is exactly what
a reopened session needs in the model's window.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    persona TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    turn_count INTEGER NOT NULL DEFAULT 0,
    digest TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'code',
    summarised_at TEXT NOT NULL DEFAULT '',
    bumped_at REAL NOT NULL DEFAULT 0,
    workdir TEXT NOT NULL DEFAULT '',
    todos TEXT NOT NULL DEFAULT '[]',
    model TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    persona TEXT NOT NULL DEFAULT '',
    via TEXT NOT NULL DEFAULT 'text',
    thinking TEXT NOT NULL DEFAULT '',
    work TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_session ON messages(session_id, id);
CREATE INDEX IF NOT EXISTS sessions_by_update ON sessions(updated_at DESC);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _bump() -> float:
    """Sort key with sub-second resolution; updated_at stays readable on the wire."""
    return time.time()


def _loads_work(raw: object) -> list[dict]:
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def new_id() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"s-{stamp}-{secrets.token_hex(2)}"


def title_from(text: str, limit: int = 70) -> str:
    """A session title is the first thing the user said, on one line."""
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    cut = clean[:limit]
    space = cut.rfind(" ")
    return (cut[:space] if space > 20 else cut).rstrip(" ,.;:") + "..."


class SessionStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(_SCHEMA)
            db.execute("PRAGMA journal_mode=WAL")
            # 0.4 added mode; an older sessions.db keeps its conversations.
            columns = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
            if "mode" not in columns:
                db.execute(
                    "ALTER TABLE sessions ADD COLUMN mode TEXT NOT NULL DEFAULT 'code'"
                )
            # 0.7 added the working directory and the todo list.
            if "workdir" not in columns:
                db.execute("ALTER TABLE sessions ADD COLUMN workdir TEXT NOT NULL DEFAULT ''")
            if "todos" not in columns:
                db.execute("ALTER TABLE sessions ADD COLUMN todos TEXT NOT NULL DEFAULT '[]'")
            # 0.7 also lets a session pin a model instead of following the router.
            if "model" not in columns:
                db.execute("ALTER TABLE sessions ADD COLUMN model TEXT NOT NULL DEFAULT ''")
            # 0.5 added the reasoning text, for the expander under a reply.
            message_columns = {
                row[1] for row in db.execute("PRAGMA table_info(messages)")
            }
            if "thinking" not in message_columns:
                db.execute(
                    "ALTER TABLE messages ADD COLUMN thinking TEXT NOT NULL DEFAULT ''"
                )
            # 0.6 added the work list, so a reopened turn can still say what it did.
            if "work" not in message_columns:
                db.execute(
                    "ALTER TABLE messages ADD COLUMN work TEXT NOT NULL DEFAULT '[]'"
                )

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # -- sessions -------------------------------------------------------

    def create(
        self, title: str = "", persona: str = "", mode: str = "code", workdir: str = ""
    ) -> dict:
        session_id = new_id()
        now = _now()
        with self._db() as db:
            db.execute(
                """INSERT INTO sessions
                       (id, title, persona, mode, created_at, updated_at, bumped_at, workdir)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, title.strip(), persona, mode.strip() or "code", now, now, _bump(), workdir),
            )
        return self.get(session_id) or {}

    def get(self, session_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if row is None:
                return None
            return {
                "id": row["id"],
                "title": row["title"],
                "persona": row["persona"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "turn_count": row["turn_count"],
                "digest": row["digest"],
                "mode": row["mode"],
                "summarised_at": row["summarised_at"],
                "workdir": row["workdir"],
                "todos": _loads_work(row["todos"]),
                "model": row["model"],
            }

    def list(self, limit: int = 200) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                """SELECT s.*,
                          (SELECT content FROM messages m
                            WHERE m.session_id = s.id
                            ORDER BY m.id DESC LIMIT 1) AS preview,
                          (SELECT COUNT(*) FROM messages m
                            WHERE m.session_id = s.id) AS message_count
                   FROM sessions s
                   ORDER BY s.bumped_at DESC, s.rowid DESC
                   LIMIT ?""",
                (int(limit),),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "title": row["title"] or "New session",
                "persona": row["persona"],
                "mode": row["mode"],
                "workdir": row["workdir"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "turn_count": row["turn_count"],
                "message_count": row["message_count"],
                "preview": (row["preview"] or "")[:120],
                "summarised": bool(row["summarised_at"]),
            }
            for row in rows
        ]

    def rename(self, session_id: str, title: str) -> bool:
        with self._db() as db:
            cursor = db.execute(
                "UPDATE sessions SET title=? WHERE id=?", (title.strip(), session_id)
            )
            return cursor.rowcount > 0

    def set_persona(self, session_id: str, persona: str) -> bool:
        with self._db() as db:
            cursor = db.execute(
                "UPDATE sessions SET persona=? WHERE id=?",
                (persona, session_id),
            )
            return cursor.rowcount > 0

    def set_mode(self, session_id: str, mode: str) -> bool:
        with self._db() as db:
            cursor = db.execute(
                "UPDATE sessions SET mode=? WHERE id=?", (mode, session_id)
            )
            return cursor.rowcount > 0

    def set_workdir(self, session_id: str, workdir: str) -> bool:
        with self._db() as db:
            cursor = db.execute(
                "UPDATE sessions SET workdir=? WHERE id=?", (workdir, session_id)
            )
            return cursor.rowcount > 0

    def set_model(self, session_id: str, model: str) -> bool:
        with self._db() as db:
            cursor = db.execute(
                "UPDATE sessions SET model=? WHERE id=?", (model, session_id)
            )
            return cursor.rowcount > 0

    def set_todos(self, session_id: str, todos: list[dict]) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE sessions SET todos=? WHERE id=?",
                (json.dumps(list(todos), ensure_ascii=False), session_id),
            )

    def user_turn_for(self, session_id: str, message_id: int) -> int | None:
        """The user message a message belongs to: itself, or the one before it."""
        with self._db() as db:
            row = db.execute(
                """SELECT id FROM messages
                    WHERE session_id=? AND role='user' AND id<=?
                    ORDER BY id DESC LIMIT 1""",
                (session_id, int(message_id)),
            ).fetchone()
        return row["id"] if row else None

    def set_digest(self, session_id: str, digest: str) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE sessions SET digest=? WHERE id=?", (digest, session_id)
            )

    def mark_summarised(self, session_id: str) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE sessions SET summarised_at=? WHERE id=?",
                (_now(), session_id),
            )

    def delete(self, session_id: str) -> bool:
        with self._db() as db:
            db.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            cursor = db.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            return cursor.rowcount > 0

    # -- messages -------------------------------------------------------

    def messages(self, session_id: str, limit: int = 500) -> list[dict]:
        """Oldest first. The tail is what the window needs."""
        with self._db() as db:
            rows = db.execute(
                """SELECT * FROM (
                       SELECT * FROM messages WHERE session_id=?
                       ORDER BY id DESC LIMIT ?
                   ) ORDER BY id""",
                (session_id, int(limit)),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "role": row["role"],
                "content": row["content"],
                "persona": row["persona"],
                "via": row["via"],
                "thinking": row["thinking"],
                "work": _loads_work(row["work"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        persona: str = "",
        via: str = "text",
        thinking: str = "",
        work: list[dict] | None = None,
    ) -> dict:
        now = _now()
        packed = json.dumps(list(work or []), ensure_ascii=False)
        with self._db() as db:
            cursor = db.execute(
                """INSERT INTO messages
                       (session_id, role, content, persona, via, thinking, work, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, role, content, persona, via, thinking, packed, now),
            )
            session = db.execute(
                "SELECT title, turn_count FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if session is None:
                raise KeyError(session_id)
            title = session["title"]
            turns = session["turn_count"]
            if role == "user" and not title:
                title = title_from(content)
            if role == "assistant":
                turns += 1
            db.execute(
                """UPDATE sessions
                      SET title=?, turn_count=?, updated_at=?, bumped_at=?
                    WHERE id=?""",
                (title, turns, now, _bump(), session_id),
            )
            return {
                "id": cursor.lastrowid,
                "role": role,
                "content": content,
                "persona": persona,
                "via": via,
                "thinking": thinking,
                "work": list(work or []),
                "created_at": now,
            }

    def delete_from(self, session_id: str, message_id: int) -> int:
        """Drop one message and everything after it. Returns rows deleted.

        Used by revert. The turn count is rebuilt from the replies that remain,
        so a reverted-feeling session does not keep bragging about turns that no
        longer exist.
        """
        with self._db() as db:
            cursor = db.execute(
                "DELETE FROM messages WHERE session_id=? AND id>=?",
                (session_id, int(message_id)),
            )
            deleted = cursor.rowcount
            if deleted:
                remaining = db.execute(
                    """SELECT COUNT(*) AS n FROM messages
                        WHERE session_id=? AND role='assistant'""",
                    (session_id,),
                ).fetchone()
                db.execute(
                    "UPDATE sessions SET turn_count=?, updated_at=?, bumped_at=? WHERE id=?",
                    (int(remaining["n"]), _now(), _bump(), session_id),
                )
            return deleted

    def last_user_text(self, session_id: str) -> str:
        """The newest user line, for a retry that rebuilds the prepared turn."""
        with self._db() as db:
            row = db.execute(
                """SELECT content FROM messages
                    WHERE session_id=? AND role='user'
                    ORDER BY id DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
        return row["content"] if row else ""

    def drop_last_assistant(self, session_id: str) -> bool:
        """Remove the newest reply so a retry replaces it instead of stacking."""
        with self._db() as db:
            row = db.execute(
                """SELECT id FROM messages
                    WHERE session_id=? AND role='assistant'
                    ORDER BY id DESC LIMIT 1""",
                (session_id,),
            ).fetchone()
            if row is None:
                return False
            db.execute("DELETE FROM messages WHERE id=?", (row["id"],))
            db.execute(
                """UPDATE sessions
                      SET turn_count = MAX(turn_count - 1, 0), updated_at=?, bumped_at=?
                    WHERE id=?""",
                (_now(), _bump(), session_id),
            )
            return True

    def stats(self) -> dict:
        with self._db() as db:
            sessions = db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            messages = db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        return {
            "sessions": sessions,
            "messages": messages,
            "path": str(self.path),
            "bytes": self.path.stat().st_size if self.path.exists() else 0,
        }
