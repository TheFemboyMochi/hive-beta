"""The OpenCode-style coding features: workspace, snapshots, tools, MCP, commands."""

import json
import sys
import tempfile
import unittest

from shellcheck import shell_works
from pathlib import Path

from jarvis.chat import collapse_tool_exchanges, estimate_tokens, prune_tool_results, work_summary
from jarvis.commands import expand, load_commands, parse_invocation
from jarvis.diagnostics import Diagnostics
from jarvis.mcp import McpManager, McpServerConfig, parse_servers
from jarvis.permissions import Guard
from jarvis.snapshots import ChangeTracker
from jarvis.tools import build_registry
from jarvis.tools.agent import build_agent_skill
from jarvis.workspace import Workspace, find_instructions, instructions_block

HERE = Path(__file__).resolve().parent


def allow_all():
    return Guard(interactive=False, policy={"file_writes": "allow", "shell": "allow", "mcp": "allow"})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / "proj"
        self.project.mkdir()
        self.tracker = ChangeTracker(self.root / "snap.db")
        self.workspace = Workspace(workdir=self.project, session_id="s1", tracker=self.tracker)
        self.registry = build_registry(
            guard=allow_all(),
            roots=[self.root],
            mode="code",
            workspace=self.workspace,
            diagnostics=Diagnostics(),
        )

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, name, **args):
        return self.registry.dispatch(name, args)


class InstructionsTest(Base):
    def test_nearest_file_comes_last_and_one_per_directory(self):
        (self.root / "AGENTS.md").write_text("root rules")
        (self.project / "AGENTS.md").write_text("project rules")
        (self.project / "CLAUDE.md").write_text("ignored, AGENTS.md wins here")
        found = [p for p in find_instructions(self.project, stop=self.root) if self.root in p.parents]
        self.assertEqual(found, [self.root / "AGENTS.md", self.project / "AGENTS.md"])
        block = instructions_block(self.project, stop=self.root)
        self.assertLess(block.index("root rules"), block.index("project rules"))
        self.assertNotIn("ignored", block)

    def test_only_hives_own_global_file_is_read_not_opencodes(self):
        import os
        from unittest import mock

        home = self.root / "home"
        (home / ".config" / "opencode").mkdir(parents=True)
        (home / ".config" / "opencode" / "AGENTS.md").write_text("You are someone else.")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.assertNotIn("someone else", instructions_block(self.project, stop=self.root))
            (home / ".config" / "hive").mkdir(parents=True)
            (home / ".config" / "hive" / "AGENTS.md").write_text("hive rules")
            block = instructions_block(self.project, stop=self.root)
        self.assertIn("hive rules", block)
        self.assertNotIn("someone else", block)

    def test_claude_md_is_used_when_there_is_no_agents_md(self):
        (self.project / "CLAUDE.md").write_text("use tabs")
        self.assertIn("use tabs", instructions_block(self.project, stop=self.root))


class FileToolsTest(Base):
    def test_relative_paths_resolve_against_the_workdir(self):
        result = self.call("file.write", path="a.txt", content="hi")
        self.assertTrue(result.ok, result.summary)
        self.assertEqual((self.project / "a.txt").read_text(), "hi")

    def test_writes_report_python_syntax_errors(self):
        result = self.call("file.write", path="bad.py", content="def x(:\n")
        self.assertTrue(result.ok)
        self.assertIn("SyntaxError", result.summary)
        good = self.call("file.write", path="good.py", content="x = 1\n")
        self.assertIn("No problems reported", good.summary)

    def test_multi_edit_is_all_or_nothing(self):
        target = self.project / "m.py"
        target.write_text("a = 1\nb = 2\n")
        bad = self.call(
            "file.multi_edit",
            path="m.py",
            edits=[{"old": "a = 1", "new": "a = 10"}, {"old": "missing", "new": "x"}],
        )
        self.assertFalse(bad.ok)
        self.assertEqual(target.read_text(), "a = 1\nb = 2\n")
        good = self.call(
            "file.multi_edit",
            path="m.py",
            edits=[{"old": "a = 1", "new": "a = 10"}, {"old": "b = 2", "new": "b = 20"}],
        )
        self.assertTrue(good.ok, good.summary)
        self.assertEqual(target.read_text(), "a = 10\nb = 20\n")

    def test_glob_finds_files_newest_first(self):
        (self.project / "src").mkdir()
        (self.project / "src" / "one.py").write_text("1")
        (self.project / "two.py").write_text("2")
        (self.project / "notes.md").write_text("x")
        result = self.call("file.glob", pattern="**/*.py")
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.data["count"], 2)
        self.assertNotIn("notes.md", result.summary)

    def test_search_files_only(self):
        (self.project / "x.py").write_text("needle\n")
        (self.project / "y.py").write_text("hay\n")
        result = self.call("file.search", pattern="needle", files_only=True)
        self.assertTrue(result.ok)
        self.assertIn("x.py", result.summary)
        self.assertNotIn("y.py", result.summary)

    @unittest.skipUnless(shell_works(), "this machine's shell does not run commands (Wine's PowerShell stub)")
    def test_shell_defaults_to_the_workdir(self):
        result = self.call("shell.run", command="pwd")
        self.assertTrue(result.ok)
        self.assertIn(str(self.project), result.summary)


