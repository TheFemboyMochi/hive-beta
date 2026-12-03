"""File and shell skills, confined to roots the user owns.

A chat assistant that cannot read the file you just pointed at is useless for
actual work. These tools close that gap without handing the model the
whole disk: every path resolves inside one of `roots`, obvious secret files are
refused, reads are capped, and every mutation goes through the permission gate.

`file.read`, `file.list`, `file.glob` and `file.search` are read risk.
`file.write`, `file.replace` and `file.multi_edit` are writes. `shell.run` is
destructive because a command can do anything a write can and more.

When a `Workspace` is attached, relative paths resolve against the session's
working directory instead of home, every write is snapshotted first (so revert
can undo it), and the written file is checked by `Diagnostics` so a syntax
error comes back in the same round.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from ..snapshots import SnapshotError
from .registry import Skill, SkillResult

MAX_READ_BYTES = 512_000
MAX_WRITE_BYTES = 512_000
MAX_OUTPUT_CHARS = 12_000
MAX_LINES = 1200
MAX_LIST = 400
MAX_MATCHES = 60

SENSITIVE_DIRS = {
    ".ssh",
    ".gnupg",
    ".aws",
    ".password-store",
    ".local/share/keyrings",
    ".config/gh",
}
SENSITIVE_NAMES = {
    ".env",
    "credentials",
    "cookies",
    "cookies.sqlite",
    "login data",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".kdbx", ".keystore"}

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    "dist",
    "build",
    "target",
}


class FileToolError(ValueError):
    pass


def _roots(paths) -> list[Path]:
    raw = list(paths or [Path.home()])
    return [Path(item).expanduser().resolve() for item in raw]


def _sensitive(path: Path) -> bool:
    parts = path.parts
    for blocked in SENSITIVE_DIRS:
        needle = Path(blocked).parts
        if any(parts[i : i + len(needle)] == needle for i in range(len(parts))):
            return True
    lowered = path.name.lower()
    if lowered in SENSITIVE_NAMES or lowered.startswith(".env."):
        return True
    if path.suffix.lower() in SENSITIVE_SUFFIXES:
        return True
    return False


class _Context:
    """What the builders share: the boundary, the workspace and the checker."""

    def __init__(self, roots: list[Path], workspace=None, diagnostics=None):
        self.roots = roots
        self.workspace = workspace
        self.diagnostics = diagnostics

    def base(self) -> Path:
        """Where a relative path starts: the session workdir when it is allowed."""
        if self.workspace is not None:
            try:
                workdir = Path(self.workspace.workdir).expanduser().resolve()
            except OSError:
                workdir = None
            if workdir is not None and any(
                workdir == root or root in workdir.parents for root in self.roots
            ):
                return workdir
        return self.roots[0]

    def resolve(self, raw: str, must_exist: bool = False) -> Path:
        return _resolve(raw, self.roots, must_exist, self.base())

    def short(self, path: Path) -> str:
        base = self.base()
        if path == base or base in path.parents:
            rel = path.relative_to(base)
            return str(rel) if str(rel) != "." else "."
        return _short(path, self.roots)

    def before_write(self, path: Path) -> None:
        if self.workspace is not None:
            try:
                self.workspace.before_write(path)
            except SnapshotError as exc:
                raise FileToolError(str(exc)) from exc
            except OSError as exc:
                raise FileToolError(f"could not snapshot {path.name}: {exc}") from exc

    def after_write(self, path: Path, result: SkillResult) -> SkillResult:
        """Append diagnostics to a successful write, so the model sees them now."""
        if self.diagnostics is None or not result.ok:
            return result
        report = self.diagnostics.check(path)
        if isinstance(result.data, dict):
            result.data["diagnostics"] = report
        if report:
            result.summary += (
                f"\nDiagnostics for {path.name} (fix these before you finish):\n{report}"
            )
        else:
            result.summary += "\nNo problems reported."
        return result


def _resolve(
    raw: str, roots: list[Path], must_exist: bool = False, base: Path | None = None
) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise FileToolError("a path is required")
    candidate = Path(os.path.expanduser(text))
    if not candidate.is_absolute():
        candidate = (base or roots[0]) / candidate
    try:
        path = candidate.resolve()
    except OSError as exc:
        raise FileToolError(f"cannot resolve {text}: {exc}") from exc
    if not any(path == root or root in path.parents for root in roots):
        raise FileToolError(f"{path} is outside the workspace roots")
    if _sensitive(path):
        raise FileToolError(f"{path.name} looks like a secret and is not opened")
    if must_exist and not path.exists():
        raise FileToolError(f"{path} does not exist")
    return path


def _short(path: Path, roots: list[Path]) -> str:
    for root in roots:
        if path == root or root in path.parents:
            rel = path.relative_to(root)
            return str(rel) if str(rel) != "." else "."
    return str(path)


def _human(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _fail(exc: Exception) -> SkillResult:
    return SkillResult(
        ok=False,
        summary=str(exc),
        error={"code": "file_error", "message": str(exc)},
    )


def _numbered(lines: list[str], start: int) -> str:
    width = len(str(start + len(lines) - 1))
    return "\n".join(f"{start + index:>{width}} | {line}" for index, line in enumerate(lines))


def _read(path: Path) -> str:
    raw = path.read_bytes()
    if len(raw) > MAX_READ_BYTES:
        raise FileToolError(
            f"{path.name} is {_human(len(raw))}; the read limit is {_human(MAX_READ_BYTES)}"
        )
    if b"\x00" in raw[:8192]:
        raise FileToolError(f"{path.name} is binary")
    return raw.decode("utf-8", errors="replace")


def _build_read(ctx: _Context) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        try:
            path = ctx.resolve(str(args.get("path") or ""), must_exist=True)
            if path.is_dir():
                raise FileToolError(f"{path} is a directory; use file.list")
            body = _read(path)
            lines = body.splitlines()
            total = len(lines)
            try:
                start = max(1, int(args.get("start_line", 1)))
                count = min(MAX_LINES, max(1, int(args.get("lines", 240))))
            except (TypeError, ValueError):
                raise FileToolError("start_line and lines must be integers")
            if total == 0:
                return SkillResult(ok=True, summary=f"{ctx.short(path)} is empty.", data={"path": str(path), "lines": 0})
            if start > total:
                raise FileToolError(f"start_line {start} is past the end ({total} lines)")
            end = min(total, start - 1 + count)
            chunk = lines[start - 1 : end]
            shown = _numbered(chunk, start)
            summary = f"{ctx.short(path)}: lines {start}-{end} of {total}\n{shown}"
            if end < total:
                summary += f"\n... {total - end} more lines, call file.read with start_line={end + 1}"
            return SkillResult(
                ok=True,
                summary=summary,
                data={
                    "path": str(path),
                    "start_line": start,
                    "end_line": end,
                    "total_lines": total,
                    "truncated": end < total,
                },
            )
        except (FileToolError, OSError) as exc:
            return _fail(exc)

    return Skill(
        name="file.read",
        description=(
            "Read a text file from the user's machine. Always call this before "
            "editing or summarising a file the user named. Returns numbered lines. Use "
            "start_line/lines to page through a long file. Secrets such as .env and "
            "private keys are refused."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path, or relative to the working directory."},
                "start_line": {"type": "integer", "description": "First line, 1 based. Default 1."},
                "lines": {"type": "integer", "description": "How many lines, default 240, max 1200."},
            },
            "required": ["path"],
        },
        risk="read",
        handler=handler,
    )


def _build_list(ctx: _Context) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        try:
            path = ctx.resolve(str(args.get("path") or "."), must_exist=True)
            pattern = str(args.get("pattern") or "").strip()
            limit = min(MAX_LIST, max(1, int(args.get("limit", 120))))
            if path.is_file():
                raise FileToolError(f"{path} is a file; use file.read")
            if pattern:
                if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
                    raise FileToolError("pattern must stay inside the listed directory")
                found = sorted(path.glob(pattern))
            else:
                found = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            rows = []
            for item in found[:limit]:
                try:
                    if item.is_dir():
                        rows.append(f"{item.name}/")
                    else:
                        rows.append(f"{item.name}  ({_human(item.stat().st_size)})")
                except OSError:
                    rows.append(item.name)
            summary = f"{ctx.short(path)}: {len(found)} item(s)"
            if len(found) > limit:
                summary += f", showing {limit}"
            if rows:
                summary += "\n" + "\n".join(rows)
            else:
                summary += "\n(empty)"
            return SkillResult(
                ok=True,
                summary=summary,
                data={"path": str(path), "count": len(found), "shown": len(rows)},
            )
        except (FileToolError, OSError, ValueError) as exc:
            return _fail(exc)

    return Skill(
        name="file.list",
        description=(
            "List a directory or a glob inside it. Use it to find the file they "
            "mean before reading. Dirs end with a slash and files show a size."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory. Default is the working directory."},
                "pattern": {"type": "string", "description": "Optional glob such as '*.py' or 'src/**/*.ts'."},
                "limit": {"type": "integer", "description": "Max entries, default 120."},
            },
            "required": [],
        },
        risk="read",
        handler=handler,
    )


def _split_eol(text: str) -> tuple[str, bool]:
    """Work on \\n text; remember whether the file was \\r\\n (Windows style)."""
    return text.replace("\r\n", "\n"), "\r\n" in text


def _write_text(path: Path, text: str, crlf: bool = False, mode: str = "w") -> None:
    """Write exactly these characters. Text mode would turn every \\n into
    \\r\\n on Windows, doubling the endings of a file read as bytes."""
    text = text.replace("\r\n", "\n")
    if crlf:
        text = text.replace("\n", "\r\n")
    with path.open(mode, encoding="utf-8", newline="") as handle:
        handle.write(text)


def _file_is_crlf(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return b"\r\n" in handle.read(65536)
    except OSError:
        return False


def _python_search(root: Path, pattern: str, limit: int, ignore_case: bool = False) -> list[str]:
    try:
        regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        matcher = regex.search
    except re.error:
        matcher = lambda line: pattern in line  # noqa: E731
    hits: list[str] = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in files:
            path = Path(base) / name
            if _sensitive(path):
                continue
            try:
                if path.stat().st_size > MAX_READ_BYTES:
                    continue
                raw = path.read_bytes()
                if b"\x00" in raw[:4096]:
                    continue
                text = raw.decode("utf-8", errors="replace")
            except OSError:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if matcher(line):
                    hits.append(f"{path}:{number}:{line.strip()[:240]}")
                    if len(hits) >= limit:
                        return hits
    return hits


def _build_search(ctx: _Context) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        pattern = str(args.get("pattern") or "")
        if not pattern.strip():
            return _fail(FileToolError("a pattern is required"))
        try:
            path = ctx.resolve(str(args.get("path") or "."), must_exist=True)
            if path.is_file():
                path = path.parent
            glob = str(args.get("glob") or "").strip()
            limit = min(MAX_MATCHES * 3, max(1, int(args.get("max", 40))))
            context = min(5, max(0, int(args.get("context", 0) or 0)))
            ignore_case = bool(args.get("ignore_case"))
            files_only = bool(args.get("files_only"))
            rg = shutil.which("rg")
            if rg:
                command = [rg, "--no-heading", "--color", "never", "--max-columns", "240"]
                if files_only:
                    command += ["--files-with-matches"]
                else:
                    command += ["--line-number", "--max-count", "8"]
                if context and not files_only:
                    command += ["--context", str(context)]
                if ignore_case:
                    command += ["--ignore-case"]
                if glob:
                    command += ["--glob", glob]
                command += ["--", pattern, str(path)]
                try:
                    done = subprocess.run(
                        command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise FileToolError(f"search failed: {exc}")
                text = done.stdout.strip()
                hits = text.splitlines()[:limit] if text else []
                error = done.stderr.strip()
                if done.returncode not in {0, 1} and not hits:
                    raise FileToolError(error or f"ripgrep exited {done.returncode}")
            else:
                hits = _python_search(path, pattern, limit, ignore_case)
                if files_only:
                    # "path:line:text", where a Windows path has its own colon (C:\\).
                    hits = list(dict.fromkeys(re.match(r"(.*?):\d+:", hit).group(1) for hit in hits))
            if not hits:
                return SkillResult(ok=True, summary=f"No matches for {pattern!r}.", data={"matches": 0})
            body = "\n".join(hits)
            if len(body) > MAX_OUTPUT_CHARS:
                body = body[:MAX_OUTPUT_CHARS] + "\n... [more matches hidden] ..."
            return SkillResult(
                ok=True,
                summary=f"{len(hits)} match(es) for {pattern!r} under {ctx.short(path)}:\n{body}",
                data={"matches": len(hits)},
            )
        except (FileToolError, OSError, ValueError) as exc:
            return _fail(exc)

    return Skill(
        name="file.search",
        description=(
            "Search file contents under a directory with ripgrep. Use it to find a "
            "symbol, a string, or where something is defined before editing. Pass a "
            "glob to narrow the files."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Text or regex to find."},
                "path": {"type": "string", "description": "Directory to search. Default is the working directory."},
                "glob": {"type": "string", "description": "Optional file glob, e.g. '*.py' or '!tests/**'."},
                "max": {"type": "integer", "description": "Max result lines, default 40."},
                "context": {"type": "integer", "description": "Lines of context around each match, 0-5."},
                "ignore_case": {"type": "boolean", "description": "Case-insensitive match."},
                "files_only": {"type": "boolean", "description": "Only list the files that match."},
            },
            "required": ["pattern"],
        },
        risk="read",
        handler=handler,
    )


def _build_write(ctx: _Context) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        try:
            path = ctx.resolve(str(args.get("path") or ""))
            content = str(args.get("content") or "")
            raw = content.encode("utf-8")
            if len(raw) > MAX_WRITE_BYTES:
                raise FileToolError(f"content is {_human(len(raw))}, limit is {_human(MAX_WRITE_BYTES)}")
            if path.exists() and path.is_dir():
                raise FileToolError(f"{path} is a directory")
            created = not path.exists()
            ctx.before_write(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if bool(args.get("append")) else "w"
            _write_text(path, content, crlf=path.is_file() and _file_is_crlf(path), mode=mode)
            verb = "Appended" if mode == "a" else ("Created" if created else "Wrote")
            return ctx.after_write(
                path,
                SkillResult(
                    ok=True,
                    summary=f"{verb} {_human(len(raw))} to {ctx.short(path)}.",
                    data={"path": str(path), "bytes": len(raw), "append": mode == "a"},
                ),
            )
        except (FileToolError, OSError) as exc:
            return _fail(exc)

    return Skill(
        name="file.write",
        description=(
            "Create a file or replace its whole contents. Use file.replace for a "
            "small change to an existing file. Parent folders are created. Needs "
            "Write or Code mode and a yes at the gate."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File to write."},
                "content": {"type": "string", "description": "The full text to store."},
                "append": {"type": "boolean", "description": "Append instead of replacing. Default false."},
            },
            "required": ["path", "content"],
        },
        risk="write",
        handler=handler,
    )


def _build_replace(ctx: _Context) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        try:
            path = ctx.resolve(str(args.get("path") or ""), must_exist=True)
            if path.is_dir():
                raise FileToolError(f"{path} is a directory")
            old = str(args.get("old") or "").replace("\r\n", "\n")
            new = str(args.get("new") or "").replace("\r\n", "\n")
            if not old:
                raise FileToolError("old must not be empty")
            body, crlf = _split_eol(_read(path))
            count = body.count(old)
            if count == 0:
                raise FileToolError("the old text was not found; read the file again")
            replace_all = bool(args.get("replace_all"))
            if count > 1 and not replace_all:
                raise FileToolError(
                    f"the old text appears {count} times; add context or set replace_all"
                )
            updated = body.replace(old, new) if replace_all else body.replace(old, new, 1)
            ctx.before_write(path)
            _write_text(path, updated, crlf)
            return ctx.after_write(
                path,
                SkillResult(
                    ok=True,
                    summary=f"Edited {ctx.short(path)}: {count if replace_all else 1} replacement(s).",
                    data={"path": str(path), "replacements": count if replace_all else 1},
                ),
            )
        except (FileToolError, OSError) as exc:
            return _fail(exc)

    return Skill(
        name="file.replace",
        description=(
            "Replace exact text in an existing file. The old text must appear once "
            "unless replace_all is true, so a sloppy edit cannot hit three places. "
            "Read the file first. Needs Write or Code mode and a yes at the gate."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File to edit."},
                "old": {"type": "string", "description": "Exact text to replace."},
                "new": {"type": "string", "description": "Replacement text."},
                "replace_all": {"type": "boolean", "description": "Replace every occurrence. Default false."},
            },
            "required": ["path", "old", "new"],
        },
        risk="write",
        handler=handler,
    )


def _build_glob(ctx: _Context) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        pattern = str(args.get("pattern") or "").strip()
        if not pattern:
            return _fail(FileToolError("a pattern is required"))
        try:
            path = ctx.resolve(str(args.get("path") or "."), must_exist=True)
            if not path.is_dir():
                raise FileToolError(f"{path} is not a directory")
            if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
                raise FileToolError("pattern must stay inside the directory")
            limit = min(MAX_LIST, max(1, int(args.get("limit", 100))))
            rg = shutil.which("rg")
            found: list[Path] = []
            if rg:
                # ripgrep honours .gitignore, which is what "files in this
                # project" means; pathlib would list node_modules too.
                try:
                    done = subprocess.run(
                        [rg, "--files", "--color", "never", "--glob", pattern, str(path)],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise FileToolError(f"glob failed: {exc}")
                found = [Path(line) for line in done.stdout.splitlines() if line.strip()]
            else:
                for item in path.glob(pattern if "/" in pattern else f"**/{pattern}"):
                    if any(part in SKIP_DIRS for part in item.relative_to(path).parts):
                        continue
                    if item.is_file():
                        found.append(item)
            found = [item for item in found if not _sensitive(item)]

            def mtime(item: Path) -> float:
                try:
                    return item.stat().st_mtime
                except OSError:
                    return 0.0

            # Newest first: the file you were just working on is usually the one.
            found.sort(key=mtime, reverse=True)
            rows = [ctx.short(item.resolve()) for item in found[:limit]]
            if not rows:
                return SkillResult(ok=True, summary=f"No files match {pattern!r}.", data={"count": 0})
            summary = f"{len(found)} file(s) match {pattern!r}"
            if len(found) > limit:
                summary += f", newest {limit} shown"
            return SkillResult(
                ok=True,
                summary=summary + ":\n" + "\n".join(rows),
                data={"count": len(found), "shown": len(rows)},
            )
        except (FileToolError, OSError, ValueError) as exc:
            return _fail(exc)

    return Skill(
        name="file.glob",
        description=(
            "Find files by name pattern, newest first, respecting .gitignore. Use it "
            "to locate files ('**/*.py', 'src/**/test_*.ts', '*config*') before "
            "reading them."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob such as '**/*.py'."},
                "path": {"type": "string", "description": "Directory to search. Default is the working directory."},
                "limit": {"type": "integer", "description": "Max files, default 100."},
            },
            "required": ["pattern"],
        },
        risk="read",
        handler=handler,
    )


def _build_multi_edit(ctx: _Context) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        try:
            path = ctx.resolve(str(args.get("path") or ""), must_exist=True)
            if path.is_dir():
                raise FileToolError(f"{path} is a directory")
            edits = args.get("edits")
            if not isinstance(edits, list) or not edits:
                raise FileToolError("edits must be a non-empty list of {old, new}")
            body, crlf = _split_eol(_read(path))
            updated = body
            total = 0
            # All or nothing: every edit is checked against the text as the
            # earlier edits left it, and the file is written once at the end.
            for index, edit in enumerate(edits, 1):
                if not isinstance(edit, dict):
                    raise FileToolError(f"edit {index} is not an object")
                old = str(edit.get("old") or "").replace("\r\n", "\n")
                new = str(edit.get("new") or "").replace("\r\n", "\n")
                if not old:
                    raise FileToolError(f"edit {index}: old must not be empty")
                count = updated.count(old)
                if count == 0:
                    raise FileToolError(
                        f"edit {index}: old text not found (after the edits before it); nothing was changed"
                    )
                replace_all = bool(edit.get("replace_all"))
                if count > 1 and not replace_all:
                    raise FileToolError(
                        f"edit {index}: old text appears {count} times; add context or set replace_all. Nothing was changed"
                    )
                updated = updated.replace(old, new) if replace_all else updated.replace(old, new, 1)
                total += count if replace_all else 1
            if updated == body:
                return SkillResult(ok=True, summary="The edits change nothing.", data={"path": str(path), "replacements": 0})
            ctx.before_write(path)
            _write_text(path, updated, crlf)
            return ctx.after_write(
                path,
                SkillResult(
                    ok=True,
                    summary=f"Edited {ctx.short(path)}: {len(edits)} edit(s), {total} replacement(s).",
                    data={"path": str(path), "edits": len(edits), "replacements": total},
                ),
            )
        except (FileToolError, OSError) as exc:
            return _fail(exc)

    return Skill(
        name="file.multi_edit",
        description=(
            "Several exact replacements in one file, applied in order, all or "
            "nothing. Prefer it to repeated file.replace calls on the same file. "
            "Each old text must be unique unless replace_all is set on that edit."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File to edit."},
                "edits": {
                    "type": "array",
                    "description": "The replacements, in order.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "old": {"type": "string"},
                            "new": {"type": "string"},
                            "replace_all": {"type": "boolean"},
                        },
                        "required": ["old", "new"],
                    },
                },
            },
            "required": ["path", "edits"],
        },
        risk="write",
        handler=handler,
    )


def _cap(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    head = text[: int(MAX_OUTPUT_CHARS * 0.75)]
    tail = text[-int(MAX_OUTPUT_CHARS * 0.2) :]
    hidden = len(text) - len(head) - len(tail)
    return f"{head}\n... [{hidden} chars hidden] ...\n{tail}"


WINDOWS = os.name == "nt"
# PowerShell on Windows: its ls, cat, rm and pipes are closer to what models
# write than cmd.exe is. Output is forced to UTF-8 so non-ASCII text survives.
PWSH_PREFIX = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $OutputEncoding = [System.Text.Encoding]::UTF8; "


def shell_argv(command: str) -> list[str]:
    if WINDOWS:
        shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        return [shell, "-NoProfile", "-NonInteractive", "-Command", PWSH_PREFIX + command]
    return ["/bin/sh", "-c", command]  # what shell=True ran before


def _build_shell(ctx: _Context) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        command = str(args.get("command") or "").strip()
        if not command:
            return _fail(FileToolError("a command is required"))
        try:
            cwd = ctx.resolve(str(args.get("cwd") or "."), must_exist=True)
            if not cwd.is_dir():
                raise FileToolError(f"{cwd} is not a directory")
            timeout = min(600, max(1, int(args.get("timeout", 60))))
            done = subprocess.run(
                shell_argv(command),
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return _fail(FileToolError(f"command timed out after {timeout}s"))
        except (FileToolError, OSError, ValueError) as exc:
            return _fail(exc)
        parts = [f"$ {command}", f"exit {done.returncode}"]
        if done.stdout.strip():
            parts.append("stdout:\n" + _cap(done.stdout.strip()))
        if done.stderr.strip():
            parts.append("stderr:\n" + _cap(done.stderr.strip()))
        if not done.stdout.strip() and not done.stderr.strip():
            parts.append("(no output)")
        return SkillResult(
            ok=done.returncode == 0,
            summary="\n".join(parts),
            data={"exit": done.returncode, "cwd": str(cwd)},
            error=None if done.returncode == 0 else {"code": "exit", "message": done.returncode},
        )

    return Skill(
        name="shell.run",
        description=(
            "Run one shell command in a project directory, for tests, builds, git "
            "status and similar. Code mode only, and always asks first. Quote paths "
            "with spaces. Do not use it to edit files when file.replace can. "
            + ("This computer runs Windows: commands run in PowerShell." if WINDOWS else "Commands run in a POSIX shell.")
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The command line to run."},
                "cwd": {"type": "string", "description": "Directory to run in. Default is the session working directory."},
                "timeout": {"type": "integer", "description": "Seconds, default 60, max 600."},
            },
            "required": ["command"],
        },
        risk="destructive",
        handler=handler,
    )


def build_file_skills(roots=None, workspace=None, diagnostics=None) -> list[Skill]:
    ctx = _Context(_roots(roots), workspace, diagnostics)
    return [
        _build_read(ctx),
        _build_list(ctx),
        _build_glob(ctx),
        _build_search(ctx),
        _build_write(ctx),
        _build_replace(ctx),
        _build_multi_edit(ctx),
        _build_shell(ctx),
    ]


__all__ = ["build_file_skills"]
