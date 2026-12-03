"""Custom slash commands: a markdown file becomes `/name`.

A command is a prompt template you would otherwise retype. Hive looks in, later
directories winning on a name clash:

    <hive>/commands/*.md                   shipped with this install
    ~/.config/hive/commands/*.md           yours, everywhere
    <workdir>/.opencode/command/*.md       OpenCode's project commands
    <workdir>/.claude/commands/*.md        Claude Code's project commands
    <workdir>/.hive/commands/*.md          this project's own

Reading the OpenCode and Claude Code folders means a repo that already has
commands for those tools works here without copying anything.

A file can start with front matter:

    ---
    description: Review the uncommitted changes
    mode: code
    ---
    Review `git diff` in $ARGUMENTS ...

In the body, `$ARGUMENTS` is everything after the command name and `$1`..`$9`
are its words. `@path/to/file` (relative to the workdir) is replaced by that
file's contents, so a command can bring context with it.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path

MAX_INCLUDE_BYTES = 100_000
_FILE_REF = re.compile(r"(?<![\w`])@([\w./~-][\w./~-]*\.[\w]+)")

BUILTIN: dict[str, tuple[str, str]] = {
    "init": (
        "Create or update AGENTS.md for this project",
        "Analyse the project in the working directory and create or update "
        "AGENTS.md at its root. First look around: list the top level, read the "
        "README, the build or package files (pyproject.toml, package.json, "
        "Makefile, Cargo.toml and so on) and a few representative source files. "
        "Then write a concise AGENTS.md (about 20 to 40 lines) covering: what the "
        "project is, how to build, run, lint and test it (exact commands, "
        "including how to run a single test), the layout of the main "
        "directories, and the code style and conventions you actually observed. "
        "If AGENTS.md already exists, improve it rather than replacing good "
        "content. Do not invent commands you did not find evidence for. "
        "$ARGUMENTS",
    ),
    "review": (
        "Review uncommitted changes for bugs",
        "Review the uncommitted changes in the working directory. Run `git status` "
        "and `git diff` (and `git diff --staged`) with shell.run, read the "
        "surrounding code where needed, and report real problems only: bugs, "
        "missed edge cases, broken error handling, security issues. For each one "
        "give the file and line, what goes wrong, and a suggested fix. Do not "
        "change any files. $ARGUMENTS",
    ),
}


@dataclass(frozen=True)
class Command:
    name: str
    description: str
    template: str
    mode: str = ""
    source: str = "builtin"


def _front_matter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    meta: dict[str, str] = {}
    for line in text[3:end].splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip().lower()] = value.strip().strip('"').strip("'")
    body = text[end + 4 :].lstrip("\n")
    return meta, body


def command_dirs(root: Path, workdir: Path | None) -> list[Path]:
    dirs = [Path(root) / "commands", Path("~/.config/hive/commands").expanduser()]
    if workdir is not None:
        base = Path(workdir)
        dirs += [base / ".opencode" / "command", base / ".claude" / "commands", base / ".hive" / "commands"]
    return dirs


def load_commands(root: Path, workdir: Path | None = None) -> dict[str, Command]:
    found = {
        name: Command(name=name, description=desc, template=body)
        for name, (desc, body) in BUILTIN.items()
    }
    for directory in command_dirs(root, workdir):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            try:
                meta, body = _front_matter(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            name = path.stem.lower()
            if not re.fullmatch(r"[\w-]+", name) or not body.strip():
                continue
            found[name] = Command(
                name=name,
                description=meta.get("description", ""),
                template=body.strip(),
                mode=meta.get("mode", "") or meta.get("agent", ""),
                source=str(path),
            )
    return found


def _include(match: re.Match, workdir: Path | None) -> str:
    raw = match.group(1)
    path = Path(raw).expanduser()
    if not path.is_absolute() and workdir is not None:
        path = Path(workdir) / path
    try:
        if not path.is_file() or path.stat().st_size > MAX_INCLUDE_BYTES:
            return match.group(0)
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return match.group(0)
    return f'{match.group(0)}\n<file path="{path}">\n{text}\n</file>\n'


def expand(command: Command, arguments: str, workdir: Path | None = None) -> str:
    try:
        words = shlex.split(arguments)
    except ValueError:
        words = arguments.split()
    text = command.template
    for index in range(9, 0, -1):
        text = text.replace(f"${index}", words[index - 1] if index <= len(words) else "")
    text = text.replace("$ARGUMENTS", arguments.strip())
    text = _FILE_REF.sub(lambda m: _include(m, workdir), text)
    return text.strip()


def parse_invocation(text: str) -> tuple[str, str] | None:
    """`/name args` -> (name, args). None when the line is not a command."""
    stripped = text.strip()
    match = re.fullmatch(r"/([\w-]+)(?:\s+(.*))?", stripped, re.DOTALL)
    if not match:
        return None
    return match.group(1).lower(), (match.group(2) or "").strip()


__all__ = ["BUILTIN", "Command", "expand", "load_commands", "parse_invocation"]
