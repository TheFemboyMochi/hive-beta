import tempfile
import unittest
from pathlib import Path

from jarvis.brain import ChatResult
from jarvis.loop import run_turn
from jarvis.personas import PersonaError, PersonaHub, choose, load_personas
from jarvis.tools import build_registry


def write_persona(directory: Path, key: str, name: str, short: str, body: str, **extra):
    lines = [f'name = "{name}"', f'short = "{short}"', f'prompt = "{key}.md"']
    for field, value in extra.items():
        if isinstance(value, list):
            rendered = ", ".join(f'"{item}"' for item in value)
            lines.append(f"{field} = [{rendered}]")
        else:
            lines.append(f'{field} = "{value}"')
    (directory / f"{key}.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (directory / f"{key}.md").write_text(body, encoding="utf-8")


class TempPersonas(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        write_persona(
            self.dir, "hive", "H.I.V.E.", "hive", "You are {{NAME}} for {{USER}}.", description="neutral"
        )
        write_persona(
            self.dir,
            "muse",
            "Muse",
            "muse",
            "You are {{NAME}}, unfiltered.",
            description="personal",
            aliases=["muse"],
        )
        write_persona(self.dir, "vex", "Vex", "vex", "You are {{NAME}}, precise.", description="work")

    def tearDown(self):
        self._tmp.cleanup()

    def hub(self) -> PersonaHub:
        return PersonaHub(self.dir, "H.I.V.E.", "Sam", "hive")


class LoadTest(TempPersonas):
    def test_loads_every_file(self):
        personas = load_personas(self.dir)
        self.assertEqual(set(personas), {"hive", "muse", "vex"})

    def test_missing_prompt_is_an_error(self):
        (self.dir / "broken.toml").write_text('name = "Broken"\nprompt = "nope.md"\n', encoding="utf-8")
        with self.assertRaises(PersonaError):
            load_personas(self.dir)

    def test_empty_directory_falls_back_to_one_persona(self):
        with tempfile.TemporaryDirectory() as empty:
            personas = load_personas(Path(empty))
        self.assertIn("hive", personas)

    def test_placeholders_render(self):
        hub = self.hub()
        self.assertIn("H.I.V.E. for Sam", hub.system_prompt())


class LookupTest(TempPersonas):
    def test_alias_and_case(self):
        hub = self.hub()
        self.assertEqual(hub.get("MUSE").key, "muse")
        self.assertEqual(hub.get("@vex").key, "vex")
        self.assertEqual(hub.get("nobody"), None)

    def test_default_persona(self):
        self.assertEqual(self.hub().current.key, "hive")

    def test_unknown_default_uses_first(self):
        hub = PersonaHub(self.dir, "H.I.V.E.", "Sam", "ghost")
        self.assertEqual(hub.current.key, "hive")


class DetectTest(TempPersonas):
    def test_at_sign_switches_and_keeps_the_rest(self):
        persona, rest = self.hub().detect("@muse tell me a secret")
        self.assertEqual(persona.key, "muse")
        self.assertEqual(rest, "tell me a secret")

    def test_greeting_switches(self):
        persona, rest = self.hub().detect("hey Vex, plan my week")
        self.assertEqual(persona.key, "vex")
        self.assertEqual(rest, "plan my week")

    def test_handoff_phrase_switches(self):
        persona, rest = self.hub().detect("switch to muse")
        self.assertEqual(persona.key, "muse")
        self.assertEqual(rest, "")

    def test_plain_words_never_switch(self):
        persona, rest = self.hub().detect("muse art is nice")
        self.assertIsNone(persona)
        self.assertEqual(rest, "muse art is nice")

    def test_unknown_name_is_not_a_switch(self):
        persona, rest = self.hub().detect("@ghost hello")
        self.assertIsNone(persona)
        self.assertEqual(rest, "@ghost hello")

    def test_filler_address_switches(self):
        persona, rest = self.hub().detect("anyways Hive, get the notes")
        self.assertEqual(persona.key, "hive")
        self.assertEqual(rest, "get the notes")

    def test_back_to_switches_without_punctuation(self):
        persona, rest = self.hub().detect("back to Vex")
        self.assertEqual(persona.key, "vex")
        self.assertEqual(rest, "")

    def test_comma_address_switches(self):
        persona, rest = self.hub().detect("Muse, read this")
        self.assertEqual(persona.key, "muse")
        self.assertEqual(rest, "read this")

    def test_ok_so_address_switches(self):
        persona, rest = self.hub().detect("ok so Vex, what is next")
        self.assertEqual(persona.key, "vex")
        self.assertEqual(rest, "what is next")

    def test_filler_before_a_statement_does_not_switch(self):
        persona, rest = self.hub().detect("so Hive is the app")
        self.assertIsNone(persona)
        self.assertEqual(rest, "so Hive is the app")


class SwitchTest(TempPersonas):
    def test_use_changes_the_voice(self):
        hub = self.hub()
        self.assertEqual(hub.use("vex").key, "vex")
        self.assertIn("precise", hub.system_prompt())

    def test_request_is_queued_not_applied(self):
        hub = self.hub()
        self.assertEqual(hub.request("muse").key, "muse")
        self.assertEqual(hub.current.key, "hive")
        self.assertEqual(hub.take_pending().key, "muse")
        self.assertEqual(hub.current.key, "muse")
        self.assertIsNone(hub.take_pending())

    def test_requesting_the_current_persona_does_nothing(self):
        hub = self.hub()
        self.assertIsNone(hub.request("hive"))
        self.assertIsNone(hub.pending)

    def test_handoff_hint_lists_the_others(self):
        prompt = self.hub().system_prompt()
        self.assertIn("persona.switch", prompt)
        self.assertIn("muse", prompt)
        self.assertIn("vex", prompt)


class SwitchSkillTest(TempPersonas):
    def test_registry_without_hub_has_no_switch(self):
        names = {spec["function"]["name"] for spec in build_registry().tool_specs()}
        self.assertNotIn("persona.switch", names)

    def test_registry_with_hub_exposes_switch(self):
        names = {spec["function"]["name"] for spec in build_registry(self.hub()).tool_specs()}
        self.assertIn("persona.switch", names)

    def test_dispatch_queues_the_handoff(self):
        hub = self.hub()
        result = build_registry(hub).dispatch("persona.switch", {"name": "muse"})
        self.assertTrue(result.ok)
        self.assertEqual(hub.pending, "muse")

    def test_unknown_persona_is_rejected(self):
        hub = self.hub()
        result = build_registry(hub).dispatch("persona.switch", {"name": "ghost"})
        self.assertFalse(result.ok)
        self.assertIsNone(hub.pending)


class RecordedBrain:
    def __init__(self, script):
        self.script = list(script)
        self.seen: list[list[dict]] = []

    def chat(self, messages, tools=None, model=None, **kwargs):
        self.seen.append([dict(m) for m in messages])
        return ChatResult(message=self.script.pop(0), elapsed_ms=1)


class MidTurnSwitchTest(unittest.TestCase):
    def test_system_prompt_is_replaced_before_the_next_round(self):
        def tool_call(name, arguments):
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": name, "arguments": arguments},
                    }
                ],
            }

        brain = RecordedBrain(
            [tool_call("clock.now", "{}"), {"role": "assistant", "content": "done"}]
        )
        messages = [{"role": "system", "content": "old"}, {"role": "user", "content": "hi"}]
        prompts = iter(["new prompt"])

        def on_switch():
            return next(prompts, None)

        outcome = run_turn(
            brain, build_registry(), messages, max_rounds=2, model="m", on_switch=on_switch
        )
        self.assertEqual(outcome.reply, "done")
        self.assertEqual(brain.seen[0][0]["content"], "old")
        self.assertEqual(brain.seen[1][0]["content"], "new prompt")
        self.assertEqual(messages[0]["content"], "new prompt")

    def test_no_switch_leaves_the_prompt_alone(self):
        brain = RecordedBrain(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": "c", "type": "function", "function": {"name": "clock.now", "arguments": "{}"}}
                    ],
                },
                {"role": "assistant", "content": "ok"},
            ]
        )
        messages = [{"role": "system", "content": "keep"}, {"role": "user", "content": "hi"}]
        run_turn(brain, build_registry(), messages, max_rounds=2, model="m", on_switch=lambda: None)
        self.assertEqual(messages[0]["content"], "keep")


