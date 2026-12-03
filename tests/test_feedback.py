import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jarvis.feedback import Feedback, format_request
from jarvis import __version__


NOTE = {
    "text": "the mic is quiet",
    "contact": "sam",
    "version": "0.6.0",
    "at": "2026-12-02T19:00:00+00:00",
    "context": {"mode": "code"},
}


def _ok():
    class Response:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    return Response()


class FormatTest(unittest.TestCase):
    def test_a_discord_webhook_gets_content_and_no_pings(self):
        url, body, headers = format_request(
            "https://discord.com/api/webhooks/1/abc", NOTE
        )
        payload = json.loads(body)
        self.assertEqual(url, "https://discord.com/api/webhooks/1/abc")
        self.assertIn("the mic is quiet", payload["content"])
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_the_forwarded_text_leaves_the_machine_fields_out(self):
        _, body, _ = format_request("https://discord.com/api/webhooks/1/a", NOTE)
        content = json.loads(body)["content"]
        self.assertNotIn("mode=code", content)
        self.assertNotIn("session=", content)
        self.assertIn("version 0.6.0", content)

    def test_an_ntfy_topic_gets_plain_text_and_a_title(self):
        url, body, headers = format_request("https://ntfy.sh/hive-secret", NOTE)
        self.assertEqual(url, "https://ntfy.sh/hive-secret")
        self.assertIn("the mic is quiet", body.decode())
        self.assertEqual(headers["Title"], "Hive feedback")
        self.assertTrue(headers["Content-Type"].startswith("text/plain"))

    def test_anything_else_gets_the_raw_note(self):
        url, body, headers = format_request("https://example.com/hook", NOTE)
        self.assertEqual(json.loads(body)["text"], "the mic is quiet")
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_the_format_can_be_forced(self):
        _, body, _ = format_request("https://example.com/hook", NOTE, "discord")
        self.assertIn("content", json.loads(body))
        _, body, _ = format_request("https://discord.com/api/webhooks/1/a", NOTE, "json")
        self.assertIn("text", json.loads(body))

    def test_discord_text_is_capped(self):
        long = dict(NOTE, text="x" * 5000)
        _, body, _ = format_request("https://discord.com/api/webhooks/1/a", long)
        self.assertLessEqual(len(json.loads(body)["content"]), 2000)


class LocalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_unknown_format_falls_back_to_auto(self):
        feedback = Feedback(self.dir, fmt="carrier-pigeon")
        self.assertEqual(feedback.fmt, "auto")

    def test_the_request_carries_an_honest_user_agent(self):
        seen = {}

        def fake(request, timeout=None):
            seen.update({key.lower(): value for key, value in request.header_items()})
            return _ok()

        feedback = Feedback(self.dir, webhook="https://canary.discord.com/api/webhooks/1/a")
        with mock.patch("jarvis.feedback.urlopen", side_effect=fake):
            feedback.submit("hi")
        # Cloudflare answers python-urllib with 403 error 1010.
        self.assertEqual(seen.get("user-agent"), f"Hive/{__version__}")

    def test_a_note_is_saved_even_when_the_webhook_is_dead(self):
        feedback = Feedback(self.dir, webhook="http://127.0.0.1:9/nope", timeout_s=0.3)
        result = feedback.submit("still here", contact="sam")
        self.assertTrue(Path(result["saved"]).is_file())
        self.assertFalse(result["sent"])
        self.assertTrue(result["error"])
        self.assertEqual(result["format"], "json")

    def test_an_unsent_note_is_queued_and_can_be_flushed_later(self):
        feedback = Feedback(self.dir, webhook="http://127.0.0.1:9/nope", timeout_s=0.2)
        first = feedback.submit("this one fails")
        self.assertFalse(first["sent"])
        self.assertEqual(len(feedback.pending()), 1)

        # Same directory, now with a webhook that answers.
        later = Feedback(self.dir, webhook="https://example.com/hook")
        with mock.patch("jarvis.feedback.urlopen", return_value=_ok()):
            result = later.flush()
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["sent"], 1)
        self.assertEqual(later.pending(), [])

    def test_flush_without_a_webhook_changes_nothing(self):
        Feedback(self.dir).submit("offline note")
        result = Feedback(self.dir).flush()
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["sent"], 0)
        self.assertEqual(result["error"], "no webhook")

    def test_the_answer_reports_where_it_went(self):
        feedback = Feedback(self.dir, webhook="https://discord.com/api/webhooks/1/a")
        with mock.patch("jarvis.feedback.urlopen", return_value=_ok()):
            result = feedback.submit("hello")
        self.assertEqual(result["format"], "discord")
        self.assertTrue(result["sent"])
        self.assertTrue(Path(result["saved"]).is_file())
