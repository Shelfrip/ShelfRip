"""
test_ripping.py - how a rip is run: MakeMKV's progress, one pass or one title at a time,
what a failed rip says, and folder errors that name the folder.
"""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import textwrap
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APPDATA", tempfile.mkdtemp())

import paths  # noqa: E402
import rip_all  # noqa: E402

# what makemkvcon -r --progress=-same prints for one `mkv` run: it opens and analyses the disc
# (with its own progress bar), then saves
FAKE_RUN = [
    'PRGT:5018,0,"Scanning CD-ROM devices"', 'PRGV:0,0,65536', 'PRGV:0,65536,65536',
    'PRGT:3404,0,"Opening Blu-ray disc"', 'PRGC:5057,0,"Analyzing seamless segments"',
    'PRGV:0,54000,65536',  # 83% through the analysis: not ripping progress
    'PRGT:5024,0,"Saving all titles to MKV files"', 'PRGC:5017,0,"Saving to MKV file"',
    'PRGV:0,0,65536', 'PRGV:0,32768,65536', 'PRGV:0,65536,65536',
    'MSG:5005,128,1,"1 titles saved","%1 titles saved","1"',
]


def fake_makemkvcon(lines: list[str]) -> str:
    d = Path(tempfile.mkdtemp())
    f = d / "makemkvcon"
    f.write_text(f"#!{sys.executable}\n" + textwrap.dedent(f"""
        for line in {lines!r}:
            print(line, flush=True)
    """))
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return str(f)


@unittest.skipIf(os.name == "nt", "uses a shebang script as a stand-in for makemkvcon")
class Progress(unittest.TestCase):
    def test_only_saving_counts(self):
        seen, phases = [], []
        rc, out = rip_all.run_makemkv({"makemkvcon_path": fake_makemkvcon(FAKE_RUN)}, ["mkv", "disc:0", "0", "/tmp"],
                                      on_progress=seen.append, on_phase=phases.append)
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [0.0, 0.5, 1.0])  # the 83% from the disc analysis is left out
        self.assertIn("Analyzing seamless segments", phases)
        self.assertEqual(phases[-1], "")  # saving: no phase shown
        self.assertIn("1 titles saved", out)

    def test_no_phase_lines_still_reports(self):
        seen = []
        rip_all.run_makemkv({"makemkvcon_path": fake_makemkvcon(["PRGV:0,10,20"])}, ["info"], on_progress=seen.append)
        self.assertEqual(seen, [0.5])


def title(tid: int, size: float, skip: bool = False) -> dict:
    t = {"title_id": tid, "size_bytes": int(size), "output_file": f"t{tid:02}.mkv", "duration_seconds": 60}
    if skip:
        t["skipped_duplicate_of"] = 0
    return t


class OnePass(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp())

    def test_many_extras_small_skips_rips_everything_once(self):
        # like Ghostbusters (2016): 27 titles to rip, a 3-minute disc analysis before each
        todo = [title(i, 3e8) for i in range(27)]
        skipped = [title(100 + i, 2e8, True) for i in range(80)]  # 16 GB of scene titles
        if rip_all.shutil.disk_usage(self.out).free < 30e9:
            self.skipTest("needs 30 GB free for the extra copies")
        self.assertTrue(rip_all.rip_all_cheaper({"min_free_gb_rips": 0}, {"disc_layout": "bluray"}, todo,
                                                todo + skipped, 190, self.out))

    def test_big_duplicate_feature_rips_one_by_one(self):
        todo = [title(0, 30e9)] + [title(i, 3e8) for i in range(1, 5)]
        skipped = [title(9, 30e9, True)]  # a second 30 GB copy of the movie
        self.assertFalse(rip_all.rip_all_cheaper({"min_free_gb_rips": 0}, {"disc_layout": "bluray"}, todo,
                                                 todo + skipped, 190, self.out))

    def test_one_title_never(self):
        self.assertFalse(rip_all.rip_all_cheaper({}, {}, [title(0, 1e9)], [title(0, 1e9), title(1, 1, True)], 600, self.out))

    def test_not_enough_room(self):
        todo = [title(i, 3e8) for i in range(27)]
        skipped = [title(100, 1e15, True)]  # more than any disk has free
        self.assertFalse(rip_all.rip_all_cheaper({}, {}, todo, todo + skipped, 190, self.out))


