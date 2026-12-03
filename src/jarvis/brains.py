"""Several OpenAI-compatible endpoints behind one `chat()`.

`Brain` speaks to one endpoint; a pool routes a model name to the provider that
serves it. A name written `runcomputer/some-model` picks that provider, a plain
name uses the default one, so the old single-provider config keeps working and
adding a second key does not touch the loop.

The pool is duck-typed to `Brain`: callers keep calling `brain.chat(...)`, and
`Service` can rebuild the pool when settings change without telling anyone.
"""

from __future__ import annotations

import http.client
import json
import threading
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from .brain import Brain, BrainError, ChatResult
from .config import Config, ProviderConfig


class BrainPool:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._brains: dict[str, Brain] = {}
        self._lock = threading.Lock()

    # -- providers ------------------------------------------------------

    def resolve(self, model: str) -> tuple[str, str]:
        """`provider/model` picks a provider; anything else uses the default."""
        head, sep, tail = (model or "").partition("/")
        if sep and head in self.cfg.providers and tail:
            return head, tail
        default = self.cfg.provider()
        if (model or "").startswith("claude-") and default.kind != "anthropic":
            for provider in self.cfg.providers.values():
                if provider.kind == "anthropic":
                    return provider.name, model
        return self.cfg.default_provider, model

    def provider_for(self, model: str) -> ProviderConfig:
        return self.cfg.provider(self.resolve(model)[0])

    def brain(self, name: str = "") -> Brain:
        chosen = self.cfg.provider(name)
        with self._lock:
            cached = self._brains.get(chosen.name)
            if cached is not None:
                return cached
            key = self.cfg.key_for(chosen.name)
            if chosen.kind == "claude-code":
                from .claude_code import ClaudeCodeBrain

                made = ClaudeCodeBrain()
                self._brains[chosen.name] = made
                return made
            if chosen.kind == "anthropic":
                from .claude import ClaudeBrain

                # No key is fine here: the SDK falls back to an `ant auth login` profile.
                made = ClaudeBrain(self.cfg.brain, key, chosen.base_url)
                self._brains[chosen.name] = made
                return made
            if not key:
                raise BrainError(
                    f"no key for provider {chosen.name!r}; set {chosen.key_env} in .env"
                )
            tuning = replace(
                self.cfg.brain, base_url=chosen.base_url, api_key_env=chosen.key_env
            )
            made = Brain(tuning, key)
            self._brains[chosen.name] = made
            return made

    # -- the Brain interface --------------------------------------------

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        model: str = "",
        max_tokens: int | None = None,
    ) -> ChatResult:
        name, real = self.resolve(model or self.cfg.models.reasoner)
        return self.brain(name).chat(messages, tools, model=real, max_tokens=max_tokens)

    def warm(self) -> None:
        try:
            self.brain()
        except BrainError:
            return

    def close(self) -> None:
        with self._lock:
            for brain in self._brains.values():
                brain.close()
            self._brains.clear()

    # -- settings -------------------------------------------------------

    def catalog(self, name: str = "") -> dict[str, Any]:
        """Ask the provider what it serves. Used by the settings pane."""
        chosen = self.cfg.provider(name)
        if chosen.kind in {"anthropic", "claude-code"}:
            try:
                return self.brain(chosen.name).catalog()
            except BrainError as exc:
                return {"ok": False, "models": [], "error": str(exc)}
        key = self.cfg.key_for(chosen.name)
        if not key:
            return {"ok": False, "models": [], "error": f"no key for {chosen.key_env}"}
        parsed = urlparse(chosen.base_url)
        https = parsed.scheme == "https"
        host = parsed.hostname or ""
        port = parsed.port or (443 if https else 80)
        path = parsed.path.rstrip("/") + "/models"
        cls = http.client.HTTPSConnection if https else http.client.HTTPConnection
        try:
            conn = cls(host, port, timeout=self.cfg.brain.timeout_s)
            conn.request(
                "GET",
                path,
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            )
            response = conn.getresponse()
            body = response.read()
            status = response.status
            conn.close()
        except (OSError, http.client.HTTPException) as exc:
            return {"ok": False, "models": [], "error": f"{type(exc).__name__}: {exc}"}
        if status != 200:
            return {
                "ok": False,
                "models": [],
                "error": f"{status} from {chosen.base_url}/models",
            }
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {"ok": False, "models": [], "error": "provider did not return JSON"}
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return {"ok": False, "models": [], "error": "no model list in the reply"}
        names = sorted(
            str(row.get("id"))
            for row in rows
            if isinstance(row, dict) and row.get("id")
        )
        return {"ok": True, "models": names, "error": ""}
