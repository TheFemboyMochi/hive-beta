"""Bring an existing OpenCode or Claude Code setup into Hive.

`scan()` looks at the usual places and lists what it found, without changing
anything. `apply(ids)` imports only the items picked. Nothing is guessed into
place silently: each item says where it came from and where it will go.

What moves over:

- MCP servers that run as a local command (stdio). Remote (http/sse) servers
  are listed but cannot be imported yet: Hive's MCP client speaks stdio only.
- OpenCode providers with an OpenAI-compatible `baseURL`. A literal apiKey goes
  into Hive's .env (mode 600); `{env:NAME}` keeps reading that variable.
- Claude Code's Anthropic endpoint (`ANTHROPIC_BASE_URL` in settings.json).
- Custom slash commands (markdown files), copied to ~/.config/hive/commands.
- Global instructions (~/.claude/CLAUDE.md), copied to ~/.config/hive/AGENTS.md.
- Claude Code's `Bash(...)` permission rules, as shell allow/deny patterns.

Already-present items are marked `exists` and skipped, so running it twice is
harmless.
"""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .settings import set_env, set_table, valid_name

HOME = Path.home()
HIVE_COMMANDS = Path("~/.config/hive/commands")
HIVE_AGENTS = Path("~/.config/hive/AGENTS.md")


@dataclass
class Item:
    id: str
    source: str  # "opencode" | "claude"
    kind: str  # "mcp" | "provider" | "command" | "instructions" | "permissions"
    name: str
    detail: str
    status: str = "new"  # new | exists | unsupported
    note: str = ""
    data: dict = field(default_factory=dict)

    def view(self) -> dict:
        out = asdict(self)
        out.pop("data")
        return out


# -- reading ------------------------------------------------------------


def load_jsonc(path: Path) -> dict:
    """JSON with comments and trailing commas, as OpenCode allows."""
    text = path.read_text(encoding="utf-8")
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(ch)
            i += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    data = json.loads(cleaned)
    return data if isinstance(data, dict) else {}


def _read(path: Path) -> dict:
    try:
        return load_jsonc(path) if path.is_file() else {}
    except (OSError, ValueError):
        return {}


def _hive_config(config_path: Path) -> dict:
    try:
        return tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _env_ref(value: str) -> str:
    """`{env:NAME}` or `${NAME}` -> NAME, anything else -> ""."""
    match = re.fullmatch(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}|\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", value.strip())
    return (match.group(1) or match.group(2)) if match else ""


def _norm_url(url: str) -> str:
    url = url.strip().rstrip("/").lower()
    return url[:-3] if url.endswith("/v1") else url


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]", "-", name.lower()).strip("-_")[:32]
    return cleaned if len(cleaned) >= 2 else f"{cleaned}-x"


def _shorten(path: Path) -> str:
    try:
        return "~/" + str(path.relative_to(HOME))
    except ValueError:
        return str(path)


# -- finding ------------------------------------------------------------


def _opencode_files(workdir: Path | None) -> list[Path]:
    base = HOME / ".config" / "opencode"
    files = [base / "opencode.json", base / "opencode.jsonc", base / "config.json"]
    if workdir is not None:
        files += [Path(workdir) / "opencode.json", Path(workdir) / "opencode.jsonc"]
    return [path for path in files if path.is_file()]


def _mcp_tables(raw: Any) -> dict:
    """OpenCode's `mcp` is name -> server; some setups nest it under `servers`."""
    if not isinstance(raw, dict):
        return {}
    if isinstance(raw.get("servers"), dict) and all(isinstance(v, dict) for v in raw["servers"].values()):
        return raw["servers"]
    return {k: v for k, v in raw.items() if isinstance(v, dict)}


