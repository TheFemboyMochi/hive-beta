"""Check a file right after the model writes it.

OpenCode asks a language server. Hive asks whatever checker is already on the
machine: Python's own compiler (plus ruff when installed), `node --check`,
`bash -n`, the json and toml parsers, and so on. The result is appended to the
write tool's answer, so the model sees "line 12: invalid syntax" in the same
round it made the mistake and fixes it before claiming it is done.

Anything can be overridden per extension in config:

    [diagnostics.commands]
    ".ts" = "npx --no-install tsc --noEmit --pretty false {file}"

A checker that is missing or times out is skipped silently. Diagnostics are a
hint for the model, never a reason to fail the write.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path

MAX_REPORT_CHARS = 2400

# Extension -> argv template. {file} becomes the path. The first word must be
# on PATH or the check is skipped.
DEFAULT_COMMANDS: dict[str, str] = {
    ".js": "node --check {file}",
    ".mjs": "node --check {file}",
    ".cjs": "node --check {file}",
    ".sh": "bash -n {file}",
    ".bash": "bash -n {file}",
    ".zsh": "zsh -n {file}",
    ".fish": "fish --no-execute {file}",
    ".go": "gofmt -l -e {file}",
    ".php": "php -l {file}",
    ".rb": "ruby -c {file}",
    ".lua": "luac -p {file}",
    ".pl": "perl -c {file}",
}


def _python(path: Path, text: str) -> list[str]:
    problems = []
    try:
        compile(text, str(path), "exec")
    except SyntaxError as exc:
        problems.append(f"{path.name}:{exc.lineno}:{exc.offset or 0}: SyntaxError: {exc.msg}")
        return problems
    ruff = shutil.which("ruff")
    if ruff:
        out = _run(
            [ruff, "check", "--quiet", "--output-format", "concise", "--no-cache", str(path)],
            path.parent,
        )
        if out:
            problems.extend(out.splitlines())
    return problems


def _json(path: Path, text: str) -> list[str]:
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        return [f"{path.name}:{exc.lineno}:{exc.colno}: {exc.msg}"]
    return []


def _toml(path: Path, text: str) -> list[str]:
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return [f"{path.name}: {exc}"]
    return []


_BUILTIN = {".py": _python, ".pyi": _python, ".json": _json, ".toml": _toml}


def _run(argv: list[str], cwd: Path, timeout: float = 20) -> str:
    try:
        done = subprocess.run(
            argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if done.returncode == 0 and not done.stderr.strip():
        # gofmt -l prints the name of a file that needs formatting; that is
        # style, not an error worth a round trip.
        return ""
    return (done.stdout + done.stderr).strip()


class Diagnostics:
    def __init__(
        self,
        enabled: bool = True,
        commands: dict[str, str] | None = None,
        timeout_s: float = 20,
    ):
        self.enabled = enabled
        self.timeout_s = timeout_s
        self.overrides: dict[str, str] = {}
        for ext, command in (commands or {}).items():
            key = ext if ext.startswith(".") else f".{ext}"
            self.overrides[key.lower()] = str(command)
        self.commands = {**DEFAULT_COMMANDS, **self.overrides}

    def check(self, path: Path) -> str:
        """Problems found in `path`, one per line, or "" when clean/unknown."""
        if not self.enabled:
            return ""
        path = Path(path)
        ext = path.suffix.lower()
        try:
            # A configured command beats the built-in checker for its extension.
            if ext in self.overrides:
                report = self._command(path, self.overrides[ext])
            elif ext in _BUILTIN:
                text = path.read_text(encoding="utf-8", errors="replace")
                report = "\n".join(_BUILTIN[ext](path, text))
            elif ext in self.commands:
                report = self._command(path, self.commands[ext])
            else:
                return ""
        except OSError:
            return ""
        report = report.strip()
        if len(report) > MAX_REPORT_CHARS:
            report = report[:MAX_REPORT_CHARS] + "\n... [more problems hidden]"
        return report

    def _command(self, path: Path, template: str) -> str:
        argv = [part.replace("{file}", str(path)) for part in shlex.split(template, posix=os.name != "nt")]
        if "{file}" not in template:
            argv.append(str(path))
        if not argv or shutil.which(argv[0]) is None:
            return ""
        return _run(argv, path.parent, self.timeout_s)


__all__ = ["DEFAULT_COMMANDS", "Diagnostics"]
