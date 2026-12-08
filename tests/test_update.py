import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from jarvis.update import UpdateError, find_repo, github_repo, read_version, run, update_zip


def make_zip(files: dict[str, str], top: str = "hive-beta-main") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(f"{top}/{name}" if top else name, text)
    return buffer.getvalue()


NEW = {
    "src/jarvis/__init__.py": '__version__ = "0.8.0"\n',
    "src/jarvis/fresh.py": "x = 1\n",
    "tests/test_a.py": "# new\n",
    "README.md": "new readme\n",
    "config.toml": "[identity]\nname = 'default'\n",
    ".env.example": "KEY=\n",
    "personas/hive.toml": "name = 'Hive v2'\n",
    "personas/muse.toml": "name = 'Muse'\n",
    "tools/build_apk.py": "# v2\n",
}


class UpdateZipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        files = {
            "src/jarvis/__init__.py": '__version__ = "0.7.0"\n',
            "src/jarvis/stale.py": "gone upstream\n",
            "tests/test_a.py": "# old\n",
            "README.md": "old readme\n",
            "config.toml": "[identity]\nname = 'mine'\n",
            ".env": "KEY=secret\n",
            "User.md": "about me\n",
            "personas/hive.toml": "name = 'My Hive'\n",
            "data/memory.db": "facts",
            ".venv/marker": "venv",
        }
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def tearDown(self):
        self.tmp.cleanup()

    def run_update(self, files=NEW, **kwargs):
        data = make_zip(files, **kwargs)
        return update_zip(self.root, "owner/hive-beta", fetch=lambda url: data)

    def text(self, name):
        return (self.root / name).read_text()

    def test_code_is_replaced_and_user_files_are_kept(self):
        changed = self.run_update()
        self.assertEqual(read_version(self.root), "0.8.0")
        self.assertTrue((self.root / "src/jarvis/fresh.py").exists())
        self.assertFalse((self.root / "src/jarvis/stale.py").exists())
        self.assertEqual(self.text("README.md"), "new readme\n")
        self.assertEqual(self.text("tools/build_apk.py"), "# v2\n")
        # Theirs: untouched.
        self.assertEqual(self.text("config.toml"), "[identity]\nname = 'mine'\n")
        self.assertEqual(self.text(".env"), "KEY=secret\n")
        self.assertEqual(self.text("User.md"), "about me\n")
        self.assertEqual(self.text("personas/hive.toml"), "name = 'My Hive'\n")
        self.assertEqual(self.text("data/memory.db"), "facts")
        self.assertEqual(self.text(".venv/marker"), "venv")
        # A persona the new version ships is added.
        self.assertEqual(self.text("personas/muse.toml"), "name = 'Muse'\n")
        self.assertIn("personas/muse.toml (new)", changed)

    def test_a_second_run_changes_nothing(self):
        self.run_update()
        self.assertEqual(self.run_update(), [])

    def test_the_source_install_is_never_overwritten(self):
        # The private install the beta is built from has tools/make_beta.py.
        (self.root / "tools").mkdir()
        (self.root / "tools" / "make_beta.py").write_text("# builder\n")
        fetched = []
        with self.assertRaises(UpdateError):
            update_zip(self.root, "o/r", fetch=lambda url: fetched.append(url) or make_zip(NEW))
        self.assertEqual(fetched, [])
        self.assertEqual(read_version(self.root), "0.7.0")
        self.assertEqual(run(self.root, "https://github.com/o/r"), 1)
        self.assertTrue((self.root / "src/jarvis/stale.py").exists())

    def test_unsafe_paths_are_refused(self):
        evil = make_zip({"hive-beta-main/src/jarvis/x.py": "", "../escape.txt": "x"}, top="")
        with self.assertRaises(UpdateError):
            update_zip(self.root, "o/r", fetch=lambda url: evil)
        self.assertFalse((self.root.parent / "escape.txt").exists())

    def test_something_that_is_not_hive_is_refused(self):
        with self.assertRaises(UpdateError):
            self.run_update({"index.html": "<html>"})
        self.assertEqual(read_version(self.root), "0.7.0")

    def test_a_non_zip_is_refused(self):
        with self.assertRaises(UpdateError):
            update_zip(self.root, "o/r", fetch=lambda url: b"<html>not found</html>")


class RepoTest(unittest.TestCase):
    def test_github_urls(self):
        self.assertEqual(github_repo("https://github.com/a/hive-beta"), "a/hive-beta")
        self.assertEqual(github_repo("https://github.com/a/hive-beta.git"), "a/hive-beta")
        self.assertEqual(github_repo("git@github.com:a/hive-beta.git"), "a/hive-beta")
        self.assertEqual(github_repo("https://example.com/a/b"), "")
        self.assertEqual(github_repo(""), "")

    def test_no_source_without_config_or_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(find_repo(Path(tmp), ""), "")
            self.assertEqual(find_repo(Path(tmp), "https://github.com/a/b"), "a/b")


if __name__ == "__main__":
    unittest.main()
