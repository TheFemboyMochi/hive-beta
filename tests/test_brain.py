import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from jarvis.brain import Brain, BrainError
from jarvis.config import BrainConfig


def script(intents):
    """A tiny provider: `intents` are (status, body) pairs, one per request."""
    seen = {"count": 0, "payloads": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length) or b"{}")
            seen["payloads"].append(request)
            index = min(seen["count"], len(intents) - 1)
            status, body = intents[index]
            seen["count"] += 1
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, seen


GOOD = {"choices": [{"message": {"role": "assistant", "content": "fine"}}]}
LONG = {
    "choices": [
        {
            "message": {"role": "assistant", "content": "half an ans"},
            "finish_reason": "length",
        }
    ]
}
OUT = {"error": {"message": "Model Ini Sementara Tidak Tersedia.", "type": "server_error"}}


class BrainRetryTest(unittest.TestCase):
    def setUp(self):
        self.server = None

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()

    def brain(self, attempts=3):
        host, port = self.server.server_address
        cfg = BrainConfig(
            base_url=f"http://{host}:{port}/v1",
            api_key_env="HIVE_TEST_KEY",
            attempts=attempts,
            backoff_s=0.01,
            timeout_s=5,
        )
        return Brain(cfg, "test-key")

    def test_503_is_retried_until_the_model_comes_back(self):
        self.server, seen = script([(503, OUT), (200, GOOD)])
        brain = self.brain()
        result = brain.chat([{"role": "user", "content": "hi"}], model="m")
        self.assertEqual(result.message["content"], "fine")
        self.assertEqual(seen["count"], 2)
        brain.close()

    def test_persistent_503_is_explained_in_english_and_does_not_loop(self):
        self.server, seen = script([(503, OUT)])
        brain = self.brain(attempts=3)
        with self.assertRaises(BrainError) as caught:
            brain.chat([{"role": "user", "content": "hi"}], model="m")
        self.assertEqual(seen["count"], 3)
        message = str(caught.exception)
        self.assertIn("503", message)
        self.assertIn("Model Ini Sementara Tidak Tersedia.", message)
        self.assertIn("temporarily unavailable", message)
        brain.close()

    def test_output_budget_is_explicit_not_a_provider_default(self):
        self.server, seen = script([(200, GOOD)])
        brain = self.brain()
        brain.cfg = type(brain.cfg)(
            **{**brain.cfg.__dict__, "max_output_tokens": 1234}
        )
        brain.chat([{"role": "user", "content": "hi"}], model="m")
        self.assertEqual(seen["payloads"][0]["max_tokens"], 1234)
        brain.close()

    def test_length_finish_reason_is_exposed(self):
        self.server, seen = script([(200, LONG)])
        brain = self.brain()
        result = brain.chat([{"role": "user", "content": "hi"}], model="m")
        self.assertEqual(result.finish_reason, "length")
        brain.close()

    def test_auth_failures_are_not_retried(self):
        deny = {"error": {"message": "bad key", "type": "auth"}}
        self.server, seen = script([(401, deny)])
        brain = self.brain()
        with self.assertRaises(BrainError):
            brain.chat([{"role": "user", "content": "hi"}], model="m")
        self.assertEqual(seen["count"], 1)
        brain.close()

    def test_one_shot_attempts_gives_up_after_the_first_failure(self):
        self.server, seen = script([(503, OUT)])
        brain = self.brain(attempts=1)
        with self.assertRaises(BrainError):
            brain.chat([{"role": "user", "content": "hi"}], model="m")
        self.assertEqual(seen["count"], 1)
        brain.close()


if __name__ == "__main__":
    unittest.main()
