"""The microphone as a service, so a button can drive it.

The terminal records between two prompts; a window has no prompt. The same
`Recorder` therefore runs in a worker thread, the UI asks `/api/mic` for the
state, and the transcript comes back here instead of on a readline.

States are deliberately few: `idle`, `listening`, `hearing`, `done`, `error`.
The last transcript stays on the status until the next recording, so a poll
that arrives late cannot lose it.
"""

from __future__ import annotations

import threading
import time

from .config import Config
from .voice import Ack, CaptureError, Recorder, SpeechProfile, SttError, Transcriber

BUSY = ("listening", "hearing")


class Mic:
    """One microphone for the whole app; a second click is a stop, not a start."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.recorder = Recorder(
            device=cfg.voice.device,
            max_seconds=cfg.voice.max_seconds,
            auto_stop=cfg.voice.auto_stop,
            silence_s=cfg.voice.stop_silence_s,
            speech_floor=cfg.voice.silence_floor,
            no_speech_s=cfg.voice.no_speech_s,
        )
        self.ear = Transcriber(model_name=cfg.voice.stt_model, threads=cfg.voice.stt_threads)
        self.profile = SpeechProfile(cfg.root / cfg.voice.profile, cfg.root / "terms.txt")
        self.ack = Ack(cfg.root / "data" / "ack.wav", enabled=cfg.voice.ack)
        # Reentrant: start() reads status() while it holds the lock.
        self._lock = threading.RLock()
        self._state = "idle"
        self._cancelled = False
        self._text = ""
        self._error = ""
        self._reason = ""
        self._seconds = 0.0
        self._started = 0.0
        self._worker: threading.Thread | None = None

    # -- lifecycle ------------------------------------------------------

    def warm(self) -> None:
        """Load whisper off the click path. Failure is not fatal, just slower."""
        try:
            self.ear.load()
        except SttError:
            pass

    def available(self) -> bool:
        return self.recorder.available()

    # -- state ----------------------------------------------------------

    def status(self) -> dict:
        with self._lock:
            state = self._state
            if state == "listening":
                seconds = time.perf_counter() - self._started
                level = self.recorder.level
            else:
                seconds = self._seconds
                level = 0
            return {
                "state": state,
                "text": self._text,
                "error": self._error,
                "reason": self._reason,
                "seconds": round(seconds, 1),
                "max_seconds": self.recorder.max_seconds,
                "level": level,
                "available": self.recorder.available(),
                "auto_stop": self.recorder.auto_stop,
            }

    # -- recording ------------------------------------------------------

    def start(self) -> dict:
        with self._lock:
            if self._state in BUSY:
                return self.status()
            self._cancelled = False
            try:
                self.recorder.start()
            except CaptureError as exc:
                self._state = "error"
                self._error = str(exc)
                self._text = ""
                self._seconds = 0.0
                return self.status()
            self._state = "listening"
            self._text = ""
            self._error = ""
            self._reason = ""
            self._seconds = 0.0
            self._started = time.perf_counter()
            self._worker = threading.Thread(target=self._run, daemon=True)
            self._worker.start()
        if self.ack.enabled:
            self.ack.play()
        return self.status()

    def stop(self) -> dict:
        """Manual stop. The worker still owns the transcription."""
        if self.recorder.recording:
            self.recorder.request_stop("manual")
        return self.status()

    def _run(self) -> None:
        self.recorder.wait()
        try:
            clip = self.recorder.stop()
        except CaptureError as exc:
            self._finish_error(str(exc))
            return
        if self._cancelled:
            with self._lock:
                self._state = "done"
                self._text = ""
                self._error = ""
            return
        with self._lock:
            self._seconds = clip.seconds
            self._reason = self.recorder.reason
            if clip.is_silent(self.cfg.voice.silence_floor):
                self._state = "done"
                self._text = ""
                self._error = ""
                return
            self._state = "hearing"
        try:
            text = self.ear.transcribe(
                clip,
                initial_prompt=self.profile.bias(),
                hotwords=self.profile.hotwords(),
            )
        except SttError as exc:
            self._finish_error(str(exc))
            return
        text = self.profile.correct(text).strip()
        if text and self.cfg.voice.learn:
            self.profile.remember(text)
        with self._lock:
            self._state = "done"
            self._text = text
            self._error = ""

    def _finish_error(self, message: str) -> None:
        with self._lock:
            self._state = "error"
            self._error = message
            self._text = ""

    def cancel(self) -> None:
        """Shutdown path: stop the process and do not transcribe."""
        self._cancelled = True
        if self.recorder.recording:
            self.recorder.request_stop("shutdown")
