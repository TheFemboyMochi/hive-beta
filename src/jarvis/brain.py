"""Provider adapter. One chat() interface, OpenAI-compatible.

Latency notes from measurement on this provider: a fixed ~4s floor no matter the
prompt, then roughly 24 tokens/sec, with large jitter (2.8s to 28s for the same
request). Reasoning tokens are generated at the same speed and are invisible, so
keeping replies short is the only client-side lever that matters.

The connection is kept alive between turns because a fresh TLS handshake costs
real time on every call, and it is retried once if the server drops an idle
socket.
"""

from __future__ import annotations

import http.client
import json
import socket
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from .config import BrainConfig

RETRY_ON = (
    http.client.RemoteDisconnected,
    http.client.CannotSendRequest,
    ConnectionResetError,
    BrokenPipeError,
)

# Provider-side bad days. 401/402/404 are permanent for this key, so no retry.
RETRY_STATUS = (429, 500, 502, 503, 504)


def _retry_after(response: http.client.HTTPResponse) -> float:
    """Honour the server's own backoff hint, capped so a turn stays a turn."""
    value = response.getheader("Retry-After") or ""
    try:
        return min(max(float(value), 0.0), 15.0)
    except ValueError:
        return 0.0


class BrainError(RuntimeError):
    """The model could not be reached or returned something unusable."""


class TurnCancelled(Exception):
    """The user stopped the turn. Not an error: nothing is reported as failed."""


@dataclass
class ChatResult:
    message: dict[str, Any]
    elapsed_ms: int
    usage: dict[str, Any] = field(default_factory=dict)
    finish_reason: str = ""  # "length" means the provider cut the reply off


class Brain:
    def __init__(self, cfg: BrainConfig, api_key: str):
        self.cfg = cfg
        self.api_key = api_key
        parsed = urlparse(cfg.base_url)
        self._https = parsed.scheme == "https"
        self._host = parsed.hostname or ""
        self._port = parsed.port or (443 if self._https else 80)
        self._path = parsed.path.rstrip("/") + "/chat/completions"
        self._conn: http.client.HTTPConnection | None = None

    # -- connection -------------------------------------------------------
    def _connection(self) -> http.client.HTTPConnection:
        if self._conn is None:
            cls = http.client.HTTPSConnection if self._https else http.client.HTTPConnection
            self._conn = cls(self._host, self._port, timeout=self.cfg.timeout_s)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def warm(self) -> None:
        """Open the socket before the first turn so it does not pay the handshake."""
        try:
            self._connection().connect()
        except OSError:
            self._conn = None

    def _explain(self, status: int, raw: bytes, attempts: int, model: str) -> str:
        """One readable line, in the provider's own words when it has any."""
        detail = raw.decode("utf-8", "replace").strip()
        reason = detail[:200]
        try:
            payload = json.loads(detail)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                reason = str(error.get("message") or error.get("type") or reason)
            elif isinstance(error, str):
                reason = error
        said = f" Provider said: {reason}" if reason else ""
        if status == 503:
            return (
                f"{model} is temporarily unavailable (503 after {attempts} tries)."
                f"{said} Try again in a minute, or switch models in config.toml."
            )
        return f"HTTP {status} from {self.cfg.base_url}.{said}"

    # -- request ----------------------------------------------------------
    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatResult:
        # Keys starting with "_" are Hive's own (e.g. Claude's raw content kept
        # for replay); an OpenAI-compatible server must never see them.
        clean = [
            {key: value for key, value in message.items() if not key.startswith("_")}
            for message in messages
        ]
        payload: dict[str, Any] = {
            "model": model or "",
            "messages": clean,
            "temperature": self.cfg.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or self.cfg.max_output_tokens,
        }
        if tools:
            payload["tools"] = tools
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Connection": "keep-alive",
        }

        started = time.perf_counter()
        response = None
        raw = b""
        attempt = 0
        while True:
            attempt += 1
            retry_after = 0.0
            try:
                conn = self._connection()
                conn.request("POST", self._path, body, headers)
                response = conn.getresponse()
                raw = response.read()
                retry_after = _retry_after(response)
                if response.will_close:
                    self.close()
            except RETRY_ON:
                self.close()
                if attempt >= self.cfg.attempts:
                    raise BrainError("Brain connection dropped on every attempt")
                time.sleep(self.cfg.backoff_s * attempt)
                continue
            except http.client.HTTPException as exc:
                self.close()
                raise BrainError(f"Brain HTTP error: {exc}") from exc
            except socket.timeout as exc:
                self.close()
                raise BrainError(
                    f"Brain timed out after {self.cfg.timeout_s}s (provider is slow right now)"
                ) from exc
            except OSError as exc:
                self.close()
                raise BrainError(f"Brain unreachable: {exc}") from exc

            # 503 "model temporarily unavailable" is the provider's own bad day,
            # not a bad request. Retry it; a 401/402 would only burn time.
            if response.status in RETRY_STATUS and attempt < self.cfg.attempts:
                self.close()
                delay = retry_after or self.cfg.backoff_s * attempt
                time.sleep(min(delay, 15.0))
                continue
            break

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if response.status >= 400:
            raise BrainError(
                self._explain(response.status, raw, attempt, model or "the model")
            )
        try:
            parsed_body = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BrainError(f"Brain returned non-JSON: {exc}") from exc
        try:
            choice = parsed_body["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise BrainError(f"Brain response missing choices: {str(parsed_body)[:200]}") from exc
        return ChatResult(
            message=message,
            elapsed_ms=elapsed_ms,
            usage=parsed_body.get("usage") or {},
            finish_reason=str(choice.get("finish_reason") or ""),
        )
