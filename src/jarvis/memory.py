"""Long-term memory: facts with dates, and episodes, in one SQLite file.

The working conversation stays in the context window. This is the part that
survives a restart: subject/predicate/object facts about the user, projects and
people, plus one row per session.

Two rules keep it honest:

1. Facts are never edited in place. A correction closes the old row with
   `valid_to` and points it at the replacement, so "where did I live before" is
   still answerable.
2. Retrieval is budgeted. The prompt gets a few ranked rows, not the database.

No embeddings yet. The GPU is busy and a local embedding server is a separate
process; FTS5 plus pinned facts covers personal scale first. Every call goes
through `MemoryStore`, so swapping in vectors later does not touch the loop.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

PREDICATES = (
    "name",
    "likes",
    "dislikes",
    "prefers",
    "uses",
    "works_on",
    "lives_in",
    "owns",
    "wants",
    "needs",
    "is",
    "has",
    "allergic_to",
    "birthday",
    "timezone",
    "speaks",
    "studies",
    "plays",
    "builds",
    "knows",
)
# These can hold several true objects at once; everything else is single-valued.
MULTI = frozenset(
    {
        "likes",
        "dislikes",
        "uses",
        "works_on",
        "owns",
        "wants",
        "needs",
        "has",
        "allergic_to",
        "speaks",
        "studies",
        "plays",
        "builds",
        "knows",
    }
)
# Small profile block that is always worth its tokens.
PINNED = ("name", "timezone", "birthday")

# A fact is `active` once it is true, `proposed` while it waits for a yes.
ACTIVE = "active"
PROPOSED = "proposed"
STATUSES = (ACTIVE, PROPOSED)

STOPWORDS = frozenset(
    """a an and are as at be but by can do does for from get got had has have
    how i if in into is it its just like me my no not of on or our out she so
    that the their them then there these they this to too us was we were what
    when where which who why will with you your""".split()
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY,
    subject TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    sensitivity TEXT NOT NULL DEFAULT 'personal',
    status TEXT NOT NULL DEFAULT 'active',
    source_episode INTEGER,
    source_quote TEXT,
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    superseded_by INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS facts_open ON facts(subject, predicate)
    WHERE valid_to IS NULL;

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    session_id TEXT NOT NULL,
    summary TEXT NOT NULL,
    topics TEXT,
    salience REAL NOT NULL DEFAULT 0.5,
    sensitivity TEXT NOT NULL DEFAULT 'personal'
);

CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(subject, predicate, object);
CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(summary, topics);

CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    source_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS journal_day ON journal(day);
CREATE VIRTUAL TABLE IF NOT EXISTS journal_fts USING fts5(text);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tokens(text: str) -> int:
    """Cheap estimate. Good enough for a hard prompt budget."""
    return max(1, len(text) // 4)


def normalise_subject(value: str) -> str:
    cleaned = re.sub(r"\s+", "_", value.strip().lower())
    return cleaned or "user"


@dataclass(frozen=True)
class Fact:
    id: int
    subject: str
    predicate: str
    object: str
    confidence: float
    source_quote: str
    valid_from: str
    valid_to: str | None = None
    superseded_by: int | None = None
    status: str = ACTIVE

    def line(self) -> str:
        return f"- {self.subject} {self.predicate.replace('_', ' ')} {self.object}"

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "subject": self.subject,
            "predicate": self.predicate,
            "object": self.object,
            "confidence": self.confidence,
            "quote": self.source_quote,
            "status": self.status,
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "superseded_by": self.superseded_by,
        }


@dataclass(frozen=True)
class Episode:
    id: int
    started_at: str
    ended_at: str | None
    session_id: str
    summary: str
    topics: tuple[str, ...]
    salience: float


class MemoryError(Exception):
    """A fact that cannot be stored as asked."""


def _row_to_fact(row: sqlite3.Row) -> Fact:
    return Fact(
        id=row["id"],
        subject=row["subject"],
        predicate=row["predicate"],
        object=row["object"],
        confidence=row["confidence"],
        source_quote=row["source_quote"] or "",
        valid_from=row["valid_from"],
        valid_to=row["valid_to"],
        superseded_by=row["superseded_by"],
        status=row["status"],
    )


def query_terms(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]{3,}", text.lower())
    return [word for word in words if word not in STOPWORDS]


class MemoryStore:
    def __init__(self, path: Path, budget_tokens: int = 2500):
        self.path = Path(path)
        self.budget = int(budget_tokens)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(_SCHEMA)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema', '1')"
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

    # -- facts ----------------------------------------------------------

    def remember(
        self,
        subject: str,
        predicate: str,
        object: str,
        confidence: float = 1.0,
        quote: str = "",
        source_episode: int | None = None,
        status: str = ACTIVE,
    ) -> tuple[Fact, int]:
        """Store a fact. Returns the row and how many older rows it closed.

        `status="proposed"` keeps the row out of retrieval until `confirm()`.
        A proposal never supersedes an active fact: it sits beside it and waits.
        """
        status = status.strip().lower()
        if status not in STATUSES:
            raise MemoryError(f"status must be one of: {', '.join(STATUSES)}")
        predicate = re.sub(r"\s+", "_", predicate.strip().lower())
        if predicate not in PREDICATES:
            raise MemoryError(
                f"{predicate!r} is not a known predicate. Use one of: {', '.join(PREDICATES)}"
            )
        subject = normalise_subject(subject)
        object = object.strip()
        if not object:
            raise MemoryError("object cannot be empty")
        confidence = min(max(float(confidence), 0.0), 1.0)
        now = _now()

        with self._db() as db:
            open_rows = db.execute(
                "SELECT * FROM facts WHERE subject=? AND predicate=? AND valid_to IS NULL",
                (subject, predicate),
            ).fetchall()
            for row in open_rows:
                if row["object"].strip().lower() == object.lower():
                    return _row_to_fact(row), 0

            cursor = db.execute(
                """INSERT INTO facts
                   (subject, predicate, object, confidence, source_episode, source_quote,
                    status, valid_from, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    subject,
                    predicate,
                    object,
                    confidence,
                    source_episode,
                    quote,
                    status,
                    now,
                    now,
                ),
            )
            new_id = int(cursor.lastrowid)
            db.execute(
                "INSERT INTO facts_fts(rowid, subject, predicate, object) VALUES (?, ?, ?, ?)",
                (new_id, subject, predicate, object),
            )

            closed = 0
            if status == ACTIVE and predicate not in MULTI and open_rows:
                for row in open_rows:
                    if row["status"] != ACTIVE:
                        continue
                    db.execute(
                        "UPDATE facts SET valid_to=?, superseded_by=? WHERE id=?",
                        (now, new_id, row["id"]),
                    )
                    closed += 1
            row = db.execute("SELECT * FROM facts WHERE id=?", (new_id,)).fetchone()
            return _row_to_fact(row), closed

    def forget(
        self,
        subject: str | None = None,
        predicate: str | None = None,
        object: str | None = None,
    ) -> int:
        clauses = ["valid_to IS NULL"]
        values: list[str] = []
        if subject:
            clauses.append("subject=?")
            values.append(normalise_subject(subject))
        if predicate:
            clauses.append("predicate=?")
            values.append(predicate.strip().lower())
        if object:
            clauses.append("lower(object)=lower(?)")
            values.append(object.strip())
        sql = f"UPDATE facts SET valid_to=? WHERE {' AND '.join(clauses)}"
        with self._db() as db:
            cursor = db.execute(sql, (_now(), *values))
            return cursor.rowcount

    def open_facts(
        self,
        subject: str | None = None,
        limit: int = 0,
        status: str | None = ACTIVE,
    ) -> list[Fact]:
        sql = "SELECT * FROM facts WHERE valid_to IS NULL"
        values: list[object] = []
        if status:
            sql += " AND status=?"
            values.append(status)
        if subject:
            sql += " AND subject=?"
            values.append(normalise_subject(subject))
        sql += " ORDER BY subject, predicate, id"
        if limit:
            sql += " LIMIT ?"
            values.append(int(limit))
        with self._db() as db:
            return [_row_to_fact(row) for row in db.execute(sql, values)]

    def search(
        self,
        query: str,
        limit: int = 8,
        subject: str | None = None,
        status: str | None = ACTIVE,
    ) -> list[Fact]:
        terms = query_terms(query)
        if not terms:
            return []
        match = " OR ".join(f'"{term}"' for term in terms)
        sql = """SELECT f.* FROM facts_fts
                 JOIN facts f ON f.id = facts_fts.rowid
                 WHERE facts_fts MATCH ? AND f.valid_to IS NULL"""
        values: list[object] = [match]
        if status:
            sql += " AND f.status=?"
            values.append(status)
        if subject:
            sql += " AND f.subject=?"
            values.append(normalise_subject(subject))
        sql += " ORDER BY facts_fts.rank LIMIT ?"
        values.append(int(limit))
        with self._db() as db:
            try:
                rows = db.execute(sql, values).fetchall()
            except sqlite3.OperationalError:
                return []
        return [_row_to_fact(row) for row in rows]

    def recent_facts(self, limit: int = 8, status: str | None = ACTIVE) -> list[Fact]:
        sql = "SELECT * FROM facts WHERE valid_to IS NULL"
        values: list[object] = []
        if status:
            sql += " AND status=?"
            values.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        values.append(int(limit))
        with self._db() as db:
            rows = db.execute(sql, values).fetchall()
        return [_row_to_fact(row) for row in rows]

    def proposed_facts(self, limit: int = 20) -> list[Fact]:
        return self.recent_facts(limit=limit, status=PROPOSED)

    def confirm(self, fact_id: int) -> tuple[Fact, int] | None:
        """Promote a proposed fact. Returns the row and how many it superseded."""
        fact = self.by_id(fact_id)
        if fact is None or fact.status != PROPOSED or fact.valid_to is not None:
            return None
        now = _now()
        closed = 0
        with self._db() as db:
            if fact.predicate not in MULTI:
                rivals = db.execute(
                    "SELECT id FROM facts WHERE subject=? AND predicate=? AND status=? "
                    "AND valid_to IS NULL AND id<>?",
                    (fact.subject, fact.predicate, ACTIVE, fact.id),
                ).fetchall()
                for rival in rivals:
                    db.execute(
                        "UPDATE facts SET valid_to=?, superseded_by=? WHERE id=?",
                        (now, fact.id, rival["id"]),
                    )
                    closed += 1
            db.execute("UPDATE facts SET status=? WHERE id=?", (ACTIVE, fact.id))
            row = db.execute("SELECT * FROM facts WHERE id=?", (fact.id,)).fetchone()
        return _row_to_fact(row), closed

    def by_id(self, fact_id: int) -> Fact | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM facts WHERE id=?", (fact_id,)).fetchone()
        return _row_to_fact(row) if row else None

    # -- episodes -------------------------------------------------------

    def add_episode(
        self,
        session_id: str,
        summary: str,
        topics: tuple[str, ...] = (),
        started_at: str | None = None,
        ended_at: str | None = None,
        salience: float = 0.5,
    ) -> int:
        summary = summary.strip()
        if not summary:
            raise MemoryError("episode summary cannot be empty")
        topics_json = json.dumps(list(topics))
        with self._db() as db:
            cursor = db.execute(
                """INSERT INTO episodes
                   (started_at, ended_at, session_id, summary, topics, salience)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    started_at or _now(),
                    ended_at or _now(),
                    session_id,
                    summary,
                    topics_json,
                    float(salience),
                ),
            )
            episode_id = int(cursor.lastrowid)
            db.execute(
                "INSERT INTO episodes_fts(rowid, summary, topics) VALUES (?, ?, ?)",
                (episode_id, summary, " ".join(topics)),
            )
            return episode_id

    def recent_episodes(self, limit: int = 5) -> list[Episode]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM episodes ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._episode(row) for row in rows]

    def search_episodes(self, query: str, limit: int = 3) -> list[Episode]:
        terms = query_terms(query)
        if not terms:
            return []
        match = " OR ".join(f'"{term}"' for term in terms)
        with self._db() as db:
            try:
                rows = db.execute(
                    """SELECT e.* FROM episodes_fts
                       JOIN episodes e ON e.id = episodes_fts.rowid
                       WHERE episodes_fts MATCH ?
                       ORDER BY episodes_fts.rank LIMIT ?""",
                    (match, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        return [self._episode(row) for row in rows]

    @staticmethod
    def _episode(row: sqlite3.Row) -> Episode:
        try:
            topics = tuple(json.loads(row["topics"] or "[]"))
        except json.JSONDecodeError:
            topics = ()
        return Episode(
            id=row["id"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            session_id=row["session_id"],
            summary=row["summary"],
            topics=topics,
            salience=row["salience"],
        )

    # -- journal --------------------------------------------------------

    def add_journal(
        self,
        day: str,
        kind: str,
        text: str,
        when: str = "",
        source_hash: str = "",
    ) -> bool:
        """Index one diary line. Duplicate content is ignored, not stacked."""
        clean = " ".join(text.split())
        if not clean:
            return False
        digest = source_hash or hashlib.sha256(
            f"{day}\x00{kind}\x00{clean}".encode("utf-8")
        ).hexdigest()[:16]
        with self._db() as db:
            try:
                cursor = db.execute(
                    """INSERT INTO journal (day, kind, text, source_hash, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (day, kind, clean, digest, when or _now()),
                )
            except sqlite3.IntegrityError:
                return False
            db.execute(
                "INSERT INTO journal_fts(rowid, text) VALUES (?, ?)",
                (int(cursor.lastrowid), clean),
            )
            return True

    def search_journal(self, query: str, limit: int = 3) -> list[dict]:
        terms = query_terms(query)
        if not terms:
            return []
        match = " OR ".join(f'"{term}"' for term in terms)
        with self._db() as db:
            try:
                rows = db.execute(
                    """SELECT j.* FROM journal_fts
                       JOIN journal j ON j.id = journal_fts.rowid
                       WHERE journal_fts MATCH ?
                       ORDER BY journal_fts.rank, j.id DESC LIMIT ?""",
                    (match, int(limit)),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        return [self._journal(row) for row in rows]

    def recent_journal(self, limit: int = 3, days: int = 7) -> list[dict]:
        """The newest diary lines, optionally only from the last few days."""
        sql = "SELECT * FROM journal"
        values: list[object] = []
        if days > 0:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
            sql += " WHERE day >= ?"
            values.append(cutoff)
        sql += " ORDER BY id DESC LIMIT ?"
        values.append(int(limit))
        with self._db() as db:
            rows = db.execute(sql, values).fetchall()
            if not rows and days > 0:
                rows = db.execute(
                    "SELECT * FROM journal ORDER BY id DESC LIMIT ?", (int(limit),)
                ).fetchall()
        return [self._journal(row) for row in rows]

    def journal_entries_list(self) -> list[dict]:
        """Every diary line, oldest first, for export."""
        with self._db() as db:
            rows = db.execute("SELECT * FROM journal ORDER BY id").fetchall()
        return [self._journal(row) for row in rows]

    def journal_days(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(DISTINCT day) FROM journal").fetchone()[0]

    def journal_entries(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM journal").fetchone()[0]

    @staticmethod
    def _journal(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "day": row["day"],
            "kind": row["kind"],
            "text": row["text"],
            "created_at": row["created_at"],
        }

    # -- retrieval ------------------------------------------------------

    def context(self, query: str = "", budget: int | None = None) -> str:
        """A prompt block with the facts that matter to this turn.

        Pinned profile facts come first, then FTS hits, then matching episodes.
        The last item is dropped first when the budget runs out.
        """
        budget = budget or self.budget
        terms = query_terms(query)
        facts: list[Fact] = []
        seen: set[int] = set()
        for predicate in PINNED:
            for fact in self.open_facts():
                if fact.predicate == predicate and fact.id not in seen:
                    facts.append(fact)
                    seen.add(fact.id)
        # A query made only of stopwords ("what do I like") has nothing to match
        # on, so fall back to the newest facts instead of saying nothing.
        hits = self.search(query, limit=8) if terms else self.recent_facts(limit=8)
        for fact in hits:
            if fact.id not in seen:
                facts.append(fact)
                seen.add(fact.id)
        episodes = self.search_episodes(query, limit=3) if terms else []
        journal = (
            self.search_journal(query, limit=3)
            if terms
            else self.recent_journal(limit=2)
        )

        fact_lines: list[str] = []
        for fact in facts:
            line = fact.line()
            if fact.source_quote:
                quote = fact.source_quote.strip().replace("\n", " ")[:80]
                line += f'  (they said "{quote}")'
            fact_lines.append(line)
        episode_lines = [
            f"- {episode.started_at[:10]}: {episode.summary.strip()[:200]}"
            for episode in episodes
        ]
        journal_lines = [
            f"- {entry['day']} ({entry['kind']}): {entry['text'][:280]}"
            for entry in journal
        ]

        sections: list[tuple[str, list[str]]] = []
        if fact_lines:
            sections.append(("Facts you already know (from memory, not guesses):", fact_lines))
        if journal_lines:
            sections.append(("From the diary (what actually happened):", journal_lines))
        if episode_lines:
            sections.append(("Earlier sessions:", episode_lines))

        # Sections are atomic: a header never survives without at least one item,
        # and an item is only kept if it fits the remaining budget whole.
        kept: list[str] = []
        used = 0
        for header, items in sections:
            room = budget - used - _tokens(header)
            if room <= 0:
                break
            taken: list[str] = []
            for line in items:
                cost = _tokens(line)
                if cost > room:
                    break
                taken.append(line)
                room -= cost
            if not taken:
                break
            kept.append(header)
            kept.extend(taken)
            used = budget - room
        return "\n".join(kept)

    # -- housekeeping ---------------------------------------------------

    def stats(self) -> dict:
        with self._db() as db:
            facts = db.execute(
                "SELECT COUNT(*) FROM facts WHERE valid_to IS NULL"
            ).fetchone()[0]
            proposed = db.execute(
                "SELECT COUNT(*) FROM facts WHERE valid_to IS NULL AND status=?",
                (PROPOSED,),
            ).fetchone()[0]
            closed = db.execute(
                "SELECT COUNT(*) FROM facts WHERE valid_to IS NOT NULL"
            ).fetchone()[0]
            episodes = db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
            journal = db.execute("SELECT COUNT(*) FROM journal").fetchone()[0]
            journal_days = db.execute(
                "SELECT COUNT(DISTINCT day) FROM journal"
            ).fetchone()[0]
        return {
            "open_facts": facts,
            "proposed_facts": proposed,
            "closed_facts": closed,
            "episodes": episodes,
            "journal_entries": journal,
            "journal_days": journal_days,
            "path": str(self.path),
            "bytes": self.path.stat().st_size if self.path.exists() else 0,
        }

    def purge_episodes(self, days: int = 90) -> int:
        """Episode retention. Facts last until deleted, sessions do not."""
        if days <= 0:
            return 0
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=days)
        ).isoformat(timespec="seconds")
        with self._db() as db:
            ids = [
                row["id"]
                for row in db.execute(
                    "SELECT id FROM episodes WHERE started_at < ?", (cutoff,)
                ).fetchall()
            ]
            for episode_id in ids:
                db.execute("DELETE FROM episodes WHERE id=?", (episode_id,))
                db.execute("DELETE FROM episodes_fts WHERE rowid=?", (episode_id,))
        return len(ids)

    def export(self, path: Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "exported_at": _now(),
            "facts": [fact.as_dict() for fact in self.open_facts(status=None)],
            "episodes": [
                {
                    "id": episode.id,
                    "started_at": episode.started_at,
                    "ended_at": episode.ended_at,
                    "session_id": episode.session_id,
                    "summary": episode.summary,
                    "topics": list(episode.topics),
                }
                for episode in self.recent_episodes(limit=10_000)
            ],
            "journal": self.journal_entries_list(),
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def wipe(self) -> None:
        with self._db() as db:
            db.execute("DELETE FROM facts")
            db.execute("DELETE FROM facts_fts")
            db.execute("DELETE FROM episodes")
            db.execute("DELETE FROM episodes_fts")
            db.execute("DELETE FROM journal")
            db.execute("DELETE FROM journal_fts")