class SnapshotTest(Base):
    def test_restore_puts_back_edits_and_removes_created_files(self):
        existing = self.project / "keep.txt"
        existing.write_text("original")
        self.workspace.turn = 10
        self.call("file.write", path="keep.txt", content="changed once")
        self.call("file.write", path="keep.txt", content="changed twice")
        self.call("file.write", path="new.txt", content="brand new")
        self.workspace.turn = 12
        self.call("file.replace", path="keep.txt", old="twice", new="thrice")

        changes = self.tracker.changes("s1", 0)
        kinds = {Path(c["path"]).name: c["kind"] for c in changes}
        self.assertEqual(kinds, {"keep.txt": "modified", "new.txt": "created"})
        self.assertIn("+changed thrice", next(c for c in changes if c["kind"] == "modified")["diff"])

        # Undo only the later turn first.
        self.tracker.restore("s1", 12)
        self.assertEqual(existing.read_text(), "changed twice")
        # Then everything from turn 10.
        result = self.tracker.restore("s1", 10)
        self.assertEqual(existing.read_text(), "original")
        self.assertFalse((self.project / "new.txt").exists())
        self.assertEqual(len(result["restored"]), 1)
        self.assertEqual(len(result["removed"]), 1)
        self.assertEqual(self.tracker.changes("s1", 0), [])

    def test_no_turn_means_no_snapshot(self):
        self.workspace.turn = None
        self.call("file.write", path="x.txt", content="x")
        self.assertEqual(self.tracker.turns("s1"), [])


class TodoAndAgentTest(Base):
    def test_todo_write_normalises_and_notifies(self):
        seen = []
        self.workspace.on_todos = seen.append
        result = self.call(
            "todo.write",
            todos=[
                {"content": "read the code", "status": "completed"},
                {"content": "fix it", "status": "in_progress"},
                "write a test",
            ],
        )
        self.assertTrue(result.ok)
        self.assertEqual([t["status"] for t in seen[-1]], ["done", "in_progress", "pending"])
        self.assertIn("fix it", self.workspace.todo_block())
        self.assertNotIn("read the code", self.workspace.todo_block())

    def test_explore_subagent_only_sees_read_tools(self):
        captured = {}

        def run(kind, prompt, allow):
            view = self.registry.view(allow)
            captured["names"] = {s["function"]["name"] for s in view.tool_specs()}
            captured["write"] = view.dispatch("file.write", {"path": "x", "content": "y"})
            return "found it in src/a.py:12"

        self.registry.register(build_agent_skill(run))
        result = self.call("agent.task", prompt="where is it", kind="explore")
        self.assertTrue(result.ok)
        self.assertIn("src/a.py:12", result.summary)
        self.assertIn("file.read", captured["names"])
        self.assertNotIn("file.write", captured["names"])
        self.assertNotIn("agent.task", captured["names"])
        self.assertNotIn("todo.write", captured["names"])
        self.assertFalse(captured["write"].ok)

    def test_work_summary_counts_new_tools(self):
        work = [
            {"name": "file.multi_edit", "ok": True},
            {"name": "agent.task", "ok": True},
        ]
        self.assertEqual(work_summary(work), "changed 1 file, ran 1 subagent")