class Finished(unittest.TestCase):
    def test_size_fallback_allows_estimate_slack(self):
        f = Path(tempfile.mkdtemp()) / "t00.mkv"
        f.write_bytes(b"x" * 920)
        cfg = {"mkvtoolnix_dir": "/nonexistent"}
        self.assertTrue(rip_all.title_complete(cfg, f, {"size_bytes": 1000}))
        self.assertFalse(rip_all.title_complete(cfg, f, {"size_bytes": 2000}))


class Messages(unittest.TestCase):
    def test_makemkv_problem(self):
        out = "\n".join([
            'MSG:4004,0,2,"The source file \'/VIDEO_TS/VTS_01_1.VOB\' is corrupt or invalid at offset 4096, attempting to work around","x"',
            'MSG:5003,0,2,"Failed to save title 3 to file E:/Ripped/X/t03.mkv","Failed to save title %1 to file %2"',
            'MSG:5004,0,2,"2 titles saved, 1 failed","%1 titles saved, %2 failed"',
        ])
        self.assertEqual(rip_all.makemkv_problem(out), "Failed to save title 3 to file E:/Ripped/X/t03.mkv")
        self.assertEqual(rip_all.makemkv_problem('MSG:5005,128,1,"1 titles saved","%1 titles saved","1"'), "")

    def test_title_summary(self):
        disc = rip_all.parse_disc_info("\n".join([
            'TINFO:0,9,0,"1:56:58"', 'TINFO:0,11,0,"30000000000"', 'TINFO:0,8,0,"28"', 'TINFO:0,16,0,"00800.mpls"',
            'SINFO:0,0,1,6201,"Video"', 'SINFO:0,0,6,0,"MPEG4-AVC"', 'SINFO:0,0,19,0,"1920x1080"',
            'SINFO:0,1,1,6202,"Audio"', 'SINFO:0,1,4,0,"English"', 'SINFO:0,1,6,0,"DTS-HD MA"',
            'SINFO:0,2,1,6203,"Subtitles"', 'SINFO:0,2,4,0,"French"',
        ]))
        s = rip_all.title_summary(disc)[0]
        self.assertEqual((s["length"], s["size"], s["chapters"], s["source"]), ("1:56:58", 30000000000, 28, "00800.mpls"))
        self.assertEqual(s["video"], "MPEG4-AVC 1920x1080")
        self.assertEqual(s["audio"], ["English DTS-HD MA"])
        self.assertEqual(s["subtitles"], ["French"])

    def test_folder_errors_name_the_folder(self):
        for platform, advice in (("win32", "Controlled folder access"), ("darwin", "Files and Folders")):
            with self.subTest(platform=platform), mock.patch.object(sys, "platform", platform):
                msg = paths.folder_problem(Path("D:/Videos/Ripped"), PermissionError(13, "Access is denied"), "the rip folder")
                self.assertIn("D:", msg)
                self.assertIn(advice, msg)
        msg = paths.folder_problem(Path("Q:/Rips"), FileNotFoundError(2, "nope"), "the rip folder")
        self.assertIn("doesn't exist", msg)

    def test_make_folder_raises_readable_error(self):
        f = Path(tempfile.mkdtemp()) / "a file"
        f.write_text("")
        with self.assertRaises(OSError) as cm:
            paths.make_folder(f / "inside", "the rip folder")
        self.assertIn("Couldn't create the rip folder", str(cm.exception))
        self.assertIn(str(f / "inside"), str(cm.exception))


