import json
import os
import shutil
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jarvis.brain import ChatResult
from jarvis.config import load_config
from jarvis.profile import Profile
from jarvis.server import Server, Service


def open_or_explain(request, timeout=15):
    """urlopen, but a 500 says what the server said, so a rare failure can be traced."""
    try:
        return urlopen(request, timeout=timeout)
    except HTTPError as exc:
        if exc.code < 500:
            raise
        detail = exc.read().decode("utf-8", "replace")[:2000]
        raise AssertionError(f"server error {exc.code}: {detail}") from exc


class FakeBrain:
    """Answers instantly, so a job finishes before the poll gives up."""

    def __init__(self, replies=None):
        self.replies = list(replies or ["Hello from the hive."])
        self.calls = []
        self.thoughts = []

    def chat(self, messages, tools=None, model=None, **kwargs):
        self.calls.append({"messages": list(messages), "tools": tools, "model": model})
        text = self.replies.pop(0) if self.replies else "Again."
        message = {"role": "assistant", "content": text}
        thought = self.thoughts.pop(0) if self.thoughts else ""
        if thought:
            message["reasoning_content"] = thought
        return ChatResult(
            message=message,
            elapsed_ms=2,
            usage={"completion_tokens": 4},
            finish_reason="stop",
        )


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("RUNCOMPUTER_API_KEY", "test-key")
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        # Work on a copy: the safety test saves settings and reloads, and that
        # must never rewrite the real config.toml (it used to reset shell to ask).
        repo = Path(__file__).resolve().parents[1]
        shutil.copy2(repo / "config.toml", root / "config.toml")
        from support import persona_dir

        shutil.copytree(persona_dir(), root / "personas")
        if (repo / "terms.txt").exists():
            shutil.copy2(repo / "terms.txt", root / "terms.txt")
        base = load_config(root / "config.toml")
        cfg = replace(
            base,
            memory=replace(base.memory, path=root / "memory.db"),
            journal=replace(base.journal, directory=root / "journal"),
            log=replace(base.log, turns=root / "turns.jsonl"),
            server=replace(base.server, sessions=root / "sessions.db"),
            feedback=replace(base.feedback, directory=root / "feedback", webhook=""),
            tools=replace(base.tools, snapshots=root / "snapshots.db"),
            mcp=(),
        )
        cls.service = Service(cfg, profile=Profile(root / "User.md"))
        cls.brain = FakeBrain()
        cls.service.brain = cls.brain
        cls.service.router.brain = cls.brain  # only used if routing goes to a model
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

    def setUp(self):
        # A fresh fake per test keeps replies predictable.
        self.brain.replies = ["A reply from the hive."]
        self.brain.calls = []
        self.brain.thoughts = []

    # -- plumbing -------------------------------------------------------

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path):
        with open_or_explain(self.url(path), timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def get_raw(self, path):
        with open_or_explain(self.url(path), timeout=15) as response:
            return response.status, response.headers["Content-Type"], response.read()

    def post(self, path, payload, headers=None):
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            self.url(path),
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        with open_or_explain(request, timeout=20) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def patch(self, path, payload):
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            self.url(path),
            data=body,
            method="PATCH",
            headers={"Content-Type": "application/json"},
        )
        with open_or_explain(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def put(self, path, payload):
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            self.url(path),
            data=body,
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with open_or_explain(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def delete(self, path):
        request = Request(self.url(path), method="DELETE")
        with open_or_explain(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def assert_client_error(self, call, code):
        with self.assertRaises(HTTPError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        caught.exception.close()

    def new_session(self, persona="muse"):
        status, data = self.post("/api/sessions", {"persona": persona})
        self.assertEqual(status, 201)
        return data["session"]

    def run_turn(self, session_id, text):
        status, data = self.post(f"/api/sessions/{session_id}/messages", {"text": text})
        self.assertEqual(status, 202)
        return self.wait(data["job"])

    def wait(self, job_id, after=0, limit=40):
        events = []
        for _ in range(limit):
            status, data = self.get(f"/api/jobs/{job_id}?after={after}&wait=5")
            self.assertEqual(status, 200)
            for event in data["events"]:
                events.append(event)
                after = max(after, event["seq"])
            if data["status"] != "running":
                return data["status"], events
        self.fail("the job never finished")

    # -- state ----------------------------------------------------------

    def test_state_describes_the_service(self):
        status, data = self.get("/api/state")
        self.assertEqual(status, 200)
        self.assertIn("personas", data)
        self.assertIn("memory", data)
        self.assertIn("sessions", data)
        keys = {item["key"] for item in data["personas"]}
        self.assertIn("muse", keys)
        self.assertIn("vex", keys)

    def test_index_is_served(self):
        status, kind, body = self.get_raw("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", kind)
        self.assertIn(b"<title>Hive</title>", body)

    def test_client_files_are_served(self):
        status, kind, body = self.get_raw("/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", kind)
        self.assertGreater(len(body), 1000)

    def test_unknown_static_path_is_404(self):
        self.assert_client_error(lambda: self.get_raw("/nope.txt"), 404)

    def test_foreign_host_header_is_refused(self):
        # DNS rebinding: a page on evil.example resolved to 127.0.0.1.
        request = Request(self.url("/api/state"), headers={"Host": f"evil.example:{self.port}"})
        self.assert_client_error(lambda: urlopen(request, timeout=15), 403)
        write = Request(
            self.url("/api/sessions"),
            data=b"{}",
            method="POST",
            headers={
                "Host": f"evil.example:{self.port}",
                "Origin": f"http://evil.example:{self.port}",
                "Content-Type": "application/json",
            },
        )
        self.assert_client_error(lambda: urlopen(write, timeout=15), 403)

    def test_localhost_host_header_is_accepted(self):
        request = Request(self.url("/api/state"), headers={"Host": f"localhost:{self.port}"})
        with urlopen(request, timeout=15) as response:
            self.assertEqual(response.status, 200)

    # -- sessions -------------------------------------------------------

    def test_create_list_and_open(self):
        row = self.new_session("muse")
        status, data = self.get("/api/sessions")
        self.assertEqual(status, 200)
        self.assertIn(row["id"], [item["id"] for item in data["sessions"]])

        status, data = self.get(f"/api/sessions/{row['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(data["persona"]["key"], "muse")
        self.assertEqual(data["messages"], [])

    def test_rename(self):
        row = self.new_session()
        status, data = self.patch(f"/api/sessions/{row['id']}", {"title": "renamed"})
        self.assertEqual(status, 200)
        self.assertEqual(data["session"]["title"], "renamed")

    def test_switch_persona(self):
        row = self.new_session("muse")
        status, data = self.patch(f"/api/sessions/{row['id']}", {"persona": "vex"})
        self.assertEqual(status, 200)
        self.assertEqual(data["session"]["persona"], "vex")
        _, opened = self.get(f"/api/sessions/{row['id']}")
        self.assertEqual(opened["persona"]["key"], "vex")

    def test_create_with_a_mode_and_switch_it(self):
        status, data = self.post("/api/sessions", {"persona": "muse", "mode": "chat"})
        self.assertEqual(status, 201)
        row = data["session"]
        self.assertEqual(row["mode"], "chat")
        status, data = self.patch(f"/api/sessions/{row['id']}", {"mode": "write"})
        self.assertEqual(status, 200)
        self.assertEqual(data["session"]["mode"], "write")
        _, opened = self.get(f"/api/sessions/{row['id']}")
        self.assertEqual(opened["session"]["mode"], "write")

    def test_unknown_mode_falls_back_to_chat(self):
        status, data = self.post("/api/sessions", {"mode": "nonsense"})
        self.assertEqual(status, 201)
        self.assertEqual(data["session"]["mode"], "chat")

    def test_profile_and_mode_reach_the_system_prompt(self):
        self.put("/api/profile", {"text": "Sam builds Coinforge."})
        try:
            row = self.new_session("muse")
            self.run_turn(row["id"], "hello")
            system = self.brain.calls[0]["messages"][0]["content"]
            self.assertIn("About the user", system)
            self.assertIn("Coinforge", system)
            self.assertIn("Mode:", system)
        finally:
            self.put("/api/profile", {"text": ""})

    def test_profile_round_trip(self):
        status, data = self.put(
            "/api/profile",
            {"fields": {"nickname": "Sam", "projects": "Coinforge\ndesk-companion"}},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["profile"]["fields"]["nickname"], "Sam")
        self.assertIn("Coinforge", data["profile"]["fields"]["projects"])
        self.assertIn("Sam", data["profile"]["rendered"])
        status, data = self.get("/api/profile")
        self.assertEqual(status, 200)
        self.assertEqual(data["profile"]["fields"]["nickname"], "Sam")
        # the old single-text form still works for scripts and the terminal
        status, data = self.put("/api/profile", {"text": "Sam builds garden planners."})
        self.assertEqual(status, 200)
        self.assertIn("garden", data["profile"]["rendered"])
        self.put("/api/profile", {"text": ""})

    def test_safety_round_trip(self):
        status, data = self.post("/api/settings/safety", {"shell": "allow"})
        self.assertEqual(status, 200)
        self.assertEqual(data["safety"]["shell"], "allow")
        try:
            self.assertIn("safety", self.get("/api/settings")[1])
        finally:
            self.post("/api/settings/safety", {"shell": "ask"})
            # reload rebuilds the brain, so keep the fake for the next test
            self.service.brain = self.brain
            self.service.router.brain = self.brain

    def test_safety_rules_round_trip_into_the_copy_not_the_repo(self):
        repo_config = (Path(__file__).resolve().parents[1] / "config.toml").read_text()
        status, data = self.post(
            "/api/settings/safety",
            {"web": "block", "dangerous_commands": "block", "shell_allow": ["git status*", " ", "pytest*"], "protected_paths": "~/x\n~/y"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["safety"]["web"], "block")
        self.assertEqual(data["safety"]["shell_allow"], ["git status*", "pytest*"])
        self.assertEqual(data["safety"]["protected_paths"], ["~/x", "~/y"])
        self.assertEqual((Path(__file__).resolve().parents[1] / "config.toml").read_text(), repo_config)
        self.post("/api/settings/safety", {"web": "allow", "dangerous_commands": "ask", "shell_allow": [], "protected_paths": []})
        self.service.brain = self.brain
        self.service.router.brain = self.brain

    def test_bad_safety_value_is_a_400(self):
        self.assert_client_error(
            lambda: self.post("/api/settings/safety", {"shell": "maybe"}), 400
        )

    def test_retry_replaces_the_last_reply(self):
        self.brain.replies = ["first answer", "second answer"]
        row = self.new_session("muse")
        self.run_turn(row["id"], "hello")
        status, reply = self.post(f"/api/sessions/{row['id']}/retry", {})
        self.assertEqual(status, 202)
        state, events = self.wait(reply["job"])
        self.assertEqual(state, "done")
        got = next(event for event in events if event["type"] == "reply")
        self.assertEqual(got["text"], "second answer")
        self.assertEqual(got["via"], "retry")

        _, opened = self.get(f"/api/sessions/{row['id']}")
        contents = [item["content"] for item in opened["messages"]]
        self.assertEqual(contents, ["hello", "second answer"])
        self.assertEqual(opened["session"]["turn_count"], 1)

    def test_retry_with_nothing_to_replace_is_a_400(self):
        row = self.new_session()
        self.assert_client_error(lambda: self.post(f"/api/sessions/{row['id']}/retry", {}), 400)

    def test_thinking_is_persisted_and_emitted(self):
        self.brain.thoughts = ["checked the clock first"]
        row = self.new_session("muse")
        _, events = self.run_turn(row["id"], "hello")
        reply = next(event for event in events if event["type"] == "reply")
        self.assertEqual(reply["thinking"], "checked the clock first")
        _, opened = self.get(f"/api/sessions/{row['id']}")
        assistant = [item for item in opened["messages"] if item["role"] == "assistant"]
        self.assertEqual(assistant[0]["thinking"], "checked the clock first")

    def test_revert_drops_the_message_and_everything_after(self):
        self.brain.replies = ["one", "two"]
        row = self.new_session("muse")
        self.run_turn(row["id"], "first")
        self.run_turn(row["id"], "second")
        _, opened = self.get(f"/api/sessions/{row['id']}")
        second_user = next(m for m in opened["messages"] if m["content"] == "second")
        status, data = self.post(
            f"/api/sessions/{row['id']}/revert", {"message_id": second_user["id"]}
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["deleted"], 2)
        self.assertEqual([m["content"] for m in data["messages"]], ["first", "one"])
        self.assertEqual(data["session"]["turn_count"], 1)
        first_user = next(m for m in opened["messages"] if m["content"] == "first")
        status, data = self.post(
            f"/api/sessions/{row['id']}/revert", {"message_id": first_user["id"]}
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["messages"], [])
        self.assertEqual(data["session"]["turn_count"], 0)

    def test_revert_with_a_bad_message_id_is_a_400(self):
        row = self.new_session()
        self.run_turn(row["id"], "hello")
        self.assert_client_error(
            lambda: self.post(f"/api/sessions/{row['id']}/revert", {"message_id": 9999}), 400
        )

    def test_work_rides_along_with_the_reply_and_is_stored(self):
        row = self.new_session("muse")
        status, events = self.run_turn(row["id"], "hello")
        self.assertEqual(status, "done")
        reply = next(event for event in events if event["type"] == "reply")
        self.assertEqual(reply["work"], [])
        self.assertEqual(reply["work_summary"], "")
        _, opened = self.get(f"/api/sessions/{row['id']}")
        assistant = [m for m in opened["messages"] if m["role"] == "assistant"]
        self.assertEqual(assistant[0]["work"], [])

    def test_feedback_is_saved_even_with_no_webhook(self):
        status, data = self.post(
            "/api/feedback",
            {"text": "the safety pane scares me", "contact": "sam", "context": {"mode": "code"}},
        )
        self.assertEqual(status, 200)
        self.assertFalse(data["sent"])
        self.assertFalse(data["webhook"])
        self.assertEqual(data["error"], "")
        saved = Path(data["saved"])
        self.assertTrue(saved.is_file())
        payload = json.loads(saved.read_text(encoding="utf-8"))
        self.assertEqual(payload["text"], "the safety pane scares me")
        self.assertEqual(payload["context"]["mode"], "code")

    def test_a_saved_note_shows_as_pending_and_flush_says_why_not(self):
        status, data = self.post("/api/feedback", {"text": "no webhook here"})
        self.assertEqual(status, 200)
        _, settings = self.get("/api/settings")
        self.assertEqual(settings["feedback"]["pending"], 1)
        self.assertFalse(settings["feedback"]["webhook"])
        status, flushed = self.post("/api/feedback/flush", {})
        self.assertEqual(status, 200)
        self.assertEqual(flushed["total"], 1)
        self.assertEqual(flushed["sent"], 0)
        self.assertEqual(flushed["error"], "no webhook")

    def test_empty_feedback_is_a_400(self):
        self.assert_client_error(lambda: self.post("/api/feedback", {"text": "   "}), 400)

    def test_unknown_persona_is_a_400(self):
        row = self.new_session()
        self.assert_client_error(lambda: self.patch(f"/api/sessions/{row['id']}", {"persona": "nobody"}), 400)

    def test_delete(self):
        row = self.new_session()
        status, data = self.delete(f"/api/sessions/{row['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(data["deleted"], row["id"])
        self.assert_client_error(lambda: self.get(f"/api/sessions/{row['id']}"), 404)

    def test_missing_session_is_404(self):
        self.assert_client_error(lambda: self.get("/api/sessions/s-20200101-000000-dead"), 404)

    # -- turns ----------------------------------------------------------

    def test_a_turn_emits_user_and_reply_and_persists(self):
        row = self.new_session("muse")
        status, events = self.run_turn(row["id"], "say hello")
        kinds = [event["type"] for event in events]
        self.assertEqual(status, "done")
        self.assertIn("user", kinds)
        self.assertIn("reply", kinds)

        reply = next(event for event in events if event["type"] == "reply")
        self.assertEqual(reply["text"], "A reply from the hive.")
        self.assertEqual(reply["persona"], "muse")
        self.assertEqual(reply["short"], "muse")

        _, opened = self.get(f"/api/sessions/{row['id']}")
        contents = [item["content"] for item in opened["messages"]]
        self.assertEqual(contents, ["say hello", "A reply from the hive."])
        self.assertEqual(opened["session"]["turn_count"], 1)

    def test_the_first_message_becomes_the_title(self):
        row = self.new_session()
        self.run_turn(row["id"], "what is a moth")
        _, data = self.get("/api/sessions")
        titles = {item["id"]: item["title"] for item in data["sessions"]}
        self.assertEqual(titles[row["id"]], "what is a moth")

    def test_empty_message_is_a_400(self):
        row = self.new_session()
        self.assert_client_error(lambda: self.post(f"/api/sessions/{row['id']}/messages", {"text": "   "}), 400)

    def test_at_persona_in_the_text_switches_the_session(self):
        row = self.new_session("muse")
        _, events = self.run_turn(row["id"], "@vex what time is it")
        types = [event["type"] for event in events]
        self.assertIn("persona", types)
        switched = next(event for event in events if event["type"] == "persona")
        self.assertEqual(switched["key"], "vex")
        _, opened = self.get(f"/api/sessions/{row['id']}")
        self.assertEqual(opened["session"]["persona"], "vex")

    def test_turn_keeps_the_clock_out_of_the_stored_messages(self):
        row = self.new_session()
        self.run_turn(row["id"], "hello")
        _, opened = self.get(f"/api/sessions/{row['id']}")
        self.assertNotIn("system", [item["role"] for item in opened["messages"]])

    def test_job_events_are_polled_from_an_offset(self):
        row = self.new_session()
        status, data = self.post(
            f"/api/sessions/{row['id']}/messages", {"text": "one turn"}
        )
        job = data["job"]
        status, events = self.wait(job)
        seqs = [event["seq"] for event in events]
        self.assertEqual(seqs, sorted(set(seqs)))
        _, later = self.get(f"/api/jobs/{job}?after={seqs[-1]}")
        self.assertEqual(later["events"], [])
        self.assertEqual(later["status"], "done")
        self.assertEqual(later["error"], "")

    def test_finished_jobs_are_pruned(self):
        from jarvis.server import Job

        for _ in range(260):
            job = Job("s-prune")
            job.finish("done")
            self.service._remember(job)
        self.assertLessEqual(len(self.service.jobs), 200)
        for key in [
            key
            for key, value in self.service.jobs.items()
            if value.session_id == "s-prune"
        ]:
            self.service.jobs.pop(key, None)

    def test_unknown_job_is_404(self):
        self.assert_client_error(lambda: self.get("/api/jobs/j-nothing"), 404)

    # -- safety ---------------------------------------------------------

    def test_cross_origin_writes_are_refused(self):
        request = Request(
            self.url("/api/sessions"),
            data=json.dumps({"persona": "muse"}).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Origin": "http://evil.example",
            },
        )
        self.assert_client_error(lambda: urlopen(request, timeout=15), 403)

    def test_approval_on_a_job_that_is_not_waiting_is_a_400(self):
        row = self.new_session()
        status, data = self.post(
            f"/api/sessions/{row['id']}/messages", {"text": "quick"}
        )
        self.wait(data["job"])
        self.assert_client_error(lambda: self.post(f"/api/jobs/{data['job']}/approval", {"decision": "yes"}), 400)

    def test_a_waiting_approval_can_be_answered_over_http(self):
        from jarvis.server import Job

        job = Job("s-manual")
        self.service.jobs[job.id] = job
        approval = job.ask("memory.remember", "write a fact", {"subject": "user"})
        status, data = self.post(
            f"/api/jobs/{job.id}/approval", {"decision": "always"}
        )
        self.assertEqual(status, 200)
        self.assertTrue(approval.event.is_set())
        self.assertEqual(approval.answer, "always")
        self.assertIsNone(job.approval)
        self.service.jobs.pop(job.id, None)

    def test_bad_decision_is_a_400(self):
        self.assert_client_error(lambda: self.post("/api/jobs/j-nothing/approval", {"decision": "maybe"}), 400)


    # -- help when things go wrong -------------------------------------

    def test_error_report_is_safe_to_paste(self):
        from jarvis import report

        report.clear()
        secret = "sk-" + "a1" * 20
        os.environ["HIVE_TEST_FAKE_KEY"] = secret
        try:
            try:
                raise RuntimeError(f"provider said no to key {secret} for someone@example.com")
            except RuntimeError as exc:
                report.note("turn", str(exc))
            status, data = self.get("/api/report")
        finally:
            os.environ.pop("HIVE_TEST_FAKE_KEY", None)
        self.assertEqual(status, 200)
        text = data["text"]
        self.assertIn("Hive error report", text)
        self.assertIn("RuntimeError", text)
        self.assertNotIn(secret, text)
        self.assertNotIn("someone@example.com", text)
        self.assertNotIn(str(Path.home()) + os.sep, text)
        report.clear()

    def test_a_failed_turn_lands_in_the_report(self):
        from jarvis import report
        from jarvis.server import Job

        report.clear()
        Job("s-x").finish("error", "BrainError: 503 from the provider")
        self.assertIn("503 from the provider", self.get("/api/report")[1]["text"])
        report.clear()

    def test_setup_check_answers(self):
        status, data = self.get("/api/setup-check")
        self.assertEqual(status, 200)
        self.assertIsInstance(data["problems"], list)

    def test_setup_check_names_a_missing_key(self):
        from jarvis import report

        from jarvis.brains import BrainPool

        cfg = self.service.cfg
        provider = BrainPool(cfg).provider_for(cfg.models.reasoner)
        saved = os.environ.pop(provider.key_env, None)
        try:
            problems = report.setup_problems(cfg)
        finally:
            if saved is not None:
                os.environ[provider.key_env] = saved
        if provider.kind == "openai":
            self.assertTrue(any(provider.key_env in p["fix"] for p in problems))

    def test_whats_new_reads_this_versions_changelog(self):
        from jarvis import __version__

        root = Path(self.tmp.name) / "wn"
        root.mkdir(exist_ok=True)
        (root / "CHANGELOG.md").write_text(
            f"# Changelog\n\n## {__version__}\n\n- shiny\n\n## 0.0.1\n\n- old\n", encoding="utf-8"
        )
        data = self.service.whats_new(root)
        self.assertEqual(data["notes"], "- shiny")
        self.assertEqual(self.get("/api/whatsnew")[0], 200)

    def test_update_now_hands_over_to_the_updater(self):
        root = Path(self.tmp.name) / "apply"
        (root / "src" / "jarvis").mkdir(parents=True, exist_ok=True)
        spawned = []
        os.environ["HIVE_LAUNCH_MODE"] = "window"
        try:
            data = self.service.start_update(
                root=root, spawn=lambda cmd, cwd, env: spawned.append((cmd, cwd, env)), exit_after=None
            )
        finally:
            os.environ.pop("HIVE_LAUNCH_MODE", None)
        self.assertTrue(data["started"])
        command, cwd, env = spawned[0]
        self.assertEqual(cwd, root)
        self.assertEqual(command[command.index("update") :][:2], ["update", "--wait"])
        self.assertEqual(command[-2:], ["--relaunch", "window"])
        self.assertEqual(env["PYTHONPATH"], "src")

    def test_update_now_waits_for_a_running_reply(self):
        root = Path(self.tmp.name) / "apply2"
        (root / "src" / "jarvis").mkdir(parents=True, exist_ok=True)
        self.service.active["s-busy"] = object()
        try:
            with self.assertRaises(ValueError):
                self.service.start_update(root=root, spawn=lambda *a: None, exit_after=None)
        finally:
            self.service.active.pop("s-busy", None)
        (root / "tools").mkdir()
        (root / "tools" / "make_beta.py").write_text("")
        with self.assertRaises(ValueError):
            self.service.start_update(root=root, spawn=lambda *a: None, exit_after=None)

    def test_update_now_is_refused_on_this_source_install_over_http(self):
        # The test run itself lives in the source install (or a beta build
        # without a running Hive); either way it must not start an updater here.
        from jarvis import report
        from jarvis.update import is_source_install

        if not is_source_install(report.install_root()):
            self.skipTest("only meaningful in the source install")
        with self.assertRaises(HTTPError) as caught:
            self.post("/api/update/apply", {})
        self.assertEqual(caught.exception.code, 400)

    def test_update_status(self):
        root = Path(self.tmp.name) / "upd"
        (root / "src" / "jarvis").mkdir(parents=True, exist_ok=True)
        service = self.service
        saved_cfg, saved_cache = service.cfg, service._update_cache
        service.cfg = replace(service.cfg, feedback=replace(service.cfg.feedback, issues="https://github.com/o/r"))
        service._update_cache = None
        releases = [{"tag_name": "v0.3", "name": "Beta 0.3", "html_url": "https://github.com/o/r/releases/tag/v0.3"}]
        try:
            # No RELEASE file: nothing to compare with, and GitHub is not asked.
            asked = []
            data = service.update_status(root=root, fetch_json=lambda url: asked.append(url) or releases)
            self.assertFalse(data["available"])
            self.assertEqual(asked, [])
            (root / "RELEASE").write_text("v0.2\n")
            data = service.update_status(root=root, fetch_json=lambda url: releases)
            self.assertTrue(data["available"])
            self.assertEqual((data["current"], data["latest"]), ("v0.2", "v0.3"))
            # Cached: GitHub is not asked again within the hour.
            data = service.update_status(root=root, fetch_json=lambda url: asked.append(url) or [])
            self.assertTrue(data["available"])
            self.assertEqual(asked, [])
            (root / "RELEASE").write_text("v0.3\n")
            self.assertFalse(service.update_status(root=root)["available"])
            # The source install never offers an update.
            (root / "tools").mkdir()
            (root / "tools" / "make_beta.py").write_text("")
            self.assertFalse(service.update_status(root=root)["available"])
        finally:
            service.cfg, service._update_cache = saved_cfg, saved_cache


class JobTest(unittest.TestCase):
    def test_approval_reports_the_answer(self):
        from jarvis.server import Job

        job = Job("s-1")
        approval = job.ask("web.fetch", "read an outside page", {"url": "https://x"})
        self.assertFalse(approval.event.is_set())
        self.assertTrue(job.answer("always"))
        self.assertTrue(approval.event.is_set())
        self.assertEqual(approval.answer, "always")

    def test_answering_twice_is_refused(self):
        from jarvis.server import Job

        job = Job("s-1")
        self.assertFalse(job.answer("yes"))
        job.ask("web.fetch", "read", {})
        self.assertTrue(job.answer("no"))
        self.assertFalse(job.answer("yes"))

    def test_events_since_an_offset(self):
        from jarvis.server import Job

        job = Job("s-1")
        job.emit("status", text="reading")
        job.emit("status", text="thinking")
        self.assertEqual([event["seq"] for event in job.since(1)], [2])


if __name__ == "__main__":
    unittest.main()
