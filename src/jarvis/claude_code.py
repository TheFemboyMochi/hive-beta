"""Claude through the local Claude Code CLI, on the user's own subscription.

Hive never touches Claude Code's login. It runs the official `claude` binary
in print mode (`claude -p`), the scripting mode Claude Code ships for exactly
this, and reads back its JSON result. Claude Code does the work with its own
tools in the session's folder; Hive only passes the conversation in and the
answer out.

Permissions are decided before the run, never during it:
- `--permission-prompts none`: nothing can stop to ask. Anything that would
  have asked is denied, and the denials are listed under the reply.
- chat and write mode: read-only. Edits and commands are switched off.
- code mode: edits follow Hive's `file_writes` setting, commands follow
  `shell`. Only "allow" lets Claude Code do it; "ask" and "deny" do not.
- `bypassPermissions` is never used.

Credentials are scrubbed from the child's environment, so an
ANTHROPIC_API_KEY in Hive's .env can never quietly bill a Console account
instead of the subscription.
"""

from __future__ import annotations

import contextvars
import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .brain import BrainError, ChatResult, TurnCancelled

# What the current turn allows. Set by Conversation around run_turn, read here.
TURN: contextvars.ContextVar["TurnContext | None"] = contextvars.ContextVar(
    "claude_code_turn", default=None
)

TIMEOUT_S = 15 * 60
MODELS = ["default", "sonnet", "opus", "haiku"]
EDIT_TOOLS = ["Edit", "Write", "NotebookEdit"]
# Never passed to the child: an API key, profile, endpoint or a parent Claude
# Code session's markers could each switch it off the subscription.
# CLAUDE_CONFIG_DIR stays: it is where Claude Code keeps its own login.
SCRUB_PREFIXES = ("ANTHROPIC_", "CLAUDE_")
SCRUB_NAMES = {"CLAUDECODE"}
KEEP_NAMES = {"CLAUDE_CONFIG_DIR"}


def child_env() -> dict[str, str]:
    return {
        k: v for k, v in os.environ.items()
        if k in KEEP_NAMES or (k not in SCRUB_NAMES and not k.startswith(SCRUB_PREFIXES))
    }
HISTORY_CHARS = 40_000
NOTE = (
    "You are answering inside H.I.V.E., a personal assistant app, through Claude Code. "
    "The text below is Hive's own briefing: who you are speaking as and what Hive knows "
    "about the user. Tool names it mentions (file.read, shell.run and so on) are Hive's, "
    "not yours; use your own tools instead. Reply in Markdown, and end with a short "
    "summary of anything you changed."
)


@dataclass(frozen=True)
class TurnContext:
    workdir: str
    mode: str
    edits: str  # Hive's file_writes policy: allow / ask / deny
    shell: str  # Hive's shell policy
    cancelled: Callable[[], bool] | None = None  # true: kill the run, the user stopped


def find_claude() -> str | None:
    """The `claude` command: on PATH, or where the installers put it."""
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    candidates = [home / ".local" / "bin" / "claude", home / ".claude" / "local" / "claude"]
    if os.name == "nt":
        appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        candidates = [
            home / ".local" / "bin" / "claude.exe",
            appdata / "npm" / "claude.cmd",
            home / ".claude" / "local" / "claude.exe",
        ]
    for path in candidates:
        if path.is_file() and (os.name == "nt" or os.access(path, os.X_OK)):
            return str(path)
    return None


def model_flag(model: str) -> list[str]:
    """Aliases and claude-* names go through; anything else is the plan's default.

    That is what makes "make default" safe: Hive's router and summaries still ask
    for their configured model names, which mean nothing to Claude Code.
    """
    name = (model or "").strip()
    if name in MODELS[1:] or name.startswith("claude-"):
        return ["--model", name]
    return []


def permission_args(ctx: TurnContext | None) -> list[str]:
    args = ["--permission-prompts", "none"]
    if ctx is None or ctx.mode != "code":
        return args + ["--disallowedTools", *EDIT_TOOLS, "Bash"]
    if ctx.edits == "allow":
        args += ["--permission-mode", "acceptEdits"]
    elif ctx.edits == "deny":
        args += ["--disallowedTools", *EDIT_TOOLS]
    if ctx.shell == "allow":
        args += ["--allowedTools", "Bash"]
    elif ctx.shell == "deny":
        args += ["--disallowedTools", "Bash"]
    return args


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def render(messages: list[dict]) -> tuple[str, str]:
    """Hive's history as (system prompt, one prompt for `claude -p`)."""
    system = "\n\n".join(_text(m.get("content")) for m in messages if m.get("role") == "system")
    turns = [
        m for m in messages
        if m.get("role") in {"user", "assistant"} and _text(m.get("content")).strip()
    ]
    if not turns or turns[-1].get("role") != "user":
        raise BrainError("Claude Code needs a message to answer")
    request = _text(turns[-1]["content"]).strip()
    earlier: list[str] = []
    used = 0
    for message in reversed(turns[:-1]):
        line = f"{'User' if message['role'] == 'user' else 'You'}: {_text(message['content']).strip()}"
        if used + len(line) > HISTORY_CHARS:
            break
        earlier.append(line)
        used += len(line)
    if not earlier:
        return system, request
    history = "\n\n".join(reversed(earlier))
    prompt = (
        "<conversation_so_far>\n" + history + "\n</conversation_so_far>\n\n"
        "The user's new message:\n\n" + request
    )
    return system, prompt


