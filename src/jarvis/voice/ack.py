"""A short ready blip, played the instant the utterance ends.

Not speech, and not a stand-in for it. The spec wants an audible acknowledgement
inside one second of you finishing; this provider has a ~4s floor before any
words exist at all. So the blip is what lands inside the budget, and it honestly
means "heard you, working on it" rather than pretending a reply is coming fast.

Synthesised with the stdlib so there is no asset to fetch or license. Writing it
is idempotent: the file is made once and reused.
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import threading
import wave
from pathlib import Path

RATE = 44_100
TONES = ((660.0, 0.055), (880.0, 0.075))
AMPLITUDE = 0.16
FADE = 0.012
PLAYERS = ("pw-play", "aplay")


def write_blip(path: Path) -> Path:
    """Two short tones, faded at the edges so it does not click."""
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = bytearray()
    for frequency, duration in TONES:
        total = int(RATE * duration)
        fade = max(1, int(RATE * FADE))
        for index in range(total):
            envelope = min(1.0, index / fade, (total - index) / fade)
            value = AMPLITUDE * envelope * math.sin(2 * math.pi * frequency * index / RATE)
            frames += struct.pack("<h", int(value * 32767))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(bytes(frames))
    return path


class Ack:
    """Fire-and-forget player. Never raises, never blocks the turn."""

    def __init__(self, path: Path, enabled: bool = True):
        self.path = path
        self.enabled = enabled
        self._player = next((p for p in PLAYERS if shutil.which(p)), None)

    @property
    def available(self) -> bool:
        return self.enabled and self._player is not None

    def ensure(self) -> None:
        if self.available and not self.path.exists():
            write_blip(self.path)

    def play(self) -> bool:
        """Returns True when a sound was actually launched."""
        if not self.available:
            return False
        try:
            self.ensure()
            subprocess.Popen(
                [self._player, str(self.path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return False
        return True

    def play_async(self) -> threading.Thread | None:
        if not self.available:
            return None
        thread = threading.Thread(target=self.play, daemon=True)
        thread.start()
        return thread
