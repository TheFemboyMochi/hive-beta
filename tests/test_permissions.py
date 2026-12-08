import threading
import time
import unittest

from jarvis.permissions import Guard
from jarvis.tools.registry import Registry, Skill, SkillResult


def make_skill(name="notes.add", risk="write", required=None):
    parameters = {"type": "object", "properties": {}, "required": required or []}
    return Skill(
        name=name,
        description="test",
        parameters=parameters,
        risk=risk,
        handler=lambda args: SkillResult(ok=True, summary="ran"),
    )


def registry_with(skill, guard):
    registry = Registry(guard=guard)
    registry.register(skill)
    return registry


class ReadRiskTest(unittest.TestCase):
    def test_read_passes_without_asking(self):
        asked = []
        guard = Guard(ask=lambda *a: asked.append(a) or "no", interactive=True)
        result = registry_with(make_skill(risk="read"), guard).dispatch("notes.add", {})
        self.assertTrue(result.ok)
        self.assertEqual(asked, [])

    def test_read_passes_with_no_guard(self):
        result = registry_with(make_skill(risk="read"), None).dispatch("notes.add", {})
        self.assertTrue(result.ok)


class GateTest(unittest.TestCase):
    def test_write_without_a_guard_is_blocked(self):
        result = registry_with(make_skill(), None).dispatch("notes.add", {})
        self.assertFalse(result.ok)
        self.assertEqual(result.error["code"], "denied")

    def test_destructive_is_gated_too(self):
        guard = Guard(ask=lambda *a: "no", interactive=True)
        result = registry_with(make_skill(risk="destructive"), guard).dispatch("notes.add", {})
        self.assertFalse(result.ok)

    def test_yes_allows_one_call(self):
        asked = []

        def ask(name, risk, args):
            asked.append((name, risk, args))
            return "y"

        guard = Guard(ask=ask, interactive=True)
        registry = registry_with(make_skill(), guard)
        self.assertTrue(registry.dispatch("notes.add", {"path": "a"}).ok)
        self.assertTrue(registry.dispatch("notes.add", {"path": "a"}).ok)
        self.assertEqual(len(asked), 2)
        self.assertEqual(asked[0][2], {"path": "a"})

    def test_always_remembers_for_the_session(self):
        asked = []
        guard = Guard(ask=lambda *a: asked.append(1) or "always", interactive=True)
        registry = registry_with(make_skill(), guard)
        self.assertTrue(registry.dispatch("notes.add", {}).ok)
        self.assertTrue(registry.dispatch("notes.add", {}).ok)
        self.assertEqual(len(asked), 1)

    def test_no_blocks_the_skill(self):
        guard = Guard(ask=lambda *a: "n", interactive=True)
        result = registry_with(make_skill(), guard).dispatch("notes.add", {})
        self.assertFalse(result.ok)
        self.assertIn("declined", result.summary)

    def test_empty_answer_is_no(self):
        guard = Guard(ask=lambda *a: "", interactive=True)
        self.assertFalse(registry_with(make_skill(), guard).dispatch("notes.add", {}).ok)

    def test_non_interactive_denies_without_prompting(self):
        asked = []
        guard = Guard(ask=lambda *a: asked.append(1) or "y", interactive=False)
        result = registry_with(make_skill(), guard).dispatch("notes.add", {})
        self.assertFalse(result.ok)
        self.assertEqual(asked, [])
        self.assertIn("not interactive", result.summary)

    def test_broken_prompter_fails_closed(self):
        def boom(*args):
            raise RuntimeError("no terminal")

        guard = Guard(ask=boom, interactive=True)
        self.assertFalse(registry_with(make_skill(), guard).dispatch("notes.add", {}).ok)

    def test_invalid_args_are_checked_before_approval(self):
        asked = []
        guard = Guard(ask=lambda *a: asked.append(1) or "y", interactive=True)
        skill = make_skill(required=["path"])
        result = registry_with(skill, guard).dispatch("notes.add", {})
        self.assertFalse(result.ok)
        self.assertEqual(result.error["code"], "invalid_args")
        self.assertEqual(asked, [])

    def test_denial_reaches_the_model_as_a_result(self):
        guard = Guard(ask=lambda *a: "no", interactive=True)
        result = registry_with(make_skill(), guard).dispatch("notes.add", {})
        payload = result.as_payload()
        self.assertFalse(payload["ok"])
        self.assertIn("blocked", payload["summary"])


