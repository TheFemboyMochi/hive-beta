import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from jarvis.journal import (
    MAX_DAY_CHARS,
    Journal,
    entry_hash,
    week_bounds,
    week_of,
)


class JournalCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "journal"
        self.journal = Journal(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def write_day(self, day: date, text: str = "a thing happened") -> Path:
        path = self.journal.day_path(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
        return path


class AppendTest(JournalCase):
    def test_append_writes_one_readable_line(self):
        stamp = datetime(2026, 12, 2, 20, 31, tzinfo=timezone.utc)
        entry = self.journal.append("The user asked about moths.", "session", when=stamp)
        self.assertEqual(entry[0], "2026-12-02")
        line = self.journal.day_path(date(2026, 12, 2)).read_text(encoding="utf-8")
        self.assertEqual(
            line, "2026-12-02T20:31:00+00:00 | session | The user asked about moths.\n"
        )

    def test_newlines_are_collapsed_to_one_line(self):
        stamp = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)
        self.journal.append("first line\nsecond   line", "fold", when=stamp)
        line = self.journal.day_path(stamp.date()).read_text(encoding="utf-8")
        self.assertTrue(line.endswith("| fold | first line second line\n"))
        self.assertEqual(len(line.strip().splitlines()), 1)

    def test_empty_text_is_not_written(self):
        self.assertIsNone(self.journal.append("   ", "note"))
        self.assertEqual(list(self.journal.days.iterdir()), [])

    def test_entries_come_back_in_order(self):
        self.journal.append("one", "note", when=datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.journal.append("two", "session", when=datetime(2026, 12, 2, tzinfo=timezone.utc))
        entries = list(self.journal.iter_entries())
        self.assertEqual([entry[2] for entry in entries], ["note", "session"])
        self.assertEqual([entry[3] for entry in entries], ["one", "two"])
        self.assertEqual(entries[1][0], "2026-12-02")

    def test_a_broken_line_is_skipped_not_fatal(self):
        path = self.write_day(date(2026, 12, 2), "not a diary line")
        with path.open("a", encoding="utf-8") as fh:
            fh.write("2026-12-02T10:00:00+00:00 | note | real entry\n")
        texts = [entry[3] for entry in self.journal.iter_entries()]
        self.assertEqual(texts, ["real entry"])

    def test_hash_is_stable_and_separates_kinds(self):
        self.assertEqual(entry_hash("2026-12-02", "note", "x"), entry_hash("2026-12-02", "note", "x"))
        self.assertNotEqual(entry_hash("2026-12-02", "note", "x"), entry_hash("2026-12-02", "session", "x"))
        self.assertNotEqual(entry_hash("2026-12-02", "note", "x"), entry_hash("2026-12-03", "note", "x"))

    def test_disabled_journal_writes_nothing(self):
        journal = Journal(self.root, enabled=False)
        self.assertIsNone(journal.append("hello", "note"))
        self.assertEqual(list(journal.iter_entries()), [])
        self.assertEqual(journal.stats()["entries"], 0)


class WeekTest(JournalCase):
    def test_week_id_and_bounds(self):
        monday = date(2026, 11, 30)
        self.assertEqual(week_of(monday), "2026-W49")
        self.assertEqual(week_bounds("2026-W49"), (monday, date(2026, 12, 6)))

    def test_only_finished_weeks_without_a_digest_are_pending(self):
        old = date.today() - timedelta(days=14)
        old_week = week_of(old)
        self.write_day(old)
        self.write_day(date.today())
        self.assertEqual(self.journal.complete_weeks(), [old_week])

    def test_a_week_with_a_digest_is_not_pending(self):
        old = date.today() - timedelta(days=14)
        self.write_day(old)
        self.journal.week_path(week_of(old)).parent.mkdir(parents=True, exist_ok=True)
        self.journal.week_path(week_of(old)).write_text("done\n", encoding="utf-8")
        self.assertEqual(self.journal.complete_weeks(), [])

    def test_week_source_caps_each_day(self):
        old = date.today() - timedelta(days=14)
        self.write_day(old, "x" * (MAX_DAY_CHARS * 3))
        source = self.journal.week_source(week_of(old))
        self.assertLess(len(source), MAX_DAY_CHARS + 200)
        self.assertIn("rest in the day file", source)

    def test_week_source_labels_the_days(self):
        old = date.today() - timedelta(days=14)
        self.write_day(old, "first")
        source = self.journal.week_source(week_of(old))
        self.assertIn(f"## {old.isoformat()}", source)

    def test_roll_week_writes_one_condensed_file(self):
        old = date.today() - timedelta(days=14)
        self.write_day(old, "built a thing")
        seen = []
        path = self.journal.roll_week(
            week_of(old), lambda text: seen.append(text) or "The week in one paragraph."
        )
        self.assertIsNotNone(path)
        text = path.read_text(encoding="utf-8")
        self.assertIn(week_of(old), text)
        self.assertIn("The week in one paragraph.", text)
        self.assertIn("built a thing", seen[0])

    def test_roll_week_is_idempotent(self):
        old = date.today() - timedelta(days=14)
        self.write_day(old)
        calls = []
        self.journal.roll_week(week_of(old), lambda text: calls.append(1) or "digest")
        self.assertIsNone(self.journal.roll_week(week_of(old), lambda text: "again"))
        self.assertEqual(len(calls), 1)

    def test_a_failed_condense_leaves_no_file(self):
        old = date.today() - timedelta(days=14)
        self.write_day(old)

        def boom(text):
            raise RuntimeError("provider down")

        self.assertIsNone(self.journal.roll_week(week_of(old), boom))
        self.assertFalse(self.journal.week_path(week_of(old)).exists())

    def test_an_empty_week_is_not_condensed(self):
        old = date.today() - timedelta(days=14)
        self.assertIsNone(self.journal.roll_week(week_of(old), lambda text: "x"))

    def test_empty_summary_is_refused(self):
        old = date.today() - timedelta(days=14)
        self.write_day(old)
        self.assertIsNone(self.journal.roll_week(week_of(old), lambda text: "   "))
        self.assertFalse(self.journal.week_path(week_of(old)).exists())


class HousekeepingTest(JournalCase):
    def test_stats_count_days_entries_and_weeks(self):
        self.journal.append("one", "note", when=datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.journal.append("two", "note", when=datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.journal.week_path("2026-W48").parent.mkdir(parents=True, exist_ok=True)
        self.journal.week_path("2026-W48").write_text("digest\n", encoding="utf-8")
        stats = self.journal.stats()
        self.assertEqual(stats["days"], 2)
        self.assertEqual(stats["entries"], 2)
        self.assertEqual(stats["weeks"], 1)
        self.assertGreater(stats["bytes"], 0)

    def test_wipe_removes_day_and_week_files(self):
        self.journal.append("one", "note")
        self.journal.week_path("2026-W48").parent.mkdir(parents=True, exist_ok=True)
        self.journal.week_path("2026-W48").write_text("digest\n", encoding="utf-8")
        self.assertEqual(self.journal.wipe(), 2)
        self.assertEqual(list(self.root.rglob("*.txt")), [])

    def test_read_day_is_empty_when_missing(self):
        self.assertEqual(self.journal.read_day(date(2020, 1, 1)), "")


if __name__ == "__main__":
    unittest.main()
