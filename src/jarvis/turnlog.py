"""One JSON line per turn. Append-only, local.

Transcripts are personal, so the default record stores a hash and a length, not
the words. Flip `[logging] store_text` when you are debugging and want the actual
sentences. The file rotates at `max_bytes` and rotated files are deleted after
`retention_days`, so a year of chatting cannot quietly become a biography.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


def digest(text: str) -> str:
    """Stable short hash. Long enough to group repeats, short enough to read."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _now() -> datetime:
    return datetime.now(timezone.utc)


class TurnLog:
    def __init__(
        self,
        path: Path,
        store_text: bool = False,
        retention_days: int = 30,
        max_bytes: int = 5_000_000,
    ):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.store_text = store_text
        self.retention_days = retention_days
        self.max_bytes = max_bytes

    # -- writing ---------------------------------------------------------

    def write(
        self,
        *,
        turn: int,
        transcript: str,
        reply: str,
        tool_calls: list[str],
        model: str,
        route: str,
        llm_ms: int,
        total_ms: int,
        usage: dict | None = None,
        via: str = "text",
        persona: str = "",
        approvals: list[dict] | None = None,
    ) -> None:
        record = {
            "ts": _now().isoformat(timespec="seconds"),
            "turn": turn,
            "model": model,
            "route": route,
            "input": via,
            "llm_ms": llm_ms,
            "total_ms": total_ms,
            "tool_calls": tool_calls,
            "transcript": self._field(transcript),
            "reply": self._field(reply),
        }
        if persona:
            record["persona"] = persona
        if approvals:
            # Arguments are already shown to the user at the prompt, so the log keeps
            # the decision and the skill name but hashes the values.
            record["approvals"] = [
                {
                    "skill": entry.get("skill", ""),
                    "risk": entry.get("risk", ""),
                    "allowed": bool(entry.get("allowed", False)),
                    "args": self._field(json.dumps(entry.get("args", {}), sort_keys=True)),
                }
                for entry in approvals
            ]
        if usage:
            record["tokens"] = {
                "completion": usage.get("completion_tokens", 0),
                "prompt": usage.get("prompt_tokens", 0),
                "cached": usage.get("prompt_cache_hit_tokens", 0),
            }
        self._rotate_if_needed()
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _field(self, text: str) -> str | dict:
        if self.store_text:
            return text
        return {"sha256": digest(text), "chars": len(text)}

    # -- rotation and retention -----------------------------------------

    def rotated(self) -> list[Path]:
        """Rotated siblings, oldest first. `turns-20261202-101500.jsonl`."""
        return sorted(self.path.parent.glob(f"{self.path.stem}-*{self.path.suffix}"))

    def _rotate_if_needed(self) -> Path | None:
        if self.max_bytes <= 0 or not self.path.exists():
            return None
        if self.path.stat().st_size < self.max_bytes:
            return None
        stamp = _now().strftime("%Y%m%d-%H%M%S")
        target = self.path.with_name(f"{self.path.stem}-{stamp}{self.path.suffix}")
        suffix = 1
        while target.exists():
            suffix += 1
            target = self.path.with_name(
                f"{self.path.stem}-{stamp}-{suffix}{self.path.suffix}"
            )
        self.path.rename(target)
        return target

    def prune(self) -> int:
        """Delete rotated files older than the retention window."""
        if self.retention_days <= 0:
            return 0
        cutoff = (_now() - timedelta(days=self.retention_days)).timestamp()
        removed = 0
        for candidate in self.rotated():
            try:
                if candidate.stat().st_mtime < cutoff:
                    candidate.unlink()
                    removed += 1
            except OSError:
                continue
        return removed

    def stats(self) -> dict:
        return {
            "path": str(self.path),
            "bytes": self.path.stat().st_size if self.path.exists() else 0,
            "rotated": len(self.rotated()),
            "store_text": self.store_text,
            "retention_days": self.retention_days,
        }
