"""Where a session works, and what the project says about itself.

OpenCode starts in a directory and treats it as the project. Hive started in the
home directory and treated everything as one big folder, so "run the tests" had
no obvious place to run. A `Workspace` is that place for one session: relative
paths resolve against it, shell commands start in it, and its instruction files
(AGENTS.md, CLAUDE.md) join the system prompt.

It also carries the per-turn state the tools need but the registry should not
own: which turn is running (so the change tracker can file a snapshot under it)
and the session's todo list.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# Checked per directory, first hit wins, so a repo with both files is read once.
INSTRUCTION_NAMES = ("AGENTS.md", "CLAUDE.md", "HIVE.md")
# Only Hive's own global file. Another tool's global file (OpenCode's
# ~/.config/opencode/AGENTS.md) is often a whole persona of its own, and
# reading it silently stacked that persona on top of Hive's. Settings, Import
# copies it here when someone really wants it.
GLOBAL_INSTRUCTIONS = (Path("~/.config/hive/AGENTS.md"),)
MAX_INSTRUCTION_CHARS = 16_000


def find_instructions(workdir: Path, stop: Path | None = None) -> list[Path]:
    """Instruction files from the global one down to `workdir`, outermost first.

    Walks up from `workdir` until `stop` (the home directory by default) so a
    monorepo's root rules and a package's own rules both apply, the nearer file
    last so it wins on conflicts.
    """
    found: list[Path] = []
    for candidate in GLOBAL_INSTRUCTIONS:
        path = candidate.expanduser()
        if path.is_file():
            found.append(path)
            break
    try:
        here = Path(workdir).expanduser().resolve()
    except OSError:
        return found
    limit = (stop or Path.home()).expanduser().resolve()
    chain: list[Path] = []
    for directory in (here, *here.parents):
        for name in INSTRUCTION_NAMES:
            path = directory / name
            if path.is_file():
                chain.append(path)
                break
        if directory == limit or directory == directory.parent:
            break
    found.extend(reversed(chain))
    # A global file that is also the project file must not be read twice.
    unique: list[Path] = []
    for path in found:
        if path.resolve() not in {item.resolve() for item in unique}:
            unique.append(path)
    return unique


def instructions_block(workdir: Path, stop: Path | None = None) -> str:
    """The prompt section built from instruction files, capped in size."""
    parts: list[str] = []
    used = 0
    for path in find_instructions(workdir, stop):
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue
        room = MAX_INSTRUCTION_CHARS - used
        if room <= 200:
            break
        if len(text) > room:
            text = text[:room] + "\n... [truncated]"
        used += len(text)
        parts.append(f'<instructions file="{path}">\n{text}\n</instructions>')
    if not parts:
        return ""
    return (
        "Project instructions. Follow them for work in this project; they "
        "override your defaults where they conflict.\n" + "\n".join(parts)
    )


TODO_STATES = ("pending", "in_progress", "done", "cancelled")


@dataclass
class Workspace:
    """Mutable per-session context shared by the tools."""

    workdir: Path = field(default_factory=Path.home)
    session_id: str = ""
    turn: int | None = None  # the user message id the current changes belong to
    tracker: object | None = None  # snapshots.ChangeTracker
    todos: list[dict] = field(default_factory=list)
    on_todos: Callable[[list[dict]], None] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def before_write(self, path: Path) -> None:
        """Called by every file tool right before it changes `path`."""
        if self.tracker is None or self.turn is None:
            return
        self.tracker.record(self.session_id, self.turn, Path(path))

    def set_todos(self, todos: list[dict]) -> list[dict]:
        with self.lock:
            self.todos = [dict(item) for item in todos]
            snapshot = list(self.todos)
        if self.on_todos is not None:
            try:
                self.on_todos(snapshot)
            except Exception:
                pass
        return snapshot

    def todo_block(self) -> str:
        """Open todos for the prompt, so they survive history compaction."""
        with self.lock:
            open_items = [t for t in self.todos if t.get("status") in {"pending", "in_progress"}]
        if not open_items:
            return ""
        lines = [f"- [{t.get('status')}] {t.get('content')}" for t in open_items]
        return "Your todo list for this task (update it with todo.write):\n" + "\n".join(lines)


__all__ = [
    "INSTRUCTION_NAMES",
    "TODO_STATES",
    "Workspace",
    "find_instructions",
    "instructions_block",
]
