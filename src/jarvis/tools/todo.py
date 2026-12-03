"""A todo list the model keeps for multi-step work.

The list lives on the session's Workspace. `todo.write` replaces it whole, the
way OpenCode's todowrite does, because a model is far better at restating a list
than at patching item 3 of it. Open items are put back into the system prompt
every round, so the plan survives history compaction. The web client shows it
live in the side panel.
"""

from __future__ import annotations

from typing import Any

from ..workspace import TODO_STATES, Workspace
from .registry import Skill, SkillResult

MAX_TODOS = 40

_MARK = {"pending": "[ ]", "in_progress": "[>]", "done": "[x]", "cancelled": "[-]"}


def render(todos: list[dict]) -> str:
    if not todos:
        return "(no todos)"
    return "\n".join(f"{_MARK.get(t['status'], '[ ]')} {t['content']}" for t in todos)


def build_todo_skills(workspace: Workspace) -> list[Skill]:
    def write(args: dict[str, Any]) -> SkillResult:
        raw = args.get("todos")
        if not isinstance(raw, list):
            return SkillResult(
                ok=False,
                summary="todos must be a list of {content, status}.",
                error={"code": "invalid_args", "message": "todos"},
            )
        clean: list[dict] = []
        for index, item in enumerate(raw[:MAX_TODOS], 1):
            if isinstance(item, str):
                item = {"content": item}
            if not isinstance(item, dict):
                continue
            content = " ".join(str(item.get("content") or "").split())[:200]
            if not content:
                continue
            status = str(item.get("status") or "pending").strip().lower().replace(" ", "_")
            if status in {"completed", "complete", "finished"}:
                status = "done"
            if status not in TODO_STATES:
                status = "pending"
            clean.append({"id": index, "content": content, "status": status})
        active = [t for t in clean if t["status"] == "in_progress"]
        saved = workspace.set_todos(clean)
        left = sum(1 for t in saved if t["status"] in {"pending", "in_progress"})
        note = ""
        if len(active) > 1:
            note = "\nKeep one item in_progress at a time."
        return SkillResult(
            ok=True,
            summary=f"Todo list saved, {left} open.\n{render(saved)}{note}",
            data={"todos": saved},
        )

    def read(args: dict[str, Any]) -> SkillResult:
        with workspace.lock:
            todos = list(workspace.todos)
        return SkillResult(ok=True, summary=render(todos), data={"todos": todos})

    return [
        Skill(
            name="todo.write",
            description=(
                "Replace the task's todo list. Use it for work with three or more "
                "steps: write the plan first, mark one item in_progress while you "
                "work on it, and mark it done as soon as it is finished. Statuses: "
                "pending, in_progress, done, cancelled."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "todos": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "content": {"type": "string"},
                                "status": {"type": "string", "enum": list(TODO_STATES)},
                            },
                            "required": ["content", "status"],
                        },
                    }
                },
                "required": ["todos"],
            },
            risk="read",  # only touches the session's own list
            handler=write,
        ),
        Skill(
            name="todo.read",
            description="Show the current todo list.",
            parameters={"type": "object", "properties": {}, "required": []},
            risk="read",
            handler=read,
        ),
    ]


__all__ = ["build_todo_skills", "render"]
