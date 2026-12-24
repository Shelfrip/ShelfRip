"""
test_manual_names.py - a disc no database knows can be named by hand on the Review tab (issue #112):
an old cartoon collection that came up as a movie is set to a TV show with a typed name and season.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs  # noqa: E402

TMP = discs.setup_env({"tmdb_api_key": "", "use_community": False, "use_thediscdb": False, "use_tvmaze": False})
import identify  # noqa: E402


class NoTMDB:
    """TMDB that knows nothing, and fails the test if the hand-typed name is looked up."""
    def search(self, kind, q):
        raise AssertionError(f"looked up {kind} {q!r}")

    def tv(self, tid):
        raise AssertionError("looked up a show")

    def movie(self, mid):
        raise AssertionError("looked up a movie")

    def season(self, tid, n):
        raise AssertionError("looked up a season")


def cartoon_disc(label="CLASSIC_CARTOONS") -> Path:
    f = TMP / "rip" / f"{label}__20261224-000000"
    f.mkdir(parents=True, exist_ok=True)
    ts = []
    for i, d in enumerate((420, 410, 430, 415, 425, 405)):  # six 7-minute shorts
        ts.append({"title_id": i, "duration_seconds": d, "size_bytes": d * 1_000_000 + i, "segments": f"{i + 1}",
                   "chapters": 2, "source_file": "", "output_file": f"{label}_t{i:02d}.mkv",
                   "streams": [{"type": "Video", "resolution": "720x480"}, {"type": "Audio", "lang3": "eng"}]})
        (f / ts[-1]["output_file"]).touch()
    (f / "disc_info.json").write_text(json.dumps({"disc_label": label, "name": "", "titles": ts}))
    return f


def plan(folder, override=None, lib=None):
    return identify.plan_folder(folder, TMP / "rip", NoTMDB(), lib or {"movies": [], "shows": []},
                                identify.load_config(), override=override)


class NamedByHand(unittest.TestCase):
    def test_tv_show_not_on_tmdb(self):
        p = plan(cartoon_disc(), {"kind": "tv", "title": "  Classic  Cartoons ", "year": "1950", "season": 2})
        self.assertEqual((p["kind"], p["title"], p["year"], p["tmdb_id"], p["season"]),
                         ("tv", "Classic Cartoons", "1950", "", 2))
        self.assertTrue(p["library_dir"].endswith("Classic Cartoons (1950)"), p["library_dir"])
        self.assertEqual(p["match_source"], "named by hand (not on TMDB)")
        eps = [it for it in p["items"] if it["role"] == "episode"]
        # six 7-minute shorts: all episodes, though most shows' episodes run 10 minutes or more
        self.assertEqual([it["name"] for it in eps], [f"Classic Cartoons (1950) - s02e{n:02d}" for n in range(1, 7)])
        self.assertFalse(any("No TMDB match" in w for w in p["warnings"]))

    def test_no_year(self):
        p = plan(cartoon_disc("NO_YEAR"), {"kind": "tv", "title": "Classic Cartoons", "year": "", "season": None})
        self.assertEqual((p["title"], p["year"], p["season"]), ("Classic Cartoons", "", 1))
        self.assertTrue(p["library_dir"].endswith("\\Classic Cartoons"), p["library_dir"])

    def test_movie_not_on_tmdb(self):
        p = plan(cartoon_disc("HOME_MOVIE"), {"kind": "movie", "title": "Family Reunion", "year": "1987abc"})
        self.assertEqual((p["kind"], p["title"], p["year"], p["tmdb_id"]), ("movie", "Family Reunion", "1987", ""))
        main = next(it for it in p["items"] if it["role"] == "main")
        self.assertEqual(main["name"], "Family Reunion (1987)")

    def test_goes_with_a_show_already_in_the_library(self):
        lib_dir = TMP / "lib" / "TV Shows" / "Classic Cartoons (1950)"
        shows = [{"title": "Classic Cartoons", "year": "1950", "id": "", "id_src": "", "norm": "classic cartoons",
                  "folder_name": "Classic Cartoons (1950)", "format_folder": "", "folder": lib_dir}]
        p = plan(cartoon_disc("SECOND_DISC"), {"kind": "tv", "title": "classic cartoons", "season": 1},
                 {"movies": [], "shows": shows})
        self.assertEqual((p["title"], p["year"]), ("Classic Cartoons", "1950"))
        p = plan(cartoon_disc("VOL_2"), {"kind": "tv", "title": "Classic Cartoons Vol 2", "season": 1},
                 {"movies": [], "shows": shows})
        self.assertEqual(p["title"], "Classic Cartoons Vol 2")  # a longer name is its own show


if __name__ == "__main__":
    unittest.main()