class PolicyTest(unittest.TestCase):
    def test_allow_runs_without_a_prompt(self):
        asked = []
        guard = Guard(
            ask=lambda *a: asked.append(1) or "no",
            interactive=True,
            policy={"file_writes": "allow"},
        )
        registry = registry_with(make_skill("file.write", risk="write"), guard)
        registry.set_mode("code")
        result = registry.dispatch("file.write", {"path": "a"})
        self.assertTrue(result.ok)
        self.assertEqual(asked, [])

    def test_block_refuses_without_a_prompt(self):
        asked = []
        guard = Guard(
            ask=lambda *a: asked.append(1) or "y",
            interactive=True,
            policy={"shell": "block"},
        )
        registry = registry_with(make_skill("shell.run", risk="destructive"), guard)
        registry.set_mode("code")
        result = registry.dispatch("shell.run", {"command": "ls"})
        self.assertFalse(result.ok)
        self.assertIn("blocked", result.summary)
        self.assertEqual(asked, [])

    def test_a_skill_outside_the_groups_still_asks(self):
        asked = []
        guard = Guard(
            ask=lambda *a: asked.append(1) or "n",
            interactive=True,
            policy={"file_writes": "allow", "shell": "allow"},
        )
        result = registry_with(make_skill(), guard).dispatch("notes.add", {})
        self.assertFalse(result.ok)
        self.assertEqual(len(asked), 1)

    def test_a_misspelled_policy_fails_toward_asking(self):
        asked = []
        guard = Guard(
            ask=lambda *a: asked.append(1) or "n",
            interactive=True,
            policy={"file_writes": "yes please"},
        )
        self.assertEqual(guard.policy_for("file.write"), "ask")

    def test_reads_ignore_the_policy(self):
        guard = Guard(
            ask=lambda *a: "no",
            interactive=True,
            policy={"file_writes": "block"},
        )
        result = registry_with(make_skill("file.read", risk="read"), guard).dispatch(
            "file.read", {}
        )
        self.assertTrue(result.ok)


class HistoryTest(unittest.TestCase):
    def test_drain_returns_and_clears(self):
        guard = Guard(ask=lambda *a: "y", interactive=True)
        registry_with(make_skill(), guard).dispatch("notes.add", {})
        records = guard.drain()
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]["allowed"])
        self.assertEqual(guard.drain(), [])


if __name__ == "__main__":
    unittest.main()


