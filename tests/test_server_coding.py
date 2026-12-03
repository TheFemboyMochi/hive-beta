"""The web service drives real file tools, and revert/undo put the disk back."""

import json
import os
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jarvis.brain import ChatResult
from jarvis.config import load_config
from jarvis.profile import Profile
from jarvis.server import Server, Service


class ScriptedBrain:
    """Each turn: optional tool calls, then a plain reply."""

    def __init__(self):
        self.script = []
        self.calls = []

    def chat(self, messages, tools=None, model=None, **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
        step = self.script.pop(0) if self.script else "ok"
        if isinstance(step, list):
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": f"c{index}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                    for index, (name, args) in enumerate(step)
                ],
            }
        else:
            message = {"role": "assistant", "content": step}
        return ChatResult(message=message, elapsed_ms=1, usage={}, finish_reason="stop")

    def warm(self):
        pass


class CodingServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("RUNCOMPUTER_API_KEY", "test-key")
        base = load_config()
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name).resolve()
        cls.root = root
        cls.project = root / "project"
        cls.project.mkdir()
        (cls.project / "AGENTS.md").write_text("Always run make check.")
        cfg = replace(
            base,
            memory=replace(base.memory, path=root / "memory.db", summaries=False),
            journal=replace(base.journal, directory=root / "journal"),
            log=replace(base.log, turns=root / "turns.jsonl"),
            server=replace(base.server, sessions=root / "sessions.db"),
            feedback=replace(base.feedback, directory=root / "feedback", webhook=""),
            tools=replace(
                base.tools, roots=(root,), workdir=cls.project, snapshots=root / "snap.db", mode="code"
            ),
            safety=replace(base.safety, file_writes="allow", shell="allow"),
            personas=replace(base.personas, auto=False),
            router=replace(base.router, mode="off"),
            brain=replace(base.brain, prefetch_search=False),
            mcp=(),
        )
        cls.service = Service(cfg, profile=Profile(root / "User.md"))
        cls.brain = ScriptedBrain()
        cls.service.brain = cls.brain
        cls.service.router.brain = cls.brain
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

    def request(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with urlopen(req, timeout=20) as response:
            return json.loads(response.read().decode())

    def turn(self, session_id, text):
        job = self.request("POST", f"/api/sessions/{session_id}/messages", {"text": text})["job"]
        events = []
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            data = self.request("GET", f"/api/jobs/{job}?after={len(events)}&wait=5")
            events.extend(data["events"])
            if data["status"] != "running":
                self.assertEqual(data["status"], "done", data["error"])
                return events
        self.fail("turn did not finish")

    def test_edit_revert_and_undo_round_trip(self):
        target = self.project / "app.py"
        target.write_text("x = 1\n")
        session = self.request("POST", "/api/sessions", {})["session"]
        self.assertEqual(session["workdir"], str(self.project))

        self.brain.script = [
            [("todo.write", {"todos": [{"content": "edit app", "status": "in_progress"}]})],
            [("file.replace", {"path": "app.py", "old": "x = 1", "new": "x = 2"}),
             ("file.write", {"path": "new.py", "content": "y = 1\n"})],
            "Changed app.py and added new.py.",
        ]
        events = self.turn(session["id"], "change x to 2")
        self.assertEqual(target.read_text(), "x = 2\n")
        self.assertTrue((self.project / "new.py").exists())
        self.assertIn("todos", {e["type"] for e in events})
        reply = next(e for e in events if e["type"] == "reply")
        self.assertIn("changed 2 files", reply["work_summary"])
        system = self.brain.calls[0]["messages"][0]["content"]
        self.assertIn("Always run make check.", system)
        self.assertIn(f"Working directory: {self.project}", system)

        changes = self.request("GET", f"/api/sessions/{session['id']}/changes")["changes"]
        self.assertEqual({Path(c["path"]).name for c in changes}, {"app.py", "new.py"})

        # A second turn, then undo only removes the second.
        self.brain.script = [[("file.replace", {"path": "app.py", "old": "x = 2", "new": "x = 3"})], "x is 3"]
        self.turn(session["id"], "now 3")
        self.assertEqual(target.read_text(), "x = 3\n")
        undone = self.request("POST", f"/api/sessions/{session['id']}/undo")
        self.assertEqual(target.read_text(), "x = 2\n")
        self.assertEqual(len(undone["files"]["restored"]), 1)
        self.assertEqual([m["content"] for m in undone["messages"]][-1], "Changed app.py and added new.py.")

        # Reverting the first reply undoes the first turn's edits too.
        opened = self.request("GET", f"/api/sessions/{session['id']}")
        answer = next(m for m in opened["messages"] if m["role"] == "assistant")
        reverted = self.request("POST", f"/api/sessions/{session['id']}/revert", {"message_id": answer["id"]})
        self.assertEqual(target.read_text(), "x = 1\n")
        self.assertFalse((self.project / "new.py").exists())
        self.assertFalse(reverted["shell_ran"])
        self.assertEqual(self.request("GET", f"/api/sessions/{session['id']}/changes")["changes"], [])
        # Todos persisted with the session.
        self.assertEqual(opened["session"]["todos"][0]["content"], "edit app")

    def test_revert_can_leave_files_alone(self):
        target = self.project / "keep.txt"
        target.write_text("a")
        session = self.request("POST", "/api/sessions", {})["session"]
        self.brain.script = [[("file.write", {"path": "keep.txt", "content": "b"})], "done"]
        self.turn(session["id"], "write b")
        opened = self.request("GET", f"/api/sessions/{session['id']}")
        first = opened["messages"][0]
        self.request("POST", f"/api/sessions/{session['id']}/revert", {"message_id": first["id"], "files": False})
        self.assertEqual(target.read_text(), "b")

    def test_workdir_can_change_but_not_escape_the_roots(self):
        session = self.request("POST", "/api/sessions", {})["session"]
        sub = self.project / "pkg"
        sub.mkdir(exist_ok=True)
        data = self.request("PATCH", f"/api/sessions/{session['id']}", {"workdir": str(sub)})
        self.assertEqual(data["session"]["workdir"], str(sub))
        with self.assertRaises(HTTPError) as caught:
            self.request("PATCH", f"/api/sessions/{session['id']}", {"workdir": "/"})
        self.assertEqual(caught.exception.code, 400)
        caught.exception.close()

    def test_slash_command_expands_but_stores_what_was_typed(self):
        commands = self.project / ".hive" / "commands"
        commands.mkdir(parents=True, exist_ok=True)
        (commands / "greet.md").write_text("Say hello to $ARGUMENTS in one word.")
        session = self.request("POST", "/api/sessions", {})["session"]
        listed = self.request("GET", f"/api/sessions/{session['id']}/commands")["commands"]
        self.assertIn("greet", {c["name"] for c in listed})
        self.brain.script = ["hello"]
        self.brain.calls = []
        self.turn(session["id"], "/greet Sam")
        sent = self.brain.calls[0]["messages"][-1]["content"]
        self.assertEqual(sent, "Say hello to Sam in one word.")
        opened = self.request("GET", f"/api/sessions/{session['id']}")
        self.assertEqual(opened["messages"][0]["content"], "/greet Sam")

    def test_a_pinned_model_answers_instead_of_the_router(self):
        session = self.request("POST", "/api/sessions", {})["session"]
        self.assertEqual(session["model"], "")
        data = self.request("PATCH", f"/api/sessions/{session['id']}", {"model": "other-model"})
        self.assertEqual(data["session"]["model"], "other-model")
        self.brain.script = ["hi"]
        self.brain.calls = []
        events = self.turn(session["id"], "hello")
        reply = next(e for e in events if e["type"] == "reply")
        self.assertEqual(reply["meta"]["model"], "other-model")
        self.request("PATCH", f"/api/sessions/{session['id']}", {"model": ""})
        self.assertEqual(self.request("GET", f"/api/sessions/{session['id']}")["session"]["model"], "")

    def test_models_lists_configured_roles(self):
        self.service.brain.catalog = lambda name="": {"ok": True, "models": ["m-one", "m-two"], "error": ""}
        try:
            data = self.request("GET", "/api/models?refresh=1")
        finally:
            del self.service.brain.catalog
        self.assertIn("reasoner", data["roles"])
        self.assertIn("m-one", data["providers"][0]["models"])


if __name__ == "__main__":
    unittest.main()
