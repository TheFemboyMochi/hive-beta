"""Console output: a fast typewriter and a waiting indicator.

The provider buffers whole replies (measured: 14.4s to first token, 14.4s total),
so there is nothing real to stream. This reveals the finished text quickly
instead. Same effect on screen, no pretending the network is faster than it is.

Both are disabled automatically when stdout is not a terminal, so piping output
into a file or a test keeps plain, unstyled text.
"""

from __future__ import annotations

import sys
import threading
import time

FRAMES = ("   ", ".  ", ".. ", "...")
SENTENCE_END = ".!?"
PAUSE_MULTIPLIER = 4


def animate(stream) -> bool:
    """Only animate on a real terminal."""
    return bool(getattr(stream, "isatty", lambda: False)())


class Typewriter:
    def __init__(self, cps: int = 800, enabled: bool = True, stream=None):
        self.cps = max(int(cps), 0)
        self.enabled = enabled
        self.stream = stream or sys.stdout

    def write(self, text: str) -> None:
        stream = self.stream
        if not self.enabled or self.cps <= 0 or not animate(stream):
            stream.write(text + "\n")
            stream.flush()
            return

        # One letter at a time, with the thinking-dots animation trailing the
        # cursor. The dots are three characters parked after the text, erased
        # before each new letter, and advanced on wall time so they keep their
        # 120 ms rhythm however fast the letters land.
        delay = 1.0 / self.cps
        frame = 0
        last_frame = time.perf_counter()
        dots = False  # three dot characters currently parked after the cursor
        for char in text:
            if dots:
                stream.write("\b\b\b")
                dots = False
            stream.write(char)
            now = time.perf_counter()
            if now - last_frame >= 0.12:
                frame = (frame + 1) % len(FRAMES)
                last_frame = now
            if char != "\n":
                stream.write(FRAMES[frame])
                dots = True
            stream.flush()
            if char in SENTENCE_END:
                time.sleep(delay * PAUSE_MULTIPLIER)
            elif char != " ":
                time.sleep(delay)
        if dots:
            stream.write("\b\b\b")
        stream.write("\n")
        stream.flush()


class Busy:
    """Animated dots while a model call is in flight, cleared when it lands."""

    def __init__(self, label: str = "thinking", enabled: bool = True, stream=None):
        self.label = label
        self.enabled = enabled
        self.stream = stream or sys.stdout
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "Busy":
        if self.enabled and animate(self.stream):
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def _run(self) -> None:
        index = 0
        while not self._stop.is_set():
            self.stream.write(f"\r  {self.label}{FRAMES[index % len(FRAMES)]}")
            self.stream.flush()
            index += 1
            self._stop.wait(0.12)

    def __exit__(self, *exc_info) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout=1.0)
        self.stream.write("\r" + " " * (len(self.label) + 6) + "\r")
        self.stream.flush()


class Pending:
    """Animated dots on the reply line, parked at the prefix when it lands.

    The dots sit where the answer will be, so a slow provider is one line that
    resolves instead of a spinner that vanishes and a reply that pops in
    somewhere else. Off a terminal nothing is animated and `release()` says so,
    leaving the caller to print the whole line in one go.
    """

    def __init__(self, prefix: str = "", label: str = "", enabled: bool = True, stream=None):
        self.prefix = prefix
        self.label = label
        self.enabled = enabled
        self.stream = stream or sys.stdout
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return self._thread is not None

    def retitle(self, prefix: str) -> None:
        """Change the parked prefix, for example after a persona handoff."""
        self.prefix = prefix

    def start(self) -> "Pending":
        if not (self.enabled and animate(self.stream)):
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        index = 0
        while not self._stop.is_set():
            frame = FRAMES[index % len(FRAMES)]
            self.stream.write(f"\r{self.prefix}{self.label}{frame}")
            self.stream.flush()
            index += 1
            self._stop.wait(0.12)

    def _halt(self) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout=1.0)
        self._thread = None

    def release(self) -> bool:
        """Stop the dots and leave the cursor right after the prefix."""
        if self._thread is None:
            return False
        self._halt()
        pad = " " * len(FRAMES[-1])
        self.stream.write(f"\r{self.prefix}{self.label}{pad}\r{self.prefix}{self.label}")
        self.stream.flush()
        return True

    def clear(self) -> None:
        """Stop and wipe the whole line, for an error that is not a reply."""
        if self._thread is None:
            return
        self._halt()
        width = len(self.prefix) + len(self.label) + len(FRAMES[-1])
        self.stream.write("\r" + " " * width + "\r")
        self.stream.flush()
