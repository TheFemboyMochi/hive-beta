import tempfile
import unittest
from pathlib import Path

from jarvis.memory import MemoryError, MemoryStore, normalise_subject, query_terms


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "memory.db"
        self.store = MemoryStore(self.path, budget_tokens=400)

    def tearDown(self):
        self._tmp.cleanup()


class SchemaTest(StoreCase):
    def test_file_is_created(self):
        self.assertTrue(self.path.exists())

    def test_empty_store_has_no_context(self):
        self.assertEqual(self.store.context("anything"), "")

    def test_schema_survives_reopen(self):
        self.store.remember("user", "name", "Sam")
        again = MemoryStore(self.path)
        self.assertEqual(again.stats()["open_facts"], 1)


class FactTest(StoreCase):
    def test_remember_returns_the_fact(self):
        fact, closed = self.store.remember(
            "user", "likes", "moths", quote="I like moths"
        )
        self.assertEqual(fact.object, "moths")
        self.assertEqual(fact.predicate, "likes")
        self.assertEqual(closed, 0)
        self.assertEqual(fact.source_quote, "I like moths")

    def test_subject_is_normalised(self):
        fact, _ = self.store.remember("  User Name ", "name", "Sam")
        self.assertEqual(fact.subject, "user_name")
        self.assertEqual(normalise_subject("  "), "user")

    def test_same_fact_is_not_duplicated(self):
        first, _ = self.store.remember("user", "likes", "moths")
        second, closed = self.store.remember("user", "likes", "Moths")
        self.assertEqual(first.id, second.id)
        self.assertEqual(closed, 0)
        self.assertEqual(len(self.store.open_facts()), 1)

    def test_single_valued_fact_is_closed_by_a_correction(self):
        old, _ = self.store.remember("user", "name", "Mads")
        new, closed = self.store.remember("user", "name", "Sam")
        self.assertEqual(closed, 1)
        self.assertIsNotNone(self.store.by_id(old.id).valid_to)
        self.assertIsNone(self.store.by_id(new.id).valid_to)
        self.assertEqual([f.object for f in self.store.open_facts()], ["Sam"])

    def test_multi_valued_fact_keeps_both(self):
        self.store.remember("user", "likes", "moths")
        self.store.remember("user", "likes", "bunnies")
        objects = sorted(f.object for f in self.store.open_facts())
        self.assertEqual(objects, ["bunnies", "moths"])

    def test_unknown_predicate_is_rejected(self):
        with self.assertRaises(MemoryError):
            self.store.remember("user", "vibes_with", "moths")

    def test_empty_object_is_rejected(self):
        with self.assertRaises(MemoryError):
            self.store.remember("user", "likes", "   ")

    def test_confidence_is_clamped(self):
        fact, _ = self.store.remember("user", "is", "tired", confidence=4.2)
        self.assertEqual(fact.confidence, 1.0)

    def test_forget_closes_a_fact_but_keeps_the_row(self):
        fact, _ = self.store.remember("user", "likes", "moths")
        self.assertEqual(self.store.forget(subject="user", object="moths"), 1)
        self.assertEqual(self.store.open_facts(), [])
        self.assertIsNotNone(self.store.by_id(fact.id))

    def test_forget_without_a_match_returns_zero(self):
        self.assertEqual(self.store.forget(subject="ghost"), 0)

    def test_history_answers_a_before_question(self):
        old, _ = self.store.remember("user", "lives_in", "Leeds")
        self.store.remember("user", "lives_in", "Sheffield")
        self.assertEqual(self.store.by_id(old.id).valid_to is not None, True)


class SearchTest(StoreCase):
    def test_search_finds_the_word(self):
        self.store.remember("user", "likes", "moths")
        self.store.remember("user", "likes", "bunnies")
        hits = self.store.search("moths")
        self.assertEqual([f.object for f in hits], ["moths"])

    def test_search_ignores_stopwords(self):
        self.assertEqual(query_terms("what do I collect"), ["collect"])

    def test_search_is_empty_for_nothing(self):
        self.assertEqual(self.store.search("the and a"), [])

    def test_closed_facts_are_not_returned(self):
        self.store.remember("user", "likes", "moths")
        self.store.forget(subject="user", object="moths")
        self.assertEqual(self.store.search("moths"), [])

    def test_subject_filter(self):
        self.store.remember("user", "likes", "moths")
        self.store.remember("project:hive", "uses", "moths")
        hits = self.store.search("moths", subject="project:hive")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].subject, "project:hive")


