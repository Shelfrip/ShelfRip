"""applog.warn: problems Shelfrip carries on through are logged, never swallowed silently."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import applog


class Warn(unittest.TestCase):
    def setUp(self):
        self.lines = []
        self.old_sink = applog.SINK
        applog.SINK = self.lines.append
        applog._SEEN.clear()

    def tearDown(self):
        applog.SINK = self.old_sink

    def test_names_function_problem_and_values(self):
        applog.warn("ripper.loop", "could not remove lock files", path="E:/x", error=OSError("busy"))
        self.assertEqual(self.lines, ["Warning in ripper.loop: could not remove lock files (path=E:/x, error=OSError: busy)"])

    def test_once_writes_a_repeating_warning_one_time(self):
        for _ in range(3):
            applog.warn("progress.poster", "TMDB offline", once=True)
        self.assertEqual(len(self.lines), 1)

    def test_a_failing_log_writer_never_raises(self):
        def broken(line):
            raise OSError("disk full")
        applog.SINK = broken
        applog.warn("x.y", "still fine")  # Must not raise.

    def test_long_values_are_cut(self):
        applog.warn("x.y", "long", value="a" * 1000)
        self.assertLess(len(self.lines[0]), 400)


if __name__ == "__main__":
    unittest.main()
