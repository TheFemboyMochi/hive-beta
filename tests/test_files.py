import tempfile
import unittest
from pathlib import Path

from jarvis.tools.files import build_file_skills


class FileToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.skills = {skill.name: skill for skill in build_file_skills([self.root])}
        self.note = self.root / "note.txt"
        self.note.write_text("alpha\nbeta\ngamma\n")

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, name, **args):
        return self.skills[name].handler(args)

    def test_read_numbers_lines(self):
        result = self.call("file.read", path=str(self.note))
        self.assertTrue(result.ok)
        self.assertIn("1 | alpha", result.summary)
        self.assertEqual(result.data["total_lines"], 3)

    def test_read_pages_through_a_long_file(self):
        result = self.call("file.read", path=str(self.note), start_line=2, lines=1)
        self.assertTrue(result.ok)
        self.assertIn("2 | beta", result.summary)
        self.assertNotIn("alpha", result.summary)

    def test_list_finds_a_glob(self):
        (self.root / "other.md").write_text("x")
        result = self.call("file.list", path=str(self.root), pattern="*.md")
        self.assertTrue(result.ok)
        self.assertIn("other.md", result.summary)
        self.assertNotIn("note.txt", result.summary)

    def test_search_returns_matching_lines(self):
        result = self.call("file.search", pattern="beta", path=str(self.root))
        self.assertTrue(result.ok)
        self.assertIn("note.txt:2:beta", result.summary)

    def test_write_and_replace(self):
        target = self.root / "sub" / "new.txt"
        wrote = self.call("file.write", path=str(target), content="one\ntwo\n")
        self.assertTrue(wrote.ok)
        self.assertEqual(target.read_text(), "one\ntwo\n")

        edited = self.call("file.replace", path=str(target), old="two", new="three")
        self.assertTrue(edited.ok)
        self.assertEqual(target.read_text(), "one\nthree\n")

    def test_append_keeps_existing_text(self):
        self.call("file.write", path=str(self.note), content="delta\n", append=True)
        self.assertIn("delta", self.note.read_text())
        self.assertIn("alpha", self.note.read_text())

    def test_path_outside_the_root_is_refused(self):
        result = self.call("file.read", path="/etc/hostname")
        self.assertFalse(result.ok)
        self.assertEqual(result.error["code"], "file_error")
        self.assertIn("outside", result.summary)

    def test_dotenv_is_refused(self):
        secret = self.root / ".env"
        secret.write_text("KEY=value\n")
        result = self.call("file.read", path=str(secret))
        self.assertFalse(result.ok)
        self.assertIn("secret", result.summary)

    def test_missing_file_errors_cleanly(self):
        result = self.call("file.read", path=str(self.root / "nope.txt"))
        self.assertFalse(result.ok)
        self.assertIn("does not exist", result.summary)

    def test_shell_runs_in_a_root(self):
        result = self.call("shell.run", command="echo hive", cwd=str(self.root))
        self.assertTrue(result.ok)
        self.assertIn("hive", result.summary)
        self.assertEqual(result.data["exit"], 0)

    def test_shell_reports_a_failing_exit(self):
        result = self.call("shell.run", command="exit 3", cwd=str(self.root))
        self.assertFalse(result.ok)
        self.assertEqual(result.data["exit"], 3)


if __name__ == "__main__":
    unittest.main()
