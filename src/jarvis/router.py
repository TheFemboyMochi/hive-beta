"""The fast classifier. Decides intent, complexity, and which model answers.

Four roles, one decision:
  router   -> cheap model that classifies unusual turns (only in auto/model mode)
  reasoner -> the normal brain
  coder    -> optional coding brain; empty until RunComputer frees one again
  subagent -> a stronger brain for complex non-code turns, filled once Claude arrives
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .brain import Brain, BrainError
from .config import ModelsConfig, RouterConfig

ROUTER_PROMPT = Path(__file__).parent / "prompts" / "router.md"

INTENTS = ("answer", "act", "remember", "recall", "stop")

_STOP_WORDS = ("stop", "cancel", "never mind", "shut up", "be quiet", "hush")
_COMPLEX_HINTS = (
    "research", "investigate", "plan", "design", "architect", "compare",
    "analyze", "analyse", "write code", "debug", "build", "automate",
    "figure out", "work out", "summarise", "summarize", "step by step",
)
_ACT_STARTS = ("add ", "set ", "remind ", "turn ", "open ", "run ", "send ", "play ", "pause ")
_CODE_WORDS = {
    "code", "coding", "python", "javascript", "typescript", "java", "rust",
    "lua", "sql", "regex", "function", "script", "debug", "debugging", "bug",
    "exception", "traceback", "compile", "compiler", "refactor", "unity",
    "programming", "programmer", "algorithm", "class", "variable",
}
_CODE_PHRASES = ("c++", "c#", "minecraft mod", "blockbench", "pull request", "stack trace")


@dataclass(frozen=True)
class Route:
    intent: str
    complexity: str
    model: str
    reason: str
    source: str  # heuristic | model | fallback


def _heuristic(text: str) -> tuple[str, str] | None:
    lowered = text.lower().strip()
    if any(lowered == word or lowered.startswith(word + " ") for word in _STOP_WORDS):
        return "stop", "simple"
    words = lowered.split()
    complexity = "complex" if len(words) > 40 or any(h in lowered for h in _COMPLEX_HINTS) else "simple"
    if lowered.endswith("?") or lowered.startswith(("what", "who", "when", "where", "why", "how")):
        return "answer", complexity
    if any(lowered.startswith(verb) for verb in _ACT_STARTS):
        return "act", complexity
    if complexity == "complex":
        return "answer", "complex"
    return None  # unsure, hand it to the model router


class Router:
    def __init__(self, cfg: RouterConfig, models: ModelsConfig, brain: Brain):
        self.cfg = cfg
        self.models = models
        self.brain = brain
        self.prompt = ROUTER_PROMPT.read_text(encoding="utf-8")

    def _model_for(self, complexity: str, text: str = "") -> str:
        """An empty coder or subagent role simply falls through to the reasoner."""
        lowered = text.lower()
        words = set(re.findall(r"[a-z+#]+", lowered))
        is_code = (
            "```" in text
            or bool(words & _CODE_WORDS)
            or any(phrase in lowered for phrase in _CODE_PHRASES)
        )
        if is_code and self.models.coder:
            return self.models.coder
        if complexity == "complex" and self.models.subagent:
            return self.models.subagent
        return self.models.reasoner

    def route(self, text: str, history: list[dict] | None = None) -> Route:
        if not self.cfg.enabled or self.cfg.mode == "off":
            return self._route_for("answer", "simple", "router disabled", "fallback")

        verdict = _heuristic(text)
        if verdict and self.cfg.mode in ("auto", "heuristic"):
            return self._route_for(verdict[0], verdict[1], "heuristic", "heuristic", text)

        if self.cfg.mode in ("auto", "model"):
            classified = self._ask_model(text, history or [])
            if classified is not None:
                return classified

        if verdict:
            return self._route_for(
                verdict[0], verdict[1], "heuristic fallback", "heuristic", text
            )
        return self._route_for("answer", "simple", "no match", "fallback", text)

    def _route_for(
        self,
        intent: str,
        complexity: str,
        reason: str,
        source: str,
        text: str = "",
    ) -> Route:
        return Route(
            intent=intent,
            complexity=complexity,
            model=self._model_for(complexity, text),
            reason=reason,
            source=source,
        )

    def _ask_model(self, text: str, history: list[dict]) -> Route | None:
        messages: list[dict] = [{"role": "system", "content": self.prompt}]
        messages.extend(history[-2:])
        messages.append({"role": "user", "content": text})
        try:
            result = self.brain.chat(messages, model=self.models.router)
        except BrainError:
            return None
        data = _extract_json((result.message.get("content") or "").strip())
        if not data:
            return None
        intent = str(data.get("intent", "answer")).lower()
        complexity = str(data.get("complexity", "simple")).lower()
        if intent not in INTENTS:
            intent = "answer"
        if complexity not in ("simple", "complex"):
            complexity = "simple"
        return Route(
            intent=intent,
            complexity=complexity,
            model=self._model_for(complexity, text),
            reason=str(data.get("reason", ""))[:60],
            source="model",
        )


def _extract_json(raw: str) -> dict[str, Any] | None:
    cleaned = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        return None
    try:
        value = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
