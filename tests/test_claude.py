"""The Claude adapter: OpenAI-shaped history in, Messages API out, and back."""

import json
import os
import unittest
from dataclasses import replace
from types import SimpleNamespace

from jarvis.claude import ClaudeBrain, api_tool_name, convert_messages, convert_tools
from jarvis.config import load_config


class FakeMessages:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        return self.replies.pop(0)


def block(**fields):
    return SimpleNamespace(to_dict=lambda: dict(fields), **fields)


def reply(*blocks, stop="end_turn"):
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop,
        usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=2, cache_creation_input_tokens=0),
    )


def make_brain(replies):
    os.environ.setdefault("RUNCOMPUTER_API_KEY", "x")
    cfg = load_config()
    brain = ClaudeBrain(cfg.brain, api_key="test-key")
    fake = FakeMessages(replies)
    brain.client = SimpleNamespace(beta=SimpleNamespace(messages=fake), close=lambda: None)
    return brain, fake


TOOLS = [
    {"type": "function", "function": {"name": "file.read", "description": "read", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "mcp.gh.list-prs", "description": "prs", "parameters": {"type": "object", "properties": {}}}},
]


class ConversionTest(unittest.TestCase):
    def test_tool_names_fit_the_api_alphabet(self):
        tools, names = convert_tools(TOOLS)
        self.assertEqual([t["name"] for t in tools], ["file__read", "mcp__gh__list-prs"])
        self.assertEqual(names["file__read"], "file.read")
        self.assertEqual(tools[0]["input_schema"]["properties"]["path"]["type"], "string")

    def test_history_converts_and_repairs(self):
        history = [
            {"role": "system", "content": "be nice"},
            {"role": "user", "content": "read a.txt"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call:1", "type": "function", "function": {"name": "file.read", "arguments": '{"path": "a.txt"}'}},
                {"id": "call:2", "type": "function", "function": {"name": "file.read", "arguments": "not json"}},
            ]},
            {"role": "tool", "tool_call_id": "call:1", "content": "hello"},
            {"role": "system", "content": "todo changed"},
            {"role": "tool", "tool_call_id": "gone", "content": "old"},
        ]
        system, messages = convert_messages(history)
        self.assertEqual(system, "be nice")
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "user"])
        uses = messages[1]["content"]
        self.assertEqual(uses[0]["id"], "call_1")
        self.assertEqual(uses[0]["name"], "file__read")
        self.assertEqual(uses[1]["input"], {})
        results = messages[2]["content"]
        # Both calls answered (the missing one filled in), results first.
        self.assertEqual([b.get("tool_use_id") for b in results[:2]], ["call_2", "call_1"])
        self.assertIn("[Hive] todo changed", json.dumps(results))
        self.assertIn("[earlier tool output] old", json.dumps(results))

    def test_history_must_start_with_the_user(self):
        _, messages = convert_messages([{"role": "assistant", "content": "hi"}])
        self.assertEqual(messages[0]["role"], "user")


try:
    import anthropic  # noqa: F401

    HAVE_SDK = True
except ImportError:
    HAVE_SDK = False


