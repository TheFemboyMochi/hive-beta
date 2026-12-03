import importlib.util
import os
import io
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

from jarvis.voice import Ack, CaptureError, Clip, Recorder, SttError, Transcriber
from jarvis.voice.capture import RATE, load_wav

SAMPLE = b"\x10\x00"


def make_clip(samples: int, value: int = 0x1000) -> Clip:
    return Clip(pcm=value.to_bytes(2, "little", signed=True) * samples)


def fake_arecord(tmp: Path, body: str) -> Path:
    """A stand-in for arecord that ignores every argument it is given."""
    script = tmp / "fake-arecord"
    script.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    script.chmod(0o755)
    return script


class ClipTest(unittest.TestCase):
    def test_seconds_from_pcm_length(self):
        clip = make_clip(RATE)  # one second of mono 16-bit
        self.assertAlmostEqual(clip.seconds, 1.0, places=3)

    def test_peak_reads_signed_samples(self):
        self.assertEqual(Clip(pcm=(-2000).to_bytes(2, "little", signed=True) * 4).peak(), 2000)

    def test_empty_clip_is_silent(self):
        self.assertEqual(Clip(pcm=b"").peak(), 0)
        self.assertTrue(Clip(pcm=b"").is_silent())

    def test_quiet_clip_is_silent_loud_one_is_not(self):
        self.assertTrue(make_clip(100, value=10).is_silent(floor=300))
        self.assertFalse(make_clip(100, value=5000).is_silent(floor=300))


@unittest.skipIf(os.name == "nt", "voice capture and the ack sound are Linux-only")
class RecorderTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_stop_without_start_is_an_error(self):
        with self.assertRaises(CaptureError):
            Recorder(device="default").stop()

    def test_start_twice_is_an_error(self):
        script = fake_arecord(self.tmp, "head -c 32000 /dev/zero; sleep 3")
        recorder = Recorder(binary=str(script), max_seconds=5)
        recorder.start()
        try:
            with self.assertRaises(CaptureError):
                recorder.start()
        finally:
            try:
                recorder.stop()
            except CaptureError:
                pass

    def test_missing_binary_is_explained(self):
        recorder = Recorder(binary=str(self.tmp / "nope"))
        self.assertFalse(recorder.available())
        with self.assertRaises(CaptureError) as caught:
            recorder.start()
        self.assertIn("not installed", str(caught.exception))

    def test_captures_pcm_and_stops_on_demand(self):
        script = fake_arecord(self.tmp, "head -c 32000 /dev/zero; sleep 5")
        recorder = Recorder(binary=str(script), max_seconds=5)
        recorder.start()
        time.sleep(0.4)
        clip = recorder.stop()
        self.assertGreater(clip.seconds, 0.5)
        self.assertFalse(recorder.recording)

    def test_silence_from_a_dead_mic_raises(self):
        script = fake_arecord(self.tmp, "sleep 5")
        recorder = Recorder(binary=str(script), max_seconds=5)
        recorder.start()
        time.sleep(0.2)
        with self.assertRaises(CaptureError) as caught:
            recorder.stop()
        self.assertIn("no audio", str(caught.exception))


