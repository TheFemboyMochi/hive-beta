"""Pairing and status for the phone app (Hive Remote).

The main server only ever listens on loopback. The phone talks to a second,
separate listener (`[remote]` in config.toml, off by default) that serves a
small mobile page and a short allowlist of API routes, and every API call on it
needs a device token.

Pairing: the window (loopback only) shows a 6-digit code that lives for ten
minutes and allows five wrong guesses. The phone trades the code for a long
random token. Only a SHA-256 of each token is kept on disk, one per device, so
a device can be revoked on its own and a leaked remote.json is not a key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

CODE_TTL_S = 600
CODE_ATTEMPTS = 5
MAX_DEVICES = 10


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class PairingError(ValueError):
    pass


class RemoteAccess:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.code = ""
        self.code_expires = 0.0
        self.code_attempts = 0
        self.devices: list[dict] = self._load()

    # -- storage --------------------------------------------------------

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        devices = data.get("devices") if isinstance(data, dict) else None
        return [d for d in devices or [] if isinstance(d, dict) and d.get("hash")]

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"devices": self.devices}, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    # -- pairing --------------------------------------------------------

    def new_code(self) -> dict:
        with self.lock:
            self.code = f"{secrets.randbelow(1_000_000):06d}"
            self.code_expires = time.time() + CODE_TTL_S
            self.code_attempts = 0
            return {"code": self.code, "expires_in": CODE_TTL_S}

    def pair(self, code: str, name: str) -> dict:
        code = "".join(ch for ch in str(code) if ch.isdigit())
        name = " ".join(str(name or "phone").split())[:40] or "phone"
        with self.lock:
            if not self.code or time.time() > self.code_expires:
                raise PairingError("no pairing code is active: make one in Hive, Settings, Phone")
            if self.code_attempts >= CODE_ATTEMPTS:
                self.code = ""
                raise PairingError("too many wrong codes: make a new one in Hive")
            if not hmac.compare_digest(code, self.code):
                self.code_attempts += 1
                raise PairingError("that code is not right")
            self.code = ""  # one use
            token = secrets.token_urlsafe(32)
            device = {
                "id": secrets.token_hex(4),
                "name": name,
                "hash": _hash(token),
                "paired_at": time.time(),
                "last_seen": time.time(),
            }
            self.devices = (self.devices + [device])[-MAX_DEVICES:]
            self._save()
        return {"token": token, "device": self._public(device)}

    def check(self, token: str) -> dict | None:
        if not token:
            return None
        digest = _hash(token)
        with self.lock:
            for device in self.devices:
                if hmac.compare_digest(device["hash"], digest):
                    # Write last_seen at most once a minute: polling is frequent.
                    if time.time() - device.get("last_seen", 0) > 60:
                        device["last_seen"] = time.time()
                        self._save()
                    return device
        return None

    def revoke(self, device_id: str = "") -> int:
        with self.lock:
            before = len(self.devices)
            self.devices = [d for d in self.devices if device_id and d["id"] != device_id]
            self._save()
            return before - len(self.devices)

    @staticmethod
    def _public(device: dict) -> dict:
        return {k: device[k] for k in ("id", "name", "paired_at", "last_seen") if k in device}

    def view(self) -> list[dict]:
        with self.lock:
            return [self._public(d) for d in self.devices]


# -- where the phone can reach this machine ------------------------------


def addresses() -> list[dict]:
    """LAN and Tailscale addresses worth showing next to the pairing code."""
    found: list[dict] = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("10.255.255.255", 1))  # no packet is sent for UDP connect
        found.append({"kind": "lan", "ip": probe.getsockname()[0]})
        probe.close()
    except OSError:
        pass
    try:
        out = subprocess.run(
            ["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=2, check=False
        ).stdout.split()
        found += [{"kind": "tailscale", "ip": ip} for ip in out if ip]
    except (OSError, subprocess.SubprocessError):
        pass
    seen, unique = set(), []
    for row in found:
        if row["ip"] not in seen and not row["ip"].startswith("127."):
            seen.add(row["ip"])
            unique.append(row)
    return unique


# -- what the phone shows -------------------------------------------------


def plain(text: str) -> str:
    """Markdown as one readable line, for notifications and previews."""
    text = re.sub(r"```[\w+-]*\n?(.*?)```", r"\1", text or "", flags=re.S)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)  # headings
    text = re.sub(r"^\s*\|?\s*:?-{2,}.*$", "", text, flags=re.M)  # table rules
    text = re.sub(r"^\s*[-*+]\s+(\[[ xX]\]\s+)?", "", text, flags=re.M)  # bullets
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # links
    text = re.sub(r"(\*\*|__|~~|`)", "", text)
    text = text.replace("|", " ")
    return " ".join(text.split())


def _short(value: Any, limit: int = 140) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def activity(service) -> dict:
    """Running turns (with any approval they are waiting on) and recent sessions."""
    running = []
    for job in list(service.jobs.values()):
        if job.status != "running":
            continue
        row = service.sessions.get(job.session_id) or {}
        last = ""
        for event in reversed(job.since(0)):
            if event["type"] == "tool":
                last = f"{event['name']} {event.get('detail', '')}".strip()
                break
            if event["type"] == "status":
                last = event.get("text", "")
                break
        approval = job.approval
        running.append(
            {
                "job": job.id,
                "session": job.session_id,
                "title": row.get("title") or "New session",
                "persona": row.get("persona") or "",
                "started": job.created_at,
                "doing": last or "working",
                "approval": None
                if approval is None
                else {
                    "name": approval.name,
                    "risk": approval.risk,
                    "args": {k: _short(v) for k, v in list(approval.args.items())[:6]},
                },
            }
        )
    running.sort(key=lambda r: r["started"])

    finished = []
    cutoff = time.time() - 1800
    for job in list(service.jobs.values()):
        if job.status == "running" or job.created_at < cutoff:
            continue
        reply = ""
        for event in reversed(job.since(0)):
            if event["type"] == "reply":
                reply = event.get("text", "")
                break
        row = service.sessions.get(job.session_id) or {}
        finished.append(
            {
                "job": job.id,
                "session": job.session_id,
                "title": row.get("title") or "New session",
                "status": job.status,
                "error": _short(job.error) if job.error else "",
                "reply": _short(plain(reply), 200),
                "started": job.created_at,
            }
        )
    finished.sort(key=lambda r: r["started"], reverse=True)
    recent = [{**row, "preview": plain(row.get("preview") or "")} for row in service.sessions.list()[:20]]
    return {"running": running, "finished": finished[:10], "sessions": recent, "now": time.time()}
