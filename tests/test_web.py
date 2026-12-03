import unittest

from jarvis.tools import build_registry
from jarvis.tools.web import _clip, _is_public_url, strip_html


class StripHtmlTest(unittest.TestCase):
    def test_removes_tags_and_scripts(self):
        raw = "<html><head><title>x</title></head><body><script>bad()</script><p>Hello &amp; welcome</p></body></html>"
        text = strip_html(raw)
        self.assertIn("Hello & welcome", text)
        self.assertNotIn("bad()", text)
        self.assertNotIn("<p>", text)


class ClipTest(unittest.TestCase):
    def test_short_untouched(self):
        self.assertEqual(_clip("abc", 10), "abc")

    def test_long_marked(self):
        out = _clip("x" * 100, 40)
        self.assertIn("chars hidden", out)


class PublicUrlTest(unittest.TestCase):
    def test_public_ok(self):
        self.assertTrue(_is_public_url("https://example.com/page"))

    def test_localhost_blocked(self):
        self.assertFalse(_is_public_url("http://localhost:8080/x"))
        self.assertFalse(_is_public_url("http://127.0.0.1/x"))
        self.assertFalse(_is_public_url("http://192.168.1.1/x"))

    def test_scheme_blocked(self):
        self.assertFalse(_is_public_url("file:///etc/passwd"))


class RegistryTest(unittest.TestCase):
    def test_web_skills_registered(self):
        names = {spec["function"]["name"] for spec in build_registry().tool_specs()}
        self.assertIn("web.search", names)
        self.assertIn("web.fetch", names)
        self.assertIn("clock.now", names)


if __name__ == "__main__":
    unittest.main()