def _denials(result: dict) -> list[str]:
    out = []
    for denial in result.get("permission_denials") or []:
        if not isinstance(denial, dict):
            continue
        name = str(denial.get("tool_name") or "a tool")
        args = denial.get("tool_input") or {}
        detail = args.get("command") or args.get("file_path") or args.get("path") or ""
        out.append(f"`{name}`" + (f" ({str(detail)[:80]})" if detail else ""))
    return out


def _kill(proc: subprocess.Popen) -> None:
    """Stop the run and anything it started (its shell commands, its tools)."""
    try:
        if os.name == "posix":
            os.killpg(proc.pid, 9)
        else:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, check=False,
            )
    except OSError:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.communicate(timeout=5)
    except Exception:
        pass


def _run(
    command: list[str], prompt: str, workdir: str, env: dict[str, str],
    timeout_s: int, cancelled: Callable[[], bool] | None,
) -> subprocess.CompletedProcess:
    """`claude -p`, but stoppable: the user's Stop kills it within a moment."""
    extra: dict[str, Any] = (
        {"start_new_session": True} if os.name == "posix"
        else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    )
    proc = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", cwd=workdir, env=env, **extra,
    )
    deadline = time.monotonic() + timeout_s
    pending: str | None = prompt
    while True:
        try:
            out, err = proc.communicate(pending, timeout=0.25)
            return subprocess.CompletedProcess(command, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            pending = None  # already written; a retry must not send it twice
        if cancelled is not None and cancelled():
            _kill(proc)
            raise TurnCancelled()
        if time.monotonic() > deadline:
            _kill(proc)
            raise BrainError(f"Claude Code took longer than {timeout_s // 60} minutes and was stopped")


class ClaudeCodeBrain:
    """Duck-typed to Brain: chat(), catalog(), warm(), close()."""

    def __init__(self, binary: str | None = None, timeout_s: int = TIMEOUT_S):
        self.binary = binary
        self.timeout_s = timeout_s

    def _binary(self) -> str:
        found = self.binary or find_claude()
        if not found:
            raise BrainError(
                "Claude Code is not installed: get it from https://claude.com/claude-code "
                "and sign in once with `claude`"
            )
        return found

    def command(self, model: str, briefing: str, ctx: TurnContext | None) -> list[str]:
        # The briefing goes in a file: it is long, multi-line, and Windows caps
        # a command line at 32k characters (less through a .cmd shim).
        return [
            self._binary(), "-p",
            "--output-format", "json",
            "--no-session-persistence",
            "--append-system-prompt-file", briefing,
            *model_flag(model),
            *permission_args(ctx),
        ]

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        model: str = "",
        max_tokens: int | None = None,
    ) -> ChatResult:
        ctx = TURN.get()
        system, prompt = render(messages)
        env = child_env()
        workdir = ctx.workdir if ctx and Path(ctx.workdir).is_dir() else str(Path.home())
        handle, briefing = tempfile.mkstemp(prefix="hive-claude-", suffix=".md")
        started = time.perf_counter()
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(NOTE + ("\n\n" + system if system else ""))
            proc = _run(
                self.command(model, briefing, ctx), prompt, workdir, env,
                self.timeout_s, ctx.cancelled if ctx else None,
            )
        except OSError as exc:
            raise BrainError(f"could not start Claude Code: {exc}")
        finally:
            try:
                os.unlink(briefing)
            except OSError:
                pass
        elapsed = int((time.perf_counter() - started) * 1000)
        result: Any = {}
        out = proc.stdout.strip()
        for candidate in (out, out.splitlines()[-1] if out else ""):
            try:
                result = json.loads(candidate)
                break
            except (json.JSONDecodeError, ValueError):
                continue
        if not isinstance(result, dict) or not result:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise BrainError(f"Claude Code failed: {(detail[-1] if detail else f'exit {proc.returncode}')[:300]}")
        text = str(result.get("result") or "").strip()
        if result.get("is_error"):
            raise BrainError(f"Claude Code: {text or result.get('subtype') or 'error'}"[:400])
        denied = _denials(result)
        if denied:
            text += (
                "\n\n> Claude Code was not allowed to use: " + ", ".join(denied)
                + (
                    ". To let it, set file writes or shell to *allow* in Settings → Safety."
                    if ctx and ctx.mode == "code"
                    else ". It can only read in this mode: switch to Code mode to let it edit or run things."
                )
            )
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        return ChatResult(
            message={"role": "assistant", "content": text or "(Claude Code finished without a reply)"},
            elapsed_ms=elapsed,
            usage={k: v for k, v in usage.items() if isinstance(v, int)},
            finish_reason="stop",
        )

    def catalog(self) -> dict[str, Any]:
        if not (self.binary or find_claude()):
            return {"ok": False, "models": [], "error": "Claude Code is not installed"}
        return {"ok": True, "models": list(MODELS), "error": ""}

    def warm(self) -> None:
        return None

    def close(self) -> None:
        return None
