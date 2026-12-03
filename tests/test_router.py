import unittest

from jarvis.config import ModelsConfig, RouterConfig
from jarvis.router import Router, _extract_json
from jarvis.tools import build_registry


def make_router(mode="heuristic", subagent="", coder=""):
    models = ModelsConfig(
        reasoner="reasoner-m", router="router-m", coder=coder, subagent=subagent
    )
    cfg = RouterConfig(enabled=True, mode=mode)
    return Router(cfg, models, brain=None)  # type: ignore[arg-type]


class HeuristicTest(unittest.TestCase):
    def test_stop(self):
        route = make_router().route("stop")
        self.assertEqual(route.intent, "stop")
        self.assertEqual(route.source, "heuristic")

    def test_question(self):
        route = make_router().route("what time is it?")
        self.assertEqual(route.intent, "answer")
        self.assertEqual(route.model, "reasoner-m")

    def test_act(self):
        route = make_router().route("add milk to my notes")
        self.assertEqual(route.intent, "act")

    def test_complex_uses_subagent(self):
        route = make_router(subagent="strong-m").route("research local stt and compare it")
        self.assertEqual(route.complexity, "complex")
        self.assertEqual(route.model, "strong-m")

    def test_complex_without_subagent_falls_back(self):
        route = make_router().route("research local stt and compare it")
        self.assertEqual(route.model, "reasoner-m")

    def test_code_uses_coder(self):
        route = make_router(coder="coder-m").route("can you write a Python script?")
        self.assertEqual(route.model, "coder-m")

    def test_code_beats_complex_subagent(self):
        # Kimi writes the code; Claude is held back for complex non-code turns.
        route = make_router(subagent="claude-m", coder="coder-m").route(
            "research and refactor this plugin code"
        )
        self.assertEqual(route.complexity, "complex")
        self.assertEqual(route.model, "coder-m")

    def test_non_code_complex_still_uses_subagent(self):
        route = make_router(subagent="claude-m", coder="coder-m").route(
            "research local weather data and compare it"
        )
        self.assertEqual(route.model, "claude-m")

    def test_disabled_is_fallback(self):
        models = ModelsConfig(reasoner="reasoner-m", router="router-m")
        router = Router(RouterConfig(enabled=False), models, brain=None)  # type: ignore[arg-type]
        route = router.route("anything at all")
        self.assertEqual(route.source, "fallback")
        self.assertEqual(route.model, "reasoner-m")


class JsonExtractTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(_extract_json('{"intent":"act"}'), {"intent": "act"})

    def test_fenced(self):
        raw = '```json\n{"intent":"stop","complexity":"simple"}\n```'
        self.assertEqual(_extract_json(raw)["intent"], "stop")

    def test_garbage(self):
        self.assertIsNone(_extract_json("no json here"))


class RegistryWiringTest(unittest.TestCase):
    def test_clock_registered(self):
        names = {spec["function"]["name"] for spec in build_registry().tool_specs()}
        self.assertIn("clock.now", names)


if __name__ == "__main__":
    unittest.main()
