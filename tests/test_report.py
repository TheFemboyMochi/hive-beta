import unittest
from pathlib import Path

from types import SimpleNamespace

from jarvis.report import _names, redact


class RedactTest(unittest.TestCase):
    def test_keys_webhooks_and_mail_are_hidden(self):
        text = (
            "key sk-or-v1-0123456789abcdef0123 and ghp_ABCDEFGHIJKLMNOPQRSTUV12 "
            "hook https://discord.com/api/webhooks/123/abcDEF-token "
            "Authorization: Bearer abcdefghijklmnop12345 "
            "api_key=hunter2hunter2 mail me@example.org"
        )
        out = redact(text)
        for secret in ("sk-or-v1", "ghp_", "webhooks/123", "abcdefghijklmnop12345", "hunter2", "me@example.org"):
            self.assertNotIn(secret, out)

    def test_known_keys_names_and_home_are_hidden(self):
        home = str(Path.home())
        text = f"Robin Example's file {home}/notes.txt failed with key zz-plain-key-value"
        out = redact(text, names=("Robin Example", "Robin"), keys=("zz-plain-key-value",))
        self.assertNotIn("Robin", out)
        self.assertNotIn(home, out)
        self.assertNotIn("zz-plain-key-value", out)
        self.assertIn("~/notes.txt", out)

    def test_default_user_is_not_a_name(self):
        cfg = SimpleNamespace(identity=SimpleNamespace(user="the user"))
        self.assertEqual(_names(cfg), ())
        cfg = SimpleNamespace(identity=SimpleNamespace(user="Robin of the Hill"))
        self.assertEqual(_names(cfg), ("Robin of the Hill", "Robin", "Hill"))

    def test_ordinary_text_survives(self):
        text = "BrainError: 503 Service Unavailable after 3 attempts (model deepseek-v4.1)"
        self.assertEqual(redact(text), text)


if __name__ == "__main__":
    unittest.main()
