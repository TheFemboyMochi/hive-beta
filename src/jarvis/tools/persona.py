"""Hand the turn to another persona.

Registered only when the loop has a live PersonaHub, so a bare registry in a
test does not grow a capability it cannot apply. The handler queues the switch;
the loop swaps the system prompt before the next model round in the same turn.
"""

from __future__ import annotations

from typing import Any

from ..personas import PersonaHub
from .registry import Skill, SkillResult


def build_switch_skill(hub: PersonaHub) -> Skill:
    keys = [persona.key for persona in hub.names()]

    def handler(args: dict[str, Any]) -> SkillResult:
        target = str(args.get("name", "")).strip()
        persona = hub.request(target)
        if persona is None:
            if hub.get(target) is not None:
                return SkillResult(ok=True, summary=f"Already speaking as {hub.current.name}.")
            return SkillResult(
                ok=False,
                summary=f"No persona named {target!r}. Choose one of: {', '.join(keys)}.",
                error={"code": "unknown_persona", "message": target},
            )
        return SkillResult(
            ok=True,
            summary=f"Handing the turn to {persona.name}.",
            data={"persona": persona.key, "name": persona.name},
        )

    return Skill(
        name="persona.switch",
        description=(
            "Hand the turn to another persona when the request clearly belongs to "
            "one of them. Keeps the conversation and memory; only the voice changes."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Persona key.",
                    "enum": keys,
                }
            },
            "required": ["name"],
        },
        risk="read",
        handler=handler,
    )
