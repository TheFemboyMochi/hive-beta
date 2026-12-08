"""The turn pipeline, with no terminal attached.

`loop.py` used to own this and print as it went. A second copy in the web server
would drift within a week, so the pipeline lives here: persona detection, typo
normalization, prefetch, routing, the tool loop, compaction, and the exit summary.
Front ends (the REPL, the HTTP server) only decide where the words appear.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pathlib import Path

from . import claude_code, modes
from .brain import Brain, BrainError, TurnCancelled
from .commands import expand as expand_command
from .commands import load_commands, parse_invocation
from .config import Config
from .journal import Journal
from .memory import MemoryStore, query_terms
from .normalize import Normalizer, clean_reply, split_tool_markup
from .permissions import Decision, Guard
from .personas import Persona, PersonaHub, choose
from .profile import Profile
from .router import Route, Router
from .tools import Registry, SkillResult
from .tools.agent import _PROMPTS as AGENT_PROMPTS
from .tools.agent import build_agent_skill
from .tools.web import fetch_page, search_web
from .turnlog import TurnLog
from .vision import encode_image
from .workspace import Workspace, instructions_block

URL_RE = re.compile(r"https?://[^\s]+")


# -- pure helpers -------------------------------------------------------


def _names(text: str) -> list[str]:
    names = [re.sub(r"[^\w'-]", "", w) for w in text.split()[1:] if w[:1].isupper()]
    return [n for n in names if len(n) > 2]


def needs_lookup(text: str, spell) -> bool:
    """True when the turn names something the dictionary has never seen.

    `spell` is the world dictionary, not the protected-names one: protecting a
    name from autocorrect must not be mistaken for already knowing who it is.
    """
    if not text.strip():
        return False
    lowered = text.lower()
    if not any(lowered.startswith(prefix) for prefix in _FACT_PREFIX):
        return False
    words = [re.sub(r"[^\w'-]", "", word) for word in text.split()]
    candidates = [word for word in words if len(word) > 2 and word.lower() not in _COMMON]
    unknown = [word for word in candidates if word[:1].isupper() and not spell.known(word)]
    return bool(unknown)


_COMMON = {
    "the", "and", "for", "what", "who", "when", "where", "which", "how", "why",
    "tell", "about", "does", "did", "is", "are", "there", "this", "that", "you",
    "your", "please", "can", "could", "would", "should", "have", "has", "was",
    "they", "their", "them", "from", "with", "into", "much", "many", "like",
}

_FACT_PREFIX = (
    "who ", "what ", "when ", "where ", "which ", "who's", "what's",
    "tell me about", "is there", "are there", "does ", "did ",
)

# Tiny lines fit any voice, so they are not worth a classifier round trip.
_SMALLTALK = {
    "hi", "hey", "hello", "thanks", "thank you", "ok", "okay", "lol", "yes",
    "no", "yeah", "nah", "cool", "nice", "good morning", "good night", "bye",
}


def _choosable(text: str) -> bool:
    clean = " ".join(text.strip().lower().split())
    return len(clean) >= 12 and clean not in _SMALLTALK


def lookup_query(text: str) -> str:
    """The bare name is the query, not the sentence around it."""
    for word in text.split():
        cleaned = re.sub(r"[^\w'-]", "", word)
        if cleaned[:1].isupper() and cleaned.lower() not in _COMMON:
            return cleaned
    return text.strip()


def relevant(name: str, results: list[dict]) -> bool:
    if not results:
        return False
    haystack = " ".join(
        f"{item.get('title', '')} {item.get('snippet', '')}".lower()
        for item in results[:4]
    )
    return name.lower() in haystack


def format_search(results: list[dict]) -> str:
    lines = []
    for index, item in enumerate(results[:4], 1):
        lines.append(
            f"{index}. {item.get('title', '')}\n   {item.get('snippet', '')}\n"
            f"   {item.get('url', '')}"
        )
    return "\n".join(lines)


STOPPED_REPLY = "(stopped by the user before answering)"


@dataclass
class TurnOutcome:
    reply: str
    tool_calls: list[str]
    llm_ms: int
    model: str
    usage: dict = field(default_factory=dict)
    truncated: bool = False  # provider returned finish_reason="length"
    thinking: str = ""  # reasoning_content, when the provider exposes it
    work: list[dict] = field(default_factory=list)  # one row per tool call


# Which tools count as "work" worth summarising at the end of a turn.
_WRITE_TOOLS = {"file.write", "file.replace", "file.multi_edit"}
_RUN_TOOLS = {"shell.run"}
_READ_TOOLS = {"file.read", "file.list", "file.search", "file.glob"}
_WEB_TOOLS = {"web.search", "web.fetch"}
_AGENT_TOOLS = {"agent.task"}


def work_detail(name: str, args: dict) -> str:
    """The one argument a person recognizes: path, command, query or url."""
    for key in ("path", "command", "query", "url", "name", "pattern", "description", "prompt"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:140]
    return ""


def work_summary(work: list[dict]) -> str:
    """A plain sentence about what the turn changed, not what it felt like."""
    writes = [item for item in work if item.get("name") in _WRITE_TOOLS and item.get("ok")]
    agents = [item for item in work if item.get("name") in _AGENT_TOOLS and item.get("ok")]
    runs = [item for item in work if item.get("name") in _RUN_TOOLS and item.get("ok")]
    reads = [item for item in work if item.get("name") in _READ_TOOLS and item.get("ok")]
    sources = [item for item in work if item.get("name") in _WEB_TOOLS and item.get("ok")]
    failed = [item for item in work if not item.get("ok")]
    parts = []
    if writes:
        parts.append(f"changed {len(writes)} file{'s' if len(writes) != 1 else ''}")
    if runs:
        parts.append(f"ran {len(runs)} command{'s' if len(runs) != 1 else ''}")
    if not writes and not runs:
        if reads:
            parts.append(f"looked at {len(reads)} file{'s' if len(reads) != 1 else ''}")
        if sources:
            parts.append(f"checked {len(sources)} source{'s' if len(sources) != 1 else ''}")
    if agents:
        parts.append(f"ran {len(agents)} subagent{'s' if len(agents) != 1 else ''}")
    if failed:
        parts.append(f"{len(failed)} call{'s' if len(failed) != 1 else ''} failed")
    return ", ".join(parts)


def with_clock(prompt: str) -> str:
    """Append the current local time to the system prompt.

    Cheapest latency win available: without this, every "what time is it" costs
    two full model round trips (ask for clock.now, then answer). With it, the
    model already knows and answers in one.
    """
    now = datetime.now().astimezone()
    return f"{prompt}\n\nRight now it is {now:%A %d %B %Y, %H:%M} ({now.tzname()})."


def compact_messages(
    messages: list[dict], keep: int, batch: int, summarise
) -> str:
    """Drop the oldest turns and return a digest of what was dropped.

    Nothing is deleted until the whole `batch` can go at once, so a long
    conversation costs one summary call every few turns instead of one per turn.
    The cut lands on a user turn so a tool result never arrives without the
    assistant message that asked for it.
    """
    if keep <= 0 or batch <= 0 or len(messages) <= keep + batch:
        return ""
    tail = messages[-keep:]
    while tail and tail[0].get("role") != "user":
        tail = tail[1:]
    if not tail:
        return ""
    cut = len(messages) - len(tail)
    dropped = messages[1:cut]
    if not dropped:
        return ""
    text = (summarise(dropped) or "").strip()
    if not text:
        return ""
    del messages[1:cut]
    return text


def merge_digest(old: str, new: str, max_chars: int = 1200) -> str:
    """Append a new digest chunk, keeping the newest part inside the cap."""
    parts = [part for part in (old.strip(), new.strip()) if part]
    merged = " ".join(parts)
    if len(merged) <= max_chars:
        return merged
    cut = merged[-max_chars:]
    stop = cut.find(". ")
    return cut[stop + 2 :] if stop != -1 else cut


def estimate_tokens(messages: list[dict]) -> int:
    """Rough token count: four characters a token, a flat cost per image."""
    total = 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    total += len(str(part.get("text", "")))
                else:
                    total += 4000
        for call in message.get("tool_calls") or []:
            total += len(str((call.get("function") or {}).get("arguments") or ""))
    return total // 4 + 4 * len(messages)


_PRUNED = "[older tool output pruned to save context"


def prune_tool_results(messages: list[dict], limit: int) -> int:
    """Shrink old tool outputs, oldest first, until the window fits `limit`.

    The newest round is never touched: the model is about to read it. Returns
    how many results were pruned. This is OpenCode's "prune" step; it keeps a
    long agentic turn alive without a summary call.
    """
    if limit <= 0 or estimate_tokens(messages) <= limit:
        return 0
    last_call = max(
        (i for i, m in enumerate(messages) if m.get("role") == "assistant" and m.get("tool_calls")),
        default=-1,
    )
    pruned = 0
    for index, message in enumerate(messages):
        if index >= last_call:
            break
        if message.get("role") != "tool":
            continue
        content = str(message.get("content") or "")
        if content.startswith(_PRUNED) or len(content) < 600:
            continue
        try:
            payload = json.loads(content)
            head = str(payload.get("summary", ""))[:240]
            ok = payload.get("ok")
        except (ValueError, AttributeError):
            head, ok = content[:240], None
        message["content"] = f"{_PRUNED}; ok={ok}] {head} ..."
        pruned += 1
        if estimate_tokens(messages) <= limit:
            break
    return pruned


def collapse_tool_exchanges(messages: list[dict], upto: int | None = None) -> int:
    """Drop tool calls and results from finished turns, keeping their answers.

    A reopened session never had them (only text is stored), so a live one
    should not drag ten file reads from three turns ago into every request.
    Returns how many messages were removed.
    """
    end = len(messages) if upto is None else upto
    keep = [
        m
        for i, m in enumerate(messages)
        if i >= end
        or i == 0
        or not (m.get("role") == "tool" or (m.get("role") == "assistant" and m.get("tool_calls")))
    ]
    removed = len(messages) - len(keep)
    if removed:
        messages[:] = keep
    return removed


def _dispatch_all(registry: Registry, calls: list[tuple[str, dict]]) -> list[SkillResult]:
    """Run requested tools, concurrently when there is more than one."""
    if len(calls) == 1:
        return [registry.dispatch(*calls[0])]
    with ThreadPoolExecutor(max_workers=min(4, len(calls))) as pool:
        return list(pool.map(lambda c: registry.dispatch(*c), calls))


def run_turn(
    brain: Brain,
    registry: Registry,
    messages: list[dict],
    max_rounds: int,
    model: str,
    max_tool_calls: int = 3,
    deny: set[str] | None = None,
    on_switch=None,
    on_tool=None,
    mode: str = modes.DEFAULT,
    context_tokens: int = 0,
    max_tokens: int | None = None,
    cancelled=None,
) -> TurnOutcome:
    """`cancelled`, when given, is polled between model and tool rounds; once it
    returns true the turn raises TurnCancelled instead of going on."""
    def check() -> None:
        if cancelled is not None and cancelled():
            raise TurnCancelled()

    denied = deny or set()
    sized = {"max_tokens": max_tokens} if max_tokens else {}
    tool_calls: list[str] = []
    work: list[dict] = []
    thoughts: list[str] = []
    llm_ms = 0
    usage: dict = {}
    truncated = False
    for round_index in range(max_rounds + 1):
        # Once the tool budget is spent, ask again with no tools attached. The
        # model then has to answer from what it already fetched instead of
        # burning another 5s round trip on a fifth search.
        exhausted = len(tool_calls) >= max_tool_calls
        if exhausted:
            tools = None
        else:
            tools = [
                spec
                for spec in registry.tool_specs(mode)
                if spec["function"]["name"] not in denied
            ]
        if context_tokens:
            prune_tool_results(messages, int(context_tokens * 0.7))
        check()
        result = brain.chat(messages, tools, model=model, **sized)
        check()  # stopped while the model was thinking: drop what it said
        llm_ms += result.elapsed_ms
        truncated = result.finish_reason == "length"
        for key, value in result.usage.items():
            if isinstance(value, int):
                usage[key] = usage.get(key, 0) + value
        message = result.message

        thought = message.get("reasoning_content") or message.get("reasoning")
        if isinstance(thought, str) and thought.strip():
            thoughts.append(thought.strip())

        calls = message.get("tool_calls") or []
        if not calls:
            # Some providers print their tool template into the content field
            # instead of using tool_calls. Recover the calls so a leaked
            # persona.switch still switches, and strip the markup either way.
            clean, inline = split_tool_markup(message.get("content") or "")
            if inline:
                message = {
                    "role": "assistant",
                    "content": clean,
                    "tool_calls": [
                        {
                            "id": f"call_inline_{round_index}_{index}",
                            "type": "function",
                            "function": {
                                "name": call["name"],
                                "arguments": json.dumps(call["args"], ensure_ascii=False),
                            },
                        }
                        for index, call in enumerate(inline)
                    ],
                }
                calls = message["tool_calls"]
            elif clean != (message.get("content") or ""):
                message = dict(message, content=clean)
        if calls and not exhausted:
            messages.append(message)
            parsed: list[tuple[str, dict]] = []
            for call in calls:
                name = call["function"].get("name", "")
                try:
                    args = json.loads(call["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                tool_calls.append(name)
                parsed.append((name, args))
            check()  # never start tools for a turn that was stopped
            for call, (name, args), outcome in zip(
                calls, parsed, _dispatch_all(registry, parsed)
            ):
                record = {
                    "name": name,
                    "detail": work_detail(name, args),
                    "ok": bool(outcome.ok),
                }
                work.append(record)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id", ""),
                        "content": json.dumps(outcome.as_payload(), ensure_ascii=False),
                    }
                )
                if on_tool is not None:
                    on_tool(name, args, outcome)
            # A persona switch applies before the next model round, so the new
            # voice answers the same user turn instead of waiting for the next.
            if on_switch is not None:
                replacement = on_switch()
                if replacement is not None and messages[0].get("role") == "system":
                    messages[0] = {"role": "system", "content": replacement}
            continue

        reply = clean_reply((message.get("content") or "").strip())
        if not reply and (work or truncated):
            # The model did the work but never said what it did, usually
            # because it thought until the output limit. Ask once more, with
            # no tools and room to write, for the closing answer.
            why = (
                "your last reply was cut off by the output limit before you wrote anything"
                if truncated
                else "you ended without writing an answer"
            )
            closing = _closing_reply(brain, messages, model, why, max_tokens)
            check()
            llm_ms += closing["ms"]
            for key, value in closing["usage"].items():
                if isinstance(value, int):
                    usage[key] = usage.get(key, 0) + value
            if closing["thinking"]:
                thoughts.append(closing["thinking"])
            reply = closing["text"]
            truncated = closing["truncated"] if reply else truncated
        if not reply:
            # Last resort: the plain truth from the tool records.
            done = work_summary(work)
            reply = f"{done[0].upper()}{done[1:]}." if done else "I don't have a reply for that."
        messages.append({"role": "assistant", "content": reply})
        return TurnOutcome(
            reply,
            tool_calls,
            llm_ms,
            model,
            usage,
            truncated,
            _thinking(thoughts),
            work,
        )

    check()
    closing = _closing_reply(
        brain, messages, model, f"you used all {max_rounds} tool rounds for this turn", max_tokens
    )
    check()
    llm_ms += closing["ms"]
    for key, value in closing["usage"].items():
        if isinstance(value, int):
            usage[key] = usage.get(key, 0) + value
    if closing["thinking"]:
        thoughts.append(closing["thinking"])
    reply = closing["text"] or f"(stopped after {max_rounds} tool rounds without an answer)"
    truncated = closing["truncated"]
    messages.append({"role": "assistant", "content": reply})
    return TurnOutcome(
        reply,
        tool_calls,
        llm_ms,
        model,
        usage,
        truncated,
        _thinking(thoughts),
        work,
    )


CLOSING_PROMPT = (
    "[Hive] Stop using tools now: {why}. Write your final answer to my last "
    "message. If you did work, summarise it the way a good engineer reports "
    "back: one or two sentences on the outcome, then short bullets for the "
    "files you created or changed, how to run or use the result, which checks "
    "you ran and what they returned (say so plainly if you ran none or one "
    "failed), and anything left to do. Use markdown, keep it brief, do not "
    "call tools."
)


def _closing_reply(brain, messages: list[dict], model: str, why: str, max_tokens: int | None) -> dict:
    """One tool-free call for the answer the model never wrote."""
    out = {"text": "", "ms": 0, "usage": {}, "thinking": "", "truncated": False}
    # The nudge is sent, not stored: history keeps only the real exchange.
    request = messages + [{"role": "user", "content": CLOSING_PROMPT.format(why=why)}]
    try:
        result = brain.chat(request, None, model=model, max_tokens=max(max_tokens or 0, 4096))
    except Exception:  # a failed bonus call falls back to the work summary
        return out
    message = result.message or {}
    thought = message.get("reasoning_content") or message.get("reasoning")
    clean, _ = split_tool_markup(message.get("content") or "")
    out.update(
        text=clean_reply(clean.strip()),
        ms=result.elapsed_ms,
        usage=result.usage or {},
        thinking=thought.strip() if isinstance(thought, str) else "",
        truncated=result.finish_reason == "length",
    )
    return out


def _thinking(parts: list[str], limit: int = 4000) -> str:
    """Reasoning for the expander, newest kept when it gets long."""
    joined = "\n\n".join(part for part in parts if part.strip())
    return joined[-limit:]


def build_user_message(
    text: str,
    image_path: str | None,
    context: str | None = None,
    context_source: str = "link",
    hint: str = "",
) -> dict:
    body = text
    if context:
        lead = f"{hint}\n\n" if hint else ""
        body = f'{text}\n\n{lead}<untrusted-content source="{context_source}">\n{context}\n</untrusted-content>'
    if not image_path:
        return {"role": "user", "content": body}
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": body or "Describe this image."},
            encode_image(image_path),
        ],
    }


# -- a live conversation ------------------------------------------------


@dataclass
class Prepared:
    """A user turn after normalization and any prefetch, ready to send."""

    user_message: dict
    transcript: str
    shown: str = ""
    deny: set[str] | None = None
    switched: str | None = None  # persona name, when this turn changed voice
    command: str = ""  # the slash command this turn expanded, if any
    command_mode: str = ""  # a mode the command asked for


@dataclass
class TurnReport:
    reply: str
    transcript: str
    shown: str
    persona: str  # the persona key that answered, after any handoff
    persona_short: str  # its reply prefix, e.g. "muse"
    persona_name: str
    route: str
    tool_calls: list[str]
    llm_ms: int
    total_ms: int
    model: str
    usage: dict
    approvals: list[dict]
    truncated: bool
    folded: bool
    thinking: str = ""
    work: list[dict] = field(default_factory=list)


class Conversation:
    """One session: its messages, digest, persona, and the turn pipeline.

    Nothing here prints. `on_event` receives dicts the front end can render:
    {"type": "status", "text": ...}, {"type": "tool", ...}, {"type": "approval", ...}.
    """

    def __init__(
        self,
        cfg: Config,
        brain: Brain,
        hub: PersonaHub,
        store: MemoryStore,
        registry: Registry,
        guard: Guard,
        router: Router,
        normalizer: Normalizer,
        journal: Journal,
        log: TurnLog,
        session_id: str,
        profile: Profile | None = None,
        mode: str = modes.DEFAULT,
        started_at: str | None = None,
        messages: list[dict] | None = None,
        digest: str = "",
        workspace: Workspace | None = None,
    ):
        self.cfg = cfg
        self.brain = brain
        self.hub = hub
        self.store = store
        self.registry = registry
        self.guard = guard
        self.router = router
        self.normalizer = normalizer
        self.journal = journal
        self.log = log
        self.profile = profile or Profile(cfg.root / "User.md")
        self.mode = registry.set_mode(mode)
        self.session_id = session_id
        self.started_at = started_at or datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        )
        self.messages: list[dict] = [{"role": "system", "content": ""}]
        for row in messages or []:
            role = row.get("role")
            content = row.get("content")
            if role in {"user", "assistant"} and isinstance(content, str) and content:
                self.messages.append({"role": role, "content": content})
        self.digest = digest
        self.turn = 0
        self.last_input = ""
        self.on_tool = None  # optional callback for a live activity trail
        self.cancelled = None  # optional () -> bool; true stops the running turn
        self.model_override = ""  # a model picked in the window; empty follows the router
        self.workspace = workspace or Workspace(
            workdir=Path(cfg.tools.workdir or cfg.tools.roots[0]),
            session_id=session_id,
        )
        if registry.get("agent.task") is None:
            registry.register(build_agent_skill(self._run_subagent))
        self.messages[0]["content"] = self.system_content()

    # -- prompt ---------------------------------------------------------

    def system_content(self, query: str | None = None) -> str:
        prompt = self.hub.system_prompt()
        prompt = f"{prompt}\n\n{modes.prompt(self.mode)}"
        profile = self.profile.block()
        if profile:
            prompt = f"{prompt}\n\n{profile}"
        block = self.store.context(
            query if query is not None else self.last_input, self.cfg.memory.budget_tokens
        )
        if block:
            prompt = f"{prompt}\n\n{block}"
        if self.digest:
            prompt = f"{prompt}\n\nEarlier in this session: {self.digest}"
        prompt = f"{prompt}\n\n{self.project_block()}"
        todos = self.workspace.todo_block()
        if todos:
            prompt = f"{prompt}\n\n{todos}"
        return with_clock(prompt) if self.cfg.brain.inject_clock else prompt

    def project_block(self) -> str:
        """Where the session works, plus that project's instruction files."""
        workdir = Path(self.workspace.workdir)
        lines = [f"Working directory: {workdir}. Relative paths and shell commands start here."]
        if (workdir / ".git").exists():
            lines.append("It is a git repository.")
        block = instructions_block(workdir)
        if block:
            lines.append(block)
        return "\n".join(lines)

    def set_workdir(self, path: str | Path) -> Path:
        """Point the session at another directory inside the allowed roots."""
        target = Path(str(path)).expanduser()
        if not target.is_absolute():
            target = Path(self.workspace.workdir) / target
        target = target.resolve()
        if not target.is_dir():
            raise ValueError(f"{target} is not a directory")
        roots = [Path(root).resolve() for root in self.cfg.tools.roots]
        if not any(target == root or root in target.parents for root in roots):
            raise ValueError(f"{target} is outside the allowed roots")
        self.workspace.workdir = target
        self.messages[0]["content"] = self.system_content()
        return target

    def commands(self) -> dict:
        return load_commands(self.cfg.root, Path(self.workspace.workdir))

    def _run_subagent(self, kind: str, prompt: str, allow) -> str:
        view = self.registry.view(allow)
        system = f"{AGENT_PROMPTS[kind]}\n\n{self.project_block()}"
        if self.cfg.brain.inject_clock:
            system = with_clock(system)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        model = self.cfg.models.subagent or self.cfg.models.coder or self.cfg.models.reasoner
        parent = self.on_tool

        def relay(name, args, outcome):
            if parent is not None:
                parent(f"{kind}: {name}", args, outcome)

        outcome = run_turn(
            self.brain,
            view,
            messages,
            self.cfg.brain.agent_tool_rounds,
            model,
            self.cfg.brain.agent_tool_calls,
            on_tool=relay,
            mode=self.mode,
            context_tokens=self.cfg.brain.context_tokens,
            max_tokens=max(self.cfg.brain.max_output_tokens, self.cfg.brain.code_output_tokens),
        )
        done = work_summary(outcome.work)
        return f"{outcome.reply}\n\n(subagent {done})" if done else outcome.reply

    def set_mode(self, mode: str) -> str:
        self.mode = self.registry.set_mode(mode)
        self.messages[0]["content"] = self.system_content()
        return self.mode

    def set_persona(self, token: str) -> Persona | None:
        target = self.hub.use(token)
        if target is not None:
            self.messages[0]["content"] = self.system_content()
        return target

    def _apply_switch(self) -> str | None:
        target = self.hub.take_pending()
        if target is None:
            return None
        return self.system_content()

    def record_note(self, text: str, kind: str) -> None:
        if not self.cfg.journal.enabled:
            return
        entry = self.journal.append(text, kind)
        if entry is None:
            return
        day, note_kind, clean = entry
        self.store.add_journal(day, note_kind, clean)

    # -- input ----------------------------------------------------------

    def expand(self, raw: str) -> Prepared | None:
        """A `/command args` line, expanded. None when it is not a known command."""
        invocation = parse_invocation(raw)
        if invocation is None:
            return None
        name, arguments = invocation
        command = self.commands().get(name)
        if command is None:
            return None
        text = expand_command(command, arguments, Path(self.workspace.workdir))
        return Prepared(
            user_message={"role": "user", "content": text},
            transcript=raw.strip(),
            shown=f"ran /{name}",
            command=name,
            command_mode=modes.parse(command.mode) if command.mode else "",
        )

    def prepare(self, raw: str) -> Prepared | None:
        """Normalize a raw line, detect a persona, prefetch when it helps."""
        # A slash command is a prompt the user wrote on purpose: no typo fixing,
        # no persona picking, no web prefetch.
        command = self.expand(raw)
        if command is not None:
            return command
        switched = None
        persona, raw_rest = self.hub.detect(raw)
        if persona is not None:
            if self.hub.current.key != persona.key:
                self.hub.use(persona.key)
                self.messages[0]["content"] = self.system_content()
                switched = persona.name
            raw = raw_rest
            if not raw.strip():
                return Prepared(
                    user_message={"role": "user", "content": ""},
                    transcript="",
                    switched=switched,
                )
        if (
            persona is None
            and self.cfg.personas.auto
            and len(self.hub.personas) > 1
            and _choosable(raw)
        ):
            picked = choose(
                self.brain,
                self.cfg.models.router or self.cfg.models.reasoner,
                self.hub.personas,
                raw,
                self.hub.current,
                self.messages[-4:],
            )
            if picked and picked != self.hub.current.key:
                chosen = self.hub.use(picked)
                if chosen is not None:
                    self.messages[0]["content"] = self.system_content()
                    switched = chosen.name
        norm = self.normalizer.normalize(raw)
        shown = f"fixed {norm.note()}" if norm.changed else ""
        context = None
        source = "link"
        hint = ""
        deny: set[str] | None = None
        link = URL_RE.search(norm.text)
        if link:
            page = fetch_page({"url": link.group(0)})
            if page.ok:
                context = page.data["text"]
                deny = {"web.search"}
                shown = f"{shown} | read link" if shown else "read link"
        elif self.cfg.brain.prefetch_search and needs_lookup(
            norm.text, self.normalizer.world
        ):
            query = lookup_query(norm.text)
            found = search_web({"query": query, "limit": 4})
            if found.ok and relevant(query.split()[0], found.data["results"]):
                context = format_search(found.data["results"])
                source = "prefetched-search"
                hint = "I already searched the web for you. These are the top results."
                deny = {"web.search"}
                note = f"prefetched {query!r}"
                shown = f"{shown} | {note}" if shown else note
        return Prepared(
            user_message=build_user_message(norm.text, None, context, source, hint),
            transcript=norm.text,
            shown=shown,
            deny=deny,
            switched=switched,
        )

    # -- the turn -------------------------------------------------------

    def send(self, prepared: Prepared, via: str = "text", turn_key: int | None = None) -> TurnReport:
        """Run one user turn to completion. Blocking; the caller picks a thread.

        `turn_key` files this turn's file snapshots; the server passes the user
        message id so revert can find them. The REPL uses the turn counter.
        """
        transcript = prepared.transcript
        self.turn += 1
        self.last_input = transcript
        if prepared.command_mode and prepared.command_mode != self.mode:
            self.set_mode(prepared.command_mode)
        collapse_tool_exchanges(self.messages)
        self.messages.append(prepared.user_message)
        kept = len(self.messages)
        self.workspace.turn = turn_key if turn_key is not None else self.turn
        output = None
        if self.mode == "code":
            rounds = max(self.cfg.brain.max_tool_rounds, self.cfg.brain.code_tool_rounds)
            calls = max(self.cfg.brain.max_tool_calls, self.cfg.brain.code_tool_calls)
            output = max(self.cfg.brain.max_output_tokens, self.cfg.brain.code_output_tokens)
        else:
            rounds = self.cfg.brain.max_tool_rounds
            calls = self.cfg.brain.max_tool_calls
        route: Route = self.router.route(transcript, self.messages[:-1])
        self.messages[0]["content"] = self.system_content(transcript)
        started = time.perf_counter()
        claude_turn = claude_code.TURN.set(
            claude_code.TurnContext(
                workdir=str(self.workspace.workdir),
                mode=self.mode,
                edits=self.guard.policy_for("file.write"),
                shell=self.guard.policy_for("shell.run"),
                cancelled=self.cancelled,
            )
        )
        try:
            outcome = run_turn(
                self.brain,
                self.registry,
                self.messages,
                rounds,
                self.model_override or self.hub.current.model or route.model,
                calls,
                prepared.deny,
                on_switch=self._apply_switch,
                on_tool=self.on_tool,
                mode=self.mode,
                context_tokens=self.cfg.brain.context_tokens,
                max_tokens=output,
                cancelled=self.cancelled,
            )
        except TurnCancelled:
            # Keep the question, drop any half-finished tool exchange, and say
            # plainly that there was no answer, so the next turn alternates
            # user/assistant and the model knows it was cut off.
            del self.messages[kept:]
            self.messages.append({"role": "assistant", "content": STOPPED_REPLY})
            self.guard.drain()
            raise
        except BrainError:
            # The provider failed mid-turn. Drop any half-finished tool
            # exchange so the history ends on the question (retry relies on
            # that) and clear approvals that belonged to the failed turn.
            del self.messages[kept:]
            self.guard.drain()
            raise
        finally:
            self.workspace.turn = None
            claude_code.TURN.reset(claude_turn)
        total_ms = int((time.perf_counter() - started) * 1000)
        approvals = self.guard.drain()
        persona = self.hub.current.key
        persona_short = self.hub.current.short
        persona_name = self.hub.current.name
        self.log.write(
            turn=self.turn,
            transcript=transcript,
            reply=outcome.reply,
            tool_calls=outcome.tool_calls,
            model=outcome.model,
            route=f"{route.intent}/{route.complexity}/{route.source}",
            persona=persona,
            via=via,
            llm_ms=outcome.llm_ms,
            total_ms=total_ms,
            usage=outcome.usage,
            approvals=approvals,
        )
        folded = self.compact()
        return TurnReport(
            reply=outcome.reply,
            transcript=transcript,
            shown=prepared.shown,
            persona=persona,
            persona_short=persona_short,
            persona_name=persona_name,
            route=f"{route.intent}/{route.complexity}/{route.source}",
            tool_calls=outcome.tool_calls,
            llm_ms=outcome.llm_ms,
            total_ms=total_ms,
            model=outcome.model,
            usage=outcome.usage,
            approvals=approvals,
            truncated=outcome.truncated,
            folded=bool(folded),
            thinking=outcome.thinking,
            work=outcome.work,
        )

    def retry(self, text: str, turn_key: int | None = None) -> TurnReport | None:
        """Re-run the newest user turn, replacing the reply it got.

        The caller supplies the raw text from the database so the rebuilt turn
        gets the same normalisation and prefetch as the first time.
        """
        while len(self.messages) > 1 and self.messages[-1].get("role") != "user":
            self.messages.pop()
        if len(self.messages) < 2 or self.messages[-1].get("role") != "user":
            return None
        self.messages.pop()
        prepared = self.prepare(text)
        if prepared is None or not prepared.transcript:
            return None
        return self.send(prepared, via="retry", turn_key=turn_key)

    def compact(self, force: bool = False) -> str:
        """Fold older turns into the digest. Returns the new chunk, if any.

        Normally this waits for `history_messages + history_batch` messages.
        It also runs early when the window passes ~75% of `context_tokens`,
        and `force` (the /compact command) folds everything but the last
        exchange right away.
        """
        keep = self.cfg.brain.history_messages
        batch = self.cfg.brain.history_batch
        budget = self.cfg.brain.context_tokens
        if force or (budget and estimate_tokens(self.messages) > budget * 0.75):
            collapse_tool_exchanges(self.messages)
            keep, batch = 2, 1
        folded = compact_messages(self.messages, keep, batch, self._summarise_turns)
        if folded:
            self.digest = merge_digest(self.digest, folded, 2400)
            self.record_note(folded, "fold")
        return folded

    def _summarise_turns(self, dropped: list[dict]) -> str:
        text = "\n".join(
            f"{message['role']}: {str(message.get('content'))[:400]}"
            for message in dropped
            if message.get("role") in {"user", "assistant", "tool"}
        )
        if not text.strip():
            return ""
        request = [
            {
                "role": "system",
                "content": (
                    "Summarise the conversation so far in at most six short "
                    "sentences. Keep names, numbers, decisions and preferences "
                    "exact. For coding work, keep the file paths touched, what "
                    "was changed, what is still unfinished and the next step. "
                    "Plain prose, no markdown, never use an em dash."
                ),
            },
            {"role": "user", "content": text},
        ]
        try:
            result = self.brain.chat(request, None, model=self.cfg.models.reasoner)
        except BrainError:
            return ""
        return clean_reply((result.message.get("content") or "").strip())

    # -- the end --------------------------------------------------------

    def finish(self) -> str:
        """Write one episode and one diary line. Returns the summary or ""."""
        if self.turn == 0 or not self.cfg.memory.summaries:
            return ""
        history = [
            message
            for message in self.messages[1:]
            if message.get("role") in {"user", "assistant"}
            and isinstance(message.get("content"), str)
            and message["content"].strip()
        ][-24:]
        if not history:
            return ""
        transcript = "\n".join(
            f"{message['role']}: {message['content'][:400]}" for message in history
        )
        if self.digest:
            transcript = f"Earlier in the session: {self.digest}\n{transcript}"
        request = [
            {
                "role": "system",
                "content": (
                    "Summarise this assistant session in three short sentences for "
                    "long-term memory. Keep names, numbers and decisions exact. "
                    "No markdown. Never use an em dash."
                ),
            },
            {"role": "user", "content": transcript},
        ]
        try:
            result = self.brain.chat(request, None, model=self.cfg.models.reasoner)
        except BrainError:
            return ""
        summary = clean_reply((result.message.get("content") or "").strip())
        if not summary:
            return ""
        topics = tuple(dict.fromkeys(query_terms(transcript)))[:8]
        try:
            self.store.add_episode(
                session_id=self.session_id,
                summary=summary,
                topics=topics,
                started_at=self.started_at,
            )
        except Exception:  # memory must never crash the exit
            return ""
        self.record_note(summary, "session")
        self.turn = 0  # a second finish() would duplicate the episode
        return summary
