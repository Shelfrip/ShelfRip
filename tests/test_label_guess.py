"""
test_label_guess.py - the box-art guess from a disc label, shown on the drive card before ripping.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs  # noqa: E402

discs.setup_env({"tmdb_api_key": ""})
import app  # noqa: E402


class LabelGuess(unittest.TestCase):
    class Fake:
        def __init__(self, movies=(), shows=()):
            self.movies, self.shows, self.asked = list(movies), list(shows), []

        def search(self, kind, query):
            self.asked.append((kind, query))
            return self.movies if kind == "movie" else self.shows

    def test_tv_label_with_season(self):
        t = self.Fake(shows=[{"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}])
        g = app.label_guess("GAME_OF_THRONES_S2_D1", t)
        self.assertEqual((g["kind"], g["tmdb_id"], g["season"]), ("tv", "1399", 2))
        self.assertEqual(t.asked[0], ("tv", "Game Of Thrones"))

    def test_movie_year_picks_that_release(self):
        t = self.Fake(movies=[{"id": 620, "title": "Ghostbusters", "release_date": "1984-06-08"},
                              {"id": 43074, "title": "Ghostbusters", "release_date": "2016-07-14"}])
        g = app.label_guess("GHOSTBUSTERS_2016", t)
        self.assertEqual((g["kind"], g["tmdb_id"], g["year"]), ("movie", "43074", "2016"))

    def test_no_guess_without_a_name_or_tmdb(self):
        self.assertIsNone(app.label_guess("DISC_1", self.Fake(movies=[{"id": 1, "title": "x"}])))
        self.assertIsNone(app.label_guess("MATRIX", None))

    def test_episode_scan_revises_movie_guess(self):
        from unittest.mock import patch
        t = self.Fake(movies=[{"id": 1, "title": "The Last: Naruto the Movie"}],
                      shows=[{"id": 46260, "name": "Naruto"}])
        r = object.__new__(app.Ripper)
        r.match = {"/dev/sr0": {"label": "Naruto_D1", **app.label_guess("Naruto_D1", t)}}
        titles = [{"duration_seconds": n} for n in [1435,1437,1440,1437,1438]]
        with patch.object(app.review, "TMDB", t):
            r.refine_guess("/dev/sr0", "Naruto_D1", titles)
        self.assertEqual(r.match["/dev/sr0"]["kind"], "tv")
        self.assertTrue(r.match["/dev/sr0"]["provisional"])
        self.assertIn("5 similar titles", r.match["/dev/sr0"]["how"])

    def test_confirmed_match_beats_runtime_guess(self):
        from unittest.mock import patch
        r = object.__new__(app.Ripper)
        r.match = {"/dev/sr0": {"label": "DISC", "kind":"movie", "tmdb_id":"1"}}
        with patch.object(app, "label_guess") as guess:
            r.refine_guess("/dev/sr0", "DISC", [{"duration_seconds":1440}] * 5)
        guess.assert_not_called()

    def test_runtime_evidence_excludes_features_duplicates_and_play_all(self):
        from identify import episode_evidence
        eps = [{"duration_seconds":n} for n in (1435,1437,1440,1437,1438)]
        self.assertTrue(episode_evidence(eps))
        self.assertFalse(episode_evidence(eps + [{"duration_seconds":7200}]))
        self.assertFalse(episode_evidence([{"duration_seconds":300}] * 8))
        self.assertFalse(episode_evidence(eps[:2]))
        duplicates = [eps[0]] + [{**t, "skipped_duplicate_of":0} for t in eps[1:]]
        self.assertFalse(episode_evidence(duplicates))
        self.assertTrue(episode_evidence(eps + [{"duration_seconds":7200, "skip_kind":"play_all"}]))
        self.assertFalse(episode_evidence([{"duration_seconds":n*60} for n in (16,26,40,60)]))


if __name__ == "__main__":
    unittest.main()
