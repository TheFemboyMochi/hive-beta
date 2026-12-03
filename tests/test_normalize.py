import unittest

from jarvis.normalize import Normalizer, _one_edit, clean_reply, split_tool_markup


class EditDistanceTest(unittest.TestCase):
    def test_substitution(self):
        self.assertTrue(_one_edit("teh", "the"))

    def test_insert(self):
        self.assertTrue(_one_edit("dont", "don't"))

    def test_far(self):
        self.assertFalse(_one_edit("teh", "elephant"))


class NormalizerTest(unittest.TestCase):
    def setUp(self):
        self.n = Normalizer()

    def test_lowercase_typo_is_fixed(self):
        result = self.n.normalize("i wnat to know teh time")
        self.assertIn("want", result.text)
        self.assertIn("the", result.text.split())
        self.assertTrue(result.changed)

    def test_capitalized_names_untouched(self):
        result = self.n.normalize("Who is Quorra?")
        self.assertIn("Quorra", result.text)

    def test_protected_term_untouched(self):
        self.n.add_term("quorra")
        result = self.n.normalize("tell me about quorra")
        self.assertIn("quorra", result.text)

    def test_unlisted_lowfreq_name_survives(self):
        # "verona" is rare enough that the fuzzy guard refuses the swap.
        result = self.n.normalize("who is quorra")
        self.assertIn("quorra", result.text)

    def test_url_untouched(self):
        url = "https://example.com/some/typoo/path"
        result = self.n.normalize(f"read {url} please")
        self.assertIn(url, result.text)

    def test_code_shaped_words_untouched(self):
        for text in [
            "calc.py has a bug",
            "edit config.toml please",
            "look in src/calc/thing",
            "run it with --verbos flag",
            "the calc_total function",
            "call `calc` twice",
        ]:
            result = self.n.normalize(text)
            self.assertEqual(result.text, text, result.corrections)

    def test_clean_text_unchanged(self):
        result = self.n.normalize("what time is it?")
        self.assertFalse(result.changed)


class CleanReplyTest(unittest.TestCase):
    def test_em_dash_becomes_a_comma(self):
        self.assertEqual(clean_reply("one thing, and this - also"), "one thing, and this - also")
        self.assertEqual(clean_reply("one thing \u2014 and this"), "one thing, and this")

    def test_en_dash_range_becomes_plain_hyphen(self):
        self.assertEqual(clean_reply("10\u201320 degrees"), "10-20 degrees")

    def test_leading_dash_is_not_a_lonely_comma(self):
        self.assertEqual(clean_reply("\u2014 hello"), "hello")

    def test_plain_text_is_untouched(self):
        self.assertEqual(clean_reply("already clean, honest."), "already clean, honest.")

    def test_leaked_tool_markup_never_reaches_the_reply(self):
        leaked = (
            "on it\n<| DSML | calls>\n"
            '<| DSML | invoke name="file.list">\n'
            '<| DSML | parameter name="path" string="true">/tmp</| DSML | parameter>\n'
            "</| DSML | invoke>\n</| DSML | calls>\n"
        )
        self.assertEqual(clean_reply(leaked), "on it")


class ToolMarkupTest(unittest.TestCase):
    def test_a_leaked_call_is_recovered(self):
        text = (
            "<| DSML | calls>\n"
            '<| DSML | invoke name="persona.switch">\n'
            '<| DSML | parameter name="name" string="true">muse</| DSML | parameter>\n'
            "</| DSML | invoke>\n</| DSML | calls>"
        )
        clean, calls = split_tool_markup(text)
        self.assertEqual(clean, "")
        self.assertEqual(calls, [{"name": "persona.switch", "args": {"name": "muse"}}])

    def test_a_non_string_argument_is_decoded(self):
        text = (
            '<| DSML | invoke name="file.read">'
            '<| DSML | parameter name="limit" string="false">20</| DSML | parameter>'
            "</| DSML | invoke>"
        )
        _, calls = split_tool_markup(text)
        self.assertEqual(calls[0]["args"], {"limit": 20})

    def test_fullwidth_pipes_still_count_as_markup(self):
        # Seen from the real provider: U+FF5C instead of ASCII pipes. Identical
        # on screen, zero matches for an ASCII-only pattern.
        text = (
            "<\uff5c DSML \uff5c calls>\n"
            '<\uff5c DSML \uff5c invoke name="file.read">\n'
            '<\uff5c DSML \uff5c parameter name="path" string="true">/tmp/a.py</\uff5c DSML \uff5c parameter>\n'
            "</\uff5c DSML \uff5c invoke>\n</\uff5c DSML \uff5c calls>"
        )
        clean, calls = split_tool_markup(text)
        self.assertEqual(clean, "")
        self.assertEqual(calls, [{"name": "file.read", "args": {"path": "/tmp/a.py"}}])
        self.assertEqual(clean_reply(text), "")

    def test_text_without_markup_is_left_alone(self):
        self.assertEqual(split_tool_markup("just words"), ("just words", []))


if __name__ == "__main__":
    unittest.main()