def _mcp_item(source: str, origin: Path, name: str, table: dict, existing: dict) -> Item:
    key = _safe_name(name)
    kind = str(table.get("type") or "").lower()
    command = table.get("command")
    if isinstance(command, str):
        command = [command, *[str(a) for a in table.get("args") or []]]
    elif isinstance(command, list):
        command = [str(part) for part in command] + [str(a) for a in table.get("args") or []]
    env = table.get("environment") or table.get("env") or {}
    env = {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {}
    item = Item(
        id=f"{source}:mcp:{key}",
        source=source,
        kind="mcp",
        name=key,
        detail=" ".join(command or []) or str(table.get("url") or ""),
        note=f"from {_shorten(origin)}",
        data={"command": command or [], "env": env, "enabled": table.get("enabled", True) is not False},
    )
    if kind in {"remote", "http", "sse", "streamable-http"} or (not command and table.get("url")):
        item.status = "unsupported"
        item.note = "remote MCP server: Hive only runs local (stdio) servers so far"
    elif not command:
        item.status = "unsupported"
        item.note = "no command to run"
    elif key in existing:
        item.status = "exists"
    if env:
        item.detail += f"  (+{len(env)} env)"
    return item


def scan(config_path: Path, workdir: Path | None = None) -> list[Item]:
    """Everything importable that was found, plus why the rest is not."""
    config_path = Path(config_path)
    hive = _hive_config(config_path)
    existing_mcp = hive.get("mcp") if isinstance(hive.get("mcp"), dict) else {}
    providers = hive.get("providers") if isinstance(hive.get("providers"), dict) else {}
    known_urls = {str(t.get("base_url") or "").rstrip("/") for t in providers.values() if isinstance(t, dict)}
    brain = hive.get("brain") or {}
    known_urls.add(str(brain.get("base_url") or "").rstrip("/"))
    known_urls = {_norm_url(url) for url in known_urls if url}
    # Without provider tables, [brain] is the provider called "runcomputer".
    known_names = set(providers) | {str(brain.get("provider") or "runcomputer")}
    items: list[Item] = []
    seen: set[str] = set()

    def add(item: Item) -> None:
        if item.id not in seen:
            seen.add(item.id)
            items.append(item)

    # OpenCode ------------------------------------------------------------
    for path in _opencode_files(workdir):
        data = _read(path)
        for name, table in _mcp_tables(data.get("mcp")).items():
            add(_mcp_item("opencode", path, name, table, existing_mcp))
        for pid, table in (data.get("provider") or {}).items():
            if not isinstance(table, dict):
                continue
            options = table.get("options") or {}
            base = str(options.get("baseURL") or options.get("baseUrl") or "").rstrip("/")
            key = _safe_name(pid)
            item = Item(
                id=f"opencode:provider:{key}",
                source="opencode",
                kind="provider",
                name=key,
                detail=base or "(no baseURL)",
                note=str(table.get("name") or ""),
            )
            api_key = str(options.get("apiKey") or "")
            env_name = _env_ref(api_key) if api_key else ""
            item.data = {
                "base_url": base,
                "key_env": env_name or f"{key.upper().replace('-', '_')}_API_KEY",
                "api_key": "" if env_name else api_key,
                "label": str(table.get("name") or pid),
            }
            models = table.get("models")
            if isinstance(models, dict) and models:
                item.detail += f"  ({len(models)} models)"
            if not base:
                item.status = "unsupported"
                item.note = "built-in OpenCode provider without a baseURL"
            elif key in known_names or _norm_url(base) in known_urls:
                item.status = "exists"
                item.note = "already set up in Hive"
            elif not api_key:
                item.note = (item.note + ", " if item.note else "") + "no key in the file: add it in Settings, Models"
            else:
                item.note = (item.note + ", " if item.note else "") + (
                    f"key read from ${env_name}" if env_name else "key goes to .env"
                )
            add(item)

    oc_dirs = [HOME / ".config" / "opencode" / "command", HOME / ".config" / "opencode" / "commands"]
    cc_dirs = [HOME / ".claude" / "commands"]
    target = HIVE_COMMANDS.expanduser()
    for source, dirs in (("opencode", oc_dirs), ("claude", cc_dirs)):
        for directory in dirs:
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.md")):
                name = path.stem.lower()
                if not re.fullmatch(r"[\w-]+", name):
                    continue
                add(
                    Item(
                        id=f"{source}:command:{name}",
                        source=source,
                        kind="command",
                        name=f"/{name}",
                        detail=_shorten(path),
                        status="exists" if (target / path.name).exists() else "new",
                        data={"path": str(path)},
                    )
                )

    # Claude Code ---------------------------------------------------------
    claude_json = HOME / ".claude.json"
    data = _read(claude_json)
    for name, table in (data.get("mcpServers") or {}).items():
        if isinstance(table, dict):
            add(_mcp_item("claude", claude_json, name, table, existing_mcp))
    if workdir is not None:
        project_mcp = Path(workdir) / ".mcp.json"
        for name, table in (_read(project_mcp).get("mcpServers") or {}).items():
            if isinstance(table, dict):
                add(_mcp_item("claude", project_mcp, name, table, existing_mcp))

    settings = _read(HOME / ".claude" / "settings.json")
    env = settings.get("env") if isinstance(settings.get("env"), dict) else {}
    base = str(env.get("ANTHROPIC_BASE_URL") or "").rstrip("/")
    if base:
        item = Item(
            id="claude:provider:claude-code",
            source="claude",
            kind="provider",
            name="claude-code",
            detail=base,
            note="Claude Code's Anthropic endpoint",
            data={
                "base_url": base,
                "key_env": "CLAUDE_CODE_API_KEY",
                "api_key": "",
                "label": "Claude Code endpoint",
                "kind": "anthropic",
            },
        )
        if "claude-code" in known_names or _norm_url(base) in known_urls:
            item.status = "exists"
        elif settings.get("apiKeyHelper"):
            item.note += ". Claude Code gets its key from an apiKeyHelper command, so set CLAUDE_CODE_API_KEY in .env after importing"
        add(item)

    perms = settings.get("permissions") if isinstance(settings.get("permissions"), dict) else {}
    allow = [_bash_pattern(rule) for rule in perms.get("allow") or []]
    deny = [_bash_pattern(rule) for rule in perms.get("deny") or []]
    allow, deny = [p for p in allow if p], [p for p in deny if p]
    if allow or deny:
        safety = hive.get("safety") if isinstance(hive.get("safety"), dict) else {}
        have = set(safety.get("shell_allow") or []) | set(safety.get("shell_deny") or [])
        new = [p for p in allow + deny if p not in have]
        add(
            Item(
                id="claude:permissions:shell",
                source="claude",
                kind="permissions",
                name="shell rules",
                detail=f"{len(allow)} allow, {len(deny)} deny",
                status="new" if new else "exists",
                note="Bash(...) rules become Safety shell patterns",
                data={"allow": allow, "deny": deny},
            )
        )

    claude_md = HOME / ".claude" / "CLAUDE.md"
    if claude_md.is_file():
        exists = HIVE_AGENTS.expanduser().is_file()
        add(
            Item(
                id="claude:instructions:global",
                source="claude",
                kind="instructions",
                name="global instructions",
                detail=_shorten(claude_md),
                status="exists" if exists else "new",
                note="becomes ~/.config/hive/AGENTS.md, replacing any you have",
                data={"path": str(claude_md)},
            )
        )

    opencode_md = HOME / ".config" / "opencode" / "AGENTS.md"
    if opencode_md.is_file():
        exists = HIVE_AGENTS.expanduser().is_file()
        add(
            Item(
                id="opencode:instructions:global",
                source="opencode",
                kind="instructions",
                name="global instructions",
                detail=_shorten(opencode_md),
                status="exists" if exists else "new",
                note=(
                    "becomes ~/.config/hive/AGENTS.md, replacing any you have. "
                    "It joins every Hive session's prompt, on top of the persona"
                ),
                data={"path": str(opencode_md)},
            )
        )
    return items


def _bash_pattern(rule: Any) -> str:
    """Claude Code `Bash(git status:*)` -> Hive `git status*`. Other tools are skipped."""
    match = re.fullmatch(r"Bash\((.+)\)", str(rule).strip())
    if not match:
        return ""
    inner = match.group(1).strip()
    if inner.endswith(":*"):
        inner = inner[:-2] + "*"
    return inner


# -- applying -----------------------------------------------------------


def apply(ids: list[str], config_path: Path, env_path: Path, workdir: Path | None = None) -> list[dict]:
    """Import the picked items. Returns one line per item: ok or why not."""
    config_path, env_path = Path(config_path), Path(env_path)
    found = {item.id: item for item in scan(config_path, workdir)}
    results = []
    for item_id in ids:
        item = found.get(item_id)
        if item is None:
            results.append({"id": item_id, "ok": False, "message": "not found any more"})
            continue
        if item.status != "new":
            results.append({"id": item_id, "ok": False, "message": f"skipped ({item.status})"})
            continue
        try:
            message = _apply_one(item, config_path, env_path)
            results.append({"id": item_id, "ok": True, "message": message})
        except (OSError, ValueError) as exc:
            results.append({"id": item_id, "ok": False, "message": str(exc)})
    return results


def _apply_one(item: Item, config_path: Path, env_path: Path) -> str:
    data = item.data
    if item.kind == "mcp":
        if not valid_name(item.name):
            raise ValueError(f"{item.name!r} is not a usable server name")
        set_table(config_path, f"mcp.{item.name}", {"command": data["command"], "enabled": data["enabled"]})
        if data["env"]:
            set_table(config_path, f"mcp.{item.name}.env", data["env"])
        return f"MCP server {item.name} added (restart Hive to start it)"
    if item.kind == "provider":
        _ensure_default_provider(config_path)
        values = {"base_url": data["base_url"], "key_env": data["key_env"], "label": data["label"]}
        if data.get("kind"):
            values["kind"] = data["kind"]
        set_table(config_path, f"providers.{item.name}", values)
        if data.get("api_key"):
            set_env(env_path, data["key_env"], data["api_key"])
        return f"provider {item.name} added"
    if item.kind == "command":
        target = HIVE_COMMANDS.expanduser()
        target.mkdir(parents=True, exist_ok=True)
        source = Path(data["path"])
        shutil.copy2(source, target / source.name)
        return f"{item.name} copied to {_shorten(target)}"
    if item.kind == "instructions":
        target = HIVE_AGENTS.expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(data["path"]), target)
        return f"copied to {_shorten(target)}"
    if item.kind == "permissions":
        hive = _hive_config(config_path)
        safety = hive.get("safety") if isinstance(hive.get("safety"), dict) else {}
        allow = list(dict.fromkeys([*(safety.get("shell_allow") or []), *data["allow"]]))
        deny = list(dict.fromkeys([*(safety.get("shell_deny") or []), *data["deny"]]))
        set_table(config_path, "safety", {"shell_allow": allow, "shell_deny": deny})
        return f"{len(data['allow'])} allow and {len(data['deny'])} deny patterns added"
    raise ValueError(f"cannot import {item.kind}")


def _ensure_default_provider(config_path: Path) -> None:
    """The first [providers.*] table would otherwise replace the implicit one.

    A config without provider tables runs on [brain] base_url as "runcomputer".
    Before adding a second provider, write that one down and pin it as the
    default, so importing never changes which model answers.
    """
    hive = _hive_config(config_path)
    if hive.get("providers"):
        return
    brain = hive.get("brain") or {}
    name = str(brain.get("provider") or "runcomputer")
    set_table(
        config_path,
        f"providers.{name}",
        {"base_url": str(brain.get("base_url") or ""), "key_env": str(brain.get("api_key_env") or "")},
    )
    set_table(config_path, "brain", {"provider": name})
