"""Beta feedback: write it down first, forward it if a webhook is set.

The window has a feedback button, and a tester should never see "send failed"
for a note that was actually typed. Every note lands as one JSON file under
`data/feedback/`, and only then is the optional webhook tried. No address, no
account, no third party required for the local path to work.

Three delivery shapes, picked from the webhook URL unless forced:

- Discord webhook: `{"content": ...}` so it shows up as a readable message.
- ntfy topic: plain text with a `Title` header, so it pushes to a phone.
- Anything else: the raw JSON note, for a Worker or a small server of your own.

Every note records `sent`. A note that fails to forward stays `false` on disk,
which is what `flush()` retries, so a webhook added or fixed later still
delivers the notes written before it worked.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from . import __version__

MAX_TEXT = 8000
VERSION = __version__
FORMATS = ("auto", "json", "discord", "ntfy")


def _detect(webhook: str) -> str:
    host = (urlparse(webhook).hostname or "").lower()
    if host in {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}:
        return "discord"
    if host == "ntfy.sh" or host.endswith(".ntfy.sh"):
        return "ntfy"
    return "json"


def _as_text(note: dict) -> str:
    # What a human reads in the channel. The machine fields (session, persona,
    # mode, page) stay in the JSON on disk, not in the message.
    lines = [note["text"]]
    if note.get("contact"):
        lines.append(f"contact: {note['contact']}")
    lines.append(f"version {note['version']} at {note['at']}")
    return "\n".join(lines)


def format_request(
    webhook: str, note: dict, forced: str = "auto"
) -> tuple[str, bytes, dict[str, str]]:
    """The URL, body and headers for one note. Pure, so it can be tested."""
    kind = forced if forced in {"json", "discord", "ntfy"} else _detect(webhook)
    text = _as_text(note)
    if kind == "discord":
        # Discord caps content at 2000 characters and pings anyone mentioned,
        # so the tester's text cannot trigger a real mention.
        body = {
            "content": text[:1900],
            "username": "Hive feedback",
            "allowed_mentions": {"parse": []},
        }
        return (
            webhook,
            json.dumps(body, ensure_ascii=False).encode("utf-8"),
            {"Content-Type": "application/json"},
        )
    if kind == "ntfy":
        # ntfy shows the body as the message and reads Title/Tags as metadata.
        return (
            webhook,
            text[:4000].encode("utf-8"),
            {
                "Content-Type": "text/plain; charset=utf-8",
                "Title": "Hive feedback",
                "Tags": "speech_balloon",
            },
        )
    return (
        webhook,
        json.dumps(note, ensure_ascii=False).encode("utf-8"),
        {"Content-Type": "application/json"},
    )


# GitHub answers 414 past roughly 8k of URL; leave room for the title and host.
ISSUE_BODY_MAX = 6000


def issue_url(repo: str, note: dict) -> str:
    """A pre-filled "new issue" link on a GitHub repo, or "" if `repo` is not one.

    This is the no-secret path: a public build cannot carry a webhook safely,
    but anyone can open a link. The tester reviews it and presses submit.
    """
    parsed = urlparse(str(repo or "").strip())
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != "github.com":
        return ""
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return ""
    owner, name = parts[0], parts[1].removesuffix(".git")
    text = str(note.get("text") or "").strip()
    first = text.splitlines()[0] if text else "feedback"
    title = f"Feedback: {first[:80]}"
    lines = [text[:ISSUE_BODY_MAX], "", "---", f"version {note.get('version', VERSION)}"]
    context = note.get("context") or {}
    for key in ("mode", "persona", "page"):
        if context.get(key):
            lines.append(f"{key}: {context[key]}")
    if note.get("contact"):
        lines.append(f"contact: {note['contact']}")
    query = urlencode({"title": title, "body": "\n".join(lines), "labels": "feedback"})
    return f"https://github.com/{owner}/{name}/issues/new?{query}"


class Feedback:
    def __init__(
        self,
        directory: Path,
        webhook: str = "",
        timeout_s: float = 6.0,
        fmt: str = "auto",
        issues: str = "",
    ):
        self.directory = Path(directory)
        self.webhook = str(webhook or "").strip()
        self.timeout_s = timeout_s
        self.fmt = fmt if fmt in FORMATS else "auto"
        self.issues = str(issues or "").strip()

    @property
    def target(self) -> str:
        return self.fmt if self.fmt != "auto" else _detect(self.webhook)

    def _send(self, note: dict) -> tuple[bool, str]:
        """POST one note. Returns (sent, error). Never raises."""
        if not self.webhook:
            return False, ""
        try:
            url, body, headers = format_request(self.webhook, note, self.fmt)
            # Discord sits behind Cloudflare, which answers the default
            # Python-urllib agent with a 403 "error code: 1010". Any honest
            # agent string gets through.
            headers.setdefault("User-Agent", f"Hive/{VERSION}")
            request = Request(url, data=body, method="POST", headers=headers)
            with urlopen(request, timeout=self.timeout_s) as response:
                return 200 <= int(response.status) < 300, ""
        except Exception as exc:  # a broken webhook must not eat the note
            return False, f"{type(exc).__name__}: {exc}"

    def _write(self, path: Path, note: dict) -> None:
        path.write_text(json.dumps(note, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def submit(
        self,
        text: str,
        contact: str = "",
        context: dict | None = None,
        version: str = VERSION,
    ) -> dict:
        clean = str(text or "").strip()
        if not clean:
            raise ValueError("feedback is empty")
        if len(clean) > MAX_TEXT:
            clean = clean[:MAX_TEXT]
        now = datetime.now(timezone.utc)
        note = {
            "text": clean,
            "contact": str(contact or "").strip()[:200],
            "version": version,
            "at": now.isoformat(timespec="seconds"),
            "context": context or {},
            "sent": False,
        }
        self.directory.mkdir(parents=True, exist_ok=True)
        name = f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}.json"
        path = self.directory / name
        # Disk first: the note exists before any network call can fail.
        self._write(path, note)

        sent, error = self._send(note)
        if sent:
            note["sent"] = True
            self._write(path, note)
        return {
            "saved": str(path),
            "sent": sent,
            "webhook": bool(self.webhook),
            "format": self.target,
            "error": error,
            "issue_url": "" if sent else issue_url(self.issues, note),
        }

    def pending(self) -> list[Path]:
        """Notes on disk that were never forwarded."""
        if not self.directory.is_dir():
            return []
        out = []
        for path in sorted(self.directory.glob("*.json")):
            try:
                note = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not note.get("sent"):
                out.append(path)
        return out

    def flush(self) -> dict:
        """Try every unsent note. Useful after adding a webhook, or from a
        tester's machine whose notes were written while it was offline."""
        queued = self.pending()
        if not self.webhook:
            return {"total": len(queued), "sent": 0, "failed": 0, "error": "no webhook"}
        sent = 0
        failed = 0
        last_error = ""
        for path in queued:
            try:
                note = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            ok, error = self._send(note)
            if ok:
                note["sent"] = True
                self._write(path, note)
                sent += 1
            else:
                failed += 1
                last_error = error
        return {
            "total": len(queued),
            "sent": sent,
            "failed": failed,
            "error": last_error,
        }


__all__ = ["Feedback", "FORMATS", "MAX_TEXT", "VERSION", "format_request", "issue_url"]
