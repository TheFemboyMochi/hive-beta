"""Subagents: hand a focused job to a fresh context and get back one answer.

The parent conversation stays small because the subagent's twenty file reads
never enter it, only the final report does. Two kinds:

- `explore`: read-only. Find files, read code, answer a question about it.
- `general`: the parent's tools (minus subagents, todos and memory), for a
  self-contained change. Writes still go through the same permission gate and
  the same snapshots, so revert undoes them too.

Several `agent.task` calls in one round run concurrently, because the turn loop
already dispatches parallel calls on a thread pool.

The subagent uses `[models] subagent`, then `coder`, then `reasoner`.
"""

from __future__ import annotations

from typing import Any, Callable

from .registry import Skill, SkillResult

MAX_REPORT_CHARS = 8000

KINDS = ("explore", "general")

_PROMPTS = {
    "explore": (
        "You are a read-only research subagent working for another assistant. "
        "Use file.glob, file.search, file.list and file.read to answer the task. "
        "You cannot change anything. Be thorough but fast: search before reading, "
        "read only what you need. Finish with a concise report that cites file "
        "paths and line numbers; the report is all the other assistant will see."
    ),
    "general": (
        "You are a subagent working for another assistant on one self-contained "
        "task. Read files before changing them, make the change, run the checks "
        "that exist, and report exactly what you changed and what the checks "
        "said. Never claim a check passed without running it. Your final message "
        "is all the other assistant will see, so include paths and results."
    ),
}

# Never available inside a subagent: no recursion, no shared-state side effects.
_NEVER = ("agent.", "todo.", "persona.", "memory.")


def build_agent_skill(
    run: Callable[[str, str, Callable[[str], bool]], str],
) -> Skill:
    """`run(kind, prompt, allow)` executes the subagent and returns its report.

    The conversation supplies `run`, because it owns the brain, the registry,
    the workspace and the live activity trail.
    """

    def handler(args: dict[str, Any]) -> SkillResult:
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return SkillResult(
                ok=False,
                summary="agent.task needs a prompt.",
                error={"code": "invalid_args", "message": "prompt"},
            )
        kind = str(args.get("kind") or "explore").strip().lower()
        if kind not in KINDS:
            kind = "explore"

        def allow(name: str, risk: str = "read") -> bool:
            if name.startswith(_NEVER):
                return False
            if kind == "explore":
                return risk == "read"
            return True

        report = run(kind, prompt, allow)
        if len(report) > MAX_REPORT_CHARS:
            report = report[:MAX_REPORT_CHARS] + "\n... [report truncated]"
        return SkillResult(
            ok=True,
            summary=f"Subagent ({kind}) report:\n{report}",
            data={"kind": kind, "description": str(args.get("description") or "")},
        )

    return Skill(
        name="agent.task",
        description=(
            "Start a subagent with a fresh context for a focused job, and get its "
            "final report. Use kind='explore' to search and read a codebase "
            "(read-only), for example 'find where sessions are saved and explain "
            "the schema'. Use kind='general' for a self-contained change. Give it a "
            "complete brief: it cannot see this conversation. Several calls in one "
            "round run in parallel."
        ),
        parameters={
            "type": "object",
            "properties": {
                "description": {"type": "string", "description": "3-6 word label for the job."},
                "prompt": {"type": "string", "description": "The full brief for the subagent."},
                "kind": {"type": "string", "enum": list(KINDS), "description": "explore (default) or general."},
            },
            "required": ["prompt"],
        },
        risk="read",  # the subagent's own tool calls are gated one by one
        handler=handler,
    )


__all__ = ["KINDS", "build_agent_skill", "_PROMPTS"]
