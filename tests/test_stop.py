"""Stopping a running turn (the Stop button, Esc twice) and the feedback issue link."""

import sys
import threading
import time
import unittest
from urllib.parse import parse_qs, urlparse

from jarvis.brain import BrainError, ChatResult, TurnCancelled
from jarvis.chat import STOPPED_REPLY
from jarvis.claude_code import _run
from jarvis.feedback import Feedback, issue_url

import test_server as _server


class SlowBrain:
    """Holds every call until the test lets it go, like a model still thinking."""

    def __init__(self):
        self.release = threading.Event()
        self.started = threading.Event()
        self.replies = []
        self.calls = []
        self.thoughts = []

    def chat(self, messages, tools=None, model=None, **kwargs):
        self.calls.append({"messages": list(messages)})
        self.started.set()
        self.release.wait(10)
        text = self.replies.pop(0) if self.replies else "the late answer"
        return ChatResult(
            message={"role": "assistant", "content": text},
            elapsed_ms=2,
            usage={},
            finish_reason="stop",
        )


class StopTest(unittest.TestCase):
    # Same server and helpers as the main server tests, with a slow model.
    setUpClass = classmethod(_server.ServerTest.setUpClass.__func__)
    tearDownClass = classmethod(_server.ServerTest.tearDownClass.__func__)
    url = _server.ServerTest.url
    get = _server.ServerTest.get
    post = _server.ServerTest.post
    wait = _server.ServerTest.wait
    new_session = _server.ServerTest.new_session

    def setUp(self):
        self.slow = SlowBrain()
        self.service.brain = self.slow
        self.service.router.brain = self.slow
        self.service.conversations.clear()

    def tearDown(self):
        self.slow.release.set()

    def wait_idle(self, session_id):
        for _ in range(200):
            if session_id not in self.service.active:
                return
            time.sleep(0.02)
        self.fail("the worker never let go of the session")

    def test_stop_ends_the_job_while_the_model_is_still_thinking(self):
        session = self.new_session()
        _, data = self.post(f"/api/sessions/{session['id']}/messages", {"text": "write me an essay"})
        self.assertTrue(self.slow.started.wait(5))

        _, stopped = self.post(f"/api/sessions/{session['id']}/cancel", {})
        self.assertTrue(stopped["stopped"])
        status, events = self.wait(data["job"])
        self.assertEqual(status, "cancelled")
        self.assertNotIn("reply", [e["type"] for e in events])

        # The model answers late: the answer is thrown away, not saved.
        self.slow.release.set()
        self.wait_idle(session["id"])
        _, full = self.get(f"/api/sessions/{session['id']}")
        texts = [(m["role"], m["content"]) for m in full["messages"]]
        self.assertIn(("user", "write me an essay"), texts)
        self.assertEqual(texts[-1], ("assistant", STOPPED_REPLY))
        self.assertNotIn("the late answer", [t for _, t in texts])

    def test_the_next_turn_runs_and_knows_the_last_one_was_stopped(self):
        session = self.new_session()
        _, data = self.post(f"/api/sessions/{session['id']}/messages", {"text": "first"})
        self.assertTrue(self.slow.started.wait(5))
        self.post(f"/api/sessions/{session['id']}/cancel", {})
        self.slow.release.set()
        self.wait_idle(session["id"])

        self.slow.replies = ["second answer"]
        _, data = self.post(f"/api/sessions/{session['id']}/messages", {"text": "second"})
        status, events = self.wait(data["job"])
        self.assertEqual(status, "done")
        self.assertEqual([e["text"] for e in events if e["type"] == "reply"], ["second answer"])
        sent = self.slow.calls[-1]["messages"]
        contents = [m.get("content") for m in sent]
        self.assertIn(STOPPED_REPLY, contents)
        self.assertNotIn("the late answer", contents)

    def test_stop_with_nothing_running_is_harmless(self):
        session = self.new_session()
        _, data = self.post(f"/api/sessions/{session['id']}/cancel", {})
        self.assertFalse(data["stopped"])


class FailingBrain:
    """Asks for one tool, then the provider falls over mid-turn."""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, model=None, **kwargs):
        self.calls += 1
        if self.calls == 1 and tools:
            call = {"id": "c1", "type": "function", "function": {"name": "clock.now", "arguments": "{}"}}
            return ChatResult(message={"role": "assistant", "content": None, "tool_calls": [call]}, elapsed_ms=1)
        raise BrainError("HTTP 503 from the provider")


