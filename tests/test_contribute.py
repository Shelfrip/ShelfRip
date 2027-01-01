"""Sharing a disc with the database without ripping it (contribute.py, issue #86)."""
from contextlib import ExitStack
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({"use_community": False, "use_thediscdb": False, "eject_after_filing": False})
import community
import contribute
import discdb
import identify
import importer
import library_index
import review
import rip_all
import ripper
import split
import web

DEV = "/dev/sr0"
CFG = {"output_root": str(review.RIP_ROOT), "min_length_seconds": 10, "community_url": "http://db.test",
       "install_id": "00000001-aaaa-bbbb-cccc-dddddddddddd", "share_discs": True}
LENGTHS = [1321, 1335, 1348, 245]  # three episodes and an extra


def drive(label="SHOW_S1_D2"):
    return {"index": 0, "device": DEV, "drive_name": "Drive", "loaded": True, "disc_label": label, "disc_id": "v1"}


def makemkv_info(lengths=LENGTHS, chapters=6):
    out = ['CINFO:1,6206,"DVD disc"', 'CINFO:2,0,"SHOW"', f"TCOUNT:{len(lengths)}"]
    for i, s in enumerate(lengths):
        out += [f'TINFO:{i},8,0,"{chapters}"', f'TINFO:{i},9,0,"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"',
                f'TINFO:{i},11,0,"{s * 600000}"', f'TINFO:{i},27,0,"title_t{i:02d}.mkv"',
                f'SINFO:{i},0,1,6201,"Video"', f'SINFO:{i},0,19,0,"720x480"',
                f'SINFO:{i},1,1,6202,"Audio"', f'SINFO:{i},1,3,0,"eng"', f'SINFO:{i},1,14,0,"2"']
    return "\n".join(out) + "\n"


def item(source, seconds, role="episode", **kw):
    eps = {"season": 1, "episode": 1, "episodes": [1]} if role == "episode" else {"category": "Other"}
    return {"source": source, "duration_seconds": seconds, "role": role, "action": "move",
            "name": "Show - s01e01" if role == "episode" else "Extra 01 (4m05s)", **eps, **kw}


def plan_of(*items):
    return {"kind": "tv", "title": "Show", "year": "", "tmdb_id": "42", "season": 1, "library_dir": "TV Shows\\Show",
            "disc_label": "SHOW_S1_D2", "warnings": [], "items": list(items)}


def episode(ep, seconds, chapters=6, season=1):
    return {"kind": "episode", "season": season, "episodes": ep if isinstance(ep, list) else [ep],
            "seconds": seconds, "chapters": chapters}


class Case(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for d in review.RIP_ROOT.iterdir():
            shutil.rmtree(d) if d.is_dir() else d.unlink()
        rip_all.STATUS.clear()
        review.JOBS.clear()
        self.use(patch.object(discdb, "mounted_root", return_value=None))
        self.use(patch.object(rip_all, "makemkv_source", return_value=f"dev:{DEV}"))  # macOS looks for the real drive
        self.use(patch.object(rip_all, "log"))

    def use(self, cm):
        return self.stack.enter_context(cm)

    def scan(self, info=None, **kw):
        self.use(patch.object(rip_all, "run_makemkv", return_value=(0, makemkv_info() if info is None else info), **kw))
        return contribute.scan(CFG, drive())


class Scan(Case):
    def test_reads_the_disc_and_saves_no_video(self):
        folder = self.scan()
        args = rip_all.run_makemkv.call_args.args[1]
        self.assertIn("info", args)
        self.assertNotIn("mkv", args)
        self.assertEqual(rip_all.run_makemkv.call_count, 1)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["disc_info.json", "makemkv_info.txt"])
        disc = json.loads((folder / "disc_info.json").read_text(encoding="utf-8"))
        self.assertTrue(disc["scan_only"])
        self.assertEqual([t["duration_seconds"] for t in disc["titles"]], LENGTHS)
        self.assertEqual(rip_all.STATUS[DEV]["state"], "scanned")
        self.assertEqual(rip_all.already_ripped(CFG, "SHOW_S1_D2", drive()), "", "the disc can still be ripped later")

    def test_unreadable_disc_leaves_nothing_behind(self):
        self.assertIsNone(self.scan('MSG:5010,0,0,"Failed to open disc","Failed to open disc"\n'))
        self.assertEqual(rip_all.STATUS[DEV]["state"], "check")
        self.assertEqual(list(review.RIP_ROOT.iterdir()), [])

    def test_cancelled(self):
        def run(*a, **k):
            rip_all.STATUS[DEV]["cancel"] = True
            return 1, ""
        self.use(patch.object(rip_all, "run_makemkv", side_effect=run))
        self.assertIsNone(contribute.scan(CFG, drive()))
        self.assertEqual(rip_all.STATUS[DEV]["state"], "cancelled")
        self.assertEqual(list(review.RIP_ROOT.iterdir()), [])


