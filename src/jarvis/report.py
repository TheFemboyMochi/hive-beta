"""What a tester pastes when something goes wrong, and what the app checks on start.

`note()` keeps the last few errors in memory (a failed turn, a 500 from the
API). `build()` turns them into a plain-text report with the version, the
system and the setup, with keys, names, e-mail addresses, webhooks and home
folders blanked out, so it is safe to paste into a chat.

`setup_problems()` is the first-run check: things that would make the first
message fail (no key for the model, Claude Code not installed), said in plain
words with where to fix them.
"""

from __future__ import annotations

import os
import platform
import re
import sys
import threading
import traceback
from collections import deque
from datetime import datetime
from pathlib import Path

from . import __version__

MAX_ERRORS = 20
_errors: deque = deque(maxlen=MAX_ERRORS)
_lock = threading.Lock()


def note(where: str, message: str, tb: str = "") -> None:
    """Remember an error for the report. Call from inside an `except` to keep the traceback."""
    if not tb and sys.exc_info()[0] is not None:
        tb = traceback.format_exc()
    with _lock:
        _errors.append(
            {
                "when": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "where": where,
                "message": str(message)[:1000],
                "traceback": tb[-3000:] if tb and "NoneType: None" not in tb else "",
            }
        )


def recent() -> list[dict]:
    with _lock:
        return list(reversed(_errors))


def clear() -> None:
    with _lock:
        _errors.clear()


_SECRET_PATTERNS = [
    # Webhooks first: they contain a token after the id.
    (re.compile(r"https://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/\S+"), "[webhook]"),
    (re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghu|ghs|github_pat|xox[abpr]|hf|gsk|AIza)[-_A-Za-z0-9]{12,}"), "[key]"),
    (re.compile(r"\bBearer\s+[-._~+/A-Za-z0-9]{12,}=*", re.I), "Bearer [key]"),
    (re.compile(r"(?i)\b(api[-_]?key|token|secret|password)(\s*[=:]\s*)\S+"), r"\1\2[hidden]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
    # Long random-looking strings (keys without a known prefix).
    (re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{40,}\b"), "[key]"),
]


def redact(text: str, names: tuple[str, ...] = (), keys: tuple[str, ...] = ()) -> str:
    """Blank out what should not leave the machine."""
    for key in keys:
        if key and len(key) >= 8:
            text = text.replace(key, "[key]")
    home = str(Path.home())
    if len(home) > 3:
        text = text.replace(home, "~")
        text = text.replace(home.replace("\\", "/"), "~")
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    for name in names:
        if name and len(name) >= 3:
            text = re.sub(rf"\b{re.escape(name)}\b", "[name]", text, flags=re.I)
    return text


def _release(root: Path) -> str:
    try:
        return (root / "RELEASE").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def install_root() -> Path:
    return Path(__file__).resolve().parents[2]


def build(cfg, extra: dict | None = None, root: Path | None = None) -> str:
    """The report as text, already redacted."""
    root = root or install_root()
    release = _release(root)
    lines = [
        "Hive error report",
        f"version: {__version__}" + (f" (release {release})" if release else ""),
        f"system: {platform.system()} {platform.release()} ({platform.machine()})",
        f"python: {platform.python_version()}",
    ]
    try:
        from .brains import BrainPool

        pool = BrainPool(cfg)
        lines.append(f"mode: {cfg.tools.mode}")
        for role in ("reasoner", "router", "coder", "subagent"):
            model = getattr(cfg.models, role, "")
            if not model:
                continue
            provider = pool.provider_for(model)
            has_key = bool(cfg.key_for(provider.name))
            lines.append(
                f"model {role}: {model} via {provider.name} ({provider.kind}, "
                f"key {'set' if has_key else 'missing'})"
            )
        lines.append(f"remote: {'on' if cfg.remote.enabled else 'off'}")
    except Exception as exc:  # a broken config is exactly when a report is wanted
        lines.append(f"config: could not read ({type(exc).__name__}: {exc})")
    for key, value in (extra or {}).items():
        lines.append(f"{key}: {value}")
    errors = recent()
    lines.append("")
    if not errors:
        lines.append("no errors since Hive started.")
    else:
        lines.append(f"recent errors (newest first, {len(errors)}):")
        for item in errors[:8]:
            lines.append(f"- [{item['when']}] {item['where']}: {item['message']}")
            tb = item.get("traceback") or ""
            if tb:
                tail = [line for line in tb.strip().splitlines() if line.strip()][-8:]
                lines.extend("    " + line for line in tail)
    names = _names(cfg)
    keys = _keys(cfg)
    return redact("\n".join(lines), names=names, keys=keys)


def _names(cfg) -> tuple[str, ...]:
    try:
        user = cfg.identity.user or ""
    except AttributeError:
        return ()
    if user.strip().lower() in {"", "user", "the user", "you", "friend", "me"}:
        return ()  # the template default is not anyone's name
    # The whole name, plus each capitalised part ("Robin" of "Robin Example"),
    # but not small words that would blank out ordinary text.
    parts = [w for w in user.split() if len(w) >= 3 and w[:1].isupper()]
    return tuple(dict.fromkeys([user.strip(), *parts]))


def _keys(cfg) -> tuple[str, ...]:
    found = []
    try:
        envs = {cfg.brain.api_key_env, *(p.key_env for p in cfg.providers.values())}
    except AttributeError:
        return ()
    for env in envs:
        value = os.environ.get(env or "", "")
        if value:
            found.append(value)
    try:
        if cfg.feedback.webhook:
            found.append(cfg.feedback.webhook)
    except AttributeError:
        pass
    return tuple(found)


def setup_problems(cfg) -> list[dict]:
    """What would make the first message fail. Each: {"text", "fix", "pane"}."""
    problems: list[dict] = []
    try:
        from .brains import BrainPool

        pool = BrainPool(cfg)
        checked: set[str] = set()
        for role in ("reasoner", "router", "coder", "subagent"):
            model = getattr(cfg.models, role, "")
            if not model:
                continue
            provider = pool.provider_for(model)
            if provider.name in checked:
                continue
            checked.add(provider.name)
            if provider.kind == "claude-code":
                from .claude_code import find_claude

                if not find_claude():
                    problems.append(
                        {
                            "text": f"The {role} model runs through Claude Code, but the `claude` command was not found.",
                            "fix": "Install Claude Code and sign in, or pick another model.",
                            "pane": "models",
                        }
                    )
                continue
            if provider.kind == "anthropic":
                continue  # the SDK can use a saved login instead of a key
            if not cfg.key_for(provider.name):
                problems.append(
                    {
                        "text": f"No API key for {provider.label or provider.name}, which the {role} model ({model}) needs.",
                        "fix": f"Add it in Settings → Models, or put {provider.key_env}=... in the .env file.",
                        "pane": "models",
                    }
                )
    except Exception as exc:
        problems.append(
            {
                "text": f"config.toml could not be read: {type(exc).__name__}: {exc}",
                "fix": "Check the line it names, or copy config.toml from a fresh download.",
                "pane": "",
            }
        )
    return problems
