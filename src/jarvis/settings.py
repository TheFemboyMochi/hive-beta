"""Writing settings back to the files they came from.

`tomllib` reads TOML, nothing in the stdlib writes it. Regenerating the whole
file would throw away the comments that explain every knob, so edits are made in
place: find the table header, replace the keys this app owns, leave the rest of
the bytes alone.

Secrets never go to config.toml. They go to `.env` with mode 600, and the config
only knows the name of the variable.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

HEADER_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
KEY_RE = re.compile(r"^(\s*)([A-Za-z0-9_-]+)(\s*)=")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name or ""))


def toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    # A TOML basic string accepts the same escapes as JSON.
    return json.dumps(str(value), ensure_ascii=False)


def _split(text: str) -> list[str]:
    return text.splitlines()


def set_table(path: Path, table: str, values: dict) -> None:
    """Replace or add keys inside `[table]`, creating the table if needed."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = _split(text)
    header = f"[{table}]"
    start = None
    end = len(lines)
    for index, line in enumerate(lines):
        match = HEADER_RE.match(line)
        if not match:
            continue
        if start is not None:
            end = index
            break
        if match.group(1).strip() == table:
            start = index
            end = len(lines)
    pending = dict(values)
    if start is not None:
        cursor = start + 1
        while cursor < end:
            match = KEY_RE.match(lines[cursor])
            if match and match.group(2) in pending:
                key = match.group(2)
                lines[cursor] = f"{match.group(1)}{key} = {toml_value(pending.pop(key))}"
            cursor += 1
        insert_at = end
        while insert_at > start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        extra = [f"{key} = {toml_value(value)}" for key, value in pending.items()]
        lines[insert_at:insert_at] = extra
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(header)
        lines.extend(f"{key} = {toml_value(value)}" for key, value in pending.items())
    atomic_write(path, "\n".join(lines) + "\n")


def remove_table(path: Path, table: str) -> bool:
    """Drop a table and its keys. Comments outside it survive."""
    if not path.exists():
        return False
    lines = _split(path.read_text(encoding="utf-8"))
    header = f"[{table}]"
    start = None
    end = len(lines)
    for index, line in enumerate(lines):
        match = HEADER_RE.match(line)
        if not match:
            continue
        if start is not None:
            end = index
            break
        if match.group(1).strip() == table:
            start = index
    if start is None:
        return False
    while end > start and not lines[end - 1].strip():
        end -= 1
    del lines[start:end]
    if start > 0 and start <= len(lines) and not lines[start - 1].strip():
        del lines[start - 1]
    atomic_write(path, "\n".join(lines).rstrip("\n") + "\n")
    return True


def set_env(path: Path, key: str, value: str) -> None:
    """One KEY=VALUE line in `.env`, mode 600, nothing else touched."""
    lines = _split(path.read_text(encoding="utf-8")) if path.exists() else []
    replaced = False
    for index, line in enumerate(lines):
        if line.strip().startswith(f"{key}="):
            lines[index] = f"{key}={value}"
            replaced = True
            break
    if not replaced:
        lines.append(f"{key}={value}")
    atomic_write(path, "\n".join(lines).rstrip("\n") + "\n", mode=0o600)


def atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
