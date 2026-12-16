"""
test_labels.py - what Shelfrip reads from a disc label, and where a TV disc's episodes start
when nothing earlier of the set is filed. From wrong answers in the shared disc database
(2026-11-25): "Season Two" read as no season, "S1D1" not split, "DE" searched for, an episode
range ("27_32") ignored, and disc 4 of a season numbered from e01.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs  # noqa: E402

TMP = discs.setup_env({"tmdb_api_key": "", "use_tvmaze": False})
(TMP / "lib").mkdir()
import identify  # noqa: E402


class Labels(unittest.TestCase):
    def test_labels(self):
        cases = {
            "Landman : Season Two Disc 1": (2, 1, None),
            "The Madison : Season One Disc 2": (1, 2, None),
            "KNIGHT_RIDER_S1D1": (1, 1, None),
            "SAILOR MOON CRYSTAL 27_32": (None, None, (27, 32)),
            "TRANSFORMERS_G1_S2_D7": (2, 7, None),
            "PEACEMAKER_SEASON_1_DISC_2": (1, 2, None),
            "FOOD_WARS_1_2": (None, None, None),        # more likely season 1 disc 2 than episodes 1-2
        }
        for label, (season, disc, eps) in cases.items():
            got = identify.parse_label(label)
            self.assertEqual((got["season"], got["disc"], got.get("episodes")), (season, disc, eps), label)

    def test_queries(self):
        self.assertEqual(identify.parse_label("KNIGHT_RIDER_S1D1")["query"], "Knight Rider")
        self.assertEqual(identify.parse_label("BEAUTY_AND_THE_BEAST_DE")["query"], "Beauty And The Beast")
        self.assertEqual(identify.parse_label("SAILOR MOON CRYSTAL 27_32")["query"], "Sailor Moon Crystal")
        self.assertEqual(identify.parse_label("DAS SCHWEIGEN DER LAEMMER")["query"], "Das Schweigen Der Laemmer")
        self.assertEqual(identify.parse_label("28_YEARS_LATER")["query"], "28 Years Later")

    def test_range_or_season_is_tv(self):
        self.assertTrue(identify.looks_like_tv([], identify.parse_label("SAILOR MOON CRYSTAL 27_32"), None))
        self.assertTrue(identify.looks_like_tv([], identify.parse_label("KNIGHT_RIDER_S1D1"), None))


class FakeTMDB:
    """A show with seasons of 14, 12 and 13 episodes, 45 minutes each."""
    SEASONS = {1: 14, 2: 12, 3: 13}

    def search(self, kind, q):
        return [{"id": 1, "name": "Show", "first_air_date": "2014-01-01"}]

    def tv(self, tid):
        return {"id": 1, "name": "Show", "first_air_date": "2014-01-01",
                "seasons": [{"season_number": 0, "episode_count": 3}] +
                           [{"season_number": n, "episode_count": c} for n, c in self.SEASONS.items()]}

    def season(self, tid, n):
        return {"episodes": [{"episode_number": e, "name": f"S{n} Ep {e}", "runtime": 45}
                             for e in range(1, self.SEASONS.get(n, 0) + 1)]}


def episodes(label, n=5, minutes=45, **label_overrides):
    titles = [{"title_id": i, "output_file": f"t{i:02d}.mkv", "duration_seconds": minutes * 60 + i,
               "size_bytes": 1_000_000_000, "chapters": 8, "streams": []} for i in range(n)]
    disc = {"titles": titles, "disc_label": label}
    folder = TMP / "rip" / f"{label}__1"
    folder.mkdir(parents=True, exist_ok=True)
    lib = identify.index_library(TMP / "lib", identify.load_config())
    warnings = []
    plan = identify.plan_tv(folder, TMP / "rip", disc, titles, {**identify.parse_label(label), **label_overrides},
                            FakeTMDB(), lib, None, identify.load_config(), warnings)
    eps = [(it["season"], it["episodes"][0] if it.get("episodes") else it["episode"]) for it in plan["items"]
           if it["role"] == "episode"]
    return plan, eps, warnings


class FirstEpisode(unittest.TestCase):
    def test_episode_range_finds_its_season(self):
        plan, eps, warnings = episodes("SAILOR_RANGE 27_31", n=5)
        self.assertEqual(eps, [(3, e) for e in range(1, 6)])  # 14 + 12 episodes before season 3
        self.assertNotIn("Assumed Season 1", " ".join(warnings))
        plan, eps, warnings = episodes("SAILOR_LATER 33_37", n=5)
        self.assertEqual(eps, [(3, e) for e in range(7, 12)])
        self.assertEqual(plan["season"], 3)

    def test_disc_number_guesses_the_start(self):
        plan, eps, warnings = episodes("PEACE_SEASON_1_DISC_2", n=4)
        self.assertEqual([e for _, e in eps], [5, 6, 7, 8])
        self.assertIn("guessed from the disc number", " ".join(warnings))

    def test_disc_one_starts_at_one(self):
        plan, eps, warnings = episodes("PEACE_B_SEASON_1_DISC_1", n=4)
        self.assertEqual([e for _, e in eps], [1, 2, 3, 4])

    def test_disc_one_ignores_existing_episode_offsets(self):
        # #108: BOONDOCKS_S3_D1 became e11-e15 because other rips claimed e01-e10.
        for have, claimed in [(set(), set(range(1, 11))), (set(range(1, 11)), set()),
                              ({1, 2, 3}, {6, 7, 8, 9, 10}), (set(), set(range(1, 15)))]:
            with self.subTest(have=have, claimed=claimed), \
                    mock.patch.object(identify, "episodes_in_library", return_value=have), \
                    mock.patch.object(identify, "episodes_claimed_by_plans", return_value=claimed):
                plan, eps, warnings = episodes("BOONDOCKS_S3_D1")
            self.assertEqual(eps, [(3, e) for e in range(1, 6)])
            self.assertIn("disc number (disc 1, 5 a disc)", plan["match_source"])

    def test_uneven_discs_continue_after_earlier_plans_only(self):
        for filed in (False, True):
            with self.subTest(filed=filed), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch(__name__ + ".TMP", Path(tmp)):
                (TMP / "lib").mkdir()
                root = TMP / "rip"
                for number, numbers in [(1, [1, 2, 3, 4]), (3, [10, 11, 12, 13])]:
                    archived = filed and number == 1
                    folder = (root / "_Filed" if archived else root) / f"disc{number}"
                    folder.mkdir(parents=True)
                    plan = {"show_key": "1", "disc_label": f"SHOW_S3_D{number}",
                            "status": "filed" if archived else "proposed",
                            "items": [{"role": "episode", "season": 3, "episodes": numbers},
                                      {"role": "episode", "season": 3, "episode": 14, "action": "skip"}]}
                    (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
                plan, eps, warnings = episodes("SHOW_S3_D2", n=5)
                self.assertEqual(eps, [(3, e) for e in range(5, 10)])
                self.assertNotIn("guessed from the disc number", plan["match_source"])

    def test_later_filed_disc_does_not_set_the_continuation(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch(__name__ + ".TMP", Path(tmp)):
            (TMP / "lib").mkdir()
            folder = TMP / "rip" / "_Filed" / "disc3"
            folder.mkdir(parents=True)
            plan = {"show_key": "1", "disc_label": "SHOW_S3_D3", "status": "filed",
                    "items": [{"role": "episode", "season": 3, "episode": 13}]}
            (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            plan, eps, warnings = episodes("SHOW_S3_D2", n=5, continue_from=13)
            self.assertEqual(eps, [(3, e) for e in range(6, 11)])

    def test_numbered_discs_claim_their_own_episode_blocks(self):
        # Review disc 3 before discs 1 and 2, with the season already claimed/filed.
        with mock.patch.dict(FakeTMDB.SEASONS, {3: 15}), \
                mock.patch.object(identify, "episodes_in_library", return_value=set(range(1, 16))), \
                mock.patch.object(identify, "episodes_claimed_by_plans", return_value=set(range(1, 16))):
            for disc in (3, 1, 2):
                with self.subTest(disc=disc):
                    plan, eps, warnings = episodes(f"BOONDOCKS_S3_D{disc}")
                    start = (disc - 1) * 5 + 1
                    self.assertEqual(eps, [(3, e) for e in range(start, start + 5)])
                    self.assertIn(f"disc number (disc {disc}, 5 a disc)", plan["match_source"])
                    self.assertIn("assumes each earlier disc has 5 episodes", " ".join(warnings))

    def test_disc_count_includes_episodes_in_combined_titles(self):
        with mock.patch.object(identify, "episodes_claimed_by_plans", return_value={12}):
            plan, eps, warnings = episodes("SHOW_S3_D2", n=2, minutes=90)
        items = [it for it in plan["items"] if it["role"] == "episode"]
        self.assertEqual([it["episodes"] for it in items], [[5, 6], [7, 8]])

    def test_disc_one_keeps_explicit_episode_range(self):
        plan, eps, warnings = episodes("SHOW_S3_D1_6_10")
        self.assertEqual(eps, [(3, e) for e in range(6, 11)])

    def test_disc_one_does_not_roll_over_to_next_season(self):
        with mock.patch.object(identify, "episodes_claimed_by_plans", return_value=set(range(1, 15))):
            plan, eps, warnings = episodes("SHOW_S1_D1")
        self.assertEqual(eps, [(1, e) for e in range(1, 6)])

    def test_disc_one_keeps_known_continuation(self):
        plan, eps, warnings = episodes("SHOW_S3_D1", continue_from=5)
        self.assertEqual(eps, [(3, e) for e in range(6, 11)])

    def test_unknown_disc_still_continues_after_claimed_episodes(self):
        with mock.patch.object(identify, "episodes_claimed_by_plans", return_value=set(range(1, 6))):
            plan, eps, warnings = episodes("SHOW_S3")
        self.assertEqual(eps, [(3, e) for e in range(6, 11)])

    def test_disc_number_uses_absolute_season_numbering(self):
        with mock.patch.object(FakeTMDB, "season", return_value={"episodes": [
                {"episode_number": e, "name": f"Ep {e}", "runtime": 45} for e in range(27, 40)]}):
            plan, eps, warnings = episodes("ABSOLUTE_S3_D2")
        self.assertEqual(eps, [(3, e) for e in range(32, 37)])

    def test_guess_past_the_season_is_not_made(self):
        plan, eps, warnings = episodes("LONG_SEASON_1_DISC_9", n=4)  # 9 * 4 > 14 episodes
        self.assertNotIn("guessed from the disc number", " ".join(warnings))


class PastTheSeason(unittest.TestCase):
    def test_episode_tmdb_doesnt_have_is_flagged(self):
        """Haven't You Heard? I'm Sakamoto, 2026-11-26: an OVA on the last disc was filed as s01e13 with
        no title. Episodes past the end of TMDB's last season now get a warning, which holds the disc."""
        plan, eps, warnings = episodes("LASTSHOW_SEASON_3", n=15)
        self.assertEqual(eps[-2:], [(3, 14), (3, 15)])
        self.assertIn("e14, e15 have no TMDB titles", " ".join(warnings))
        plan, eps, warnings = episodes("FITSHOW_SEASON_3", n=13)
        self.assertNotIn("no TMDB title", " ".join(warnings))