class ContextTest(StoreCase):
    def test_context_block_names_the_source(self):
        self.store.remember("user", "name", "Sam", quote="call me Sam")
        block = self.store.context("who am I")
        self.assertIn("Facts you already know", block)
        self.assertIn("Sam", block)

    def test_pinned_fact_appears_without_a_query(self):
        self.store.remember("user", "timezone", "Europe/London")
        self.assertIn("Europe/London", self.store.context(""))

    def test_stopword_query_falls_back_to_recent_facts(self):
        self.store.remember("user", "likes", "moths")
        self.assertIn("moths", self.store.context("what do I like"))

    def test_budget_drops_the_sessions_before_the_facts(self):
        tight = MemoryStore(self.path, budget_tokens=40)
        tight.remember("user", "name", "Sam")
        tight.add_episode("s1", "Built personas and memory. " * 20)
        block = tight.context("Sam persona memory")
        self.assertIn("Sam", block)
        self.assertNotIn("Earlier sessions", block)


class EpisodeTest(StoreCase):
    def test_episode_round_trip(self):
        episode_id = self.store.add_episode(
            "s1", "Built personas and memory.", topics=("hive", "personas")
        )
        latest = self.store.recent_episodes(1)[0]
        self.assertEqual(latest.id, episode_id)
        self.assertEqual(latest.topics, ("hive", "personas"))

    def test_empty_summary_is_rejected(self):
        with self.assertRaises(MemoryError):
            self.store.add_episode("s1", "  ")

    def test_episode_search(self):
        self.store.add_episode("s1", "Built personas and memory.", topics=("hive",))
        found = self.store.search_episodes("personas")
        self.assertEqual(len(found), 1)

    def test_context_includes_sessions(self):
        self.store.add_episode("s1", "Built persona switching today.")
        self.assertIn("persona switching", self.store.context("persona"))


class ProposedTest(StoreCase):
    def test_proposed_is_stored_but_not_retrieved(self):
        fact, _ = self.store.remember(
            "person:maya", "is", "my cousin", status="proposed"
        )
        self.assertEqual(fact.status, "proposed")
        self.assertEqual(self.store.open_facts(), [])
        self.assertEqual(self.store.recent_facts(), [])
        self.assertEqual(self.store.search("cousin"), [])
        self.assertNotIn("cousin", self.store.context("cousin"))

    def test_proposed_never_supersedes_an_active_fact(self):
        self.store.remember("user", "name", "Sam")
        self.store.remember("user", "name", "Mads", status="proposed")
        self.assertEqual([f.object for f in self.store.open_facts()], ["Sam"])

    def test_proposals_are_listed_when_asked(self):
        self.store.remember("person:maya", "is", "my cousin", status="proposed")
        self.assertEqual(len(self.store.proposed_facts()), 1)

    def test_bad_status_is_rejected(self):
        with self.assertRaises(MemoryError):
            self.store.remember("user", "name", "Sam", status="maybe")

    def test_confirm_promotes_and_supersedes(self):
        self.store.remember("user", "name", "Mads")
        proposed, _ = self.store.remember("user", "name", "Sam", status="proposed")
        fact, closed = self.store.confirm(proposed.id)
        self.assertEqual(fact.status, "active")
        self.assertEqual(closed, 1)
        self.assertEqual([f.object for f in self.store.open_facts()], ["Sam"])

    def test_confirm_twice_is_refused(self):
        proposed, _ = self.store.remember("user", "likes", "moths", status="proposed")
        self.store.confirm(proposed.id)
        self.assertIsNone(self.store.confirm(proposed.id))

    def test_confirm_unknown_id_is_none(self):
        self.assertIsNone(self.store.confirm(999))

    def test_stats_count_proposals(self):
        self.store.remember("user", "likes", "moths", status="proposed")
        self.assertEqual(self.store.stats()["proposed_facts"], 1)

    def test_export_keeps_the_status(self):
        self.store.remember("user", "likes", "moths", status="proposed")
        out = self.store.export(Path(self._tmp.name) / "out.json")
        text = out.read_text(encoding="utf-8")
        self.assertIn('"status": "proposed"', text)


class RetentionTest(StoreCase):
    def test_old_episodes_are_purged(self):
        self.store.add_episode("old", "an old session", started_at="2020-01-01T00:00:00+00:00")
        self.store.add_episode("new", "a fresh session")
        self.assertEqual(self.store.purge_episodes(90), 1)
        self.assertEqual([e.summary for e in self.store.recent_episodes()], ["a fresh session"])

    def test_zero_days_keeps_everything(self):
        self.store.add_episode("old", "an old session", started_at="2020-01-01T00:00:00+00:00")
        self.assertEqual(self.store.purge_episodes(0), 0)

    def test_purged_episode_is_not_searchable(self):
        self.store.add_episode("old", "model trains", started_at="2020-01-01T00:00:00+00:00")
        self.store.purge_episodes(90)
        self.assertEqual(self.store.search_episodes("trains"), [])