class ContextTest(unittest.TestCase):
    def history(self):
        big = json.dumps({"ok": True, "summary": "x" * 4000})
        return [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "file.read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "1", "content": big},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "2", "function": {"name": "file.read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "2", "content": big},
        ]

    def test_prune_spares_the_newest_round(self):
        messages = self.history()
        before = estimate_tokens(messages)
        pruned = prune_tool_results(messages, before - 100)
        self.assertEqual(pruned, 1)
        self.assertIn("pruned", messages[3]["content"])
        self.assertNotIn("pruned", messages[5]["content"])

    def test_collapse_drops_tool_traffic_but_keeps_answers(self):
        messages = self.history() + [{"role": "assistant", "content": "done"}]
        removed = collapse_tool_exchanges(messages)
        self.assertEqual(removed, 4)
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant"])


class CommandsTest(unittest.TestCase):
    def test_builtins_and_project_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workdir = root / "w"
            (workdir / ".hive" / "commands").mkdir(parents=True)
            (workdir / ".hive" / "commands" / "fix.md").write_text(
                "---\ndescription: Fix an issue\nmode: code\n---\nFix issue $1 in @notes.txt: $ARGUMENTS\n"
            )
            (workdir / "notes.txt").write_text("the notes")
            found = load_commands(root, workdir)
            self.assertIn("init", found)
            self.assertIn("review", found)
            self.assertEqual(found["fix"].description, "Fix an issue")
            self.assertEqual(found["fix"].mode, "code")
            text = expand(found["fix"], "42 quickly", workdir)
            self.assertIn("Fix issue 42", text)
            self.assertIn("42 quickly", text)
            self.assertIn("the notes", text)

    def test_parse_invocation(self):
        self.assertEqual(parse_invocation("/init"), ("init", ""))
        self.assertEqual(parse_invocation("/fix 12 now"), ("fix", "12 now"))
        self.assertIsNone(parse_invocation("hello /init"))
        self.assertIsNone(parse_invocation("/path/to/file"))


class DiagnosticsTest(unittest.TestCase):
    def test_json_and_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "a.json"
            bad.write_text("{nope")
            self.assertIn("a.json", Diagnostics().check(bad))
            other = Path(tmp) / "a.xyz"
            other.write_text("whatever")
            self.assertEqual(Diagnostics().check(other), "")
            self.assertEqual(Diagnostics(enabled=False).check(bad), "")


class McpTest(unittest.TestCase):
    def setUp(self):
        self.manager = McpManager(
            [McpServerConfig(name="fake", command=(sys.executable, str(HERE / "fake_mcp_server.py")), timeout_s=10)]
        )
        self.manager.start(background=False)

    def tearDown(self):
        self.manager.stop()

    def test_tools_become_skills_with_the_right_risk(self):
        self.assertEqual(self.manager.errors, {})
        skills = {skill.name: skill for skill in self.manager.skills()}
        self.assertEqual(set(skills), {"mcp.fake.echo", "mcp.fake.boom"})
        self.assertEqual(skills["mcp.fake.echo"].risk, "read")
        self.assertEqual(skills["mcp.fake.boom"].risk, "destructive")

    def test_calls_go_through_registry_mode_and_gate(self):
        registry = build_registry(guard=allow_all(), mode="chat", extra=self.manager.skills())
        echoed = registry.dispatch("mcp.fake.echo", {"text": "hi"})
        self.assertTrue(echoed.ok)
        self.assertEqual(echoed.summary, "echo: hi")
        hidden = registry.dispatch("mcp.fake.boom", {})
        self.assertEqual(hidden.error["code"], "mode")
        registry.set_mode("code")
        failed = registry.dispatch("mcp.fake.boom", {})
        self.assertFalse(failed.ok)
        self.assertIn("it broke", failed.summary)

    def test_parse_servers_skips_bad_tables(self):
        servers = parse_servers({"good": {"command": ["x"]}, "bad": {"enabled": True}, "str": {"command": "a b"}})
        self.assertEqual([s.name for s in servers], ["good", "str"])
        self.assertEqual(servers[1].command, ("a", "b"))


if __name__ == "__main__":
    unittest.main()
