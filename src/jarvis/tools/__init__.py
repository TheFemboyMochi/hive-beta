"""The skill registry. Add a file, register it here, nothing else changes."""

from __future__ import annotations

from pathlib import Path

from ..personas import PersonaHub
from .clock import CLOCK
from .files import build_file_skills
from .memory import build_memory_skills
from .persona import build_switch_skill
from .registry import Registry, RegistryView, Skill, SkillResult
from .todo import build_todo_skills
from .web import WEB_FETCH, WEB_SEARCH


def build_registry(
    persona_hub: PersonaHub | None = None,
    guard=None,
    store=None,
    roots=None,
    mode: str = "code",
    workspace=None,
    diagnostics=None,
    extra=None,
) -> Registry:
    registry = Registry(guard=guard, mode=mode)
    registry.register(CLOCK)
    registry.register(WEB_SEARCH)
    registry.register(WEB_FETCH)
    for skill in build_file_skills(roots or [Path.home()], workspace, diagnostics):
        registry.register(skill)
    if workspace is not None:
        for skill in build_todo_skills(workspace):
            registry.register(skill)
    if persona_hub is not None:
        registry.register(build_switch_skill(persona_hub))
    if store is not None:
        for skill in build_memory_skills(store):
            registry.register(skill)
    for skill in extra or []:
        if registry.get(skill.name) is None:
            registry.register(skill)
    return registry


__all__ = ["Registry", "RegistryView", "Skill", "SkillResult", "build_registry"]
