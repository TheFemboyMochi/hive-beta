import tempfile
import unittest
from pathlib import Path

from jarvis.sessions import SessionStore, title_from


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = SessionStore(Path(self.dir.name) / "sessions.db")

    def tearDown(self):
        self.dir.cleanup()

    def test_new_session_starts_empty_and_untitled(self):
        row = self.store.create()
        self.assertTrue(row["id"].startswith("s-"))
        self.assertEqual(row["title"], "")
        self.assertEqual(row["turn_count"], 0)
        self.assertEqual(self.store.messages(row["id"]), [])

    def test_first_user_message_becomes_the_title(self):
        row = self.store.create()
        self.store.add_message(row["id"], "user", "Coinforge needs a new coin texture")
        listed = self.store.list()
        self.assertEqual(listed[0]["title"], "Coinforge needs a new coin texture")

    def test_a_second_user_message_does_not_replace_the_title(self):
        row = self.store.create()
        self.store.add_message(row["id"], "user", "first thing")
        self.store.add_message(row["id"], "user", "second thing")
        self.assertEqual(self.store.get(row["id"])["title"], "first thing")

    def test_long_title_is_cut_on_a_word(self):
        title = title_from("word " * 40)
        self.assertLessEqual(len(title), 73)
        self.assertTrue(title.endswith("..."))
        self.assertNotIn("wor...", title)

    def test_messages_come_back_oldest_first(self):
        row = self.store.create()
        self.store.add_message(row["id"], "user", "one")
        self.store.add_message(row["id"], "assistant", "two")
        self.store.add_message(row["id"], "user", "three")
        rows = self.store.messages(row["id"])
        self.assertEqual([item["content"] for item in rows], ["one", "two", "three"])

    def test_turn_count_counts_replies(self):
        row = self.store.create()
        self.store.add_message(row["id"], "user", "hi")
        self.store.add_message(row["id"], "assistant", "hello")
        self.assertEqual(self.store.get(row["id"])["turn_count"], 1)

    def test_list_puts_the_newest_session_first(self):
        first = self.store.create(title="first")
        second = self.store.create(title="second")
        self.store.add_message(first["id"], "user", "bump the old one")
        ids = [row["id"] for row in self.store.list()]
        self.assertEqual(ids[0], first["id"])
        self.assertIn(second["id"], ids)

    def test_list_preview_is_the_last_message(self):
        row = self.store.create()
        self.store.add_message(row["id"], "user", "question")
        self.store.add_message(row["id"], "assistant", "answer")
        self.assertEqual(self.store.list()[0]["preview"], "answer")

    def test_list_counts_messages(self):
        row = self.store.create()
        self.store.add_message(row["id"], "user", "a")
        self.store.add_message(row["id"], "assistant", "b")
        self.assertEqual(self.store.list()[0]["message_count"], 2)

    def test_rename_keeps_messages(self):
        row = self.store.create()
        self.store.add_message(row["id"], "user", "something")
        self.assertTrue(self.store.rename(row["id"], "the good one"))
        self.assertEqual(self.store.get(row["id"])["title"], "the good one")
        self.assertEqual(len(self.store.messages(row["id"])), 1)

    def test_persona_is_stored_on_the_session(self):
        row = self.store.create(persona="muse")
        self.assertEqual(row["persona"], "muse")
        self.store.set_persona(row["id"], "vex")
        self.assertEqual(self.store.get(row["id"])["persona"], "vex")

    def test_digest_round_trips(self):
        row = self.store.create()
        self.store.set_digest(row["id"], "they talked about moths")
        self.assertEqual(self.store.get(row["id"])["digest"], "they talked about moths")

    def test_delete_from_drops_that_message_and_its_reply(self):
        row = self.store.create()
        first = self.store.add_message(row["id"], "user", "first")
        self.store.add_message(row["id"], "assistant", "one")
        second = self.store.add_message(row["id"], "user", "second")
        self.store.add_message(row["id"], "assistant", "two")
        self.assertEqual(self.store.delete_from(row["id"], second["id"]), 2)
        self.assertEqual([m["content"] for m in self.store.messages(row["id"])], ["first", "one"])
        self.assertEqual(self.store.get(row["id"])["turn_count"], 1)
        self.assertEqual(self.store.delete_from(row["id"], first["id"]), 2)
        self.assertEqual(self.store.messages(row["id"]), [])
        self.assertEqual(self.store.get(row["id"])["turn_count"], 0)

    def test_work_is_stored_with_a_reply(self):
        row = self.store.create()
        saved = self.store.add_message(
            row["id"],
            "assistant",
            "done",
            work=[{"name": "file.write", "detail": "a.py", "ok": True}],
        )
        self.assertEqual(self.store.messages(row["id"])[0]["work"][0]["name"], "file.write")
        self.assertEqual(saved["work"][0]["detail"], "a.py")

    def test_delete_removes_the_messages_too(self):
        row = self.store.create()
        self.store.add_message(row["id"], "user", "gone soon")
        self.assertTrue(self.store.delete(row["id"]))
        self.assertIsNone(self.store.get(row["id"]))
        self.assertEqual(self.store.messages(row["id"]), [])

    def test_adding_to_a_missing_session_raises(self):
        with self.assertRaises(KeyError):
            self.store.add_message("s-nope", "user", "hello")

    def test_stats_counts_rows(self):
        row = self.store.create()
        self.store.add_message(row["id"], "user", "hi")
        self.store.add_message(row["id"], "assistant", "hey")
        stats = self.store.stats()
        self.assertEqual(stats["sessions"], 1)
        self.assertEqual(stats["messages"], 2)
        self.assertGreater(stats["bytes"], 0)


if __name__ == "__main__":
    unittest.main()
