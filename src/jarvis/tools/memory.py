"""Memory skills: remember, recall, forget.

`memory.remember` is a write and goes through the permission gate. That is on
purpose: a fact should be visible in the prompt ("here is what I am about to
store") before it lands, because a bad memory is worse than no memory.
"""

from __future__ import annotations

from typing import Any

from ..memory import PROPOSED, MemoryError, MemoryStore
from .registry import Skill, SkillResult


def _remember(store: MemoryStore) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        try:
            fact, closed = store.remember(
                subject=str(args.get("subject") or "user"),
                predicate=str(args.get("predicate") or "is"),
                object=str(args.get("object") or ""),
                confidence=float(args.get("confidence", 1.0)),
                quote=str(args.get("quote") or ""),
                status=str(args.get("status") or "active"),
            )
        except (MemoryError, ValueError) as exc:
            return SkillResult(
                ok=False, summary=str(exc), error={"code": "bad_fact", "message": str(exc)}
            )
        summary = f"Remembered: {fact.line()[2:]}"
        if closed:
            summary += f" (replaced {closed} older value{'s' if closed > 1 else ''})"
        if fact.status == PROPOSED:
            summary = (
                f"Proposed, not stored yet: {fact.line()[2:]} (id {fact.id}). "
                "Ask one short question and call memory.confirm if they agree."
            )
        return SkillResult(ok=True, summary=summary, data=fact.as_dict())

    return Skill(
        name="memory.remember",
        description=(
            "Store a durable fact about the user, a person or a project. Only for "
            "things worth keeping across sessions: names, preferences, allergies, "
            "projects, birthdays, corrections. Never store credentials or passing "
            "mentions. Include the exact quote that says it."
        ),
        parameters={
            "type": "object",
            "properties": {
                "subject": {
                    "type": "string",
                    "description": "Who or what the fact is about. 'user' for the person talking, "
                    "or 'person:name', 'project:name'.",
                },
                "predicate": {
                    "type": "string",
                    "description": "Controlled relation, one from the enum.",
                    "enum": [
                        "name",
                        "likes",
                        "dislikes",
                        "prefers",
                        "uses",
                        "works_on",
                        "lives_in",
                        "owns",
                        "wants",
                        "needs",
                        "is",
                        "has",
                        "allergic_to",
                        "birthday",
                        "timezone",
                        "speaks",
                        "studies",
                        "plays",
                        "builds",
                        "knows",
                    ],
                },
                "object": {"type": "string", "description": "The value, in their words."},
                "quote": {
                    "type": "string",
                    "description": "The exact sentence that states the fact.",
                },
                "confidence": {
                    "type": "number",
                    "description": "0.0 to 1.0. Lower it for inferences.",
                },
                "status": {
                    "type": "string",
                    "enum": ["active", "proposed"],
                    "description": (
                        "Use 'active' for something they said plainly. Use 'proposed' "
                        "for an inference, a guess about someone else, or anything "
                        "health, money or relationship shaped."
                    ),
                },
            },
            "required": ["subject", "predicate", "object"],
        },
        risk="write",
        handler=handler,
    )


def _recall(store: MemoryStore) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        query = str(args.get("query") or "").strip()
        subject = args.get("subject")
        limit = int(args.get("limit", 8))
        facts = (
            store.search(query, limit=limit, subject=str(subject) if subject else None)
            if query
            else store.open_facts(subject=str(subject) if subject else None, limit=limit)
        )
        lines = [
            f"{fact.id}. {fact.subject} {fact.predicate.replace('_', ' ')} {fact.object}"
            for fact in facts
        ]
        summary = (
            "Nothing stored about that yet."
            if not lines
            else f"{len(lines)} fact(s):\n" + "\n".join(lines)
        )
        pending = store.proposed_facts(limit=5)
        if pending:
            ids = ", ".join(str(fact.id) for fact in pending)
            summary += f"\nAlso {len(pending)} proposed fact(s) waiting on a yes (ids {ids})."
        return SkillResult(ok=True, summary=summary, data=[f.as_dict() for f in facts])

    return Skill(
        name="memory.recall",
        description=(
            "Look up stored facts. Use when the user asks what you remember, or "
            "when a name or project might be in memory. This is free and local."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Words to look for."},
                "subject": {"type": "string", "description": "Optional exact subject."},
                "limit": {"type": "integer", "description": "Max rows, default 8."},
            },
            "required": [],
        },
        risk="read",
        handler=handler,
    )


def _forget(store: MemoryStore) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        closed = store.forget(
            subject=str(args["subject"]) if args.get("subject") else None,
            predicate=str(args["predicate"]) if args.get("predicate") else None,
            object=str(args["object"]) if args.get("object") else None,
        )
        if not closed:
            return SkillResult(ok=True, summary="No matching fact was open.")
        return SkillResult(
            ok=True,
            summary=f"Forgot {closed} fact{'s' if closed > 1 else ''}.",
            data={"closed": closed},
        )

    return Skill(
        name="memory.forget",
        description=(
            "Close stored facts so they stop being used. History stays in the "
            "database for undo, but retrieval ignores them. Be specific."
        ),
        parameters={
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "predicate": {"type": "string"},
                "object": {"type": "string"},
            },
            "required": ["subject"],
        },
        risk="destructive",
        handler=handler,
    )


def _confirm(store: MemoryStore) -> Skill:
    def handler(args: dict[str, Any]) -> SkillResult:
        try:
            fact_id = int(args.get("id", 0))
        except (TypeError, ValueError):
            fact_id = 0
        outcome = store.confirm(fact_id)
        if outcome is None:
            return SkillResult(
                ok=False,
                summary=f"No proposed fact with id {fact_id}.",
                error={"code": "no_such_fact", "message": fact_id},
            )
        fact, closed = outcome
        summary = f"Confirmed: {fact.line()[2:]}"
        if closed:
            summary += f" (replaced {closed} older value{'s' if closed > 1 else ''})"
        return SkillResult(ok=True, summary=summary, data=fact.as_dict())

    return Skill(
        name="memory.confirm",
        description=(
            "Promote a proposed fact after the user agrees to it. Only use it when they "
            "answered yes to the proposal, never on your own initiative."
        ),
        parameters={
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "The proposed fact id."},
            },
            "required": ["id"],
        },
        risk="write",
        handler=handler,
    )


def build_memory_skills(store: MemoryStore) -> list[Skill]:
    return [_remember(store), _recall(store), _confirm(store), _forget(store)]
