"""What Hive is allowed to do this turn.

A mode changes two things: the paragraph appended to the system prompt, and which
mutating tools the model is offered. Reading and searching files is always on, so
"look at this file" works in any conversation. Writing files needs Write or Code.
Running a command needs Code and a yes at the permission gate.
"""

from __future__ import annotations

DEFAULT = "chat"
MODES = ("chat", "write", "code")
LABELS = {
    "chat": "Chat",
    "write": "Write",
    "code": "Code",
}

_PROMPTS = {
    "chat": (
        "Mode: Chat. Conversation first. You can read, list and search files when "
        "they point at one, but you do not change files or run commands. If the "
        "work needs edits, say so and let them pick Write or Code."
    ),
    "write": (
        "Mode: Write. Prose work: notes, docs, READMEs, letters, fiction, UI copy. "
        "Read a file before rewriting it, then save with file.write or file.replace. "
        "Match the voice and formatting already in the document. No shell commands. "
        "No em dashes, not even in files you author."
    ),
    "code": (
        "Mode: Code. Repository work, like a build mode. Work in the session's "
        "working directory unless told otherwise. Find files with file.glob and "
        "file.search, and read a file before you change it. Prefer file.replace or "
        "file.multi_edit for edits and file.write for new files. Follow the "
        "surrounding style. Every write reports diagnostics; fix any it shows. "
        "For a task with three or more steps, keep a plan with todo.write and "
        "update it as you go. Hand broad codebase searches to agent.task with "
        "kind='explore' so the files you skim do not fill this conversation. Run "
        "tests, builds or linters with shell.run when they exist, and report what "
        "actually came back; never claim a check passed without running it. When "
        "the task is done, finish with a short report in markdown: the outcome in "
        "a sentence or two, then bullets for files changed, how to run it, checks "
        "and their results, and anything left. No em dashes in code, comments, "
        "docs or commit messages."
    ),
}

_MUTATORS = {"file.write", "file.replace", "file.multi_edit"}


def parse(value: str | None) -> str:
    """Return a known mode, falling back to chat for anything else."""
    text = str(value or "").strip().lower()
    return text if text in MODES else DEFAULT


def prompt(mode: str) -> str:
    return _PROMPTS[parse(mode)]


def allows(mode: str, tool: str, risk: str = "read") -> bool:
    """True when `tool` may be offered in `mode`.

    MCP tools are someone else's code: the read-only ones work everywhere, the
    rest are treated like a shell command and need Code mode.
    """
    chosen = parse(mode)
    if tool == "shell.run":
        return chosen == "code"
    if tool.startswith("mcp.") and risk != "read":
        return chosen == "code"
    if tool in _MUTATORS:
        return chosen in {"write", "code"}
    return True


__all__ = ["DEFAULT", "LABELS", "MODES", "allows", "parse", "prompt"]
