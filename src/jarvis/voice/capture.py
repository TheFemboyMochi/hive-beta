"""Push-to-talk capture: ALSA's `arecord` on a pipe.

Raw PCM, not WAV. A killed `arecord` can leave a WAV header claiming zero
frames, and the fix for that is more parser code than the whole recorder. Raw
bytes have nothing to corrupt, and they are exactly what the transcriber wants.

Nothing touches disk. The spec's `store_audio: false` is the default here: the
clip lives in RAM, gets transcribed, and is dropped.
"""

from __future__ import annotations

import shutil
import os
import subprocess
import threading
import time
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path

RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH = 2  # bytes, S16_LE


class CaptureError(RuntimeError):
    """The microphone is missing, busy, or delivered nothing usable."""


@dataclass(frozen=True)
class Clip:
    """One utterance of mono 16 kHz PCM, held in memory."""

    pcm: bytes
    rate: int = RATE

    @property
    def seconds(self) -> float:
        return len(self.pcm) / (self.rate * SAMPLE_WIDTH * CHANNELS)

    def peak(self) -> int:
        """Loudest sample, 0 to 32767.

        Cheap enough to run before paying for transcription, and it is the
        honest source of "I didn't hear anything" instead of feeding silence
        to Whisper and getting a hallucinated sentence back.
        """
        if len(self.pcm) < SAMPLE_WIDTH:
            return 0
        samples = array("h")
        samples.frombytes(self.pcm[: len(self.pcm) - len(self.pcm) % SAMPLE_WIDTH])
        return max(max(samples), -min(samples))

    def is_silent(self, floor: int = 300) -> bool:
        return self.peak() < floor


def _chunk_peak(chunk: bytes) -> int:
    """Loudest sample in a raw S16_LE chunk. One pass, no copy of the whole clip."""
    if len(chunk) < SAMPLE_WIDTH:
        return 0
    samples = array("h")
    samples.frombytes(chunk[: len(chunk) - len(chunk) % SAMPLE_WIDTH])
    peak = max(samples)
    return max(peak, -min(samples))