class LongFinale(unittest.TestCase):
    def test_finale_longer_than_other_discs_episodes(self):
        """GoT S2 D4: other discs' episodes run 54 min, the finale 63. It was planned as an extra
        because only the other discs' length counted; TMDB's own runtime for it now counts too."""
        from unittest import mock

        class Finale(FakeTMDB):
            SEASONS = {1: 10}

            def season(self, tid, n):
                return {"episodes": [{"episode_number": e, "name": f"Ep {e}", "runtime": 64 if e == 10 else 54}
                                     for e in range(1, 11)]}
        label = "FINALE_S1_D4"
        titles = [{"title_id": 0, "output_file": "t00.mkv", "duration_seconds": 3809, "size_bytes": 9_000_000_000,
                   "chapters": 8, "streams": []},
                  {"title_id": 1, "output_file": "t01.mkv", "duration_seconds": 900, "size_bytes": 900_000_000,
                   "chapters": 1, "streams": []}]
        folder = TMP / "rip" / f"{label}__1"
        folder.mkdir(parents=True, exist_ok=True)
        lib = identify.index_library(TMP / "lib", identify.load_config())
        warnings = []
        with mock.patch.object(identify, "episode_lengths_from_plans", lambda *a: [3240, 3250, 3230, 3245]):
            plan = identify.plan_tv(folder, TMP / "rip", {"titles": titles, "disc_label": label}, titles,
                                    identify.parse_label(label), Finale(), lib, None, identify.load_config(), warnings)
        roles = {it["source"]: it["role"] for it in plan["items"]}
        self.assertEqual(roles["t00.mkv"], "episode")
        self.assertNotIn("No episode-length titles", " ".join(warnings))


if __name__ == "__main__":
    unittest.main()