class HousekeepingTest(StoreCase):
    def test_stats_counts_both_states(self):
        self.store.remember("user", "name", "Mads")
        self.store.remember("user", "name", "Sam")
        self.store.add_episode("s1", "a session")
        stats = self.store.stats()
        self.assertEqual(stats["open_facts"], 1)
        self.assertEqual(stats["closed_facts"], 1)
        self.assertEqual(stats["episodes"], 1)
        self.assertGreater(stats["bytes"], 0)

    def test_export_writes_json(self):
        self.store.remember("user", "name", "Sam")
        out = self.store.export(Path(self._tmp.name) / "out.json")
        self.assertTrue(out.exists())
        self.assertIn("Sam", out.read_text(encoding="utf-8"))

    def test_wipe_empties_everything(self):
        self.store.remember("user", "name", "Sam")
        self.store.add_episode("s1", "a session")
        self.store.wipe()
        self.assertEqual(self.store.open_facts(), [])
        self.assertEqual(self.store.recent_episodes(), [])


class JournalIndexTest(StoreCase):
    def test_one_line_is_indexed(self):
        self.assertTrue(self.store.add_journal("2026-12-02", "session", "built a mod"))
        self.assertEqual(self.store.journal_entries(), 1)
        self.assertEqual(self.store.journal_days(), 1)

    def test_the_same_line_is_not_indexed_twice(self):
        self.assertTrue(self.store.add_journal("2026-12-02", "session", "built a mod"))
        self.assertFalse(self.store.add_journal("2026-12-02", "session", "built a mod"))
        self.assertEqual(self.store.journal_entries(), 1)

    def test_empty_text_is_refused(self):
        self.assertFalse(self.store.add_journal("2026-12-02", "session", "   "))

    def test_search_finds_a_diary_line(self):
        self.store.add_journal("2026-12-02", "session", "We fixed the voice capture loop")
        hits = self.store.search_journal("voice capture")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["day"], "2026-12-02")

    def test_search_with_stopwords_only_is_empty(self):
        self.store.add_journal("2026-12-02", "session", "we did a thing")
        self.assertEqual(self.store.search_journal("what was that"), [])

    def test_recent_journal_prefers_the_last_week(self):
        self.store.add_journal("2020-01-01", "session", "ancient")
        self.store.add_journal("2999-01-01", "session", "futuristic")
        days = [entry["day"] for entry in self.store.recent_journal(limit=2)]
        self.assertEqual(days, ["2999-01-01"])

    def test_recent_journal_falls_back_to_the_newest(self):
        self.store.add_journal("2020-01-01", "session", "ancient")
        days = [entry["day"] for entry in self.store.recent_journal(limit=2)]
        self.assertEqual(days, ["2020-01-01"])

    def test_context_carries_the_diary(self):
        self.store.add_journal("2026-12-02", "session", "We talked about the moths")
        block = self.store.context("moths")
        self.assertIn("From the diary", block)
        self.assertIn("moths", block)

    def test_context_without_terms_shows_recent_diary(self):
        from datetime import datetime, timezone

        today = datetime.now(timezone.utc).date().isoformat()
        self.store.add_journal(today, "session", "a fresh session")
        block = self.store.context("what do I like")
        self.assertIn("From the diary", block)

    def test_stats_count_diary_lines(self):
        self.store.add_journal("2026-12-02", "session", "one")
        self.store.add_journal("2026-12-03", "fold", "two")
        stats = self.store.stats()
        self.assertEqual(stats["journal_entries"], 2)
        self.assertEqual(stats["journal_days"], 2)

    def test_export_includes_the_diary(self):
        self.store.add_journal("2026-12-02", "session", "exported line")
        out = self.store.export(Path(self._tmp.name) / "out.json")
        text = out.read_text(encoding="utf-8")
        self.assertIn('"journal"', text)
        self.assertIn("exported line", text)

    def test_wipe_clears_the_diary_index(self):
        self.store.add_journal("2026-12-02", "session", "gone")
        self.store.wipe()
        self.assertEqual(self.store.journal_entries(), 0)
        self.assertEqual(self.store.search_journal("gone"), [])


if __name__ == "__main__":
    unittest.main()
