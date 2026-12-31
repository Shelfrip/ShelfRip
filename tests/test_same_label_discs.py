"""Discs of a set that share a volume label (many DVDs are all DVDVIDEO) are told apart (#98)."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({})
import rip_all
import ripper

DISC1 = {"device": "/dev/sr1", "loaded": True, "disc_label": "DVDVIDEO", "disc_id": "2011-05-03-12-00-00-00 3929424"}
DISC2 = {"device": "/dev/sr1", "loaded": True, "disc_label": "DVDVIDEO", "disc_id": "2011-05-03-13-30-00-00 3811072"}


def rip_folder(root: Path, name: str, **info) -> Path:
    d = root / name
    d.mkdir()
    (d / "disc_info.json").write_text(json.dumps({"titles_saved": 9, "disc_label": "DVDVIDEO", **info}))
    (d / "t00.mkv").write_bytes(b"x")
    return d


class Ids(unittest.TestCase):
    def test_keys(self):
        self.assertEqual(rip_all.disc_key({"disc_label": "DVDVIDEO"}), "DVDVIDEO")
        self.assertTrue(rip_all.same_key(rip_all.disc_key(DISC1), rip_all.disc_key(dict(DISC1))))
        self.assertFalse(rip_all.same_key(rip_all.disc_key(DISC1), rip_all.disc_key(DISC2)))
        self.assertFalse(rip_all.same_key(None, rip_all.disc_key(DISC1)))
        # the OS reporting only part of the id (size, no serial yet) still fits the same disc
        self.assertTrue(rip_all.same_key("DVDVIDEO|3929424", rip_all.disc_key(DISC1)))
        self.assertFalse(rip_all.same_key("DVDVIDEO|3811072", rip_all.disc_key(DISC1)))
        # a key saved before this change (label only) still matches
        self.assertTrue(rip_all.same_key("DVDVIDEO", rip_all.disc_key(DISC1)))

    def test_windows_volume_id(self):
        out = Mock(stdout=json.dumps([{"DeviceID": "E:", "VolumeName": "DVDVIDEO",
                                       "VolumeSerialNumber": "4C3A12F0", "Size": "8047460352"}]))
        with patch.object(rip_all.subprocess, "run", return_value=out):
            d = rip_all.windows_drives()[0]
        self.assertEqual(d["disc_id"], "4C3A12F0 8047460352")
        self.assertEqual(rip_all.volume_id(None, None), "")


class AlreadyRipped(unittest.TestCase):
    def test_other_disc_with_the_same_label_is_not_already_ripped(self):
        with tempfile.TemporaryDirectory() as root:
            d = rip_folder(Path(root), "DVDVIDEO__20261224-100000", disc_id=DISC1["disc_id"])
            cfg = {"output_root": root}
            self.assertEqual(rip_all.already_ripped(cfg, "DVDVIDEO", dict(DISC1)), d.name)
            self.assertEqual(rip_all.already_ripped(cfg, "DVDVIDEO", dict(DISC2)), "")
            self.assertEqual(rip_all.already_ripped(cfg, "DVDVIDEO"), d.name)  # no drive: as before

    def test_filed_rip_of_disc_1_does_not_hide_disc_2(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "_Filed").mkdir()
            rip_folder(Path(root) / "_Filed", "DVDVIDEO__20261224-100000", disc_id=DISC1["disc_id"])
            self.assertEqual(rip_all.already_ripped({"output_root": root}, "DVDVIDEO", dict(DISC2)), "")

    def test_older_rip_without_an_id_uses_the_fingerprint(self):
        with tempfile.TemporaryDirectory() as root:
            d = rip_folder(Path(root), "DVDVIDEO__20261224-100000", content_hash="AAA")
            cfg = {"output_root": root}
            with patch.object(rip_all, "drive_fingerprint", return_value={"content_hash": "BBB"}):
                self.assertEqual(rip_all.already_ripped(cfg, "DVDVIDEO", dict(DISC2)), "")
            with patch.object(rip_all, "drive_fingerprint", return_value={"content_hash": "AAA"}):
                self.assertEqual(rip_all.already_ripped(cfg, "DVDVIDEO", dict(DISC2)), d.name)
            with patch.object(rip_all, "drive_fingerprint", return_value=None):  # can't tell: same as before
                self.assertEqual(rip_all.already_ripped(cfg, "DVDVIDEO", dict(DISC2)), d.name)

    def test_unfinished_rip_of_disc_1_is_not_resumed_for_disc_2(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root) / "DVDVIDEO__20261224-100000"
            d.mkdir()
            (d / "makemkv_info.txt").write_text("x")
            (d / "disc_id.txt").write_text(DISC1["disc_id"])
            with patch.object(rip_all.time, "time", return_value=4e9):
                self.assertIsNone(rip_all.partial_rip({"output_root": root}, "DVDVIDEO", dict(DISC2)))
                self.assertEqual(rip_all.partial_rip({"output_root": root}, "DVDVIDEO", dict(DISC1)), d)


class RipLoaded(unittest.TestCase):
    def run_once(self, drive, finished):
        busy = set()
        with patch.object(rip_all, "scan_drives", return_value=[dict(drive)]), \
             patch.object(rip_all, "already_ripped", return_value=""), \
             patch.object(rip_all, "low_space", return_value=""), \
             patch.object(rip_all, "same_disc_elsewhere", return_value=False), \
             patch.object(rip_all, "acquire_lock", return_value=Mock()), \
             patch.object(rip_all.threading, "Thread"):
            return rip_all.rip_loaded({}, busy, finished)

    def test_swap_between_polls_rips_disc_2(self):
        finished = {"/dev/sr1": rip_all.disc_key(DISC1)}  # disc 1 ripped, never seen empty
        self.assertEqual(self.run_once(DISC1, dict(finished)), [])
        self.assertEqual(len(self.run_once(DISC2, finished)), 1)
        self.assertEqual(finished["/dev/sr1"], rip_all.disc_key(DISC2))


class DriveCard(unittest.TestCase):
    def ripper(self):
        r = object.__new__(ripper.Ripper)
        r.busy, r.finished, r.held, r.match, r.seen = set(), {}, {}, {}, {}
        r.auto, r.error, r.rip_request, r.leftovers = False, "", {}, {"t": 1e18, "n": 0, "gui": False}
        r.wake = threading.Event()
        return r

    def test_swap_forgets_disc_1(self):
        r = self.ripper()
        r.forget_swapped([dict(DISC1)])
        r.finished["/dev/sr1"] = rip_all.disc_key(DISC1)
        r.match["/dev/sr1"] = {"label": "DVDVIDEO", "title": "Awkward."}
        rip_all.STATUS["/dev/sr1"] = {"label": "DVDVIDEO", "state": "done", "message": "9 titles ripped in 71 min"}
        r.forget_swapped([dict(DISC1)])  # same disc: kept
        self.assertIn("/dev/sr1", r.finished)
        r.forget_swapped([dict(DISC2)])
        self.assertNotIn("/dev/sr1", r.finished)
        self.assertNotIn("/dev/sr1", r.match)
        self.assertNotIn("/dev/sr1", rip_all.STATUS)

    def test_plan_of_disc_1_is_not_shown_for_disc_2(self):
        r = self.ripper()
        r.drives = [dict(DISC2)]
        r.finished["/dev/sr1"] = rip_all.disc_key(DISC1)
        plan = {"disc_label": "DVDVIDEO", "disc_id": DISC1["disc_id"], "kind": "tv", "title": "Awkward.",
                "season": 1, "folder": "DVDVIDEO__20261224-100000"}
        r.review = Mock(list_plans=Mock(return_value=[plan]), filing_status=Mock(return_value=None),
                        filed_label=Mock(return_value=False), RIP_ROOT=Path(TMP), JOBS={})
        r.setup_check, r.rips_in_progress = (lambda: []), (lambda root: [])
        r.job_stats = lambda w, b: {}
        with patch.object(ripper.trouble, "pending", return_value=[]):
            card = r.state()["drives"][0]
        self.assertFalse(card["already"])
        self.assertNotIn("match", card)
        r.drives = [dict(DISC1)]
        with patch.object(ripper.trouble, "pending", return_value=[]):
            card = r.state()["drives"][0]
        self.assertTrue(card["already"])
        self.assertEqual(card["match"]["how"], "named for review")


if __name__ == "__main__":
    unittest.main()
