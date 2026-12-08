"""The permission gate: nothing with side effects runs unasked.

Every skill declares a `risk`. Read skills pass straight through, except the
read-risk groups you can still gate (web, subagents, persona hand-offs). Write
and destructive skills stop at the gate, show exactly what they want to do, and
need a yes. `always` remembers that kind of call for the rest of the session,
so a run of small writes is one decision instead of ten.

On top of the per-group policy (`[safety]` in config.toml) sit rules that can
only make a call stricter or, for shell allow patterns, skip a question:

1. Hive's own config.toml and `protected_paths` are never written.
2. `shell_deny` patterns are refused.
3. Dangerous commands (rm -rf, sudo, git push --force, curl | sh, ...) follow
   `dangerous_commands`, and "always" is never remembered for them.
4. File writes outside the session's working directory follow
   `outside_workdir` when that is stricter than `file_writes`.
5. A command whose every part matches `shell_allow` runs without asking.
6. Otherwise the group policy decides.

Non-interactive sessions (pipes, cron, tests) cannot answer, so they deny by
default. That is deliberate: a script must never inherit a permission nobody
granted.
"""

from __future__ import annotations

import fnmatch
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .tools.registry import Skill

ONCE = "once"
ALWAYS = "always"
NO = "no"

POLICIES = ("ask", "allow", "block")
_STRICTNESS = {"allow": 0, "ask": 1, "block": 2}

# Which settings toggle owns a skill. A skill that is not listed here always
# asks, so a new side effect cannot arrive pre-approved.
GROUPS = {
    "file.write": "file_writes",
    "file.replace": "file_writes",
    "file.multi_edit": "file_writes",
    "shell.run": "shell",
    "memory.remember": "memory_writes",
    "memory.forget": "memory_writes",
    "memory.confirm": "memory_writes",
    "web.search": "web",
    "web.fetch": "web",
    "agent.task": "subagents",
    "persona.switch": "persona_switch",
}
# Read-risk groups that can still be gated. They default to allow, so a guard
# configured before these existed behaves exactly as it did.
READ_GROUP_DEFAULTS = {"web": "allow", "subagents": "allow", "persona_switch": "allow"}
WRITE_TOOLS = {"file.write", "file.replace", "file.multi_edit"}

# Commands that deserve a second look whatever the shell policy says.
DANGEROUS = [
    (re.compile(r"\brm\s+(?:-[a-zA-Z]*[rRf][a-zA-Z]*\s+|--recursive\s+|--force\s+)"), "rm -r/-f"),
    (re.compile(r"(?:^|[;&|]\s*)(?:sudo|doas|pkexec)\b"), "runs as root"),
    (re.compile(r"\bmkfs(?:\.\w+)?\b|\bwipefs\b|\bshred\b"), "wipes a disk or file"),
    (re.compile(r"\bdd\b[^|;&]*\bof="), "dd to a device or file"),
    (re.compile(r">\s*/dev/(?:sd|nvme|hd|vd)"), "writes to a block device"),
    (re.compile(r"\bgit\s+push\b[^;&|]*(?:--force\b|-f\b|--force-with-lease\b)"), "force push"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), "git reset --hard"),
    (re.compile(r"\bgit\s+clean\s+-[a-zA-Z]*f"), "git clean -f"),
    (re.compile(r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh|fish|python3?)\b"), "pipes a download into a shell"),
    (re.compile(r"\bchmod\s+-R\b|\bchown\s+-R\b"), "recursive permission change"),
    (re.compile(r":\(\)\s*\{\s*:\|:&\s*\};:"), "fork bomb"),
    (re.compile(r"\b(?:shutdown|reboot|poweroff|halt)\b"), "power off or reboot"),
    (re.compile(r"\bsystemctl\s+(?:stop|disable|mask|kill)\b"), "stops a system service"),
    (re.compile(r"\b(?:pacman\s+-R|apt(?:-get)?\s+(?:remove|purge)|dnf\s+remove|pip3?\s+uninstall|npm\s+uninstall\s+-g)\b"), "removes packages"),
    (re.compile(r"\bkill(?:all)?\s+-9\b|\bpkill\b"), "kills processes"),
    (re.compile(r"\bfind\b[^;&|]*\s-delete\b"), "find -delete"),
    # Windows: PowerShell and cmd.exe spellings of the same risks.
    (re.compile(r"\b(?:Remove-Item|ri|rm|del|erase|rmdir|rd)\b[^;&|]*\s-(?:Recurse|Force|r\b|fo\b)", re.I), "recursive or forced delete"),
    (re.compile(r"\b(?:del|erase|rmdir|rd)\b[^;&|]*\s/[sSqQ]\b"), "recursive delete"),
    (re.compile(r"\bformat(?:\.com)?\s+[a-zA-Z]:|\bdiskpart\b|\bClear-Disk\b|\bFormat-Volume\b", re.I), "wipes a disk"),
    (re.compile(r"\bStart-Process\b[^;&|]*-Verb\s+RunAs\b|\brunas\b", re.I), "runs as administrator"),
    (re.compile(r"\b(?:iwr|irm|Invoke-WebRequest|Invoke-RestMethod|curl|wget)\b[^;&]*\|\s*(?:iex|Invoke-Expression)\b", re.I), "pipes a download into a shell"),
    (re.compile(r"\b(?:Stop-Computer|Restart-Computer)\b|\bshutdown(?:\.exe)?\s+/[srpf]\b", re.I), "power off or reboot"),
    (re.compile(r"\bSet-ExecutionPolicy\b|\breg(?:\.exe)?\s+delete\b|\bRemove-ItemProperty\b[^;&|]*HK(?:LM|CU)", re.I), "changes system policy or the registry"),
    (re.compile(r"\btaskkill\b[^;&|]*/[fF]\b|\bStop-Process\b[^;&|]*-Force\b", re.I), "kills processes"),
    (re.compile(r"\b(?:Stop-Service|Set-Service)\b|\bsc(?:\.exe)?\s+(?:stop|delete|config)\b", re.I), "stops or changes a system service"),
    (re.compile(r"\b(?:winget|choco|scoop)\s+uninstall\b", re.I), "removes packages"),
]
_SPLIT = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")