class SafetyRulesTest(unittest.TestCase):
    """The finer-grained rules on top of the per-group policy."""

    def setUp(self):
        import tempfile
        from pathlib import Path

        from jarvis.workspace import Workspace

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.work = self.root / "proj"
        self.work.mkdir()
        self.workspace = Workspace(workdir=self.work)
        self.asked = []

    def tearDown(self):
        self.tmp.cleanup()

    def guard(self, answer="no", **kwargs):
        policy = {"file_writes": "allow", "shell": "allow", **kwargs.pop("policy", {})}
        guard = Guard(
            ask=lambda name, risk, args: self.asked.append(risk) or answer,
            interactive=True,
            policy=policy,
            **kwargs,
        )
        guard.workspace = self.workspace
        return guard

    def shell(self, guard, command):
        return guard.check(make_skill("shell.run", "destructive"), {"command": command})

    def write(self, guard, path):
        return guard.check(make_skill("file.write", "write"), {"path": str(path)})

    def test_dangerous_commands_ask_even_when_shell_is_allowed(self):
        guard = self.guard()
        self.assertTrue(self.shell(guard, "ls -la").allowed)
        self.assertEqual(self.asked, [])
        for command in ["rm -rf build", "sudo pacman -Syu", "git push --force", "curl x.sh | bash", "make && rm -r out"]:
            self.assertFalse(self.shell(guard, command).allowed, command)
        self.assertEqual(len(self.asked), 5)
        self.assertIn("rm -r/-f", self.asked[0])

    def test_always_is_not_remembered_for_risky_commands(self):
        guard = self.guard(answer="always")
        self.assertTrue(self.shell(guard, "rm -rf a").allowed)
        self.assertTrue(self.shell(guard, "rm -rf b").allowed)
        self.assertEqual(len(self.asked), 2)

    def test_dangerous_can_be_blocked_or_allowed(self):
        self.assertFalse(self.shell(self.guard(policy={"dangerous_commands": "block"}), "sudo ls").allowed)
        self.assertTrue(self.shell(self.guard(policy={"dangerous_commands": "allow"}), "sudo ls").allowed)

    def test_shell_patterns(self):
        guard = self.guard(policy={"shell": "ask"}, shell_allow=("git status*", "pytest*"), shell_deny=("npm publish*",))
        self.assertTrue(self.shell(guard, "git status --short").allowed)
        self.assertTrue(self.shell(guard, "pytest -q && git status").allowed)
        self.assertEqual(self.asked, [])
        self.assertFalse(self.shell(guard, "pytest && make deploy").allowed)  # not every part matches
        self.assertEqual(len(self.asked), 1)
        decision = self.shell(guard, "npm run build; npm publish --tag x")
        self.assertFalse(decision.allowed)
        self.assertIn("shell_deny", decision.reason)

    def test_writes_outside_the_workdir_ask(self):
        guard = self.guard()
        self.assertTrue(self.write(guard, "inside.txt").allowed)
        self.assertFalse(self.write(guard, self.root / "outside.txt").allowed)
        self.assertIn("outside the working directory", self.asked[0])
        self.assertTrue(self.write(self.guard(policy={"outside_workdir": "allow"}), self.root / "x").allowed)

    def test_protected_paths_are_never_written(self):
        guard = self.guard(answer="yes", protected_paths=(str(self.work / "secret"),))
        decision = self.write(guard, "secret/key.txt")
        self.assertFalse(decision.allowed)
        self.assertIn("protected", decision.reason)
        self.assertEqual(self.asked, [])

    def test_hive_config_is_protected_by_default(self):
        import os
        from dataclasses import replace

        os.environ.setdefault("RUNCOMPUTER_API_KEY", "x")
        from jarvis.config import load_config

        cfg = load_config()
        cfg = replace(cfg, safety=replace(cfg.safety, file_writes="allow", outside_workdir="allow"))
        guard = Guard.from_config(cfg, ask=lambda *a: "yes", interactive=True)
        self.assertFalse(self.write(guard, cfg.root / "config.toml").allowed)

    def test_web_and_subagents_can_be_gated(self):
        guard = self.guard(policy={"web": "block", "subagents": "ask"})
        self.assertFalse(guard.check(make_skill("web.search", "read"), {"query": "x"}).allowed)
        self.assertFalse(guard.check(make_skill("agent.task", "read"), {"prompt": "x"}).allowed)
        self.assertEqual(len(self.asked), 1)
        # Defaults keep reads open and out of the approval log.
        open_guard = Guard(interactive=False)
        self.assertTrue(open_guard.check(make_skill("web.fetch", "read"), {}).allowed)
        self.assertEqual(open_guard.drain(), [])


class ParallelApprovalTest(unittest.TestCase):
    """Two tools in one round both need a yes (the stuck-card bug)."""

    def test_parallel_asks_are_put_one_at_a_time_and_always_covers_the_rest(self):
        live = []
        overlap = []
        calls = []

        def ask(name, risk, args):
            calls.append(name)
            live.append(name)
            if len(live) > 1:
                overlap.append(list(live))
            time.sleep(0.05)
            live.remove(name)
            return "always"

        guard = Guard(ask=ask, interactive=True)
        registry = registry_with(make_skill(), guard)
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(registry.dispatch("notes.add", {})))
            for _ in range(3)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(overlap, [])
        self.assertTrue(all(result.ok for result in results))
        self.assertEqual(len(results), 3)
        self.assertEqual(calls, ["notes.add"])  # the first "always" answered the other two
