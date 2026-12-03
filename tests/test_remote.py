"""The phone's door: pairing, device tokens, and what a phone may touch."""

import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jarvis.config import load_config
from jarvis.profile import Profile
from jarvis.remote import RemoteAccess
from jarvis.server import RemoteListener, Server, Service


class AccessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "remote.json"
        self.access = RemoteAccess(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_pair_once_and_tokens_are_hashed(self):
        code = self.access.new_code()["code"]
        paired = self.access.pair(code, "Muse 9")
        self.assertTrue(self.access.check(paired["token"]))
        self.assertNotIn(paired["token"], self.path.read_text())
        if os.name != "nt":  # Windows has no POSIX mode bits
            self.assertEqual(oct(self.path.stat().st_mode & 0o777), "0o600")
        with self.assertRaises(ValueError):
            self.access.pair(code, "again")  # one use
        # A fresh store reads the same devices back.
        self.assertTrue(RemoteAccess(self.path).check(paired["token"]))
        self.assertIsNone(self.access.check("nope"))

    def test_wrong_codes_lock_the_code(self):
        code = self.access.new_code()["code"]
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            with self.assertRaises(ValueError):
                self.access.pair(wrong, "x")
        with self.assertRaises(ValueError):
            self.access.pair(code, "x")  # even the right one, now

    def test_codes_expire_and_devices_revoke(self):
        code = self.access.new_code()["code"]
        self.access.code_expires = time.time() - 1
        with self.assertRaises(ValueError):
            self.access.pair(code, "x")
        token = self.access.pair(self.access.new_code()["code"], "a")["token"]
        other = self.access.pair(self.access.new_code()["code"], "b")["token"]
        device = self.access.check(token)
        self.access.revoke(device["id"])
        self.assertIsNone(self.access.check(token))
        self.assertTrue(self.access.check(other))


class PlainTest(unittest.TestCase):
    def test_markdown_becomes_one_readable_line(self):
        from jarvis.remote import plain

        text = "### Done\nI listed it.\n\n- `m.db` is **fine**\n\n```bash\nls -la\n```\n| a | b |\n| --- | --- |\n[docs](http://x)"
        self.assertEqual(plain(text), "Done I listed it. m.db is fine ls -la a b docs")


class RemoteHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("RUNCOMPUTER_API_KEY", "test-key")
        base = load_config()
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.config = root / "config.toml"
        cls.config.write_text((Path(__file__).resolve().parents[1] / "config.toml").read_text())
        cfg = replace(
            base,
            root=root,
            memory=replace(base.memory, path=root / "memory.db", summaries=False),
            journal=replace(base.journal, directory=root / "journal"),
            log=replace(base.log, turns=root / "turns.jsonl"),
            server=replace(base.server, sessions=root / "sessions.db"),
            feedback=replace(base.feedback, directory=root / "feedback", webhook=""),
            tools=replace(base.tools, snapshots=root / "snap.db"),
            remote=replace(base.remote, host="127.0.0.1", port=0, state=root / "remote.json"),
            mcp=(),
        )
        cls.service = Service(cfg, profile=Profile(root / "User.md"))
        cls.service.config_path = lambda: cls.config
        cls.httpd = Server(("127.0.0.1", 0), cls.service, quiet=True)
        import threading

        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.local = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.listener = RemoteListener(cls.service)
        cls.service.remote_listener = cls.listener
        assert cls.listener.start(), cls.listener.error
        cls.phone = f"http://127.0.0.1:{cls.listener.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.listener.stop()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def call(self, base, method, path, payload=None, token=""):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(base + path, data=data, method=method, headers=headers)
        try:
            with urlopen(request, timeout=10) as response:
                body = response.read()
                kind = response.headers.get("Content-Type", "")
                return response.status, (json.loads(body) if "json" in kind else body.decode())
        except HTTPError as exc:
            body = exc.read()
            exc.close()
            return exc.code, json.loads(body or b"{}")

    def pair(self):
        _, code = self.call(self.local, "POST", "/api/remote/code", {})
        status, data = self.call(self.phone, "POST", "/api/pair", {"code": code["code"], "name": "test"})
        self.assertEqual(status, 200)
        return data["token"]

    def test_page_is_public_but_the_api_needs_a_token(self):
        status, page = self.call(self.phone, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Hive Remote", page)
        self.assertEqual(self.call(self.phone, "GET", "/index.html")[0], 404)  # not the desktop app
        self.assertEqual(self.call(self.phone, "GET", "/api/sessions")[0], 401)
        self.assertEqual(self.call(self.phone, "GET", "/api/sessions", token="forged")[0], 401)

    def test_a_paired_phone_can_look_and_talk_but_not_administer(self):
        token = self.pair()
        status, data = self.call(self.phone, "GET", "/api/remote/activity", token=token)
        self.assertEqual(status, 200)
        self.assertIn("running", data)
        status, data = self.call(self.phone, "POST", "/api/sessions", {}, token=token)
        self.assertEqual(status, 201)
        for method, path in [
            ("GET", "/api/settings"),
            ("GET", "/api/memory"),
            ("GET", "/api/remote"),
            ("POST", "/api/remote/code"),
            ("POST", "/api/settings/safety"),
            ("POST", "/api/import"),
            ("DELETE", f"/api/sessions/{data['session']['id']}"),
        ]:
            self.assertEqual(self.call(self.phone, method, path, {}, token=token)[0], 403, path)

    def test_toggle_writes_config_and_reports_devices(self):
        token = self.pair()
        self.assertTrue(token)
        status, data = self.call(self.local, "GET", "/api/remote")
        self.assertEqual(status, 200)
        self.assertTrue(data["devices"])
        self.assertTrue(data["listening"])
        self.call(self.local, "POST", "/api/remote/enable", {"enabled": True})
        self.assertIn("[remote]", self.config.read_text())


if __name__ == "__main__":
    unittest.main()
