import contextlib
import os
import sys
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

import socket

from jarvis.update import (
    UpdateError,
    find_repo,
    github_repo,
    hive_running,
    latest_release,
    read_release,
    read_version,
    run,
    main,
    newer,
    relaunch,
    undo,
    update_zip,
)
from unittest import mock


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

    def test_pips_egg_info_does_not_count_as_a_change(self):
        self.run_update()
        info = self.root / "src" / "hive.egg-info"
        info.mkdir()
        (info / "PKG-INFO").write_text("x")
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
        with contextlib.redirect_stdout(io.StringIO()):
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


    def test_the_launcher_stays_executable(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, text in NEW.items():
                archive.writestr(f"hive-beta-main/{name}", text)
            info = zipfile.ZipInfo("hive-beta-main/hive")
            info.external_attr = 0o100755 << 16
            archive.writestr(info, "#!/bin/sh\n")
        data = buffer.getvalue()
        update_zip(self.root, "o/r", fetch=lambda url: data)
        self.assertTrue((self.root / "hive").stat().st_mode & 0o100)

    def test_a_release_tag_is_fetched_and_remembered(self):
        urls = []
        data = make_zip(NEW, top="hive-beta-0.3")
        update_zip(self.root, "o/r", tag="v0.3", fetch=lambda url: urls.append(url) or data)
        self.assertEqual(urls, ["https://github.com/o/r/archive/refs/tags/v0.3.zip"])
        self.assertEqual(read_release(self.root), "v0.3")
        undo(self.root)
        self.assertEqual(read_release(self.root), "")

    def test_undo_puts_the_old_code_back(self):
        self.run_update()
        self.assertEqual(read_version(self.root), "0.8.0")
        self.assertEqual(undo(self.root), "0.7.0")
        self.assertEqual(read_version(self.root), "0.7.0")
        self.assertTrue((self.root / "src/jarvis/stale.py").exists())
        self.assertFalse((self.root / "src/jarvis/fresh.py").exists())
        self.assertEqual(self.text("README.md"), "old readme\n")
        # tools/ did not exist before the update, so it goes again.
        self.assertFalse((self.root / "tools").exists())
        # Their files are still theirs.
        self.assertEqual(self.text("config.toml"), "[identity]\nname = 'mine'\n")
        self.assertFalse((self.root / ".update-backup").exists())
        with self.assertRaises(UpdateError):
            undo(self.root)

    def test_nothing_new_keeps_the_backup_of_the_last_real_update(self):
        self.run_update()
        self.run_update()
        self.assertEqual(undo(self.root), "0.7.0")

    def test_update_refuses_while_hive_is_running(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        try:
            self.assertTrue(hive_running(port))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run(self.root, "https://github.com/o/r", port=port), 1)
        finally:
            listener.close()
        self.assertEqual(read_version(self.root), "0.7.0")


class ReleaseTest(unittest.TestCase):
    def test_newest_non_draft_release_wins(self):
        releases = [
            {"tag_name": "v0.4", "draft": True},
            {"tag_name": "v0.3", "name": "Beta 0.3", "html_url": "https://x/v0.3", "body": "notes", "prerelease": True},
            {"tag_name": "v0.2"},
        ]
        release = latest_release("o/r", fetch_json=lambda url: releases)
        self.assertEqual(release["tag"], "v0.3")
        self.assertEqual(release["notes"], "notes")

    def test_no_releases(self):
        self.assertEqual(latest_release("o/r", fetch_json=lambda url: []), {})
        self.assertEqual(latest_release("o/r", fetch_json=lambda url: {"message": "Not Found"}), {})

    def test_odd_tags_are_ignored(self):
        self.assertEqual(latest_release("o/r", fetch_json=lambda url: [{"tag_name": "../x"}]), {})


class StandaloneTest(unittest.TestCase):
    def test_a_folder_that_is_not_hive_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([tmp, "--repo", "o/r"]), 1)
        self.assertIn("not a Hive folder", out.getvalue())

    def test_the_updater_needs_only_the_standard_library(self):
        import ast

        source = (Path(__file__).resolve().parents[1] / "src" / "jarvis" / "update.py").read_text()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.level, 1, "update.py must not import from jarvis")
                self.assertNotIn("jarvis", node.module or "")

    def test_relaunch_reopens_hive_in_the_same_mode(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("subprocess.Popen") as popen:
            root = Path(tmp)
            (root / "hive").write_text("#!/bin/sh\n")
            relaunch(root, "serve")
        argv = popen.call_args.args[0]
        self.assertEqual(argv[-1], "serve")
        self.assertEqual(argv[0], "cmd" if os.name == "nt" else sys.executable)
        self.assertEqual(popen.call_args.kwargs["cwd"], root)
        self.assertEqual(popen.call_args.kwargs["env"]["HIVE_RESTARTED"], "1")

    def test_relaunch_happens_even_when_the_update_fails(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("jarvis.update.relaunch") as again:
            root = Path(tmp)
            (root / "tools").mkdir()
            (root / "tools" / "make_beta.py").write_text("")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run(root, "", relaunch_mode="window"), 1)
        again.assert_called_once_with(root, "window")


class NewerTest(unittest.TestCase):
    def test_versions(self):
        self.assertTrue(newer("v0.3", "v0.2"))
        self.assertTrue(newer("v0.10", "v0.9"))
        self.assertFalse(newer("v0.2", "v0.3"))
        self.assertFalse(newer("v0.3", "v0.3"))
        self.assertFalse(newer("", "v0.3"))


class DownloadTest(unittest.TestCase):
    def test_a_cut_off_download_is_tried_again(self):
        import http.client

        from jarvis import update

        calls = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n):
                calls.append(1)
                if len(calls) == 1:
                    raise http.client.IncompleteRead(b"x")
                return b"zipdata"

        with mock.patch.object(update, "urlopen", lambda *a, **k: Response()), mock.patch.object(update.time, "sleep"):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(update._download("https://x"), b"zipdata")
        self.assertEqual(len(calls), 2)

    def test_an_unexpected_crash_still_reopens_hive(self):
        from jarvis import update

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(update, "relaunch") as again, \
                mock.patch.object(update, "_run", side_effect=RuntimeError("boom")):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(update.run(Path(tmp), relaunch_mode="serve"), 1)
        again.assert_called_once()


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
