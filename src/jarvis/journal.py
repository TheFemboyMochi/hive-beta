"""The diary: one text file per day, one condensed file per week.

Memory (facts, episodes) is retrieval. This is chronology, and it is allowed to be
verbose: every folded digest and every session summary is appended to today's file
as a plain line. Storage is cheap, so nothing here is trimmed to fit a prompt.

At the end of a week the seven day files are condensed into one weekly file by one
model call. The dailies stay on disk. The weekly file is the smaller thing you read
a month later; the dailies are the receipt.

Line format, so a rebuild can re-read the files without a second format:

    2026-12-02T20:31:00+00:00 | session | The user asked about ...

No transcript is stored, only summaries. Audio and exact wording stay in RAM.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Iterator

KINDS = ("session", "fold", "note", "week")
MAX_DAY_CHARS = 4_000  # per day, when a week is being condensed
MAX_WEEK_CHARS = 24_000  # whole prompt for the condense call


def _now() -> datetime:
    return datetime.now(timezone.utc)


def entry_hash(day: str, kind: str, text: str) -> str:
    return hashlib.sha256(f"{day}\x00{kind}\x00{text}".encode("utf-8")).hexdigest()[:16]


def week_of(day: date) -> str:
    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def week_bounds(week_id: str) -> tuple[date, date]:
    year_text, week_text = week_id.split("-W")
    monday = date.fromisocalendar(int(year_text), int(week_text), 1)
    return monday, monday + timedelta(days=6)


def _one_line(text: str) -> str:
    return " ".join(text.split())


class Journal:
    def __init__(self, root: Path, enabled: bool = True):
        self.root = Path(root)
        self.enabled = enabled
        self.days = self.root / "days"
        self.weeks = self.root / "weeks"
        if self.enabled:
            self.days.mkdir(parents=True, exist_ok=True)
            self.weeks.mkdir(parents=True, exist_ok=True)

    # -- writing ---------------------------------------------------------

    def day_path(self, day: date) -> Path:
        return self.days / f"{day.isoformat()}.txt"

    def week_path(self, week_id: str) -> Path:
        return self.weeks / f"{week_id}.txt"

    def append(
        self,
        text: str,
        kind: str = "note",
        when: datetime | None = None,
    ) -> tuple[str, str, str] | None:
        """Append one line to today's file. Returns (day, kind, text) or None.

        `kind` is a shape hint for the reader, not a security boundary. Empty text
        is a no-op so a failed summary can never write a blank line.
        """
        if not self.enabled:
            return None
        clean = _one_line(text)
        if not clean:
            return None
        stamp = when or _now()
        day = stamp.date().isoformat()
        path = self.day_path(stamp.date())
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp.isoformat(timespec='seconds')} | {kind} | {clean}\n")
        return day, kind, clean

    # -- reading ---------------------------------------------------------

    def read_day(self, day: date) -> str:
        path = self.day_path(day)
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def iter_entries(self) -> Iterator[tuple[str, str, str, str]]:
        """(day, when, kind, text) for every line in every day file, oldest first."""
        if not self.enabled:
            return
        for path in sorted(self.days.glob("*.txt")):
            day = path.stem
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                parts = line.split(" | ", 2)
                if len(parts) != 3:
                    continue
                when, kind, text = parts
                if text.strip():
                    yield day, when, kind, text.strip()

    def days_on_disk(self) -> list[date]:
        found: list[date] = []
        for path in sorted(self.days.glob("*.txt")):
            try:
                found.append(date.fromisoformat(path.stem))
            except ValueError:
                continue
        return found

    def stats(self) -> dict:
        days = self.days_on_disk()
        entries = sum(1 for _ in self.iter_entries())
        return {
            "path": str(self.root),
            "days": len(days),
            "entries": entries,
            "weeks": len(list(self.weeks.glob("*.txt"))) if self.enabled else 0,
            "bytes": sum(path.stat().st_size for path in self.days.glob("*.txt")),
        }

    # -- weekly condensation ---------------------------------------------

    def complete_weeks(self, today: date | None = None) -> list[str]:
        """Weeks whose days are all in the past and that have no digest yet."""
        if not self.enabled:
            return []
        today = today or _now().date()
        seen: dict[str, bool] = {}
        for day in self.days_on_disk():
            week_id = week_of(day)
            _, sunday = week_bounds(week_id)
            seen[week_id] = sunday < today
        return [
            week_id
            for week_id, finished in sorted(seen.items())
            if finished and not self.week_path(week_id).exists()
        ]

    def week_source(self, week_id: str) -> str:
        """The seven days, each capped, so a loud week cannot blow the context."""
        monday, sunday = week_bounds(week_id)
        chunks: list[str] = []
        total = 0
        for offset in range(7):
            day = monday + timedelta(days=offset)
            text = self.read_day(day).strip()
            if not text:
                continue
            if len(text) > MAX_DAY_CHARS:
                text = text[:MAX_DAY_CHARS].rstrip() + "\n[... rest in the day file]"
            room = MAX_WEEK_CHARS - total
            if room <= 0:
                chunks.append(f"## {day.isoformat()}\n[... omitted, read the day file]")
                continue
            text = text[:room]
            chunks.append(f"## {day.isoformat()}\n{text}")
            total += len(text)
        return "\n\n".join(chunks)

    def roll_week(
        self,
        week_id: str,
        summarise: Callable[[str], str],
    ) -> Path | None:
        """Condense one finished week into `weeks/<week>.txt`. Best effort."""
        if not self.enabled or self.week_path(week_id).exists():
            return None
        source = self.week_source(week_id)
        if not source:
            return None
        try:
            digest = summarise(source)
        except Exception:
            return None
        clean = (digest or "").strip()
        if not clean:
            return None
        monday, sunday = week_bounds(week_id)
        header = f"# {week_id} ({monday.isoformat()} to {sunday.isoformat()})\n\n"
        self.weeks.mkdir(parents=True, exist_ok=True)
        path = self.week_path(week_id)
        path.write_text(header + clean.rstrip() + "\n", encoding="utf-8")
        return path

    def iter_weeks(self) -> Iterable[tuple[str, str]]:
        if not self.enabled:
            return []
        return [
            (path.stem, path.read_text(encoding="utf-8"))
            for path in sorted(self.weeks.glob("*.txt"))
        ]

    def wipe(self) -> int:
        """Delete every day and week file. Only called behind a typed confirmation."""
        if not self.enabled:
            return 0
        removed = 0
        for folder in (self.days, self.weeks):
            for path in folder.glob("*.txt"):
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    continue
        return removed
