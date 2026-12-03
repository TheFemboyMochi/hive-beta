"""Skill contract and dispatch. One shape for every capability."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Callable

from .. import modes

RISK_LEVELS = ("read", "write", "destructive")


@dataclass
class SkillResult:
    ok: bool
    summary: str
    data: Any = None
    error: dict[str, Any] | None = None

    def as_payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Skill:
    name: str
    description: str
    parameters: dict[str, Any]
    risk: str
    handler: Callable[[dict[str, Any]], SkillResult]
    dry_run: Callable[[dict[str, Any]], SkillResult] | None = None

    def tool_spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class Registry:
    def __init__(self, guard=None, mode: str = modes.DEFAULT) -> None:
        self._skills: dict[str, Skill] = {}
        self.guard = guard
        self.mode = modes.parse(mode)

    def set_mode(self, mode: str) -> str:
        self.mode = modes.parse(mode)
        return self.mode

    def register(self, skill: Skill) -> None:
        if skill.risk not in RISK_LEVELS:
            raise ValueError(f"{skill.name}: unknown risk {skill.risk!r}")
        if skill.name in self._skills:
            raise ValueError(f"duplicate skill {skill.name!r}")
        self._skills[skill.name] = skill

    def get(self, name: str) -> Skill | None:
        return self._skills.get(name)

    def names(self) -> list[str]:
        return list(self._skills)

    def tool_specs(self, mode: str | None = None) -> list[dict[str, Any]]:
        chosen = self.mode if mode is None else modes.parse(mode)
        return [
            skill.tool_spec()
            for skill in self._skills.values()
            if modes.allows(chosen, skill.name, skill.risk)
        ]

    def view(self, allow: Callable[[str, str], bool]) -> "RegistryView":
        """A narrower registry over the same skills, for subagents."""
        return RegistryView(self, allow)

    def dispatch(self, name: str, args: dict[str, Any]) -> SkillResult:
        skill = self._skills.get(name)
        if skill is None:
            return SkillResult(
                ok=False,
                summary=f"No skill named {name!r}.",
                error={"code": "unknown_skill", "message": name},
            )
        if not modes.allows(self.mode, name, skill.risk):
            return SkillResult(
                ok=False,
                summary=f"{name} is not available in {modes.LABELS[self.mode]} mode.",
                error={"code": "mode", "message": self.mode},
            )
        required = skill.parameters.get("required", [])
        missing = [field for field in required if field not in args]
        if missing:
            return SkillResult(
                ok=False,
                summary=f"Missing argument(s): {', '.join(missing)}.",
                error={"code": "invalid_args", "message": missing},
            )
        # The gate sits after validation, so nobody is asked to approve a call
        # that would have failed anyway. A registry without a guard still refuses
        # side effects: silence must never mean consent.
        gated = self.guard is not None and getattr(self.guard, "gates", lambda _n: False)(name)
        if skill.risk != "read" or gated:
            if self.guard is None:
                return SkillResult(
                    ok=False,
                    summary=f"{skill.name} was blocked: no permission gate is attached.",
                    error={"code": "denied", "message": "no permission gate"},
                )
            decision = self.guard.check(skill, args)
            if not decision.allowed:
                return SkillResult(
                    ok=False,
                    summary=f"{skill.name} was blocked: {decision.reason}.",
                    error={"code": "denied", "message": decision.reason},
                )
        try:
            return skill.handler(args)
        except Exception as exc:  # a skill must never crash the loop
            return SkillResult(
                ok=False,
                summary=f"{name} failed: {exc}",
                error={"code": "handler_error", "message": str(exc)},
            )


class RegistryView:
    """Same skills, same gate, fewer of them. Dispatch refuses the rest."""

    def __init__(self, parent: Registry, allow: Callable[[str, str], bool]):
        self.parent = parent
        self.allow = allow

    @property
    def mode(self) -> str:
        return self.parent.mode

    def _allowed(self, name: str) -> bool:
        skill = self.parent.get(name)
        return skill is not None and bool(self.allow(name, skill.risk))

    def get(self, name: str) -> Skill | None:
        return self.parent.get(name) if self._allowed(name) else None

    def tool_specs(self, mode: str | None = None) -> list[dict[str, Any]]:
        return [
            spec
            for spec in self.parent.tool_specs(mode)
            if self._allowed(spec["function"]["name"])
        ]

    def dispatch(self, name: str, args: dict[str, Any]) -> SkillResult:
        if not self._allowed(name):
            return SkillResult(
                ok=False,
                summary=f"{name} is not available to this subagent.",
                error={"code": "denied", "message": "subagent"},
            )
        return self.parent.dispatch(name, args)
