"""Claude Code as a provider: prompt shape, permissions, env scrubbing, results."""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jarvis.brain import BrainError
from jarvis.claude_code import ClaudeCodeBrain, TURN, TurnContext, permission_args, render

FAKE = r'''#!PY
import json, os, sys
argv = sys.argv[1:]
brief = argv[argv.index("--append-system-prompt-file") + 1]
record = {"argv": argv, "cwd": os.getcwd(), "stdin": sys.stdin.read(), "brief": open(brief, encoding="utf-8").read(),
          "env": sorted(k for k in os.environ if k.startswith(("ANTHROPIC", "CLAUDE")) and k != "CLAUDE_CONFIG_DIR")}
open(os.environ["FAKE_RECORD"], "w").write(json.dumps(record))
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "error":
    print(json.dumps({"type": "result", "is_error": True, "result": "Claude AI usage limit reached"}))
    sys.exit(1)
if mode == "garbage":
    print("boom", file=sys.stderr); sys.exit(2)
print(json.dumps({"type": "result", "is_error": False, "result": "Fixed it.",
    "usage": {"input_tokens": 10, "output_tokens": 5},
    "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}}]}))
'''


class RenderTest(unittest.TestCase):
    def test_history_and_system_are_split(self):
        system, prompt = render([
            {"role": "system", "content": "You are Claude in Hive."},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
            {"role": "tool", "content": "ignored"},
            {"role": "user", "content": "fix the tests"},
        ])
        self.assertEqual(system, "You are Claude in Hive.")
        self.assertIn("User: hi", prompt)
        self.assertIn("You: hello", prompt)
        self.assertNotIn("ignored", prompt)
        self.assertTrue(prompt.endswith("fix the tests"))

    def test_first_message_is_sent_plain(self):
        self.assertEqual(render([{"role": "user", "content": "hi"}])[1], "hi")

    def test_needs_a_user_message(self):
        with self.assertRaises(BrainError):
            render([{"role": "system", "content": "x"}])


class PermissionTest(unittest.TestCase):
    def test_chat_mode_is_read_only(self):
        args = permission_args(TurnContext("/tmp", "chat", "allow", "allow"))
        self.assertIn("Bash", args)
        self.assertIn("Edit", args)
        self.assertNotIn("acceptEdits", args)
        self.assertEqual(args[:2], ["--permission-prompts", "none"])

    def test_code_mode_follows_hive_safety(self):
        allow = permission_args(TurnContext("/tmp", "code", "allow", "allow"))
        self.assertIn("acceptEdits", allow)
        self.assertEqual(allow[allow.index("--allowedTools") + 1], "Bash")
        ask = permission_args(TurnContext("/tmp", "code", "ask", "ask"))
        self.assertNotIn("acceptEdits", ask)
        self.assertNotIn("--allowedTools", ask)
        deny = permission_args(TurnContext("/tmp", "code", "deny", "deny"))
        self.assertIn("--disallowedTools", deny)

    def test_never_bypasses(self):
        for mode in ("chat", "code"):
            for policy in ("allow", "ask", "deny"):
                self.assertNotIn("bypassPermissions", permission_args(TurnContext("/", mode, policy, policy)))


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        script = root / "fake_claude.py"
        script.write_text(FAKE.replace("#!PY", "#!" + sys.executable), encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        if os.name == "nt":
            # Like an npm install: claude.cmd wrapping the real program.
            self.binary = root / "claude.cmd"
            self.binary.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        else:
            self.binary = script
        self.record = root / "record.json"
        self.work = root / "proj"
        self.work.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "FAKE_RECORD": str(self.record), "ANTHROPIC_API_KEY": "sk-test",
            "CLAUDECODE": "1", "FAKE_MODE": "ok",
        })
        self.env.start()
        self.brain = ClaudeCodeBrain(str(self.binary), timeout_s=30)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_chat(self, model="sonnet"):
        token = TURN.set(TurnContext(str(self.work), "code", "allow", "ask"))
        try:
            return self.brain.chat([{"role": "system", "content": "persona"}, {"role": "user", "content": "go"}], model=model)
        finally:
            TURN.reset(token)

    def test_runs_in_the_session_folder_without_api_credentials(self):
        result = self.run_chat()
        seen = json.loads(self.record.read_text())
        self.assertEqual(Path(seen["cwd"]).resolve(), self.work.resolve())
        self.assertEqual(seen["env"], [])  # API key and nesting markers scrubbed
        self.assertEqual(seen["stdin"], "go")
        self.assertIn("-p", seen["argv"])
        self.assertEqual(seen["argv"][seen["argv"].index("--model") + 1], "sonnet")
        self.assertIn("acceptEdits", seen["argv"])
        self.assertTrue(result.message["content"].startswith("Fixed it."))
        self.assertIn("rm -rf build", result.message["content"])  # denial reported
        self.assertEqual(result.usage["output_tokens"], 5)

    def test_default_model_passes_no_flag(self):
        self.run_chat(model="default")
        self.assertNotIn("--model", json.loads(self.record.read_text())["argv"])

    def test_foreign_model_names_fall_back_to_the_plan_default(self):
        # "make default" leaves Hive asking for e.g. its router model by name.
        self.run_chat(model="deepseek-v4.1-flash-1017")
        self.assertNotIn("--model", json.loads(self.record.read_text())["argv"])
        self.run_chat(model="claude-sonnet-5-5")
        argv = json.loads(self.record.read_text())["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "claude-sonnet-5-5")

    def test_briefing_goes_in_a_file_that_is_removed(self):
        self.run_chat()
        seen = json.loads(self.record.read_text())
        self.assertIn("persona", seen["brief"])
        self.assertIn("H.I.V.E.", seen["brief"])
        brief = seen["argv"][seen["argv"].index("--append-system-prompt-file") + 1]
        self.assertFalse(Path(brief).exists())

    def test_errors_become_brain_errors(self):
        os.environ["FAKE_MODE"] = "error"
        with self.assertRaisesRegex(BrainError, "usage limit"):
            self.run_chat()
        os.environ["FAKE_MODE"] = "garbage"
        with self.assertRaisesRegex(BrainError, "boom"):
            self.run_chat()

    def test_missing_binary(self):
        brain = ClaudeCodeBrain()
        with mock.patch("jarvis.claude_code.find_claude", return_value=None):
            with self.assertRaisesRegex(BrainError, "not installed"):
                brain.chat([{"role": "user", "content": "hi"}])
            self.assertFalse(brain.catalog()["ok"])


if __name__ == "__main__":
    unittest.main()