class Recorder:
    """Start, then stop when the user says so. Hard capped by `arecord -d`.

    Two ways to stop: `stop()` from the caller, or the recorder noticing that you
    stopped talking. `auto_stop` watches the peak of each 128 ms chunk: once it
    has heard a voice, a run of quiet longer than `silence_s` ends the recording.
    That is what removes the second Enter, without a wake word and without VAD
    weights. Push-to-talk is still there, because `auto_stop = false` exists.
    """

    def __init__(
        self,
        binary: str = "arecord",
        device: str = "default",
        max_seconds: float = 45.0,
        auto_stop: bool = True,
        silence_s: float = 1.2,
        speech_floor: int = 300,
        no_speech_s: float = 12.0,
    ):
        self.binary = binary
        self.device = device
        self.max_seconds = max_seconds
        self.auto_stop = auto_stop
        self.silence_s = max(0.2, silence_s)
        self.speech_floor = speech_floor
        self.no_speech_s = no_speech_s
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._chunks: list[bytes] = []
        self._lock = threading.Lock()
        self._started = 0.0
        self._heard = False
        self._last_voice_at = 0.0
        self._speech_end = 0
        self._read_total = 0
        self._reason = ""

    def available(self) -> bool:
        return shutil.which(self.binary) is not None

    @property
    def recording(self) -> bool:
        return self._proc is not None

    def start(self) -> None:
        if self._proc is not None:
            raise CaptureError("already recording")
        if not self.available():
            raise CaptureError(f"{self.binary} is not installed (package alsa-utils)")
        command = [
            self.binary,
            "-q",
            "-D",
            self.device,
            "-f",
            "S16_LE",
            "-r",
            str(RATE),
            "-c",
            str(CHANNELS),
            "-t",
            "raw",
            "-d",
            str(max(1, round(self.max_seconds))),
        ]
        try:
            self._proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            if os.name == "nt":
                raise CaptureError("voice input works on Linux only for now; type instead") from exc
            raise CaptureError(f"could not start {self.binary}: {exc}") from exc
        self._chunks = []
        self._started = time.perf_counter()
        self._heard = False
        self._last_voice_at = 0.0
        self._speech_end = 0
        self._read_total = 0
        self._reason = ""
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    @property
    def level(self) -> int:
        """Peak of the newest 128 ms chunk, for a meter. 0 when nothing is in yet."""
        with self._lock:
            if not self._chunks:
                return 0
            return _chunk_peak(self._chunks[-1])

    @property
    def finished(self) -> bool:
        """True once the capture process is gone, for any reason."""
        proc = self._proc
        return proc is None or proc.poll() is not None

    @property
    def reason(self) -> str:
        """Why the capture ended: `manual`, `silence`, `no-speech`, `max` or `""`."""
        return self._reason

    def wait(self, poll: float = 0.05) -> str:
        """Block until the recorder stops itself. Ctrl+C stops it early."""
        try:
            while not self.finished:
                time.sleep(poll)
        except (KeyboardInterrupt, EOFError):
            self.request_stop("manual")
            deadline = time.perf_counter() + 3
            while not self.finished and time.perf_counter() < deadline:
                time.sleep(0.02)
        return self._reason

    def request_stop(self, reason: str = "manual") -> None:
        """Ask the capture thread to finish. Safe to call from anywhere."""
        if not self._reason:
            self._reason = reason
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _drain(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        while True:
            try:
                chunk = proc.stdout.read(4096)
            except (OSError, ValueError):  # pipe closed underneath us on shutdown
                break
            if not chunk:
                break
            now = time.perf_counter()
            with self._lock:
                self._chunks.append(chunk)
                self._read_total += len(chunk)
                if _chunk_peak(chunk) >= self.speech_floor:
                    self._heard = True
                    self._last_voice_at = now
                    self._speech_end = self._read_total
            if self.auto_stop and self._heard:
                if now - self._last_voice_at >= self.silence_s:
                    self.request_stop("silence")
            elif self.no_speech_s > 0 and now - self._started >= self.no_speech_s:
                self.request_stop("no-speech")

    def stop(self) -> Clip:
        proc, thread = self._proc, self._thread
        if proc is None:
            raise CaptureError("not recording")
        if not self._reason:
            self._reason = "manual"
        stderr = b""
        try:
            if proc.poll() is None:
                proc.terminate()
            if thread is not None:
                thread.join(timeout=3)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
            if proc.stderr is not None:
                try:
                    stderr = proc.stderr.read() or b""
                except (OSError, ValueError):
                    stderr = b""
        finally:
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except (OSError, ValueError):
                        pass
            self._proc = None
            self._thread = None
            with self._lock:
                pcm = b"".join(self._chunks)
                self._chunks = []
                speech_end = self._speech_end

        pcm = pcm[: len(pcm) - len(pcm) % SAMPLE_WIDTH]
        if self._reason == "silence" and speech_end:
            # Keep a quarter second after the last loud chunk so the tail of the
            # word is not clipped, and drop the silence that triggered the stop.
            pad = int(0.25 * RATE * SAMPLE_WIDTH)
            pcm = pcm[: speech_end + pad]
        if not pcm:
            detail = stderr.decode("utf-8", "replace").strip().splitlines()
            reason = detail[0] if detail else "no audio from the microphone"
            raise CaptureError(reason)
        return Clip(pcm=pcm, rate=RATE)


def load_wav(path: Path) -> Clip:
    """A WAV file as a Clip, for testing the ear without a microphone.

    Any rate and channel count, because `ffmpeg` is already a dependency of
    every Linux desktop that would run this. The stdlib path stays for the
    common case where the file is already 16 kHz mono.
    """
    source = Path(path).expanduser()
    if not source.exists():
        raise CaptureError(f"no such file: {source}")
    try:
        with wave.open(str(source), "rb") as wav:
            if (
                wav.getframerate() == RATE
                and wav.getnchannels() == CHANNELS
                and wav.getsampwidth() == SAMPLE_WIDTH
            ):
                return Clip(pcm=wav.readframes(wav.getnframes()), rate=RATE)
    except (wave.Error, EOFError):
        pass
    if shutil.which("ffmpeg") is None:
        raise CaptureError("need a 16 kHz mono 16-bit WAV, or ffmpeg to convert one")
    command = [
        "ffmpeg",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "-ar",
        str(RATE),
        "-ac",
        str(CHANNELS),
        "-",
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CaptureError(f"ffmpeg could not read {source.name}: {exc}") from exc
    if result.returncode != 0 or not result.stdout:
        raise CaptureError(f"could not decode {source.name}")
    return Clip(pcm=result.stdout, rate=RATE)
