"""Importing an OpenCode / Claude Code setup, against a fake home directory."""

import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from jarvis import importer

CONFIG = """[brain]
base_url = "https://api.runcomputer.test/v1"
api_key_env = "RUNCOMPUTER_API_KEY"

[safety]
shell = "ask"
"""


class ImporterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.hive = self.home / "Hive"
        self.hive.mkdir()
        self.config = self.hive / "config.toml"
        self.config.write_text(CONFIG)
        self.env = self.hive / ".env"
        oc = self.home / ".config" / "opencode"
        (oc / "command").mkdir(parents=True)
        (oc / "command" / "ship.md").write_text("---\ndescription: ship it\n---\nShip $ARGUMENTS\n")
        (oc / "opencode.json").write_text(
            """{
  // comments and trailing commas are fine in OpenCode
  "mcp": {"servers": {
    "github": {"type": "local", "command": ["npx", "gh-mcp"], "environment": {"TOKEN": "{env:GH_TOKEN}"}},
    "far": {"type": "remote", "url": "https://mcp.example/x"},
  }},
  "provider": {
    "deepai": {"name": "DeepAI", "options": {"baseURL": "https://api.deepai.test/v1", "apiKey": "sk-secret-value"}},
    "envy": {"options": {"baseURL": "https://envy.test/v1", "apiKey": "{env:ENVY_KEY}"}},
    "runcomputer": {"options": {"baseURL": "https://api.runcomputer.test/v1/"}},
    "builtin": {"options": {}},
  },
}"""
        )
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "CLAUDE.md").write_text("Be brief.\n")
        (self.home / ".claude" / "settings.json").write_text(
            json.dumps({"permissions": {"allow": ["Bash(git status:*)", "Read(*)"], "deny": ["Bash(rm -rf:*)"]}})
        )
        (self.home / ".claude.json").write_text(
            json.dumps({"mcpServers": {"files": {"command": "fs-mcp", "args": ["--root", "/tmp"]}}})
        )
        patches = [
            mock.patch.object(importer, "HOME", self.home),
            mock.patch.object(importer, "HIVE_COMMANDS", self.home / ".config" / "hive" / "commands"),
            mock.patch.object(importer, "HIVE_AGENTS", self.home / ".config" / "hive" / "AGENTS.md"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def by_id(self):
        return {item.id: item for item in importer.scan(self.config)}

    def test_scan_finds_and_classifies(self):
        items = self.by_id()
        self.assertEqual(items["opencode:mcp:github"].status, "new")
        self.assertEqual(items["opencode:mcp:far"].status, "unsupported")
        self.assertEqual(items["opencode:provider:runcomputer"].status, "exists")
        self.assertEqual(items["opencode:provider:builtin"].status, "unsupported")
        self.assertEqual(items["opencode:provider:envy"].data["key_env"], "ENVY_KEY")
        self.assertEqual(items["claude:mcp:files"].data["command"], ["fs-mcp", "--root", "/tmp"])
        self.assertEqual(items["claude:permissions:shell"].data, {"allow": ["git status*"], "deny": ["rm -rf*"]})
        self.assertIn("opencode:command:ship", items)
        self.assertIn("claude:instructions:global", items)
        # The scan never shows a key.
        self.assertNotIn("sk-secret", json.dumps([i.view() for i in items.values()]))

    def test_opencode_global_instructions_are_offered_not_read(self):
        oc = self.home / ".config" / "opencode" / "AGENTS.md"
        oc.write_text("OpenCode rules\n")
        items = self.by_id()
        item = items["opencode:instructions:global"]
        self.assertEqual(item.kind, "instructions")
        results = importer.apply([item.id], self.config, self.env)
        self.assertTrue(results[0]["ok"], results)
        hive = self.home / ".config" / "hive" / "AGENTS.md"
        self.assertEqual(hive.read_text(), "OpenCode rules\n")

    def test_apply_writes_everything_and_is_idempotent(self):
        ids = [i.id for i in importer.scan(self.config) if i.status == "new"]
        results = importer.apply(ids, self.config, self.env)
        self.assertTrue(all(r["ok"] for r in results), results)
        cfg = tomllib.loads(self.config.read_text())
        self.assertEqual(cfg["mcp"]["github"]["command"], ["npx", "gh-mcp"])
        self.assertEqual(cfg["mcp"]["github"]["env"], {"TOKEN": "{env:GH_TOKEN}"})
        # The implicit default was written down first, so it stays the default.
        self.assertEqual(cfg["brain"]["provider"], "runcomputer")
        self.assertEqual(cfg["providers"]["runcomputer"]["base_url"], "https://api.runcomputer.test/v1")
        self.assertEqual(cfg["providers"]["deepai"]["key_env"], "DEEPAI_API_KEY")
        self.assertIn("DEEPAI_API_KEY=sk-secret-value", self.env.read_text())
        self.assertEqual(cfg["safety"]["shell_allow"], ["git status*"])
        self.assertEqual(cfg["safety"]["shell"], "ask")
        self.assertTrue((self.home / ".config" / "hive" / "commands" / "ship.md").is_file())
        self.assertEqual((self.home / ".config" / "hive" / "AGENTS.md").read_text(), "Be brief.\n")
        # Second scan: everything imported now reads as already there.
        again = [i for i in importer.scan(self.config) if i.status == "new"]
        self.assertEqual(again, [])

    def test_mcp_env_references_expand(self):
        from jarvis.mcp import parse_servers

        with mock.patch.dict("os.environ", {"GH_TOKEN": "abc"}):
            server = parse_servers({"gh": {"command": ["x"], "env": {"A": "{env:GH_TOKEN}", "B": "${GH_TOKEN}!"}}})[0]
        self.assertEqual(server.env, {"A": "abc", "B": "abc!"})


if __name__ == "__main__":
    unittest.main()
