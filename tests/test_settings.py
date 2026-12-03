import json
import os
import tempfile
import threading
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jarvis.brain import ChatResult
from jarvis.config import REPO_ROOT, load_config
from jarvis.personas import persona_source, remove_persona, write_persona
from jarvis.server import Server, Service
from jarvis.settings import remove_table, set_env, set_table, valid_name


class TomlWriterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_set_table_keeps_comments_and_other_tables(self):
        path = self.root / "config.toml"
        path.write_text(
            "# a comment that must survive\n"
            "[brain]\n"
            "base_url = \"https://one.test/v1\"  # inline note\n"
            "temperature = 0.4\n"
            "\n"
            "[models]\n"
            "reasoner = \"old\"\n"
        )
        set_table(path, "models", {"reasoner": "new", "coder": "code-model"})
        text = path.read_text()
        self.assertIn("# a comment that must survive", text)
        self.assertIn("# inline note", text)
        raw = tomllib.loads(text)
        self.assertEqual(raw["models"]["reasoner"], "new")
        self.assertEqual(raw["models"]["coder"], "code-model")
        self.assertEqual(raw["brain"]["temperature"], 0.4)

    def test_set_table_creates_a_nested_provider(self):
        path = self.root / "config.toml"
        path.write_text("[brain]\nbase_url = \"https://one.test/v1\"\n")
        set_table(path, "providers.beta", {"base_url": "https://two.test/v1", "key_env": "BETA_KEY"})
        raw = tomllib.loads(path.read_text())
        self.assertEqual(raw["providers"]["beta"]["key_env"], "BETA_KEY")
        self.assertEqual(raw["brain"]["base_url"], "https://one.test/v1")

    def test_remove_table_takes_only_that_table(self):
        path = self.root / "config.toml"
        path.write_text(
            "[providers.alpha]\nbase_url = \"https://a.test/v1\"\n\n"
            "[providers.beta]\nbase_url = \"https://b.test/v1\"\n"
        )
        self.assertTrue(remove_table(path, "providers.alpha"))
        raw = tomllib.loads(path.read_text())
        self.assertNotIn("alpha", raw["providers"])
        self.assertIn("beta", raw["providers"])
        self.assertFalse(remove_table(path, "providers.alpha"))

    def test_set_env_is_private_and_keeps_other_lines(self):
        path = self.root / ".env"
        path.write_text("OTHER=1\nBETA_API_KEY=old\n")
        set_env(path, "BETA_API_KEY", "new-secret")
        text = path.read_text()
        self.assertIn("OTHER=1", text)
        self.assertIn("BETA_API_KEY=new-secret", text)
        self.assertNotIn("old", text)
        if os.name != "nt":  # Windows has no POSIX mode bits
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_name_validation(self):
        self.assertTrue(valid_name("runcomputer"))
        self.assertTrue(valid_name("my-host_2"))
        self.assertFalse(valid_name("Has Space"))
        self.assertFalse(valid_name("Uni-Code"))
        self.assertFalse(valid_name("x"))
        self.assertFalse(valid_name(""))


class PersonaFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_read_remove(self):
        saved = write_persona(
            self.root,
            "raven",
            {
                "name": "Raven",
                "short": "rav",
                "description": "test persona",
                "aliases": "bird, corvid",
                "prompt": "You are {{NAME}} for {{USER}}.",
            },
        )
        self.assertEqual(saved["key"], "raven")
        self.assertEqual(saved["aliases"], ["raven", "bird", "corvid"])
        self.assertIn("{{NAME}}", saved["prompt"])

        self.assertTrue((self.root / "raven.toml").is_file())
        self.assertTrue((self.root / "raven.md").is_file())
        self.assertIsNotNone(persona_source(self.root, "raven"))

        self.assertTrue(remove_persona(self.root, "raven"))
        self.assertIsNone(persona_source(self.root, "raven"))
        self.assertFalse(remove_persona(self.root, "raven"))

    def test_bad_key_is_rejected(self):
        with self.assertRaises(ValueError):
            write_persona(self.root, "../escape", {"name": "x", "prompt": "y"})

    def test_empty_prompt_is_rejected(self):
        with self.assertRaises(ValueError):
            write_persona(self.root, "raven", {"name": "Raven", "prompt": "  "})


MINIMAL_CONFIG = """\
# a tiny project for the settings routes
[identity]
name = "Test Hive"
short = "hive"
user = "Tester"

[brain]
base_url = "https://api.example.test/v1"
api_key_env = "TEST_PROVIDER_KEY"
provider = "alpha"

[providers.alpha]
base_url = "https://api.example.test/v1"
key_env = "TEST_PROVIDER_KEY"

[models]
reasoner = "test-model"
router = "test-model"
coder = ""

[personas]
dir = "personas"
default = "hive"
"""


class FakeBrain:
    def chat(self, messages, tools=None, model=None, **kwargs):
        return ChatResult(
            message={"role": "assistant", "content": "test reply"},
            elapsed_ms=1,
            usage={},
            finish_reason="stop",
        )


class SettingsRoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["TEST_PROVIDER_KEY"] = "alpha-secret-1234"
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        personas = cls.root / "personas"
        personas.mkdir()
        from support import persona_dir

        for source in persona_dir().glob("*"):
            if source.is_file() and source.suffix in {".toml", ".md"}:
                (personas / source.name).write_bytes(source.read_bytes())
        (cls.root / "config.toml").write_text(MINIMAL_CONFIG)
        cfg = load_config(cls.root / "config.toml")
        cls.service = Service(cfg)
        cls.service.brain = FakeBrain()
        cls.httpd = Server(("127.0.0.1", 0), cls.service, quiet=True)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        cls.tmp.cleanup()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path):
        with urlopen(self.url(path), timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))

    def send(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(
            self.url(path),
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def assert_client_error(self, call, code):
        with self.assertRaises(HTTPError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        caught.exception.close()

    def test_settings_view_never_leaks_the_key(self):
        data = self.get("/api/settings")
        alpha = data["providers"][0]
        self.assertEqual(alpha["name"], "alpha")
        self.assertTrue(alpha["has_key"])
        self.assertTrue(alpha["key_hint"].endswith("1234"))
        self.assertNotIn("alpha-secret-1234", json.dumps(data))
        self.assertEqual(data["default_provider"], "alpha")

    def test_add_provider_writes_config_and_env(self):
        status, data = self.send(
            "POST",
            "/api/settings/providers",
            {
                "name": "beta",
                "label": "Beta",
                "base_url": "https://api.beta.test/v1/",
                "api_key": "beta-secret-9876",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["provider"]["base_url"], "https://api.beta.test/v1")
        self.assertTrue(data["provider"]["has_key"])
        raw = tomllib.loads((self.root / "config.toml").read_text())
        self.assertEqual(raw["providers"]["beta"]["key_env"], "BETA_API_KEY")
        self.assertIn("BETA_API_KEY=beta-secret-9876", (self.root / ".env").read_text())
        view = self.get("/api/settings")
        self.assertEqual({p["name"] for p in view["providers"]}, {"alpha", "beta", "anthropic", "claude-code"})

    def test_bad_provider_is_a_client_error(self):
        self.assert_client_error(
            lambda: self.send("POST", "/api/settings/providers", {"name": "no space"}),
            400,
        )
        self.assert_client_error(
            lambda: self.send(
                "POST",
                "/api/settings/providers",
                {"name": "gamma", "base_url": "ftp://nope.test"},
            ),
            400,
        )

    def test_models_and_default_provider_change(self):
        status, data = self.send(
            "POST",
            "/api/settings/models",
            {"reasoner": "a-model", "router": "r-model", "coder": "c-model"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["models"]["coder"], "c-model")
        self.send("POST", "/api/settings/providers/alpha/default", {})
        raw = tomllib.loads((self.root / "config.toml").read_text())
        self.assertEqual(raw["brain"]["provider"], "alpha")
        self.assertEqual(raw["models"]["reasoner"], "a-model")

        status, data = self.send("POST", "/api/settings/models", {"coder": ""})
        self.assertEqual(status, 200)
        self.assertEqual(data["models"]["coder"], "")
        raw = tomllib.loads((self.root / "config.toml").read_text())
        self.assertEqual(raw["models"]["coder"], "")

    def test_new_provider_can_be_removed(self):
        self.send(
            "POST",
            "/api/settings/providers",
            {"name": "gamma", "base_url": "https://api.gamma.test/v1"},
        )
        status, data = self.send("DELETE", "/api/settings/providers/gamma")
        self.assertEqual(status, 200)
        self.assertEqual(data["deleted"], "gamma")
        view = self.get("/api/settings")
        self.assertNotIn("gamma", {p["name"] for p in view["providers"]})

    def test_default_provider_cannot_be_removed(self):
        self.assert_client_error(
            lambda: self.send("DELETE", "/api/settings/providers/alpha"), 400
        )

    def test_persona_crud(self):
        status, data = self.send(
            "POST",
            "/api/personas",
            {
                "key": "raven",
                "name": "Raven",
                "short": "rav",
                "description": "settings test",
                "aliases": ["bird"],
                "prompt": "You are {{NAME}}. Never use an em dash.",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(data["persona"]["key"], "raven")
        self.assertTrue((self.root / "personas" / "raven.md").is_file())

        listing = self.get("/api/personas")
        self.assertIn("raven", {row["key"] for row in listing["personas"]})

        status, data = self.send(
            "PUT",
            "/api/personas/raven",
            {
                "name": "Raven",
                "short": "rav",
                "description": "edited",
                "aliases": ["bird", "corvid"],
                "prompt": "Short and sharp.",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["persona"]["description"], "edited")
        self.assertEqual(data["persona"]["prompt"], "Short and sharp.")

        status, data = self.send("DELETE", "/api/personas/raven")
        self.assertEqual(status, 200)
        self.assertFalse((self.root / "personas" / "raven.md").exists())
        self.assertFalse((self.root / "personas" / "raven.toml").exists())

    def test_default_persona_cannot_be_removed(self):
        self.assert_client_error(lambda: self.send("DELETE", "/api/personas/hive"), 400)

    def test_mic_status_is_available(self):
        data = self.get("/api/mic")
        self.assertEqual(data["state"], "idle")
        self.assertIn("available", data)
        self.assertGreater(data["max_seconds"], 0)


if __name__ == "__main__":
    unittest.main()