class BrainErrorTest(unittest.TestCase):
    setUpClass = classmethod(_server.ServerTest.setUpClass.__func__)
    tearDownClass = classmethod(_server.ServerTest.tearDownClass.__func__)
    url = _server.ServerTest.url
    get = _server.ServerTest.get
    post = _server.ServerTest.post
    wait = _server.ServerTest.wait
    new_session = _server.ServerTest.new_session

    def test_a_failed_turn_leaves_the_history_ending_on_the_question(self):
        brain = FailingBrain()
        self.service.brain = brain
        self.service.router.brain = brain
        self.service.conversations.clear()
        session = self.new_session()
        _, data = self.post(f"/api/sessions/{session['id']}/messages", {"text": "what time is it"})
        status, _ = self.wait(data["job"])
        self.assertEqual(status, "error")
        conv = self.service.conversations[session["id"]]
        self.assertEqual(conv.messages[-1], {"role": "user", "content": "what time is it"})
        self.assertFalse(any(m.get("role") == "tool" for m in conv.messages))


class SleepSettingTest(unittest.TestCase):
    setUpClass = classmethod(_server.ServerTest.setUpClass.__func__)
    tearDownClass = classmethod(_server.ServerTest.tearDownClass.__func__)
    url = _server.ServerTest.url
    get = _server.ServerTest.get
    post = _server.ServerTest.post
    assert_client_error = _server.ServerTest.assert_client_error

    def test_idle_minutes_round_trip_through_config(self):
        _, data = self.post("/api/settings/ui", {"idle_minutes": 12})
        self.assertEqual(data["ui"]["idle_minutes"], 12)
        _, again = self.get("/api/settings")
        self.assertEqual(again["ui"]["idle_minutes"], 12)
        _, off = self.post("/api/settings/ui", {"idle_minutes": 0})
        self.assertEqual(off["ui"]["idle_minutes"], 0)

    def test_out_of_range_idle_minutes_are_refused(self):
        for bad in (-1, 241, "soon"):
            self.assert_client_error(
                lambda: self.post("/api/settings/ui", {"idle_minutes": bad}), 400
            )


class ClaudeCodeStopTest(unittest.TestCase):
    def test_a_stopped_run_is_killed_quickly(self):
        flag = threading.Event()
        threading.Timer(0.3, flag.set).start()
        started = time.monotonic()
        with self.assertRaises(TurnCancelled):
            _run(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                "", ".", None, 60, flag.is_set,
            )
        self.assertLess(time.monotonic() - started, 5)

    def test_an_unstopped_run_returns_its_output(self):
        proc = _run(
            [sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"],
            "hello", ".", None, 60, lambda: False,
        )
        self.assertEqual(proc.stdout.strip(), "HELLO")


class IssueLinkTest(unittest.TestCase):
    NOTE = {
        "text": "the mic is quiet\nsecond line",
        "contact": "a@b.c",
        "version": "0.6.0",
        "context": {"mode": "code", "persona": "hive"},
    }

    def test_a_github_repo_gets_a_prefilled_issue(self):
        url = issue_url("https://github.com/someone/hive-beta.git", self.NOTE)
        parsed = urlparse(url)
        self.assertEqual(parsed.netloc, "github.com")
        self.assertEqual(parsed.path, "/someone/hive-beta/issues/new")
        query = parse_qs(parsed.query)
        self.assertEqual(query["title"], ["Feedback: the mic is quiet"])
        self.assertIn("version 0.6.0", query["body"][0])
        self.assertIn("mode: code", query["body"][0])

    def test_anything_else_gets_no_link(self):
        for repo in ("", "http://github.com/a/b", "https://evil.example/a/b", "https://github.com/a"):
            self.assertEqual(issue_url(repo, self.NOTE), "", repo)

    def test_an_undelivered_note_offers_the_link(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            feedback = Feedback(tmp, webhook="", issues="https://github.com/someone/hive-beta")
            result = feedback.submit("broken")
            self.assertFalse(result["sent"])
            self.assertTrue(result["issue_url"].startswith("https://github.com/someone/hive-beta/issues/new?"))


if __name__ == "__main__":
    unittest.main()


class ApprovalJobTest(unittest.TestCase):
    def test_an_expired_card_is_taken_down_and_announced(self):
        from jarvis.server import Job

        job = Job("s")
        approval = job.ask("file.write", "write", {})
        job.expire(approval)
        self.assertIsNone(job.approval)
        self.assertEqual(approval.answer, "no")
        self.assertEqual(job.events[-1]["type"], "approval_done")
        self.assertEqual(job.events[-1]["decision"], "expired")
        self.assertFalse(job.answer("yes"))

    def test_a_stopped_job_never_shows_a_new_card(self):
        from jarvis.server import Job

        job = Job("s")
        job.cancel()
        approval = job.ask("file.write", "write", {})
        self.assertTrue(approval.event.is_set())
        self.assertEqual(approval.answer, "no")
        self.assertNotIn("approval", [e["type"] for e in job.events])
