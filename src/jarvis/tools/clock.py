"""clock.now: the first skill. Live machine time, read-only."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .registry import Skill, SkillResult


def _now(_args: dict[str, Any]) -> SkillResult:
    now = datetime.now().astimezone()
    return SkillResult(
        ok=True,
        summary=now.strftime("%A %d %B %Y, %H:%M"),
        data={
            "iso": now.isoformat(timespec="seconds"),
            "timezone": now.tzname(),
            "date": now.strftime("%A %d %B %Y"),
            "time": now.strftime("%H:%M"),
        },
    )


CLOCK = Skill(
    name="clock.now",
    description=(
        "Return the current local date and time on this machine, including the "
        "timezone. Use whenever the answer depends on the present moment."
    ),
    parameters={"type": "object", "additionalProperties": False, "properties": {}},
    risk="read",
    handler=_now,
)
