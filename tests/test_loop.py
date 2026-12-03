import unittest

from jarvis.brain import ChatResult
from jarvis.loop import compact_messages, edit_transcript, merge_digest, run_turn
from jarvis.chat import work_summary
from jarvis.tools import build_registry


class FakeBrain:
    def __init__(self, script):
        self.script = list(script)

    def chat(self, messages, tools=None, model=None, **kwargs):
        return ChatResult(message=self.script.pop(0), elapsed_ms=5)


class RecordingBrain:
    def __init__(self, script, finish):
        self.script = list(script)
        self.finish = list(finish)
        self.calls = []

    def chat(self, messages, tools=None, model=None, max_tokens=None, **kwargs):
        self.calls.append({"messages": list(messages), "tools": tools, "max_tokens": max_tokens})
        return ChatResult(message=self.script.pop(0), elapsed_ms=5, finish_reason=self.finish.pop(0))


def tool_call(name="clock.now", arguments="{}"):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": name, "arguments": arguments}}
        ],
    }


class LoopTest(unittest.TestCase):
    def test_tool_call_round_trip(self):
        brain = FakeBrain([tool_call(), {"role": "assistant", "content": "It is noon."}])
        messages = [{"role": "user", "content": "what time is it"}]
        outcome = run_turn(brain, build_registry(), messages, max_rounds=4, model="m")
        self.assertEqual(outcome.tool_calls, ["clock.now"])
        self.assertEqual(outcome.reply, "It is noon.")
        self.assertTrue(any(m.get("role") == "tool" for m in messages))

    def test_stops_after_max_rounds(self):
        brain = FakeBrain([tool_call()] * 10)
        messages = [{"role": "user", "content": "loop forever"}]
        outcome = run_turn(brain, build_registry(), messages, max_rounds=2, model="m")
        self.assertIn("stopped", outcome.reply)
        self.assertEqual(len(outcome.tool_calls), 3)

    def test_tool_callback_sees_the_name_and_args(self):
        seen = []
        brain = FakeBrain([tool_call(), {"role": "assistant", "content": "done"}])
        messages = [{"role": "user", "content": "what time is it"}]
        run_turn(
            brain,
            build_registry(),
            messages,
            max_rounds=4,
            model="m",
            on_tool=lambda name, args, outcome: seen.append((name, args, outcome.ok)),
        )
        self.assertEqual(seen[0][0], "clock.now")
        self.assertEqual(seen[0][1], {})
        self.assertTrue(seen[0][2])

    def test_work_records_the_tool_and_prepares_a_summary(self):
        brain = FakeBrain([tool_call(), {"role": "assistant", "content": "done"}])
        messages = [{"role": "user", "content": "what time is it"}]
        outcome = run_turn(brain, build_registry(), messages, max_rounds=4, model="m")
        self.assertEqual(outcome.work[0]["name"], "clock.now")
        self.assertTrue(outcome.work[0]["ok"])
        self.assertEqual(work_summary(outcome.work), "")

    def test_leaked_tool_markup_runs_the_call_and_never_shows(self):
        leaked = {
            "role": "assistant",
            "content": (
                "<| DSML | calls>\n"
                '<| DSML | invoke name="clock.now">\n'
                "</| DSML | invoke>\n</| DSML | calls>"
            ),
        }
        brain = FakeBrain([leaked, {"role": "assistant", "content": "It is noon."}])
        messages = [{"role": "user", "content": "what time is it"}]
        outcome = run_turn(brain, build_registry(), messages, max_rounds=4, model="m")
        self.assertEqual(outcome.tool_calls, ["clock.now"])
        self.assertEqual(outcome.reply, "It is noon.")
        self.assertNotIn("<|", "".join(m.get("content") or "" for m in messages))

    def test_markup_with_no_budget_left_is_stripped_not_printed(self):
        leaked = {
            "role": "assistant",
            "content": '<| DSML | invoke name="clock.now"></| DSML | invoke>',
        }
        brain = FakeBrain([tool_call(), leaked])
        messages = [{"role": "user", "content": "hi"}]
        outcome = run_turn(
            brain, build_registry(), messages, max_rounds=4, max_tool_calls=1, model="m"
        )
        self.assertNotIn("DSML", outcome.reply)
        self.assertTrue(outcome.reply)

    def test_silent_turn_after_work_gets_a_closing_summary(self):
        cut = {"role": "assistant", "content": "", "reasoning_content": "planning..."}
        brain = RecordingBrain(
            [tool_call(), cut, {"role": "assistant", "content": "Done. Checked the clock."}],
            finish=["tool_calls", "length", "stop"],
        )
        messages = [{"role": "user", "content": "check the time"}]
        outcome = run_turn(brain, build_registry(), messages, max_rounds=4, model="m", max_tokens=8192)
        self.assertEqual(outcome.reply, "Done. Checked the clock.")
        self.assertFalse(outcome.truncated)
        # The closing call had no tools and room to write, and its nudge was not stored.
        self.assertIsNone(brain.calls[-1]["tools"])
        self.assertGreaterEqual(brain.calls[-1]["max_tokens"], 8192)
        self.assertIn("[Hive]", brain.calls[-1]["messages"][-1]["content"])
        self.assertFalse(any("[Hive]" in str(m.get("content")) for m in messages))
        self.assertEqual(messages[-1]["content"], "Done. Checked the clock.")

    def test_failed_closing_call_falls_back_to_work_summary(self):
        brain = FakeBrain([tool_call(), {"role": "assistant", "content": ""}])
        outcome = run_turn(brain, build_registry(), [{"role": "user", "content": "x"}], max_rounds=4, model="m")
        self.assertTrue(outcome.reply)

    def test_work_summary_names_reads_writes_and_failures(self):
        reads = [{"name": "file.read", "detail": "a.py", "ok": True}]
        self.assertEqual(work_summary(reads), "looked at 1 file")
        sources = [{"name": "web.fetch", "detail": "https://x", "ok": True}]
        self.assertEqual(work_summary(sources), "checked 1 source")
        work = [
            {"name": "file.write", "detail": "a.py", "ok": True},
            {"name": "file.replace", "detail": "b.py", "ok": True},
            {"name": "shell.run", "detail": "pytest", "ok": False},
        ]
        self.assertEqual(work_summary(work), "changed 2 files, 1 call failed")