class DriveTrouble(unittest.TestCase):
    """Gilmore Girls S1 D1 (2026-11-28): a scratched disc in G:. While it was being read, Windows hid
    the drive's letter, MakeMKV listed it as \\Device\\CdRom0, and a second rip of the same disc
    started there; it found 0 titles and went on "Ripping..." anyway."""
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.cfg = {"output_root": str(self.root), "min_length_seconds": 120, "retry_failed_titles": True}
        rip_all.STATUS.clear()

    def test_same_disc_without_a_letter_isnt_ripped_again(self):
        from unittest import mock
        drives = [{"index": 0, "loaded": True, "drive_name": "", "disc_label": "GILMORE_GIRLS_S1_US_D1", "device": "G:"},
                  {"index": 1, "loaded": True, "drive_name": "", "disc_label": "GILMORE_GIRLS_S1_US_D1",
                   "device": "\\Device\\CdRom0"}]
        rip_all.STATUS["G:"] = {"label": "GILMORE_GIRLS_S1_US_D1", "state": "scanning"}
        with mock.patch.object(rip_all, "scan_drives", lambda cfg: drives), \
                mock.patch.object(rip_all, "acquire_lock", side_effect=AssertionError("started a second rip")), \
                mock.patch.object(rip_all, "low_space", lambda cfg, d: ""), \
                mock.patch.object(rip_all, "already_ripped", lambda cfg, label, drive=None: False):
            self.assertEqual(rip_all.rip_loaded(self.cfg, {"G:"}, {}), [])
        # ...and the same from another Shelfrip window, which only leaves its lock file
        rip_all.STATUS.clear()
        rip_all.lock_path(self.cfg, "G:").write_text('{"pid": 1, "disc_label": "GILMORE_GIRLS_S1_US_D1"}')
        self.assertTrue(rip_all.same_disc_elsewhere(self.cfg, drives[1], set()))
        self.assertFalse(rip_all.same_disc_elsewhere(self.cfg, drives[0], set()))  # a lettered drive is itself
        other = dict(drives[1], disc_label="SOMETHING_ELSE")
        self.assertFalse(rip_all.same_disc_elsewhere(self.cfg, other, set()))

    def test_busy_drives_keep_the_last_windows_list(self):
        """When Windows is slow to answer, the last list is kept instead of asking MakeMKV, which
        listed a busy drive as \\Device\\CdRom0, a drive that doesn't exist (2026-11-29)."""
        from unittest import mock
        good = [{"index": 0, "loaded": True, "drive_name": "", "disc_label": "X", "device": "F:"}]
        answers = [good, None, None]
        makemkv = 'DRV:0,2,999,1,"BD","X","F:"\nDRV:1,2,999,1,"BD","","\\Device\\CdRom0"'
        with mock.patch.object(rip_all.os, "name", "nt"), \
                mock.patch.object(rip_all, "windows_drives", lambda: answers.pop(0)), \
                mock.patch.object(rip_all, "run_makemkv", side_effect=AssertionError("asked MakeMKV")), \
                mock.patch.dict(sys.modules, {"music": mock.Mock()}):
            rip_all._LAST_WINDOWS_DRIVES = None
            self.assertEqual([d["device"] for d in rip_all.scan_drives({})], ["F:"])
            self.assertEqual([d["device"] for d in rip_all.scan_drives({})], ["F:"])
        # never answered: MakeMKV's list, without the letterless ghost
        with mock.patch.object(rip_all.os, "name", "nt"), mock.patch.object(rip_all, "windows_drives", lambda: None), \
                mock.patch.object(rip_all, "run_makemkv", lambda cfg, args, **kw: (0, makemkv)), \
                mock.patch.dict(sys.modules, {"music": mock.Mock()}):
            rip_all._LAST_WINDOWS_DRIVES = None
            self.assertEqual([d["device"] for d in rip_all.scan_drives({})], ["F:"])

    @unittest.skipIf(os.name == "nt", "uses a shebang script as a stand-in for makemkvcon")
    def test_makemkv_timeout(self):
        import time
        cli = fake_makemkvcon(["DRV:0,0,999,0,\"\",\"\",\"\""])
        slow = Path(cli).read_text().replace("print(line, flush=True)", "print(line, flush=True)\nimport time; time.sleep(30)")
        Path(cli).write_text(slow)
        for platform in ("linux", "darwin"):
            with self.subTest(platform=platform), mock.patch.object(sys, "platform", platform):
                t0 = time.time()
                rip_all.run_makemkv({"makemkvcon_path": cli}, ["info", "disc:9999"], timeout=1)
                self.assertLess(time.time() - t0, 10)

    def test_stale_locks_are_cleared(self):
        old, new = rip_all.lock_path(self.cfg, "G:"), rip_all.lock_path(self.cfg, "F:")
        old.write_text("{}")
        new.write_text("{}")
        os.utime(old, (0, 0))
        self.assertEqual(rip_all.clear_stale_locks(self.cfg), 1)
        self.assertEqual((old.exists(), new.exists()), (False, True))

    def test_no_titles_stops_before_ripping(self):
        from unittest import mock
        calls = []

        def fake(cfg, args, device=None, on_phase=None, **kw):
            calls.append(args)
            return 1, 'MSG:5010,0,0,"Failed to open disc","Failed to open disc"\nTCOUNT:0'
        drive = {"index": 1, "loaded": True, "drive_name": "", "disc_label": "GILMORE_GIRLS_S1_US_D1", "device": "G:"}
        with mock.patch.object(rip_all, "run_makemkv", fake), mock.patch.object(rip_all.time, "sleep", lambda s: None), \
                mock.patch.object(rip_all, "label_in_drive", lambda dev: "GILMORE_GIRLS_S1_US_D1"):  # not the real G:
            self.assertEqual(rip_all.rip_disc(self.cfg, drive), {})
        self.assertEqual([a[-2] for a in calls], ["info", "info"])  # scanned twice, never "mkv"
        st = rip_all.STATUS["G:"]
        self.assertEqual(st["state"], "check")
        self.assertIn("Failed to open disc", st["message"])
        self.assertIn("GILMORE_GIRLS_S1_US_D1", (self.root / "rip_history.csv").read_text())

    def test_stuck_scan_gives_the_drive_back(self):
        # Gilmore Girls S1 D4 (2026-12-01): MakeMKV read the scratched disc for 19 hours
        from unittest import mock
        calls, ejected, now = [], [], [1000.0]

        def fake(cfg, args, device=None, on_phase=None, timeout=0, **kw):
            calls.append((args, timeout))
            now[0] += timeout  # killed at the time limit
            return 1, ""
        drive = {"index": 1, "loaded": True, "drive_name": "", "disc_label": "GILMORE_GIRLS_S1_US_D4", "device": "G:"}
        with mock.patch.object(rip_all, "run_makemkv", fake), \
                mock.patch.object(rip_all.time, "time", lambda: now[0]), \
                mock.patch.object(rip_all, "eject", ejected.append):
            self.assertEqual(rip_all.rip_disc(self.cfg, drive), {})
        self.assertEqual(len(calls), 1)  # not read a second time
        self.assertEqual(calls[0][1], 30 * 60)
        self.assertEqual(ejected, ["G:"])
        st = rip_all.STATUS["G:"]
        self.assertEqual(st["state"], "check")
        self.assertIn("still trying to read the disc after 30 min", st["message"])
        damaged = (self.root / rip_all.DAMAGED).read_text()
        self.assertIn("GILMORE_GIRLS_S1_US_D4", damaged)

    def test_stuck_retry_gives_the_drive_back_too(self):
        # PR #52 review: the first read fails at once, the second one hangs until the time limit
        from unittest import mock
        calls, ejected, now = [], [], [1000.0]

        def fake(cfg, args, device=None, on_phase=None, timeout=0, **kw):
            calls.append(args)
            if len(calls) == 2:
                now[0] += timeout
            return 1, "TCOUNT:0"
        drive = {"index": 1, "loaded": True, "drive_name": "", "disc_label": "GILMORE_GIRLS_S1_US_D4", "device": "G:"}
        with mock.patch.object(rip_all, "run_makemkv", fake), mock.patch.object(rip_all.time, "sleep", lambda s: None), \
                mock.patch.object(rip_all.time, "time", lambda: now[0]), \
                mock.patch.object(rip_all, "label_in_drive", lambda dev: "GILMORE_GIRLS_S1_US_D4"), \
                mock.patch.object(rip_all, "eject", ejected.append):
            self.assertEqual(rip_all.rip_disc(self.cfg, drive), {})
        self.assertEqual(len(calls), 2)
        self.assertEqual(ejected, ["G:"])
        self.assertIn("still trying to read the disc", rip_all.STATUS["G:"]["message"])
        self.assertIn("GILMORE_GIRLS_S1_US_D4", (self.root / rip_all.DAMAGED).read_text())

    def test_swapped_disc_isnt_ripped_under_the_old_name(self):
        # 2026-12-02: the retry after a failed read found Disc 5 in the drive and ripped it as Disc 4
        from unittest import mock
        calls = []

        def fake(cfg, args, device=None, on_phase=None, **kw):
            calls.append(args)
            return 1, "TCOUNT:0"
        drive = {"index": 1, "loaded": True, "drive_name": "", "disc_label": "GILMORE_GIRLS_S1_US_D4", "device": "G:"}
        with mock.patch.object(rip_all, "run_makemkv", fake), mock.patch.object(rip_all.time, "sleep", lambda s: None), \
                mock.patch.object(rip_all, "label_in_drive", lambda dev: "GILMORE_GIRLS_S1_US_D5"):
            self.assertEqual(rip_all.rip_disc(self.cfg, drive), {})
        self.assertEqual(len(calls), 1)
        self.assertEqual(rip_all.STATUS["G:"]["state"], "idle")
        self.assertFalse((self.root / "rip_history.csv").exists())

    def test_label_in_drive(self):
        from unittest import mock
        listed = [{"device": "G:", "loaded": True, "disc_label": "DISC_5"}, {"device": "F:", "loaded": False, "disc_label": ""}]
        with mock.patch.object(rip_all.os, "name", "nt"), mock.patch.object(rip_all, "windows_drives", lambda: listed):
            self.assertEqual(rip_all.label_in_drive("G:"), "DISC_5")
            self.assertEqual(rip_all.label_in_drive("F:"), "")
            self.assertIsNone(rip_all.label_in_drive("J:"))
        with mock.patch.object(rip_all.os, "name", "nt"), mock.patch.object(rip_all, "windows_drives", lambda: None):
            self.assertIsNone(rip_all.label_in_drive("G:"))

    def test_clean_but_short_titles_arent_read_again(self):
        # Gilmore Girls S1 D3 (2026-11-29): no read errors, MakeMKV left out each episode's last
        # cell, the files came out shorter than the disc listed, and all four were re-read for nothing
        from unittest import mock
        info = "\n".join([
            'TCOUNT:2',
            'TINFO:0,9,0,"0:49:50"', 'TINFO:0,11,0,"1853505536"', 'TINFO:0,27,0,"ep_t00.mkv"', 'TINFO:0,8,0,"6"',
            'TINFO:1,9,0,"0:48:16"', 'TINFO:1,11,0,"1784246272"', 'TINFO:1,27,0,"ep_t01.mkv"', 'TINFO:1,8,0,"6"',
        ])
        calls = []

        def fake(cfg, args, device=None, on_phase=None, logfile=None, **kw):
            calls.append(args)
            if "mkv" in args:
                out = Path(args[-1])
                for n in ("ep_t00.mkv", "ep_t01.mkv"):
                    (out / n).write_bytes(b"x" * 100)
                if logfile:
                    Path(logfile).write_text('MSG:3038,16777216,2,"Cells 7-7 were removed from title end"\n'
                                             'MSG:5036,260,1,"Copy complete. 2 titles saved."\n')
                return 0, 'MSG:5036,260,1,"Copy complete. 2 titles saved."'
            return 0, info
        drive = {"index": 1, "loaded": True, "drive_name": "", "disc_label": "GILMORE_GIRLS_S1_US_D3", "device": "G:"}
        with mock.patch.object(rip_all, "run_makemkv", fake), \
                mock.patch.object(rip_all, "title_complete", lambda cfg, path, t: False), \
                mock.patch.object(rip_all, "check_before_rip", lambda *a, **k: None, create=True):
            try:
                rip_all.rip_disc(self.cfg, drive)
            except Exception:
                pass  # what happens after the rip (naming etc.) isn't what's tested here
        mkv_runs = [a for a in calls if "mkv" in a]
        self.assertEqual(len(mkv_runs), 1, calls)


if __name__ == "__main__":
    unittest.main()
