"""
test_read_errors.py - the kinds of read error MakeMKV reports on a damaged disc (issue #99), and
the opt-in limit that stops a disc early instead of grinding through repeated errors.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APPDATA", tempfile.mkdtemp())

import rip_all  # noqa: E402

MEDIUM = ('MSG:2003,0,3,"Error \'Scsi error - MEDIUM ERROR:L-EC UNCORRECTABLE ERROR\' occurred while reading '
          '\'/VIDEO_TS/VTS_15_1.VOB\' at offset \'1048576\'","Error \'%1\' occurred while reading \'%2\' at offset '
          '\'%3\'","Scsi error - MEDIUM ERROR:L-EC UNCORRECTABLE ERROR","/VIDEO_TS/VTS_15_1.VOB","1048576"')
HARDWARE = ('MSG:2003,0,3,"Error \'Scsi error - HARDWARE ERROR:TRACKING SERVO FAILURE\' occurred while reading '
            '\'/BDMV/STREAM/00010.m2ts\' at offset \'0\'","","","",""')
OS_ERR = ('MSG:2003,0,3,"Error \'OS error - The request could not be performed because of an I/O device error\' '
          'occurred while reading \'/BDMV/STREAM/00011.m2ts\' at offset \'0\'","","","",""')
HASH = 'MSG:2004,0,3,"Hash check failed for file \'00012.m2ts\' at offset 6230016, file is corrupt or damaged","","","",""'
ODD = ('MSG:2003,0,3,"Error \'Some new thing - SPINDLE WOBBLE\' occurred while reading \'/BDMV/STREAM/00013.m2ts\' '
       'at offset \'0\'","","","",""')
OTHER_DRIVE = 'MSG:2003,0,3,"Error \'Scsi error - MEDIUM ERROR:NO SEEK COMPLETE\' occurred while reading \'D:\'","","",""'
NOT_AN_ERROR = 'MSG:5005,128,1,"1 titles saved","%1 titles saved","1"'


class Kinds(unittest.TestCase):
    def log(self, *lines: str) -> Path:
        p = Path(tempfile.mkdtemp()) / "rip.log"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return p

    def test_each_kind_is_kept_apart(self):
        errs = rip_all.read_errors(self.log(MEDIUM, MEDIUM, HARDWARE, OS_ERR, HASH, NOT_AN_ERROR))
        self.assertEqual(errs["count"], 5)
        kinds = {k["kind"]: k for k in errs["kinds"]}
        self.assertEqual(set(kinds), {"medium", "hardware", "os", "hash"})
        self.assertEqual(errs["kinds"][0]["kind"], "medium")  # most common first
        self.assertEqual(kinds["medium"]["count"], 2)
        self.assertEqual(kinds["medium"]["details"], ["L-EC UNCORRECTABLE ERROR"])
        self.assertEqual(kinds["medium"]["files"], ["/VIDEO_TS/VTS_15_1.VOB"])
        self.assertEqual(kinds["hardware"]["details"], ["TRACKING SERVO FAILURE"])
        self.assertIn("00012.m2ts", kinds["hash"]["files"][0])
        self.assertEqual(errs["files"][0], "/VIDEO_TS/VTS_15_1.VOB")

    def test_hints_dont_claim_a_scratch_as_proof(self):
        label, hint = rip_all.READ_ERROR_KINDS["medium"]
        self.assertEqual(label, "Medium error")
        self.assertIn("Often", hint)
        self.assertIn("drive", hint)

    def test_unknown_errors_keep_makemkvs_words(self):
        errs = rip_all.read_errors(self.log(ODD))
        self.assertEqual(errs["kinds"][0]["kind"], "other")
        self.assertIn("SPINDLE WOBBLE", errs["kinds"][0]["examples"][0])

    def test_other_drives_errors_are_left_out(self):
        self.assertIsNone(rip_all.read_error(OTHER_DRIVE))
        self.assertEqual(rip_all.read_errors(self.log(OTHER_DRIVE, NOT_AN_ERROR))["count"], 0)

    def test_missing_log(self):
        self.assertEqual(rip_all.read_errors(Path(tempfile.mkdtemp()) / "nope.log"),
                         {"count": 0, "files": [], "kinds": []})

    def test_kinds_are_kept_with_the_damaged_disc(self):
        root = Path(tempfile.mkdtemp())
        kinds = rip_all.read_errors(self.log(MEDIUM))["kinds"]
        rip_all.note_damaged({"output_root": str(root)}, "BOONDOCKS_SEASON_ONE_DISC_ONE", root / "x", 1, 0,
                             ["/VIDEO_TS/VTS_15_1.VOB"], "", kinds)
        row = json.loads((root / rip_all.DAMAGED).read_text())[0]
        self.assertEqual(row["error_kinds"][0]["label"], "Medium error")
        self.assertIsNone(row["stopped_early"])


INFO = "\n".join([
    'TCOUNT:3',
    'TINFO:0,9,0,"0:22:00"', 'TINFO:0,11,0,"1000000000"', 'TINFO:0,27,0,"ep_t00.mkv"', 'TINFO:0,8,0,"6"',
    'TINFO:1,9,0,"0:22:00"', 'TINFO:1,11,0,"1000000000"', 'TINFO:1,27,0,"ep_t01.mkv"', 'TINFO:1,8,0,"6"',
    'TINFO:2,9,0,"0:22:00"', 'TINFO:2,11,0,"1000000000"', 'TINFO:2,27,0,"ep_t02.mkv"', 'TINFO:2,8,0,"6"',
])


class Limit(unittest.TestCase):
    """A disc with 4 read errors in each of its 3 titles: ripped in one pass, then the 2 short ones
    one at a time."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.cfg = {"output_root": str(self.root), "min_length_seconds": 120, "retry_failed_titles": True,
                    "eject_when_done": False}
        rip_all.STATUS.clear()
        self.mkv_runs, self.terminated = [], []

    def rip(self, **cfg):
        def fake(cfg, args, device=None, on_phase=None, logfile=None, on_line=None, **kw):
            if "mkv" not in args:
                return 0, INFO
            self.mkv_runs.append(args)
            out, n = Path(args[-1]), args[-2]
            proc = mock.Mock()
            proc.terminate.side_effect = lambda: self.terminated.append(n)
            lines = []
            with open(logfile, "a", encoding="utf-8") as fh:
                for t in (["0", "1", "2"] if n == "all" else [n]):
                    if self.terminated:
                        break
                    (out / f"ep_t0{t}.mkv").write_bytes(b"x" * 100)
                    for ln in [MEDIUM] * 4:
                        lines.append(ln)
                        fh.write(ln + "\n")
                        if on_line:
                            on_line(ln, proc)
                            if self.terminated:
                                break
            return 0, "\n".join(lines)
        drive = {"index": 1, "loaded": True, "drive_name": "", "disc_label": "BOONDOCKS_S1_D1", "device": "G:"}
        with mock.patch.object(rip_all, "run_makemkv", fake), \
                mock.patch.object(rip_all, "title_complete", lambda cfg, path, t: t["title_id"] == 0):
            return rip_all.rip_disc({**self.cfg, **cfg}, drive)

    def test_off_by_default_keeps_ripping_and_retries(self):
        self.assertEqual(rip_all.read_error_limit({}), 0)
        disc = self.rip()
        self.assertNotIn("stopped_early", disc)
        self.assertEqual(len(self.mkv_runs), 3)  # one pass, then the 2 short titles once more
        self.assertEqual(self.terminated, [])

    def test_limit_stops_the_disc_and_doesnt_retry(self):
        disc = self.rip(stop_after_read_errors=6)
        self.assertEqual(len(self.mkv_runs), 1)  # 4 errors in title 0, the 6th in title 1: no retry
        self.assertEqual(self.terminated, ["all"])
        folder = next(p for p in self.root.iterdir() if p.is_dir())
        self.assertFalse((folder / "ep_t02.mkv").exists())  # never started
        self.assertEqual(disc["stopped_early"]["limit"], 6)
        self.assertEqual(disc["stopped_early"]["errors"], 6)
        self.assertIn("MEDIUM ERROR", disc["stopped_early"]["trigger"])
        self.assertEqual(disc["status"], "check")
        self.assertEqual((disc["titles_saved"], disc["titles_failed"]), (1, 2))  # title 0 kept
        st = rip_all.STATUS["G:"]
        self.assertEqual(st["state"], "check")
        self.assertIn("read-error limit", st["message"])
        row = json.loads((self.root / rip_all.DAMAGED).read_text())[0]
        self.assertEqual(row["stopped_early"]["limit"], 6)
        self.assertIn("read-error limit", row["problem"])
        self.assertTrue(rip_all.already_ripped(self.cfg, "BOONDOCKS_S1_D1"))  # not started again by itself

    def test_stopped_disc_with_nothing_saved_isnt_ripped_again_by_itself(self):
        folder = self.root / "BOONDOCKS_S1_D1__20261224-100000"
        folder.mkdir()
        (folder / "disc_info.json").write_text(json.dumps({"titles_saved": 0, "stopped_early": {"limit": 1}}))
        self.assertFalse(rip_all.saved_nothing(folder))
        (folder / "disc_info.json").write_text(json.dumps({"titles_saved": 0}))
        self.assertTrue(rip_all.saved_nothing(folder))

    def test_retry_counts_towards_the_limit(self):
        disc = self.rip(stop_after_read_errors=13)  # 12 in the first pass, the 13th in the retry
        self.assertEqual(len(self.mkv_runs), 2)
        self.assertEqual(self.terminated, ["1"])
        self.assertEqual(disc["stopped_early"]["errors"], 13)


if __name__ == "__main__":
    unittest.main()