@unittest.skipUnless(HAVE_SDK, "the anthropic package is optional")
class ChatTest(unittest.TestCase):
    def test_tool_call_round_trip_keeps_thinking(self):
        brain, fake = make_brain([
            reply(
                block(type="thinking", thinking="", signature="sig"),
                block(type="tool_use", id="toolu_1", name="file__read", input={"path": "a.txt"}),
                stop="tool_use",
            ),
            reply(block(type="text", text="It says hello.")),
        ])
        history = [{"role": "system", "content": "sys"}, {"role": "user", "content": "read a.txt"}]
        first = brain.chat(history, TOOLS, model="claude-opus-5-5", max_tokens=1024)
        self.assertEqual(first.finish_reason, "tool_calls")
        call = first.message["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "file.read")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"path": "a.txt"})
        request = fake.requests[0]
        self.assertGreaterEqual(request["max_tokens"], 16000)  # room to think
        self.assertEqual(request["thinking"]["block_binding"]["prefix_mismatch_behavior"], "drop_block")
        self.assertIn("thinking-binding-controls-2026-08-01", request["betas"])
        self.assertEqual(request["fallbacks"], "default")
        self.assertNotIn("temperature", request)

        history += [first.message, {"role": "tool", "tool_call_id": "toolu_1", "content": "hello"}]
        second = brain.chat(history, TOOLS, model="claude-opus-5-5")
        self.assertEqual(second.message["content"], "It says hello.")
        self.assertEqual(second.finish_reason, "stop")
        self.assertEqual(second.usage["prompt_tokens"], 12)
        replayed = fake.requests[1]["messages"][1]["content"]
        self.assertEqual(replayed[0], {"type": "thinking", "thinking": "", "signature": "sig"})

    def test_cut_off_and_refusal(self):
        brain, _ = make_brain([reply(stop="max_tokens"), reply(stop="refusal")])
        self.assertEqual(brain.chat([{"role": "user", "content": "x"}]).finish_reason, "length")
        refused = brain.chat([{"role": "user", "content": "x"}])
        self.assertEqual(refused.finish_reason, "refusal")
        self.assertTrue(refused.message["content"])

    def test_older_models_get_no_adaptive_thinking(self):
        brain, fake = make_brain([reply(block(type="text", text="hi"))])
        brain.chat([{"role": "user", "content": "x"}], model="claude-haiku-4-5")
        self.assertNotIn("thinking", fake.requests[0])
        self.assertNotIn("betas", fake.requests[0])


class RoutingTest(unittest.TestCase):
    def test_claude_is_built_in_and_routes_by_name(self):
        from jarvis.brains import BrainPool

        os.environ.setdefault("RUNCOMPUTER_API_KEY", "x")
        cfg = load_config()
        self.assertEqual(cfg.providers["anthropic"].kind, "anthropic")
        pool = BrainPool(cfg)
        self.assertEqual(pool.resolve("anthropic/claude-opus-5-5"), ("anthropic", "claude-opus-5-5"))
        self.assertEqual(pool.resolve("claude-sonnet-5-5"), ("anthropic", "claude-sonnet-5-5"))
        self.assertEqual(pool.resolve("deepseek-v4.1-flash-1017")[0], cfg.default_provider)

    def test_private_keys_never_reach_an_openai_provider(self):
        from jarvis.brain import Brain

        os.environ.setdefault("RUNCOMPUTER_API_KEY", "x")
        cfg = load_config()
        brain = Brain(replace(cfg.brain, attempts=1), "k")
        sent = {}

        class Conn:
            def request(self, method, path, body, headers):
                sent["body"] = json.loads(body)

            def getresponse(self):
                return SimpleNamespace(
                    status=200, will_close=False, getheader=lambda *_: "",
                    read=lambda: b'{"choices":[{"message":{"role":"assistant","content":"ok"}}]}',
                )

        brain._conn = Conn()
        brain.chat([{"role": "assistant", "content": "x", "_claude_content": [{"type": "text"}]}])
        self.assertNotIn("_claude_content", sent["body"]["messages"][0])

    def test_a_persona_can_pin_its_model(self):
        import tempfile
        from pathlib import Path

        from jarvis.personas import load_personas, write_persona

        with tempfile.TemporaryDirectory() as tmp:
            write_persona(Path(tmp), "sage", {"prompt": "hi", "model": "anthropic/claude-opus-5-5"})
            write_persona(Path(tmp), "plain", {"prompt": "hi"})
            # An edit that leaves the model out keeps it.
            write_persona(Path(tmp), "sage", {"prompt": "hello"})
            personas = load_personas(Path(tmp))
        self.assertEqual(personas["sage"].model, "anthropic/claude-opus-5-5")
        self.assertEqual(personas["plain"].model, "")


if __name__ == "__main__":
    unittest.main()


class SignInTest(unittest.TestCase):
    def test_sign_in_is_seen_by_file_presence_only(self):
        import tempfile
        from unittest import mock
        from pathlib import Path
        from jarvis.claude import claude_signed_in

        with tempfile.TemporaryDirectory() as tmp:
            env = {"ANTHROPIC_CONFIG_DIR": tmp, "ANTHROPIC_PROFILE": ""}
            with mock.patch.dict("os.environ", env):
                self.assertFalse(claude_signed_in())
                creds = Path(tmp) / "credentials"
                creds.mkdir()
                (creds / "default.json").write_text("{}")
                self.assertTrue(claude_signed_in())

