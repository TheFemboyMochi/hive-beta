"""Claude, through Anthropic's own Messages API.

Hive speaks the OpenAI chat shape everywhere (messages with `tool_calls`,
`role: "tool"` results, function tools). This adapter keeps that contract and
translates at the edge, so the loop, the gate and the logs never learn there is
a second wire format:

- the first system message becomes the top-level `system`; later ones become
  plain `[Hive]` notes in a user turn,
- tool names are mapped to the API's alphabet (`file.read` -> `file__read`)
  and mapped back on the way out,
- `role: "tool"` results become `tool_result` blocks in one user message,
- Claude's raw content (thinking blocks included) rides along on the returned
  message as `_claude_content` and is replayed verbatim inside the tool loop,
  so Claude keeps its reasoning between tool calls. Other providers never see
  it: `Brain` strips private keys.

Hive rebuilds the system prompt each turn and collapses old tool traffic, which
edits history. Every request therefore sets `prefix_mismatch_behavior:
"drop_block"`, so an outdated thinking block is dropped instead of failing the
turn.

Credentials: an API key from the provider's env var (ANTHROPIC_API_KEY), or,
with none set, whatever the SDK resolves itself (an `ant auth login` profile).
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from .brain import BrainError, ChatResult
from .config import BrainConfig

DEFAULT_BASE_URL = "https://api.anthropic.com"
DEFAULT_MODEL = "claude-opus-5-5"
BINDING_BETA = "thinking-binding-controls-2026-08-01"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Models that take adaptive thinking (and accept block_binding with it).
_ADAPTIVE = re.compile(r"^claude-(fable|mythos|opus-5|sonnet-5|haiku-5|opus-4-[678]|sonnet-4-6)")
# Models whose refusals can be rescued server-side with `fallbacks: "default"`.
_FALLBACKS = re.compile(r"^claude-(fable-5-[12]|opus-5-5|opus-5$|sonnet-5-5)")
_NAME_OK = re.compile(r"[^a-zA-Z0-9_-]")
_ID_OK = re.compile(r"[^a-zA-Z0-9_-]")

# Thinking counts toward max_tokens. Hive's chat budget (1024) would leave no
# room for the answer, which is exactly how the empty-reply bug happened before.
MIN_OUTPUT_TOKENS = 16000
MIN_TIMEOUT_S = 300

_FINISH = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "pause_turn": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "refusal": "refusal",
}


def api_tool_name(name: str) -> str:
    return _NAME_OK.sub("_", name.replace(".", "__"))[:128] or "tool"


def _tool_id(raw: str) -> str:
    return _ID_OK.sub("_", raw or "")[:64] or "call"


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text") or ""))
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return "" if content is None else str(content)


def _user_blocks(content: Any) -> list[dict]:
    """OpenAI user content (string or parts) as Messages API blocks."""
    if not isinstance(content, list):
        text = _text_of(content)
        return [{"type": "text", "text": text}] if text.strip() else []
    blocks: list[dict] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and str(part.get("text") or "").strip():
            blocks.append({"type": "text", "text": str(part["text"])})
        elif part.get("type") == "image_url":
            url = str((part.get("image_url") or {}).get("url") or "")
            match = re.match(r"data:(image/[\w.+-]+);base64,(.+)", url, re.S)
            if match:
                source = {"type": "base64", "media_type": match.group(1), "data": match.group(2)}
            else:
                source = {"type": "url", "url": url}
            blocks.append({"type": "image", "source": source})
    return blocks


def convert_tools(tools: list[dict] | None) -> tuple[list[dict], dict[str, str]]:
    """Function tools as Messages API tools, plus api name -> Hive name."""
    converted: list[dict] = []
    names: dict[str, str] = {}
    for tool in tools or []:
        fn = tool.get("function") if isinstance(tool, dict) else None
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        hive_name = str(fn["name"])
        api_name = api_tool_name(hive_name)
        if api_name in names:  # two names collapsed to one: keep them apart
            api_name = f"{api_name[:120]}_{len(names)}"
        names[api_name] = hive_name
        schema = fn.get("parameters") or {"type": "object", "properties": {}}
        converted.append(
            {
                "name": api_name,
                "description": str(fn.get("description") or "")[:4000],
                "input_schema": schema,
            }
        )
    return converted, names


def convert_messages(messages: list[dict]) -> tuple[str, list[dict]]:
    """OpenAI-shaped history as (system, messages) for the Messages API."""
    system = ""
    out: list[dict] = []

    def push(role: str, blocks: list[dict]) -> None:
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for index, message in enumerate(messages):
        role = message.get("role")
        if role == "system":
            text = _text_of(message.get("content"))
            if index == 0 and not system:
                system = text
            elif text.strip():
                push("user", [{"type": "text", "text": f"[Hive] {text}"}])
        elif role == "user":
            push("user", _user_blocks(message.get("content")))
        elif role == "tool":
            result = _text_of(message.get("content")) or "(no output)"
            push(
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": _tool_id(str(message.get("tool_call_id") or "")),
                        "content": result,
                    }
                ],
            )
        elif role == "assistant":
            raw = message.get("_claude_content")
            if isinstance(raw, list) and raw:
                push("assistant", [dict(block) for block in raw])
                continue
            blocks: list[dict] = []
            text = _text_of(message.get("content"))
            if text.strip():
                blocks.append({"type": "text", "text": text})
            for call in message.get("tool_calls") or []:
                fn = call.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, json.JSONDecodeError):
                    args = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": _tool_id(str(call.get("id") or "")),
                        "name": api_tool_name(str(fn.get("name") or "tool")),
                        "input": args if isinstance(args, dict) else {"value": args},
                    }
                )
            push("assistant", blocks)
    return system, _repair(out)


def _repair(messages: list[dict]) -> list[dict]:
    """Make the history valid: user first, every tool_use answered, no orphans."""
    if not messages or messages[0]["role"] != "user":
        messages.insert(0, {"role": "user", "content": [{"type": "text", "text": "(conversation continues)"}]})
    for index, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        wanted = [b["id"] for b in message["content"] if b.get("type") == "tool_use"]
        if not wanted:
            continue
        following = messages[index + 1] if index + 1 < len(messages) else None
        if following is None:
            # A dangling tool call at the end is a round still in progress; the
            # caller appends the results. Leave it.
            continue
        if following["role"] != "user":
            following = {"role": "user", "content": []}
            messages.insert(index + 1, following)
        have = {b.get("tool_use_id") for b in following["content"] if b.get("type") == "tool_result"}
        missing = [
            {"type": "tool_result", "tool_use_id": tool_id, "content": "(no result recorded)"}
            for tool_id in wanted
            if tool_id not in have
        ]
        # Results first in the user turn, as the API expects.
        following["content"][:0] = missing
    # A tool_result whose call is gone (history was trimmed) becomes plain text.
    known: set[str] = set()
    for message in messages:
        if message["role"] == "assistant":
            known.update(b["id"] for b in message["content"] if b.get("type") == "tool_use")
            continue
        fixed = []
        for block in message["content"]:
            if block.get("type") == "tool_result" and block.get("tool_use_id") not in known:
                fixed.append({"type": "text", "text": f"[earlier tool output] {_text_of(block.get('content'))}"})
            else:
                fixed.append(block)
        message["content"] = fixed or [{"type": "text", "text": "(empty)"}]
    return messages


def _as_dict(block: Any) -> dict:
    for attr in ("to_dict", "model_dump"):
        method = getattr(block, attr, None)
        if callable(method):
            try:
                return method(exclude_none=True) if attr == "model_dump" else method()
            except TypeError:
                return method()
    return dict(block)


def claude_signed_in() -> bool:
    """True when `ant auth login` has left a sign-in on this machine.

    Only checks that the profile's files exist; the tokens are never read.
    """
    import os
    from pathlib import Path

    base = os.environ.get("ANTHROPIC_CONFIG_DIR") or os.path.join(
        os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config", "anthropic"
    )
    profile = os.environ.get("ANTHROPIC_PROFILE") or "default"
    return (Path(base) / "credentials" / f"{profile}.json").is_file()


class ClaudeBrain:
    """Same `chat()` and `close()` as `Brain`, backed by the official SDK."""

    def __init__(self, cfg: BrainConfig, api_key: str = "", base_url: str = ""):
        try:
            import anthropic
        except ImportError as exc:  # optional dependency
            raise BrainError(
                "Claude needs the anthropic package: .venv/bin/pip install anthropic"
            ) from exc
        self._sdk = anthropic
        self.cfg = cfg
        url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        if url.endswith("/v1"):
            url = url[:-3]
        options: dict[str, Any] = {
            "timeout": float(max(cfg.timeout_s, MIN_TIMEOUT_S)),
            "max_retries": max(cfg.attempts - 1, 0),
        }
        if url != DEFAULT_BASE_URL:
            options["base_url"] = url
        if api_key:
            options["api_key"] = api_key
        try:
            self.client = anthropic.Anthropic(**options)
        except Exception as exc:  # no key and no `ant auth login` profile
            raise BrainError(
                "no Claude credentials: run `ant auth login`, or set ANTHROPIC_API_KEY in .env"
            ) from exc

    def warm(self) -> None:
        return

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass

    def _call(self, request: dict):
        sdk = self._sdk
        try:
            return self.client.beta.messages.create(**request)
        except sdk.AuthenticationError as exc:
            raise BrainError(
                "Claude rejected the credentials (401). Run `ant auth login` or check ANTHROPIC_API_KEY."
            ) from exc
        except sdk.PermissionDeniedError as exc:
            raise BrainError(f"Claude: this key cannot use {request['model']} (403).") from exc
        except sdk.NotFoundError as exc:
            raise BrainError(f"Claude: no model called {request['model']!r} (404).") from exc
        except sdk.RateLimitError as exc:
            raise BrainError("Claude is rate limiting this key right now. Try again in a minute.") from exc
        except sdk.BadRequestError as exc:
            raise BrainError(f"Claude refused the request: {exc.message}") from exc
        except sdk.APITimeoutError as exc:
            raise BrainError("Claude timed out. Long thinking turns can take a while; try again.") from exc
        except sdk.APIStatusError as exc:
            raise BrainError(f"Claude returned HTTP {exc.status_code}: {exc.message}") from exc
        except sdk.APIConnectionError as exc:
            raise BrainError(f"Claude unreachable: {exc}") from exc
        except TypeError as exc:
            # The SDK's way of saying it found no key, token or profile at all.
            if "authentication" not in str(exc).lower():
                raise
            raise BrainError(
                "no Claude credentials: run `ant auth login`, or set ANTHROPIC_API_KEY in .env"
            ) from exc

    def request_for(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        model: str,
        max_tokens: int | None,
    ) -> tuple[dict, dict[str, str]]:
        system, converted = convert_messages(messages)
        api_tools, names = convert_tools(tools)
        model = model or DEFAULT_MODEL
        request: dict[str, Any] = {
            "model": model,
            "max_tokens": max(int(max_tokens or 0), MIN_OUTPUT_TOKENS),
            "messages": converted,
        }
        if system:
            request["system"] = system
        if api_tools:
            request["tools"] = api_tools
        betas: list[str] = []
        if _ADAPTIVE.match(model):
            request["thinking"] = {
                "type": "adaptive",
                "block_binding": {"prefix_mismatch_behavior": "drop_block"},
            }
            betas.append(BINDING_BETA)
        if _FALLBACKS.match(model):
            request["fallbacks"] = "default"
            betas.append(FALLBACK_BETA)
        if betas:
            request["betas"] = betas
        return request, names

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        model: str | None = None,
        temperature: float | None = None,  # not sent: current Claude models reject sampling params
        max_tokens: int | None = None,
    ) -> ChatResult:
        request, names = self.request_for(messages, tools, model or "", max_tokens)
        started = time.perf_counter()
        response = self._call(request)
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        raw_blocks = [_as_dict(block) for block in response.content]
        texts: list[str] = []
        calls: list[dict] = []
        for block in raw_blocks:
            kind = block.get("type")
            if kind == "text":
                texts.append(str(block.get("text") or ""))
            elif kind == "tool_use":
                api_name = str(block.get("name") or "")
                calls.append(
                    {
                        "id": str(block.get("id") or ""),
                        "type": "function",
                        "function": {
                            "name": names.get(api_name, api_name.replace("__", ".")),
                            "arguments": json.dumps(block.get("input") or {}),
                        },
                    }
                )
        stop = str(getattr(response, "stop_reason", "") or "")
        content = "\n\n".join(t for t in texts if t.strip())
        if stop == "refusal" and not content and not calls:
            content = "Claude declined to answer that one."
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if calls:
            message["tool_calls"] = calls
        message["_claude_content"] = raw_blocks

        usage_obj = getattr(response, "usage", None)
        usage: dict[str, Any] = {}
        if usage_obj is not None:
            cached = int(getattr(usage_obj, "cache_read_input_tokens", 0) or 0)
            written = int(getattr(usage_obj, "cache_creation_input_tokens", 0) or 0)
            prompt = int(getattr(usage_obj, "input_tokens", 0) or 0) + cached + written
            completion = int(getattr(usage_obj, "output_tokens", 0) or 0)
            usage = {
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": prompt + completion,
                "cache_read_tokens": cached,
            }
        return ChatResult(
            message=message,
            elapsed_ms=elapsed_ms,
            usage=usage,
            finish_reason=_FINISH.get(stop, stop or "stop"),
        )

    def catalog(self) -> dict[str, Any]:
        try:
            names = sorted({model.id for model in self.client.models.list()})
        except TypeError:
            return {"ok": False, "models": [], "error": "no Claude credentials: run `ant auth login` or set ANTHROPIC_API_KEY"}
        except Exception as exc:
            return {"ok": False, "models": [], "error": f"{type(exc).__name__}: {exc}"[:200]}
        return {"ok": True, "models": names, "error": ""}