@unittest.skipIf(os.name == "nt", "voice capture and the ack sound are Linux-only")
class AutoStopTest(unittest.TestCase):
    """The recorder that stops when you stop talking, without a wake word."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def paced(self, loud_chunks: int, quiet_chunks: int, delay: float = 0.05) -> Path:
        """A fake mic that streams in real time: loud chunks, then true silence.

        Real arecord delivers 128 ms at a time, so the walls in `_drain` are
        judged on real elapsed time. A script that dumps 2 seconds instantly
        would look like one long instant and prove nothing.
        """
        return fake_arecord(
            self.tmp,
            "python3 -c 'import sys,time;"
            "w=sys.stdout.buffer;"
            "loud=(5000).to_bytes(2,\"little\",signed=True)*2048;"
            "quiet=b\"\\x00\\x00\"*2048;"
            f"[(w.write(loud),w.flush(),time.sleep({delay})) for _ in range({loud_chunks})];"
            f"[(w.write(quiet),w.flush(),time.sleep({delay})) for _ in range({quiet_chunks})]'",
        )

    def test_stops_itself_after_a_run_of_silence(self):
        recorder = Recorder(
            binary=str(self.paced(3, 12)),
            max_seconds=10,
            silence_s=0.15,
            speech_floor=300,
            no_speech_s=0,
        )
        recorder.start()
        reason = recorder.wait()
        clip = recorder.stop()
        self.assertEqual(reason, "silence")
        self.assertFalse(recorder.recording)
        self.assertGreater(clip.peak(), 300)

    def test_trailing_silence_is_trimmed_from_the_clip(self):
        recorder = Recorder(
            binary=str(self.paced(4, 20)),
            max_seconds=10,
            silence_s=0.15,
            speech_floor=300,
            no_speech_s=0,
        )
        recorder.start()
        recorder.wait()
        clip = recorder.stop()
        self.assertLess(clip.seconds, 1.0)
        self.assertGreater(clip.seconds, 0.3)

    def test_no_voice_gives_up_before_the_cap(self):
        recorder = Recorder(
            binary=str(self.paced(0, 20)),
            max_seconds=10,
            silence_s=0.15,
            speech_floor=300,
            no_speech_s=0.2,
        )
        recorder.start()
        reason = recorder.wait()
        clip = recorder.stop()
        self.assertEqual(reason, "no-speech")
        self.assertTrue(clip.is_silent(300))

    def test_auto_stop_off_records_until_asked(self):
        recorder = Recorder(
            binary=str(self.paced(20, 4)),
            max_seconds=10,
            auto_stop=False,
            no_speech_s=0,
        )
        recorder.start()
        time.sleep(0.3)
        clip = recorder.stop()
        self.assertEqual(recorder.reason, "manual")
        self.assertGreater(clip.seconds, 0.2)

    def test_request_stop_is_safe_before_start(self):
        recorder = Recorder(binary=str(self.tmp / "nope"))
        recorder.request_stop()
        self.assertEqual(recorder.reason, "manual")
        self.assertTrue(recorder.finished)


class LoadWavTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, path: Path, rate: int, channels: int, frames: bytes) -> Path:
        with wave.open(str(path), "wb") as out:
            out.setnchannels(channels)
            out.setsampwidth(2)
            out.setframerate(rate)
            out.writeframes(frames)
        return path

    def test_reads_sixteen_kilohertz_mono(self):
        path = self.write(self.tmp / "a.wav", RATE, 1, b"\x01\x00" * 1600)
        clip = load_wav(path)
        self.assertAlmostEqual(clip.seconds, 0.1, places=3)

    def test_missing_file_is_explained(self):
        with self.assertRaises(CaptureError):
            load_wav(self.tmp / "absent.wav")

    def test_other_rates_go_through_ffmpeg(self):
        if not __import__("shutil").which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        path = self.write(self.tmp / "b.wav", 22_050, 2, b"\x00\x00\x00\x00" * 4410)
        clip = load_wav(path)
        self.assertAlmostEqual(clip.seconds, 0.2, places=2)


@unittest.skipIf(os.name == "nt", "voice capture and the ack sound are Linux-only")
class AckTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "ack.wav"

    def tearDown(self):
        self._tmp.cleanup()

    def test_writes_a_short_mono_wav(self):
        self.assertFalse(self.path.exists())
        Ack(self.path).ensure()
        with wave.open(str(self.path)) as wav:
            self.assertEqual(wav.getnchannels(), 1)
            self.assertEqual(wav.getsampwidth(), 2)
            self.assertLess(wav.getnframes() / wav.getframerate(), 0.5)

    def test_disabled_ack_is_a_no_op(self):
        ack = Ack(self.path, enabled=False)
        self.assertFalse(ack.available)
        self.assertFalse(ack.play())
        self.assertFalse(self.path.exists())

    def test_play_does_not_raise_without_a_player(self):
        ack = Ack(self.path)
        ack._player = "/nonexistent/player"
        self.assertTrue(ack.available)
        self.assertFalse(ack.play())


@unittest.skipUnless(importlib.util.find_spec("numpy"), "voice extras (numpy, faster-whisper) not installed")
class TranscriberTest(unittest.TestCase):
    def test_model_is_not_loaded_until_asked(self):
        self.assertFalse(Transcriber().loaded)

    def test_missing_faster_whisper_says_how_to_install(self):
        with mock.patch.dict(sys.modules, {"faster_whisper": None}):
            with self.assertRaises(SttError) as caught:
                Transcriber().load()
        self.assertIn("pip install faster-whisper", str(caught.exception))

    def _fake_model(self, calls):
        class Segment:
            text = " hello "

        class Fake:
            def transcribe(self, audio, **kwargs):
                calls.append(kwargs)
                return [Segment()], None

        return Fake()

    def test_speech_profile_reaches_whisper(self):
        calls = []
        ear = Transcriber()
        ear._model = self._fake_model(calls)
        text = ear.transcribe(
            make_clip(64),
            initial_prompt="Names I use: Quorra.",
            hotwords="Quorra",
        )
        self.assertEqual(text, "hello")
        self.assertEqual(calls[0]["initial_prompt"], "Names I use: Quorra.")
        self.assertEqual(calls[0]["hotwords"], "Quorra")

    def test_without_a_profile_nothing_is_biased(self):
        calls = []
        ear = Transcriber()
        ear._model = self._fake_model(calls)
        ear.transcribe(make_clip(64))
        self.assertNotIn("initial_prompt", calls[0])
        self.assertNotIn("hotwords", calls[0])


if __name__ == "__main__":
    unittest.main()