class Naming(Case):
    def test_waits_on_review_and_is_never_filed(self):
        folder = self.scan()
        self.use(patch.dict(review.CFG, {"auto_file": True, "auto_file_minutes": 0, "subtitle_check": True}))
        self.assertEqual(review.plan_new_folders(), 1)
        plan = review.list_plans()[0]
        self.assertTrue(plan["scan_only"])
        self.assertEqual(len(plan["items"]), 4)
        self.assertNotIn("subcheck", plan)
        self.assertEqual(review.auto_file_tick(log=Mock()), [])
        self.assertIn("nothing to file", review.start_filing(folder, plan)[0])
        plan.pop("scan_only")  # the page can't talk it into filing either
        self.assertIn("nothing to file", review.start_filing(folder, plan)[0])
        self.assertEqual(review.JOBS, {})

    def test_episodes_already_in_the_library_dont_shift_the_numbers(self):
        disc = {"scan_only": True, "titles": []}
        titles = [{"title_id": i, "output_file": f"t{i}.mkv", "duration_seconds": s, "duration": "", "chapters": 6}
                  for i, s in enumerate((1321, 1335, 1348))]
        def first(d):
            p = identify.plan_tv(review.RIP_ROOT / "x", review.RIP_ROOT, {**d, "titles": titles}, [dict(t) for t in titles],
                                 {**identify.parse_label("SHOW"), "season": 1}, None, {"movies": [], "shows": []}, None, dict(review.CFG), [])
            return min(i["episode"] for i in p["items"] if i["role"] == "episode")
        with patch.object(identify, "episodes_in_library", return_value={1, 2, 3}):
            self.assertEqual(first(disc), 1)
            self.assertEqual(first({"titles": []}), 4)

    def test_a_show_in_the_library_gets_its_tmdb_id(self):
        show = {"norm": "show", "title": "Show", "year": "2004", "id_src": "", "id": "", "folder_name": "Show (2004)", "format_folder": ""}
        found = [{"id": 7, "name": "Show", "first_air_date": "1999-01-01"}, {"id": 42, "name": "Show", "first_air_date": "2004-09-12"},
                 {"id": 9, "name": "Show Time", "first_air_date": "2004-01-01"}]
        tmdb = Mock(search=Mock(return_value=found), tv=Mock(return_value={"seasons": []}), season=Mock(return_value={"episodes": []}))
        titles = [{"title_id": 0, "output_file": "t0.mkv", "duration_seconds": 1321, "duration": "", "chapters": 6}]
        def tid(scan, year="2004"):
            disc = {"scan_only": scan, "titles": titles}
            return identify.plan_tv(review.RIP_ROOT / "x", review.RIP_ROOT, disc, [dict(titles[0])], {**identify.parse_label("SHOW"), "season": 1},
                                    tmdb, {"movies": [], "shows": []}, {**show, "year": year}, dict(review.CFG), [])["tmdb_id"]
        self.assertEqual(tid(True), "42")
        self.assertEqual(tid(True, ""), "", "two shows of that name: you pick")
        self.assertEqual(tid(False), "", "a rip is named as before")

    def test_a_waiting_scan_claims_no_episodes(self):
        for name, scan in (("A__scan-1", True), ("B__1", False)):
            d = review.RIP_ROOT / name
            d.mkdir()
            plan = {**plan_of(item("a", 1321, episode=7, episodes=[7])), "show_key": "42", "scan_only": scan}
            (d / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        claimed = lambda but: library_index.episodes_claimed_by_plans(review.RIP_ROOT, review.RIP_ROOT / but, "42", 1)
        self.assertEqual(claimed("B__1"), set())
        self.assertEqual(claimed("A__scan-1"), {7})
        self.assertEqual(len(list(library_index.other_show_plans(review.RIP_ROOT, review.RIP_ROOT / "C", "42"))), 1)


class MatchLibrary(unittest.TestCase):
    DISC = {"titles": [{"output_file": f"t{i}", "chapters": 6} for i in range(4)]}

    def match(self, plan, videos):
        contribute.match_library(plan, self.DISC, videos)
        contribute.mark_unsure(plan)
        return [(it.get("episodes"), bool(it.get("unsure"))) for it in plan["items"]]

    def test_episodes_take_the_numbers_of_the_same_lengths(self):
        plan = plan_of(item("t0", 1321), item("t1", 1335), item("t2", 1348))
        plan["warnings"] = ["Episodes are numbered from e01, guessed", "Another"]
        got = self.match(plan, [episode(5, 1348.4), episode(4, 1320.7), episode(6, 1335.2), episode(1, 1400)])
        self.assertEqual(got, [([4], False), ([6], False), ([5], False)])
        self.assertEqual(plan["items"][0]["name"], "Show - s01e04")
        self.assertEqual(plan["warnings"], ["Another"])

    def test_dvd_and_bluray_copies_of_an_episode_are_one_answer(self):
        plan = plan_of(item("t0", 1321))
        self.assertEqual(self.match(plan, [episode(4, 1321), episode(4, 1321.5)]), [([4], False)])

    def test_a_length_two_episodes_share_stays_unsure(self):
        plan = plan_of(item("t0", 1321), item("t1", 1335), item("t2", 1348))
        got = self.match(plan, [episode(4, 1321), episode(5, 1321), episode(6, 1335), episode(7, 1348)])
        self.assertEqual(got, [([1], True), ([6], False), ([7], False)])

    def test_one_chance_match_says_nothing(self):
        plan = plan_of(item("t0", 1321), item("t1", 1335), item("t2", 1348))
        self.assertEqual(self.match(plan, [episode(9, 1335)]), [([1], True)] * 3)

    def test_other_chapters_is_another_video(self):
        plan = plan_of(item("t0", 1321))
        self.assertEqual(self.match(plan, [episode(4, 1321, chapters=12)]), [([1], True)])

    def test_double_episode(self):
        plan = plan_of(item("t0", 2650))
        self.assertEqual(self.match(plan, [episode([1, 2], 2650)]), [([1, 2], False)])
        self.assertEqual(plan["items"][0]["name"], "Show - s01e01-e02")

    def test_extras_get_their_names(self):
        plan = plan_of(item("t0", 245, role="extra"), item("t1", 300, role="extra"))
        got = self.match(plan, [{"kind": "extra", "category": "Featurettes", "name": "Making Of", "seconds": 245, "chapters": 1},
                                {"kind": "extra", "category": "Featurettes", "name": "Cast", "seconds": 245, "chapters": 6}])
        self.assertEqual(plan["items"][0]["name"], "Cast")
        self.assertEqual(plan["items"][0]["category"], "Featurettes")
        self.assertEqual([u for _, u in got], [False, True], "an extra nobody could name is left out until you name it")

    def test_a_known_disc_keeps_the_databases_answers(self):
        plan = {**plan_of(item("t0", 1321, db_numbered=True)), "discdb_matched": True}
        self.assertEqual(self.match(plan, [episode(4, 1321)]), [([1], False)])

    def test_reads_only_this_season_and_sorts_extras(self):
        show = TMP / "lib" / "TV Shows" / "Show"
        for name in ("Season 1/Show - s01e01 - Pilot.mkv", "Season 1/Show - s01e02-e03.mkv", "Season 2/Show - s02e01.mkv",
                     "Season 1/Featurettes/Making Of.mkv", "Season 1/Show - s01e01 - Pilot-deleted.mkv",
                     "Season 2/Featurettes/Other.mkv", "Season 1/Gag Reel-short.mkv", "Season 1/poster.jpg"):
            p = show / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
        read = Mock(return_value={"duration_seconds": 100, "chapters": 2})
        with patch.object(split, "tool", return_value="mkvmerge"), patch.object(importer, "read_title", read), \
                patch.object(identify, "library_folders", return_value=[{"folder": show}]):
            got = contribute.library_videos(plan_of(), {}, {})
            contribute.library_videos(plan_of(), {}, {})
        self.assertEqual(read.call_count, 4, "each file is read once, however often the disc is named")
        self.assertEqual([v["episodes"] for v in got if v["kind"] == "episode"], [[1], [2, 3]])
        self.assertEqual(sorted((v["category"], v["name"]) for v in got if v["kind"] == "extra"),
                         [("Featurettes", "Making Of"), ("Shorts", "Gag Reel")])


class Share(Case):
    def setUp(self):
        super().setUp()
        self.folder = self.scan()
        self.disc = review.read_disc_info(self.folder)
        self.plan = plan_of(item("title_t00.mkv", 1321), item("title_t01.mkv", 1335, unsure=True))
        self.http = self.use(patch.object(community, "_http", return_value={"ok": True}))
        self.use(patch.dict(review.CFG, CFG))

    def post(self, path="/api/contribute"):
        h = object.__new__(review.Handler)
        h.path, h.headers, h.send = path, {}, Mock()
        h.body = lambda: {"folder": self.folder.name, "plan": self.plan}
        h.do_POST()
        return h.send.call_args.args

    def test_sends_only_what_youre_sure_of_then_clears_the_scan(self):
        code, r = self.post()
        self.assertEqual((code, r["ok"]), (200, True))
        url, body = self.http.call_args.args
        self.assertEqual(url, "http://db.test/v1/contribute")
        self.assertEqual([t["episode"] for t in body["titles"]], [1])
        self.assertNotIn(str(review.RIP_ROOT), json.dumps(body))
        self.assertFalse(self.folder.exists())
        self.assertEqual(review.JOBS[self.folder.name]["current"], "Shared")
        self.assertEqual(rip_all.STATUS[DEV]["state"], "shared")

    def test_a_failure_keeps_the_scan_and_your_answers(self):
        for exc, says in ((urllib.error.HTTPError("u", 404, "", {}, io.BytesIO()), "weren't ripped"),
                          (OSError("offline"), "Couldn't reach")):
            self.http.side_effect = exc
            self.assertIn(says, self.post()[1]["error"])
            self.assertTrue(json.loads((self.folder / "plan.json").read_text(encoding="utf-8"))["items"][1]["unsure"])

    def test_refusals(self):
        self.plan["items"][0]["unsure"] = True
        self.assertIn("Not sure", self.post()[1]["error"])
        self.plan["items"][0]["unsure"] = False
        self.plan["tmdb_id"] = ""
        self.assertIn("TMDB", self.post()[1]["error"])
        self.plan["tmdb_id"] = "42"
        with patch.dict(review.CFG, {"share_discs": False}):
            self.assertIn("Sharing is off", self.post()[1]["error"])
        self.http.assert_not_called()

    def test_a_real_rip_isnt_shared_this_way(self):
        info = {**self.disc, "scan_only": False}
        (self.folder / "disc_info.json").write_text(json.dumps(info), encoding="utf-8")
        self.assertEqual(self.post()[0], 400)
        self.http.assert_not_called()


class Drives(Case):
    def setUp(self):
        super().setUp()
        for name in ("ON_TITLES", "ON_EJECT", "ON_DONE", "ON_LOW_SPACE", "ON_CHOOSE", "ON_ERROR"):
            self.use(patch.object(rip_all, name, []))
        with patch.object(ripper.threading, "Thread"):
            self.ripper = ripper.Ripper(
                review=SimpleNamespace(RIP_ROOT=review.RIP_ROOT, JOBS={}, UPDATING=False, LOCK=review.LOCK,
                                       list_plans=Mock(return_value=[]), plan_new_folders=Mock(), filed_label=Mock(return_value=False)),
                notify=Mock(), weekly_recap=Mock(), setup_check=Mock(return_value=[]),
                job_stats=Mock(return_value={}), rips_in_progress=Mock(return_value=[]))
        self.ripper.cfg = dict(CFG)
        self.ripper.drives = [drive()]

    def run_now(self):
        """Run the background work in place."""
        class Now:
            def __init__(self, target, args=(), daemon=None):
                self.go = target if target is not rip_all.heartbeat else lambda *a: None
                self.args = args
            def start(self):
                self.go(*self.args)
        with patch.object(ripper.threading, "Thread", Now):
            return self.ripper.contribute(DEV)

    def test_reads_then_frees_the_drive_and_auto_rip_leaves_it(self):
        with patch.object(contribute, "scan", return_value=Path("x")) as scan:
            self.assertEqual(self.run_now(), "")
        scan.assert_called_once()
        self.ripper.review.plan_new_folders.assert_called_once()
        self.assertEqual(self.ripper.busy, set())
        self.assertFalse(rip_all.drive_locked(CFG, DEV))
        with patch.object(rip_all, "scan_drives", return_value=[drive()]), patch.object(rip_all, "rip_disc") as rip:
            rip_all.rip_loaded(CFG, self.ripper.busy, self.ripper.finished)
        rip.assert_not_called()

    def test_a_crash_frees_the_drive_and_says_why(self):
        with patch.object(contribute, "scan", side_effect=OSError("disk gone")):
            self.run_now()
        self.assertEqual(self.ripper.busy, set())
        self.assertFalse(rip_all.drive_locked(CFG, DEV))
        self.assertIn("disk gone", rip_all.STATUS[DEV]["message"])

    def test_refusals(self):
        with patch.object(contribute, "scan") as scan:
            for change, says in (({"loaded": False}, "no disc"), ({"audio": True}, "music"), ({"access_error": "No access"}, "No access")):
                self.ripper.drives = [{**drive(), **change}]
                self.assertIn(says, self.run_now())
            self.ripper.drives = [drive()]
            self.ripper.cfg["share_discs"] = False
            self.assertIn("Sharing is off", self.run_now())
            self.ripper.cfg["share_discs"] = True
            self.ripper.busy.add(DEV)
            self.assertIn("busy", self.run_now())
        scan.assert_not_called()

    def test_page_action(self):
        handler = object.__new__(web.make_handler(SimpleNamespace(lifecycle=SimpleNamespace(ripper=self.ripper))))
        handler.path, handler.headers, handler.send = "/api/rip", {}, Mock()
        handler.body = lambda: {"action": "contribute", "device": "/dev/sr9"}
        handler.do_POST()
        self.assertIn("no disc", handler.send.call_args.args[1]["error"])


@unittest.skipUnless(shutil.which("node"), "Node required for UI regression tests")
class Page(unittest.TestCase):
    def test_page(self):
        subprocess.run(["node", str(Path(__file__).with_name("contribute_ui.cjs"))], check=True)


if __name__ == "__main__":
    unittest.main()
