import tempfile
import unittest
from pathlib import Path

from jarvis.memory import MemoryStore
from jarvis.permissions import Guard
from jarvis.tools import build_registry


class ToolCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self._tmp.name) / "memory.db")
        self.guard = Guard(ask=lambda *a: "y", interactive=True)
        self.registry = build_registry(guard=self.guard, store=self.store)

    def tearDown(self):
        self._tmp.cleanup()


class RegistryTest(ToolCase):
    def test_memory_skills_are_registered(self):
        names = {spec["function"]["name"] for spec in self.registry.tool_specs()}
        self.assertIn("memory.remember", names)
        self.assertIn("memory.recall", names)
        self.assertIn("memory.forget", names)

    def test_no_store_means_no_memory_skills(self):
        names = {spec["function"]["name"] for spec in build_registry().tool_specs()}
        self.assertNotIn("memory.remember", names)


class RememberTest(ToolCase):
    def test_write_goes_through_the_gate(self):
        result = self.registry.dispatch(
            "memory.remember",
            {"subject": "user", "predicate": "likes", "object": "moths", "quote": "I like moths"},
        )
        self.assertTrue(result.ok)
        self.assertIn("moths", result.summary)
        self.assertEqual(len(self.store.open_facts()), 1)

    def test_denied_write_stores_nothing(self):
        strict = build_registry(
            guard=Guard(ask=lambda *a: "no", interactive=True), store=self.store
        )
        result = strict.dispatch(
            "memory.remember", {"subject": "user", "predicate": "likes", "object": "moths"}
        )
        self.assertFalse(result.ok)
        self.assertEqual(self.store.open_facts(), [])

    def test_bad_predicate_reports_an_error(self):
        result = self.registry.dispatch(
            "memory.remember", {"subject": "user", "predicate": "vibes", "object": "x"}
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.error["code"], "bad_fact")

    def test_correction_is_summarised(self):
        self.registry.dispatch(
            "memory.remember", {"subject": "user", "predicate": "name", "object": "Mads"}
        )
        result = self.registry.dispatch(
            "memory.remember", {"subject": "user", "predicate": "name", "object": "Sam"}
        )
        self.assertIn("replaced 1 older value", result.summary)


class RecallTest(ToolCase):
    def test_recall_needs_no_approval(self):
        self.store.remember("user", "likes", "moths")
        asked = []
        registry = build_registry(
            guard=Guard(ask=lambda *a: asked.append(1) or "no", interactive=True),
            store=self.store,
        )
        result = registry.dispatch("memory.recall", {"query": "moths"})
        self.assertTrue(result.ok)
        self.assertIn("moths", result.summary)
        self.assertEqual(asked, [])

    def test_recall_empty_is_honest(self):
        result = self.registry.dispatch("memory.recall", {"query": "dragons"})
        self.assertIn("Nothing stored", result.summary)

    def test_recall_without_a_query_lists_facts(self):
        self.store.remember("user", "likes", "moths")
        result = self.registry.dispatch("memory.recall", {})
        self.assertIn("moths", result.summary)


class ConfirmToolTest(ToolCase):
    def test_confirm_promotes_a_proposal(self):
        fact, _ = self.store.remember("user", "likes", "moths", status="proposed")
        result = self.registry.dispatch("memory.confirm", {"id": fact.id})
        self.assertTrue(result.ok)
        self.assertIn("Confirmed", result.summary)
        self.assertEqual(len(self.store.open_facts()), 1)

    def test_confirm_unknown_id_is_an_error(self):
        result = self.registry.dispatch("memory.confirm", {"id": 12345})
        self.assertFalse(result.ok)
        self.assertEqual(result.error["code"], "no_such_fact")

    def test_confirm_is_gated(self):
        fact, _ = self.store.remember("user", "likes", "moths", status="proposed")
        strict = build_registry(
            guard=Guard(ask=lambda *a: "no", interactive=True), store=self.store
        )
        self.assertFalse(strict.dispatch("memory.confirm", {"id": fact.id}).ok)
        self.assertEqual(self.store.open_facts(), [])

    def test_proposed_remember_says_it_is_not_stored(self):
        result = self.registry.dispatch(
            "memory.remember",
            {"subject": "person:maya", "predicate": "is", "object": "cousin", "status": "proposed"},
        )
        self.assertIn("Proposed, not stored yet", result.summary)
        self.assertEqual(self.store.open_facts(), [])

    def test_recall_mentions_waiting_proposals(self):
        self.store.remember("user", "likes", "moths", status="proposed")
        result = self.registry.dispatch("memory.recall", {})
        self.assertIn("waiting on a yes", result.summary)


class ForgetTest(ToolCase):
    def test_forget_is_gated_and_closes_the_fact(self):
        self.store.remember("user", "likes", "moths")
        result = self.registry.dispatch("memory.forget", {"subject": "user", "object": "moths"})
        self.assertTrue(result.ok)
        self.assertEqual(self.store.open_facts(), [])

    def test_forget_without_a_match_says_so(self):
        result = self.registry.dispatch("memory.forget", {"subject": "ghost"})
        self.assertIn("No matching fact", result.summary)


if __name__ == "__main__":
    unittest.main()
