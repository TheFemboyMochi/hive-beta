import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from jarvis.turnlog import TurnLog, digest


def write_one(log: TurnLog, transcript: str = "what time is it", reply: str = "noon") -> None:
    log.write(
        turn=1,
        transcript=transcript,
        reply=reply,
        tool_calls=["clock.now"],
        model="m",
        route="answer/simple/by-rule",
        llm_ms=10,
        total_ms=20,
        usage={"completion_tokens": 4, "prompt_tokens": 100, "prompt_cache_hit_tokens": 64},
        persona="muse",
        approvals=[
            {
                "skill": "memory.remember",
                "risk": "write",
                "allowed": True,
                "reason": "approved once",
                "args": {"subject": "user"},
            }
        ],
    )


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "logs" / "turns.jsonl"

    def tearDown(self):
        self._tmp.cleanup()

    def records(self, path: Path | None = None) -> list[dict]:
        text = (path or self.path).read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]


class HashingTest(TempCase):
    def test_text_is_hashed_by_default(self):
        log = TurnLog(self.path)
        write_one(log)
        record = self.records()[0]
        self.assertEqual(record["transcript"], {"sha256": digest("what time is it"), "chars": 15})
        self.assertEqual(record["reply"]["chars"], 4)
        self.assertNotIn("noon", self.path.read_text(encoding="utf-8"))

    def test_store_text_keeps_the_words(self):
        log = TurnLog(self.path, store_text=True)
        write_one(log)
        record = self.records()[0]
        self.assertEqual(record["transcript"], "what time is it")
        self.assertEqual(record["reply"], "noon")

    def test_hash_is_stable_and_short(self):
        self.assertEqual(digest("hello"), digest("hello"))
        self.assertEqual(len(digest("hello")), 16)
        self.assertNotEqual(digest("hello"), digest("hello "))

    def test_approval_arguments_are_hashed_too(self):
        log = TurnLog(self.path)
        write_one(log)
        approval = self.records()[0]["approvals"][0]
        self.assertEqual(approval["skill"], "memory.remember")
        self.assertTrue(approval["allowed"])
        self.assertIn("sha256", approval["args"])

    def test_metadata_survives_hashing(self):
        log = TurnLog(self.path)
        write_one(log)
        record = self.records()[0]
        self.assertEqual(record["persona"], "muse")
        self.assertEqual(record["tokens"]["cached"], 64)
        self.assertEqual(record["tool_calls"], ["clock.now"])
        self.assertEqual(record["route"], "answer/simple/by-rule")


class RotationTest(TempCase):
    def test_small_files_do_not_rotate(self):
        log = TurnLog(self.path, max_bytes=1_000_000)
        write_one(log)
        self.assertEqual(log.rotated(), [])
        self.assertTrue(self.path.exists())

    def test_a_full_file_rotates_before_the_next_write(self):
        log = TurnLog(self.path, max_bytes=400)
        for index in range(4):
            write_one(log, transcript=f"turn {index}", reply="ok")
        files = log.rotated()
        self.assertGreaterEqual(len(files), 1)
        self.assertTrue(self.path.exists())
        for path in files:
            self.assertTrue(path.name.startswith("turns-"))
            self.assertTrue(path.name.endswith(".jsonl"))

    def test_rotation_does_not_clobber_a_same_second_file(self):
        log = TurnLog(self.path, max_bytes=1)
        write_one(log)
        write_one(log)
        write_one(log)
        names = [path.name for path in log.rotated()]
        self.assertEqual(len(names), len(set(names)))

    def test_rotation_can_be_disabled(self):
        log = TurnLog(self.path, max_bytes=0)
        for index in range(3):
            write_one(log, transcript="x" * 500)
        self.assertEqual(log.rotated(), [])
        self.assertEqual(len(self.records()), 3)

    def test_rotated_records_are_still_valid_json(self):
        log = TurnLog(self.path, max_bytes=400, store_text=True)
        write_one(log, transcript="first")
        for _ in range(3):
            write_one(log, transcript="later")
        for path in log.rotated():
            for record in self.records(path):
                self.assertIn("ts", record)


class RetentionTest(TempCase):
    def old_file(self, name: str, days: int) -> Path:
        path = self.dir / "logs" / name
        path.write_text("{}\n", encoding="utf-8")
        stamp = time.time() - days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def test_old_rotated_files_are_deleted(self):
        log = TurnLog(self.path, retention_days=30)
        stale = self.old_file("turns-2020.jsonl", 400)
        fresh = self.old_file("turns-2026.jsonl", 1)
        self.assertEqual(log.prune(), 1)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())

    def test_the_live_file_is_never_pruned(self):
        log = TurnLog(self.path, retention_days=30)
        write_one(log)
        old = time.time() - 400 * 86400
        os.utime(self.path, (old, old))
        self.assertEqual(log.prune(), 0)
        self.assertTrue(self.path.exists())

    def test_unrelated_files_are_left_alone(self):
        log = TurnLog(self.path, retention_days=30)
        other = self.old_file("notes.jsonl", 400)
        stale = self.old_file("turns-2020.jsonl", 400)
        log.prune()
        self.assertTrue(other.exists())
        self.assertFalse(stale.exists())

    def test_zero_retention_keeps_everything(self):
        log = TurnLog(self.path, retention_days=0)
        stale = self.old_file("turns-2020.jsonl", 400)
        self.assertEqual(log.prune(), 0)
        self.assertTrue(stale.exists())


class StatsTest(TempCase):
    def test_stats_describe_an_empty_log(self):
        stats = TurnLog(self.path).stats()
        self.assertEqual(stats["bytes"], 0)
        self.assertEqual(stats["rotated"], 0)
        self.assertFalse(stats["store_text"])

    def test_stats_count_bytes_and_rotated_files(self):
        log = TurnLog(self.path, max_bytes=300)
        for index in range(3):
            write_one(log, transcript=f"turn {index}")
        stats = log.stats()
        self.assertGreater(stats["bytes"], 0)
        self.assertGreaterEqual(stats["rotated"], 1)


if __name__ == "__main__":
    unittest.main()
