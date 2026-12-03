import unittest

from jarvis import modes
from jarvis.tools import build_registry


class ModesTest(unittest.TestCase):
    def test_unknown_mode_falls_back_to_chat(self):
        self.assertEqual(modes.parse("nonsense"), "chat")
        self.assertEqual(modes.parse(None), "chat")
        self.assertEqual(modes.parse("CODE"), "code")

    def test_each_mode_has_a_prompt(self):
        for name in modes.MODES:
            self.assertIn("Mode:", modes.prompt(name))
            self.assertTrue(modes.LABELS[name])
        self.assertIn("No em dashes", modes.prompt("write"))

    def test_allows_matrix(self):
        allowed = {
            "chat": {"file.read", "file.search", "web.search", "persona.switch"},
            "write": {"file.read", "file.write", "file.replace"},
            "code": {"shell.run", "file.write", "file.replace"},
        }
        allowed["chat"].add("file.list")
        allowed["write"].add("file.list")
        allowed["code"].add("file.list")
        for mode, names in allowed.items():
            for name in names:
                self.assertTrue(modes.allows(mode, name), f"{mode} should allow {name}")
        self.assertFalse(modes.allows("chat", "file.write"))
        self.assertFalse(modes.allows("chat", "shell.run"))
        self.assertFalse(modes.allows("write", "shell.run"))
        self.assertTrue(modes.allows("code", "shell.run"))


class RegistryModeTest(unittest.TestCase):
    def names(self, mode):
        return {spec["function"]["name"] for spec in build_registry(mode=mode).tool_specs()}

    def test_specs_follow_the_mode(self):
        chat = self.names("chat")
        write = self.names("write")
        code = self.names("code")
        self.assertIn("file.read", chat)
        self.assertNotIn("file.write", chat)
        self.assertNotIn("shell.run", chat)
        self.assertIn("file.write", write)
        self.assertNotIn("shell.run", write)
        self.assertIn("shell.run", code)

    def test_dispatch_refuses_a_tool_the_mode_hides(self):
        registry = build_registry(mode="chat")
        result = registry.dispatch("file.write", {"path": "/tmp/x", "content": "x"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error["code"], "mode")

    def test_set_mode_changes_what_is_offered(self):
        registry = build_registry(mode="chat")
        self.assertNotIn("shell.run", {s["function"]["name"] for s in registry.tool_specs()})
        registry.set_mode("code")
        self.assertIn("shell.run", {s["function"]["name"] for s in registry.tool_specs()})


if __name__ == "__main__":
    unittest.main()
