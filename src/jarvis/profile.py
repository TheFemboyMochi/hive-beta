"""The user profile: who the assistant is talking to.

`personas/<name>.md` is who the assistant is. `User.md` is who it is talking to.
Keeping them apart means a persona can be rewritten without losing the facts
about the person using it, and the profile can be edited from the settings
sheet without touching a prompt. Empty or missing means nothing is injected.

The file is plain markdown with one `## Heading` per field, so it stays readable
and editable by hand. A file with no known headings is treated as free notes,
which is what an older freeform `User.md` becomes without a migration step.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

MAX_CHARS = 6000
DEFAULT_NAME = "User.md"

# key, heading, hint. The order is the order in the pane and in the prompt.
FIELDS = (
    ("name", "Name", "the name to use"),
    ("nickname", "Nickname", "what you actually want to be called"),
    ("pronouns", "Pronouns", "she/they, he/him, they/them"),
    ("likes", "Likes", "one per line"),
    ("dislikes", "Dislikes", "one per line"),
    ("hyperfixations", "Hyperfixations", "current obsessions, one per line"),
    ("projects", "Projects", "what you are building, one per line"),
    ("how", "How to answer", "tone, length, pet peeves"),
    ("notes", "Notes", "anything else worth knowing"),
)

LIST_FIELDS = {"likes", "dislikes", "hyperfixations", "projects"}

_HEADING_RE = re.compile(r"^\s*##\s+(.+?)\s*$", re.MULTILINE)


def _key_for(heading: str) -> str | None:
    needle = heading.strip().lower().rstrip(":")
    for key, label, _ in FIELDS:
        if needle in {key, label.lower()}:
            return key
    return None


def _parse(text: str) -> dict[str, str]:
    values = {key: "" for key, _, _ in FIELDS}
    if not text.strip():
        return values
    matches = list(_HEADING_RE.finditer(text))
    if not matches:
        values["notes"] = text.strip()
        return values
    lead = text[: matches[0].start()].strip()
    if lead:
        values["notes"] = lead
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.end() : end].strip()
        key = _key_for(match.group(1))
        if key is None:
            joined = f"## {match.group(1).strip()}\n{body}".strip()
            values["notes"] = (values["notes"] + "\n\n" + joined).strip()
            continue
        values[key] = body
    return values


def _render(values: dict[str, str]) -> str:
    parts = []
    for key, label, _ in FIELDS:
        body = str(values.get(key) or "").strip()
        if not body:
            continue
        parts.append(f"## {label}\n\n{body}")
    return "\n\n".join(parts)


def prompt_block(values: dict[str, str]) -> str:
    """Turn the fields into the paragraph every persona prompt gets."""
    lines = []
    for key, label, _ in FIELDS:
        body = str(values.get(key) or "").strip()
        if not body:
            continue
        if key in LIST_FIELDS:
            items = [item.strip() for item in re.split(r"[\n,]", body) if item.strip()]
            if not items:
                continue
            lines.append(f"{label}: " + ", ".join(items))
        elif "\n" in body:
            lines.append(f"{label}:\n{body}")
        else:
            lines.append(f"{label}: {body}")
    return "\n".join(lines)


class Profile:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def read(self) -> str:
        with self._lock:
            if not self.path.is_file():
                return ""
            try:
                return self.path.read_text(encoding="utf-8").strip()
            except OSError:
                return ""

    def fields(self) -> dict[str, str]:
        return _parse(self.read())

    def save(self, data: dict | str) -> dict[str, str]:
        """Save a field dict, or a bare string as notes. Returns the new fields."""
        with self._lock:
            current = _parse(self.read())
            if isinstance(data, str):
                current["notes"] = str(data or "").strip()
                values = current
            else:
                incoming = data.get("fields")
                if not isinstance(incoming, dict):
                    incoming = data if any(key in data for key, _, _ in FIELDS) else None
                if incoming is None:
                    current["notes"] = str(data.get("text") or "").strip()
                    values = current
                else:
                    values = dict(current)
                    for key, _, _ in FIELDS:
                        if key in incoming:
                            values[key] = str(incoming.get(key) or "").strip()
            text = _render(values)
            if not any(values.values()):
                self._backup()
                if self.path.is_file():
                    self.path.unlink()
                return values
            self._backup()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(text + "\n", encoding="utf-8")
            return values

    def _backup(self) -> None:
        """Keep one copy of the previous profile before any overwrite or wipe.

        A settings pane is a destructive editor by nature: clearing every box
        and saving used to delete the file outright. The backup makes that
        recoverable without asking the user to think about it first.
        """
        if not self.path.is_file():
            return
        try:
            old = self.path.read_text(encoding="utf-8")
        except OSError:
            return
        if not old.strip():
            return
        backup = self.path.with_name(self.path.name + ".bak")
        try:
            backup.write_text(old, encoding="utf-8")
        except OSError:
            pass

    def block(self) -> str:
        """The prompt fragment, capped so a long profile cannot eat the budget."""
        values = self.fields()
        text = prompt_block(values)
        if not text:
            return ""
        if len(text) > MAX_CHARS:
            text = (
                text[:MAX_CHARS]
                + f"\n... [{len(text) - MAX_CHARS} chars hidden, edit {self.path.name} to shorten] ..."
            )
        return f"About the user, from {self.path.name}:\n{text}"

    def view(self) -> dict:
        values = self.fields()
        rendered = prompt_block(values)
        return {
            "path": str(self.path),
            "text": values.get("notes", ""),
            "fields": values,
            "rendered": rendered,
            "chars": len(rendered),
            "max_chars": MAX_CHARS,
            "labels": [[key, label, hint] for key, label, hint in FIELDS],
        }


__all__ = ["DEFAULT_NAME", "FIELDS", "MAX_CHARS", "Profile", "prompt_block"]
