"""Speech to text: faster-whisper on the CPU, int8, loaded once and kept warm.

GPU is left alone on purpose. ComfyUI holds most of the 8 GB card and a
transcription of a five second utterance is under half a second on CPU, so
there is nothing to win by fighting for VRAM.

Whisper is fed a numpy array rather than a file path. faster-whisper's file
decoder wants a specific PyAV build, and passer-by dependencies are not worth
carrying; the recorder already hands over exactly the samples the model wants.
"""

from __future__ import annotations

from .capture import Clip

DEFAULT_MODEL = "base.en"


class SttError(RuntimeError):
    """The model is missing or could not transcribe."""


class Transcriber:
    """Lazy model handle. `load()` is what makes it warm, per the spec."""

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        device: str = "cpu",
        compute_type: str = "int8",
        threads: int = 4,
    ):
        self.model_name = model_name
        self.device = device
        self.compute_type = compute_type
        self.threads = threads
        self._model = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self):
        if self._model is not None:
            return self._model
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise SttError(
                "faster-whisper is not installed. Run: "
                ".venv/bin/pip install faster-whisper"
            ) from exc
        try:
            self._model = WhisperModel(
                self.model_name,
                device=self.device,
                compute_type=self.compute_type,
                cpu_threads=self.threads,
            )
        except Exception as exc:  # download failure, bad compute type, no AVX
            raise SttError(f"could not load {self.model_name}: {exc}") from exc
        return self._model

    def transcribe(
        self,
        clip: Clip,
        initial_prompt: str = "",
        hotwords: str = "",
    ) -> str:
        import numpy as np

        model = self.load()
        audio = np.frombuffer(clip.pcm, dtype=np.int16).astype(np.float32) / 32768.0
        # Bias, not training: their names and the words they actually say, so a
        # weird pronunciation lands on the right spelling instead of a homophone.
        extra = {}
        if initial_prompt:
            extra["initial_prompt"] = initial_prompt
        if hotwords:
            extra["hotwords"] = hotwords
        try:
            segments, _info = model.transcribe(
                audio,
                language="en",
                beam_size=1,
                vad_filter=True,
                condition_on_previous_text=False,
                **extra,
            )
            return " ".join(segment.text.strip() for segment in segments).strip()
        except Exception as exc:
            raise SttError(f"transcription failed: {exc}") from exc