Ask = Callable[[str, str, dict[str, Any]], str]


def dangerous_reason(command: str) -> str:
    for pattern, reason in DANGEROUS:
        if pattern.search(command):
            return reason
    return ""


def command_parts(command: str) -> list[str]:
    return [part.strip() for part in _SPLIT.split(command or "") if part.strip()]


def matches(command: str, patterns) -> bool:
    """True when the command, or any part of a chain, matches a pattern."""
    parts = [command.strip(), *command_parts(command)]
    return any(fnmatch.fnmatchcase(part, pattern) for part in parts for pattern in patterns)


def all_parts_match(command: str, patterns) -> bool:
    """True only when every part of a chain is covered by an allow pattern."""
    parts = command_parts(command)
    return bool(parts) and all(
        any(fnmatch.fnmatchcase(part, pattern) for pattern in patterns) for part in parts
    )


def _stricter(a: str, b: str) -> str:
    return a if _STRICTNESS.get(a, 1) >= _STRICTNESS.get(b, 1) else b


@dataclass
class Decision:
    allowed: bool
    reason: str = ""
    remembered: bool = False


@dataclass
class Guard:
    ask: Ask | None = None
    interactive: bool | None = None
    session: set[str] = field(default_factory=set)
    history: list[dict[str, Any]] = field(default_factory=list)
    policy: dict[str, str] = field(default_factory=dict)
    shell_allow: tuple[str, ...] = ()
    shell_deny: tuple[str, ...] = ()
    protected_paths: tuple[str, ...] = ()
    workspace: Any = None  # the session Workspace, for workdir and relative paths
    roots: tuple[Path, ...] = ()
    # Tools in one round run in parallel. Only one approval is put to the user
    # at a time, so two cards never fight over the same answer slot.
    _ask_lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if self.ask is None:
            self.ask = ask_terminal
        if self.interactive is None:
            self.interactive = sys.stdin.isatty()

    @classmethod
    def from_config(cls, cfg, **kwargs) -> "Guard":
        """A guard with every rule from `[safety]`, plus Hive's own config protected."""
        protected = (*cfg.safety.protected_paths, str(cfg.root / "config.toml"))
        return cls(
            policy=cfg.safety.as_policy(),
            shell_allow=cfg.safety.shell_allow,
            shell_deny=cfg.safety.shell_deny,
            protected_paths=protected,
            roots=tuple(cfg.tools.roots),
            **kwargs,
        )

    # -- policy ---------------------------------------------------------

    def group_for(self, name: str) -> str | None:
        return GROUPS.get(name) or ("mcp" if name.startswith("mcp.") else None)

    def gates(self, name: str) -> bool:
        """True for read-risk skills that still pass through the gate."""
        return self.group_for(name) in READ_GROUP_DEFAULTS

    def policy_for(self, name: str) -> str:
        group = self.group_for(name)
        default = READ_GROUP_DEFAULTS.get(group or "", "ask")
        value = str(self.policy.get(group or "", default)).strip().lower()
        return value if value in POLICIES else "ask"

    def _named(self, key: str, default: str) -> str:
        value = str(self.policy.get(key, default)).strip().lower()
        return value if value in POLICIES else "ask"

    # -- paths ----------------------------------------------------------

    def _base(self) -> Path:
        if self.workspace is not None:
            return Path(self.workspace.workdir)
        return Path(self.roots[0]) if self.roots else Path.home()

    def _target(self, args: dict[str, Any]) -> Path | None:
        raw = str(args.get("path") or "").strip()
        if not raw:
            return None
        path = Path(os.path.expanduser(raw))
        if not path.is_absolute():
            path = self._base() / path
        try:
            return path.resolve()
        except OSError:
            return None

    def _protected(self, path: Path) -> str:
        for raw in self.protected_paths:
            try:
                guard = Path(os.path.expanduser(raw)).resolve()
            except OSError:
                continue
            if path == guard or guard in path.parents:
                return raw
        return ""

    def _outside_workdir(self, path: Path) -> bool:
        if self.workspace is None:
            return False
        try:
            workdir = Path(self.workspace.workdir).resolve()
        except OSError:
            return False
        return not (path == workdir or workdir in path.parents)

    # -- the check ------------------------------------------------------

    def check(self, skill: Skill, args: dict[str, Any]) -> Decision:
        if skill.risk == "read" and not self.gates(skill.name):
            return Decision(True, "read")
        policy = self.policy_for(skill.name)
        if skill.risk == "read" and policy == "allow":
            return Decision(True, "read")
        what = skill.risk  # the phrase the approval card shows
        memory_key = skill.name
        remember = True

        if skill.name in WRITE_TOOLS:
            target = self._target(args)
            if target is not None:
                protected = self._protected(target)
                if protected:
                    return self._record(
                        skill, args, Decision(False, f"{target} is protected ({protected})")
                    )
                if self._outside_workdir(target):
                    outside = self._named("outside_workdir", "ask")
                    if _STRICTNESS[outside] > _STRICTNESS[policy]:
                        policy = outside
                        what = f"write outside the working directory: {target}"
                        memory_key = f"{skill.name}:outside"

        if skill.name == "shell.run":
            command = str(args.get("command") or "")
            if self.shell_deny and matches(command, self.shell_deny):
                return self._record(skill, args, Decision(False, "matches a shell_deny pattern"))
            danger = dangerous_reason(command)
            if danger:
                level = self._named("dangerous_commands", "ask")
                policy = _stricter(policy, level) if level != "allow" else policy
                if level == "block":
                    return self._record(
                        skill, args, Decision(False, f"dangerous command blocked: {danger}")
                    )
                if policy == "ask":
                    what = f"run a risky command ({danger})"
                    remember = False  # every risky command gets its own yes
            elif self.shell_allow and all_parts_match(command, self.shell_allow):
                if policy != "block":
                    return self._record(skill, args, Decision(True, "matches shell_allow"))

        if policy == "block":
            return self._record(skill, args, Decision(False, "blocked in settings"))
        if policy == "allow":
            return self._record(skill, args, Decision(True, "allowed in settings"))
        if remember and memory_key in self.session:
            return self._record(skill, args, Decision(True, "approved for this session"))

        if not self.interactive:
            return self._record(
                skill,
                args,
                Decision(False, "needs approval, but this session is not interactive"),
            )

        with self._ask_lock:
            # An "always" given while this call waited its turn covers it too.
            if remember and memory_key in self.session:
                return self._record(skill, args, Decision(True, "approved for this session"))
            try:
                answer = str(self.ask(skill.name, what, args) or NO).strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = NO
            except Exception as exc:  # a broken prompter must fail closed
                answer = NO
                print(f"  [approval] prompt failed: {exc}")

        if answer in {"a", "always", "all", "yes always"}:
            if remember:
                self.session.add(memory_key)
                return self._record(skill, args, Decision(True, "approved for this session", True))
            return self._record(skill, args, Decision(True, "approved once (risky commands are never remembered)"))
        if answer in {"y", "yes", "ok", "once", "1"}:
            return self._record(skill, args, Decision(True, "approved once"))
        return self._record(skill, args, Decision(False, "declined"))

    def _record(self, skill: Skill, args: dict[str, Any], decision: Decision) -> Decision:
        self.history.append(
            {
                "skill": skill.name,
                "risk": skill.risk,
                "allowed": decision.allowed,
                "reason": decision.reason,
                "args": args,
            }
        )
        return decision

    def drain(self) -> list[dict[str, Any]]:
        """Hand the decisions made during one turn to the log, then forget them."""
        records, self.history = self.history, []
        return records


def ask_terminal(name: str, risk: str, args: dict[str, Any]) -> str:
    """Ask on the real terminal. Anything other than yes is a no."""
    detail = ", ".join(f"{key}={value!r}" for key, value in args.items()) or "no arguments"
    print(f"\n  [approval] {name} wants to {risk}: {detail}")
    try:
        answer = input("  allow? [y]es once / [a]lways this session / [N]o: ")
    except (EOFError, KeyboardInterrupt):
        print()
        return NO
    return answer.strip().lower()
