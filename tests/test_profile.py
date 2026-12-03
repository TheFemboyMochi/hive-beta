import tempfile
import unittest
from pathlib import Path

from jarvis.profile import MAX_CHARS, Profile, prompt_block


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "User.md"
        self.profile = Profile(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_profile_is_empty_and_injects_nothing(self):
        self.assertEqual(self.profile.read(), "")
        self.assertEqual(self.profile.block(), "")

    def test_save_and_read_round_trip(self):
        self.profile.save("  Sam, they/them. Builds garden planners.  ")
        self.assertIn("Sam, they/them. Builds garden planners.", self.profile.read())
        self.assertTrue(self.path.is_file())
        self.assertIn("About the user", self.profile.block())
        self.assertIn("garden", self.profile.block())

    def test_blank_save_removes_the_file(self):
        self.profile.save("something")
        self.profile.save("   ")
        self.assertFalse(self.path.exists())
        self.assertEqual(self.profile.read(), "")

    def test_long_profile_is_capped_with_a_marker(self):
        self.profile.save("x" * (MAX_CHARS + 50))
        block = self.profile.block()
        self.assertIn("chars hidden", block)
        self.assertLess(len(block), MAX_CHARS + 200)

    def test_view_reports_size(self):
        self.profile.save("hello")
        view = self.profile.view()
        self.assertEqual(view["chars"], len(prompt_block(self.profile.fields())))
        self.assertEqual(view["path"], str(self.path))
        self.assertEqual(view["max_chars"], MAX_CHARS)

    def test_fields_round_trip_and_backup(self):
        self.profile.save({"fields": {"nickname": "Sam", "pronouns": "they/them"}})
        fields = self.profile.fields()
        self.assertEqual(fields["nickname"], "Sam")
        self.assertEqual(fields["pronouns"], "they/them")
        self.assertIn("Nickname: Sam", self.profile.block())
        self.profile.save({"fields": {"nickname": "Mad"}})
        backup = self.path.with_name(self.path.name + ".bak")
        self.assertTrue(backup.is_file())
        self.assertIn("they/them", backup.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
