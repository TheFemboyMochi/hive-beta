import io
import time
import unittest

from jarvis.ui import Busy, Pending, Typewriter, animate


class FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


def render(raw: str) -> list[str]:
    """Resolve backspaces and carriage returns the way a terminal would."""
    lines = [""]
    column = 0
    for char in raw:
        if char == "\n":
            lines = [line.strip() for line in lines]
            lines.append("")
            column = 0
        elif char == "\r":
            column = 0
        elif char == "\b":
            column = max(0, column - 1)
        else:
            line = lines[-1]
            if column < len(line):
                lines[-1] = line[:column] + char + line[column + 1 :]
            else:
                lines[-1] = line + char
            column += 1
    return [line.strip() for line in lines if line.strip()]


class TypewriterTest(unittest.TestCase):
    def test_plain_stream_is_instant_and_complete(self):
        buf = io.StringIO()
        started = time.perf_counter()
        Typewriter(cps=50, stream=buf).write("a" * 300)
        self.assertEqual(buf.getvalue(), "a" * 300 + "\n")
        self.assertLess(time.perf_counter() - started, 0.5)

    def test_tty_keeps_every_character(self):
        buf = FakeTty()
        Typewriter(cps=4000, stream=buf).write("hive> fine.")
        self.assertEqual(render(buf.getvalue()), ["hive> fine."])

    def test_tty_shows_the_dots_animation(self):
        # Slow enough that the dots have time to cycle while letters appear.
        buf = FakeTty()
        Typewriter(cps=8, stream=buf).write("hi.")
        self.assertIn("...", buf.getvalue())
        self.assertIn("\b\b\b", buf.getvalue())

    def test_dots_never_touch_a_prefix(self):
        buf = FakeTty()
        buf.write("hive> ")
        Typewriter(cps=4000, stream=buf).write("ok")
        self.assertEqual(render(buf.getvalue()), ["hive> ok"])

    def test_disabled_is_instant(self):
        buf = FakeTty()
        Typewriter(cps=1, enabled=False, stream=buf).write("x" * 200)
        self.assertEqual(buf.getvalue(), "x" * 200 + "\n")

    def test_zero_cps_falls_back_to_plain(self):
        buf = FakeTty()
        Typewriter(cps=0, stream=buf).write("hello")
        self.assertEqual(buf.getvalue(), "hello\n")

    def test_animate_detects_terminal(self):
        self.assertFalse(animate(io.StringIO()))
        self.assertTrue(animate(FakeTty()))


class BusyTest(unittest.TestCase):
    def test_silent_without_terminal(self):
        buf = io.StringIO()
        with Busy(stream=buf):
            pass
        self.assertEqual(buf.getvalue(), "")

    def test_clears_line_on_terminal(self):
        buf = FakeTty()
        with Busy(label="thinking", stream=buf):
            time.sleep(0.05)
        self.assertIn("thinking", buf.getvalue())
        self.assertTrue(buf.getvalue().endswith("\r"))


class PendingTest(unittest.TestCase):
    def test_no_terminal_nothing_happens(self):
        buf = io.StringIO()
        pending = Pending("hive> ", stream=buf).start()
        self.assertFalse(pending.release())
        self.assertEqual(buf.getvalue(), "")

    def test_dots_sit_on_the_reply_line(self):
        buf = FakeTty()
        pending = Pending("hive> ", stream=buf).start()
        time.sleep(0.15)
        raw = buf.getvalue()
        self.assertIn("\rhive> ", raw)

        self.assertTrue(pending.release())
        self.assertFalse(pending.active)
        self.assertTrue(buf.getvalue().endswith("\rhive> "))

    def test_reply_types_over_the_dots(self):
        buf = FakeTty()
        pending = Pending("hive> ", stream=buf).start()
        time.sleep(0.15)
        self.assertTrue(pending.release())
        Typewriter(cps=4000, stream=buf).write("hello.")
        self.assertEqual(render(buf.getvalue()), ["hive> hello."])

    def test_clear_wipes_the_line_for_an_error(self):
        buf = FakeTty()
        pending = Pending("hive> ", stream=buf).start()
        time.sleep(0.15)
        pending.clear()
        self.assertEqual(render(buf.getvalue()), [])

    def test_release_twice_is_harmless(self):
        buf = FakeTty()
        pending = Pending("hive> ", stream=buf).start()
        time.sleep(0.15)
        self.assertTrue(pending.release())
        self.assertFalse(pending.release())


if __name__ == "__main__":
    unittest.main()