class CompactTest(unittest.TestCase):
    def conversation(self, pairs: int) -> list[dict]:
        messages = [{"role": "system", "content": "s"}]
        for index in range(pairs):
            messages.append({"role": "user", "content": f"u{index}"})
            messages.append({"role": "assistant", "content": f"a{index}"})
        return messages

    def test_below_the_batch_nothing_moves(self):
        messages = self.conversation(5)
        digest = compact_messages(messages, keep=4, batch=8, summarise=lambda d: "x")
        self.assertEqual(digest, "")
        self.assertEqual(len(messages), 11)

    def test_a_batch_is_dropped_and_summarised(self):
        messages = self.conversation(10)
        seen = []
        digest = compact_messages(
            messages, keep=4, batch=8, summarise=lambda d: seen.append(d) or "they talked"
        )
        self.assertEqual(digest, "they talked")
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")
        self.assertEqual(len(messages), 5)
        self.assertEqual(len(seen), 1)

    def test_nothing_is_dropped_if_the_summary_fails(self):
        messages = self.conversation(10)
        digest = compact_messages(messages, keep=4, batch=8, summarise=lambda d: "")
        self.assertEqual(digest, "")
        self.assertEqual(len(messages), 21)

    def test_keep_of_zero_does_nothing(self):
        messages = self.conversation(10)
        self.assertEqual(compact_messages(messages, 0, 8, lambda d: "x"), "")
        self.assertEqual(len(messages), 21)

    def test_the_tail_never_starts_with_a_tool_result(self):
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u0"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "c"}]},
            {"role": "tool", "tool_call_id": "c", "content": "{}"},
            {"role": "assistant", "content": "a0"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "a2"},
        ]
        compact_messages(messages, keep=5, batch=1, summarise=lambda d: "x")
        self.assertEqual(messages[1]["role"], "user")


class MergeDigestTest(unittest.TestCase):
    def test_appends(self):
        self.assertEqual(merge_digest("old", "new"), "old new")

    def test_ignores_empty_parts(self):
        self.assertEqual(merge_digest("", "new"), "new")
        self.assertEqual(merge_digest("old", ""), "old")

    def test_caps_and_keeps_the_newest(self):
        merged = merge_digest("a" * 100, "b" * 100, max_chars=120)
        self.assertLessEqual(len(merged), 120)
        self.assertTrue(merged.endswith("b"))

    def test_cuts_at_a_sentence_boundary(self):
        merged = merge_digest("first sentence. " * 20, "last sentence.", max_chars=40)
        self.assertTrue(merged.endswith("sentence."))
        self.assertFalse(merged.startswith("irst"))


class FakeReadline:
    def __init__(self):
        self.prefill = ""

    def insert_text(self, text):
        self.prefill = text

    def set_startup_hook(self, hook):
        if hook is not None:
            hook()


class EditTranscriptTest(unittest.TestCase):
    def test_blank_enter_sends_the_transcript(self):
        self.assertEqual(edit_transcript("hello", input_fn=lambda prompt: ""), "hello")

    def test_typed_correction_replaces_the_transcript(self):
        self.assertEqual(
            edit_transcript("garbled", input_fn=lambda prompt: "fixed"), "fixed"
        )

    def test_cancel_discards_without_a_model_call(self):
        self.assertIsNone(edit_transcript("garbled", input_fn=lambda prompt: "/cancel"))

    def test_readline_prefills_an_editable_line_and_clears_the_hook(self):
        reader = FakeReadline()

        def editable(prompt):
            self.assertEqual(reader.prefill, "original")
            return "corrected"

        self.assertEqual(edit_transcript("original", reader=reader, input_fn=editable), "corrected")

    def test_piped_input_never_waits_for_an_editor(self):
        def should_not_run(prompt):
            raise AssertionError("piped sessions should auto-send")

        self.assertEqual(edit_transcript("hello", interactive=False, input_fn=should_not_run), "hello")


if __name__ == "__main__":
    unittest.main()
