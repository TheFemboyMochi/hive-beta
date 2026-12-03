"""Model Context Protocol servers as Hive skills.

Each `[mcp.<name>]` table in config.toml starts one local server over stdio:

    [mcp.github]
    command = ["npx", "-y", "@modelcontextprotocol/server-github"]
    env = { GITHUB_PERSONAL_ACCESS_TOKEN = "$GITHUB_TOKEN" }   # $VAR reads .env
    enabled = true
    timeout_s = 60

Every tool the server lists becomes a skill named `mcp.<server>.<tool>`. Tools
that declare `readOnlyHint` are read risk; everything else is destructive, needs
Code mode, and goes through the gate under the `[safety] mcp` setting.

Pure standard library: newline-delimited JSON-RPC 2.0 on the child's stdin and
stdout, one reader thread per server. Remote (HTTP) servers are not supported
yet; wrap them with a stdio bridge such as `mcp-remote`.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import re
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from . import __version__
from .tools.registry import Skill, SkillResult

log = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-06-18"
MAX_RESULT_CHARS = 16_000
_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


@dataclass(frozen=True)
class McpServerConfig:
    name: str
    command: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    enabled: bool = True
    timeout_s: float = 60.0


def _expand(value: str) -> str:
    """`{env:NAME}` (OpenCode) and `${NAME}` (Claude Code) read the environment."""
    import os

    return re.sub(
        r"\{env:([A-Za-z_]\w*)\}|\$\{([A-Za-z_]\w*)\}",
        lambda m: os.environ.get(m.group(1) or m.group(2), ""),
        value,
    )


def parse_servers(raw: dict) -> list[McpServerConfig]:
    """`[mcp.<name>]` tables from config.toml, skipping malformed ones."""
    servers = []
    for name, table in (raw or {}).items():
        if not isinstance(table, dict):
            continue
        command = table.get("command")
        if isinstance(command, str):
            command = command.split()
        if not command or not all(isinstance(part, str) for part in command):
            log.warning("mcp.%s has no command; skipped", name)
            continue
        env = {str(k): _expand(str(v)) for k, v in (table.get("env") or {}).items()}
        servers.append(
            McpServerConfig(
                name=_NAME_RE.sub("_", str(name)),
                command=tuple(command),
                env=env,
                cwd=str(table.get("cwd") or ""),
                enabled=bool(table.get("enabled", True)),
                timeout_s=float(table.get("timeout_s", 60)),
            )
        )
    return servers


class McpError(RuntimeError):
    pass



def resolve_command(argv: list[str]) -> list[str]:
    """On Windows `npx`, `uvx` and friends are .cmd files that CreateProcess
    will not find by bare name; look them up the way a shell would."""
    if os.name == "nt" and argv and not os.path.dirname(argv[0]):
        found = shutil.which(argv[0])
        if found:
            return [found, *argv[1:]]
    return argv

class McpClient:
    """One running server and its request/response bookkeeping."""

    def __init__(self, config: McpServerConfig):
        self.config = config
        self.proc: subprocess.Popen | None = None
        self.tools: list[dict] = []
        self.error = ""
        self._next_id = 0
        self._pending: dict[int, dict] = {}
        self._events: dict[int, threading.Event] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._reader: threading.Thread | None = None

    # -- transport ------------------------------------------------------

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        for key, value in self.config.env.items():
            # "$NAME" pulls a secret from the environment (.env is loaded at
            # startup), so tokens never have to live in config.toml.
            if value.startswith("$"):
                value = os.environ.get(value[1:], "")
            env[key] = value
        return env

    def start(self) -> None:
        try:
            self.proc = subprocess.Popen(
                resolve_command(list(self.config.command)),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=os.path.expanduser(self.config.cwd) if self.config.cwd else None,
                env=self._env(),
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as exc:
            raise McpError(f"could not start {self.config.command[0]}: {exc}") from exc
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "hive", "version": __version__},
            },
        )
        self.notify("notifications/initialized")
        self.tools = self._list_tools()

    def _list_tools(self) -> list[dict]:
        tools: list[dict] = []
        cursor = None
        for _ in range(20):
            params = {"cursor": cursor} if cursor else {}
            result = self.request("tools/list", params)
            tools.extend(item for item in result.get("tools", []) if isinstance(item, dict))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def _send(self, payload: dict) -> None:
        if self.proc is None or self.proc.stdin is None or self.proc.poll() is not None:
            raise McpError(f"{self.config.name} is not running")
        line = json.dumps(payload, ensure_ascii=False)
        with self._write_lock:
            try:
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError) as exc:
                raise McpError(f"{self.config.name}: write failed: {exc}") from exc

    def notify(self, method: str, params: dict | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._send(payload)

    def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            event = threading.Event()
            self._events[rid] = event
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        if not event.wait(timeout or self.config.timeout_s):
            with self._lock:
                self._events.pop(rid, None)
            raise McpError(f"{self.config.name}: {method} timed out")
        with self._lock:
            self._events.pop(rid, None)
            reply = self._pending.pop(rid, {})
        if "error" in reply:
            error = reply["error"] or {}
            raise McpError(f"{self.config.name}: {error.get('message') or error}")
        return reply.get("result") or {}

    def _read_loop(self) -> None:
        stream = self.proc.stdout if self.proc else None
        if stream is None:
            return
        try:
            self._read_lines(stream)
        except (OSError, ValueError):
            pass  # stop() closed the pipe under us
        # The process ended: wake anyone still waiting so they fail fast.
        with self._lock:
            for rid, event in list(self._events.items()):
                self._pending[rid] = {"error": {"message": "server exited"}}
                event.set()

    def _read_lines(self, stream) -> None:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue  # servers sometimes print banners to stdout
            if not isinstance(message, dict):
                continue
            if "method" in message and "id" in message:
                self._answer_server_request(message)
                continue
            rid = message.get("id")
            if isinstance(rid, int):
                with self._lock:
                    event = self._events.get(rid)
                    if event is not None:
                        self._pending[rid] = message
                if event is not None:
                    event.set()

    def _answer_server_request(self, message: dict) -> None:
        method = message.get("method")
        if method == "ping":
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"], "result": {}}
        elif method == "roots/list":
            reply = {"jsonrpc": "2.0", "id": message["id"], "result": {"roots": []}}
        else:
            reply = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32601, "message": f"hive does not support {method}"},
            }
        try:
            self._send(reply)
        except McpError:
            pass

    # -- tools ----------------------------------------------------------

    def call(self, tool: str, args: dict) -> SkillResult:
        try:
            result = self.request("tools/call", {"name": tool, "arguments": args or {}})
        except McpError as exc:
            return SkillResult(ok=False, summary=str(exc), error={"code": "mcp", "message": str(exc)})
        parts: list[str] = []
        for item in result.get("content") or []:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind == "text":
                parts.append(str(item.get("text", "")))
            elif kind == "resource":
                resource = item.get("resource") or {}
                parts.append(str(resource.get("text") or resource.get("uri") or ""))
            elif kind in {"image", "audio"}:
                parts.append(f"[{kind} {item.get('mimeType', '')} omitted]")
        if not parts and result.get("structuredContent") is not None:
            parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
        text = "\n".join(part for part in parts if part).strip() or "(no output)"
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + "\n... [truncated]"
        failed = bool(result.get("isError"))
        return SkillResult(
            ok=not failed,
            summary=text,
            error={"code": "mcp_tool", "message": text[:200]} if failed else None,
        )

    def stop(self) -> None:
        if self.proc is None:
            return
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.terminate()
            self.proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                self.proc.kill()
            except OSError:
                pass
        if self.proc.stdout:
            try:
                self.proc.stdout.close()
            except OSError:
                pass
        self.proc = None


def skill_name(server: str, tool: str) -> str:
    name = f"mcp.{_NAME_RE.sub('_', server)}.{_NAME_RE.sub('_', tool)}"
    return name[:64]


def tool_skill(client: McpClient, tool: dict) -> Skill:
    name = str(tool.get("name") or "")
    annotations = tool.get("annotations") or {}
    read_only = bool(annotations.get("readOnlyHint"))
    schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
    if not isinstance(schema, dict) or schema.get("type") != "object":
        schema = {"type": "object", "properties": {}}
    schema.setdefault("properties", {})
    description = str(tool.get("description") or name).strip()
    return Skill(
        name=skill_name(client.config.name, name),
        description=f"[{client.config.name} MCP] {description}"[:1000],
        parameters=schema,
        risk="read" if read_only else "destructive",
        handler=lambda args, _tool=name: client.call(_tool, args),
    )


class McpManager:
    """All configured servers. Starts them in the background, once."""

    def __init__(self, servers: list[McpServerConfig]):
        self.servers = [server for server in servers if server.enabled]
        self.clients: dict[str, McpClient] = {}
        self.errors: dict[str, str] = {}
        self.ready = threading.Event()
        self._listeners: list[Callable[[list[Skill]], None]] = []
        self._lock = threading.Lock()
        if not self.servers:
            self.ready.set()

    def start(self, background: bool = True) -> None:
        if not self.servers:
            return
        if background:
            threading.Thread(target=self._start_all, daemon=True).start()
        else:
            self._start_all()

    def _start_all(self) -> None:
        threads = [
            threading.Thread(target=self._start_one, args=(server,), daemon=True)
            for server in self.servers
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.ready.set()
        skills = self.skills()
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(skills)
            except Exception:
                log.exception("mcp listener failed")

    def _start_one(self, server: McpServerConfig) -> None:
        client = McpClient(server)
        try:
            client.start()
        except McpError as exc:
            self.errors[server.name] = str(exc)
            client.stop()
            log.warning("mcp %s failed: %s", server.name, exc)
            return
        with self._lock:
            self.clients[server.name] = client

    def on_ready(self, listener: Callable[[list[Skill]], None]) -> None:
        """Call `listener(skills)` once the servers are up (now, if they are)."""
        with self._lock:
            if not self.ready.is_set():
                self._listeners.append(listener)
                return
        listener(self.skills())

    def skills(self) -> list[Skill]:
        with self._lock:
            clients = list(self.clients.values())
        out: list[Skill] = []
        seen: set[str] = set()
        for client in clients:
            for tool in client.tools:
                skill = tool_skill(client, tool)
                if skill.name in seen:
                    continue
                seen.add(skill.name)
                out.append(skill)
        return out

    def status(self) -> list[dict]:
        rows = []
        for server in self.servers:
            client = self.clients.get(server.name)
            rows.append(
                {
                    "name": server.name,
                    "running": client is not None and client.proc is not None,
                    "tools": [t.get("name") for t in client.tools] if client else [],
                    "error": self.errors.get(server.name, ""),
                    "starting": not self.ready.is_set(),
                }
            )
        return rows

    def stop(self) -> None:
        with self._lock:
            clients = list(self.clients.values())
            self.clients.clear()
        for client in clients:
            client.stop()


__all__ = ["McpClient", "McpManager", "McpServerConfig", "parse_servers", "skill_name"]