if __name__ == "__main__":
    unittest.main()


class ChooseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        write_persona(
            self.dir, "hive", "H.I.V.E.", "hive", "You are {{NAME}}.", description="neutral helper"
        )
        write_persona(
            self.dir, "muse", "Muse", "muse", "You are {{NAME}}.", description="playful and personal"
        )
        self.people = load_personas(self.dir)
        self.current = self.people["hive"]

    def tearDown(self):
        self._tmp.cleanup()

    def test_the_model_can_pick_a_voice(self):
        brain = RecordedBrain([{"role": "assistant", "content": "muse"}])
        picked = choose(brain, "m", self.people, "i missed you, be filthy with me", self.current)
        self.assertEqual(picked, "muse")
        system = brain.seen[0][0]["content"]
        self.assertIn("muse", system)
        self.assertIn("playful and personal", system)

    def test_keep_returns_none(self):
        brain = RecordedBrain([{"role": "assistant", "content": "keep"}])
        self.assertIsNone(choose(brain, "m", self.people, "what time is it", self.current))

    def test_an_unknown_answer_returns_none(self):
        brain = RecordedBrain([{"role": "assistant", "content": "banana"}])
        self.assertIsNone(choose(brain, "m", self.people, "hello there friend", self.current))

    def test_a_broken_model_returns_none(self):
        class Broken:
            def chat(self, *args, **kwargs):
                raise RuntimeError("402")

        self.assertIsNone(choose(Broken(), "m", self.people, "hello there friend", self.current))

    def test_recent_context_is_included(self):
        brain = RecordedBrain([{"role": "assistant", "content": "muse"}])
        history = [
            {"role": "user", "content": "earlier question"},
            {"role": "assistant", "content": "earlier answer"},
        ]
        choose(brain, "m", self.people, "and now this", self.current, history)
        user = brain.seen[0][1]["content"]
        self.assertIn("earlier question", user)
        self.assertIn("and now this", user)
