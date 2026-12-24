"""
test_dvd_mode.py - DVDs that MakeMKV's Auto mode can't open (The Matrix, issue #119): Shelfrip tries
the CellTrim and CellFull DVD opening modes, and always puts the user's own MakeMKV setting back.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APPDATA", tempfile.mkdtemp())

import dvd_mode  # noqa: E402
import rip_all  # noqa: E402

FAILED = 'MSG:5010,0,0,"Failed to open disc","Failed to open disc"\nTCOUNT:0'
OPENED = 'TCOUNT:1\nTINFO:0,9,0,"2:16:08"\nTINFO:0,11,0,"7000000000"\nTINFO:0,27,0,"The_Matrix_t00.mkv"'


class Isolated(unittest.TestCase):
    """Each test gets its own settings.conf and data folder (never the real MakeMKV settings)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.conf = self.dir / ".MakeMKV" / "settings.conf"
        patches = [mock.patch.object(dvd_mode, "REGISTRY", False),
                   mock.patch.object(dvd_mode, "settings_file", lambda: self.conf),
                   mock.patch.object(dvd_mode.paths, "DATA_DIR", self.dir / "data")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class Setting(Isolated):
    def test_reads_and_writes_settings_conf(self):
        self.assertIsNone(dvd_mode.read_value())
        self.conf.parent.mkdir()
        self.conf.write_text('app_Key = "T-abc"\ndvd_SPRemoveMethod = "1"\n')
        self.assertEqual(dvd_mode.read_value(), "1")
        dvd_mode.write_value("2")
        self.assertEqual(self.conf.read_text(), 'app_Key = "T-abc"\ndvd_SPRemoveMethod = "2"\n')
        dvd_mode.write_value(None)
        self.assertEqual(self.conf.read_text(), 'app_Key = "T-abc"\n')  # the key is kept

    @unittest.skipUnless(os.name == "nt", "the Windows registry")
    def test_registry(self):
        import winreg
        with mock.patch.object(dvd_mode, "REGISTRY", True), \
                mock.patch.object(dvd_mode, "REG_PATH", r"Software\ShelfripTest\MakeMKV"):
            self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, r"Software\ShelfripTest")
            self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, r"Software\ShelfripTest\MakeMKV")
            self.assertIsNone(dvd_mode.read_value())
            applied = dvd_mode.Applied("celltrim")
            applied.apply()
            self.assertEqual(dvd_mode.read_value(), "2")
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, dvd_mode.REG_PATH) as key:
                self.assertEqual(winreg.QueryValueEx(key, dvd_mode.KEY)[1], winreg.REG_SZ)
            applied.release()
            self.assertIsNone(dvd_mode.read_value())

    def test_applied_puts_the_users_mode_back(self):
        applied = dvd_mode.Applied("cellfull")
        applied.apply()
        self.assertEqual(dvd_mode.read_value(), "3")
        self.assertTrue(dvd_mode.note_path().exists())
        applied.release()
        applied.release()  # twice is harmless
        self.assertIsNone(dvd_mode.read_value())
        self.assertFalse(dvd_mode.note_path().exists())
        self.assertFalse(dvd_mode.LOCK.locked())

    def test_a_crash_is_undone_before_the_next_rip(self):
        self.conf.parent.mkdir()
        self.conf.write_text('dvd_SPRemoveMethod = "1"\n')
        dvd_mode.Applied("celltrim").apply()
        dvd_mode.LOCK.release()  # Shelfrip "crashed" here: the mode is still CellTrim
        self.assertEqual(dvd_mode.read_value(), "2")
        dvd_mode.wait_turn()
        self.assertEqual(dvd_mode.read_value(), "1")
        self.assertFalse(dvd_mode.note_path().exists())

    def test_is_dvd(self):
        root = self.dir / "disc"
        (root / "VIDEO_TS").mkdir(parents=True)
        self.assertTrue(dvd_mode.is_dvd("", str(root)))
        (root / "BDMV").mkdir()
        self.assertFalse(dvd_mode.is_dvd("", str(root)))
        self.assertTrue(dvd_mode.is_dvd('DRV:0,2,999,1,"DVD+R-DL","MATRIX","/dev/sr0"\nMSG:..."DVD"', None))
        self.assertFalse(dvd_mode.is_dvd(FAILED, None))


def fake_makemkvcon(conf: Path, seen: Path) -> str:
    """Notes the DVD mode it was started in, then prints an opened disc."""
    f = conf.parent.parent / "makemkvcon"
    f.write_text(f"#!{sys.executable}\n" + textwrap.dedent(f"""
        import pathlib, time
        conf = pathlib.Path({str(conf)!r})
        pathlib.Path({str(seen)!r}).write_text(conf.read_text() if conf.exists() else "")
        print("TCOUNT:1", flush=True)
        time.sleep(0.3)
        print("TINFO:0,9,0,\\"1:00:00\\"", flush=True)
    """))
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return str(f)


@unittest.skipIf(os.name == "nt", "uses a shebang script as a stand-in for makemkvcon")
class RunInMode(Isolated):
    def test_mode_is_set_for_the_start_and_put_back_once_opened(self):
        seen = self.dir / "seen.txt"
        self.conf.parent.mkdir()
        self.conf.write_text('dvd_SPRemoveMethod = "1"\n')
        exe = fake_makemkvcon(self.conf, seen)
        rc, out = rip_all.run_makemkv({"makemkvcon_path": exe}, ["info", "disc:0"], dvd_mode="celltrim")
        self.assertEqual(rc, 0)
        self.assertIn('dvd_SPRemoveMethod = "2"', seen.read_text())
        self.assertEqual(dvd_mode.read_value(), "1")
        self.assertFalse(dvd_mode.LOCK.locked())

    def test_other_drives_wait_until_the_disc_is_open(self):
        seen = self.dir / "seen.txt"
        exe = fake_makemkvcon(self.conf, seen)
        applied = dvd_mode.Applied("celltrim")
        applied.apply()
        other = threading.Thread(target=rip_all.run_makemkv, args=({"makemkvcon_path": exe}, ["info", "disc:1"]))
        other.start()
        other.join(0.5)
        self.assertTrue(other.is_alive())  # waiting: it would have opened its disc in CellTrim
        self.assertFalse(seen.exists())
        applied.release()
        other.join(5)
        self.assertNotIn("dvd_SPRemoveMethod", seen.read_text())


class RipDisc(Isolated):
    def setUp(self):
        super().setUp()
        self.cfg = {"output_root": str(self.dir / "rips"), "min_length_seconds": 120, "makemkvcon_path": "x"}
        self.drive = {"index": 1, "loaded": True, "drive_name": "", "disc_label": "THE_MATRIX", "device": "G:"}
        rip_all.STATUS.pop("G:", None)
        root = self.dir / "mnt"
        (root / "VIDEO_TS").mkdir(parents=True)
        p = mock.patch("discdb.mounted_root", lambda dev: str(root))
        p.start()
        self.addCleanup(p.stop)

    def scan(self, answers: dict):
        calls = []

        def fake(cfg, args, dvd_mode="", **kw):
            calls.append(("mkv" if "mkv" in args else args[-2], dvd_mode))
            return 0, answers.get(dvd_mode, FAILED)
        return calls, fake

    def test_celltrim_opens_the_matrix(self):
        calls, fake = self.scan({"celltrim": OPENED})
        with mock.patch.object(rip_all, "run_makemkv", fake):
            mode, info, disc, tried = rip_all.try_dvd_modes(self.cfg, self.drive, "dev:G:", "120", self.dir, FAILED,
                                                           None, 300)
        self.assertEqual((mode, tried), ("celltrim", ["CellTrim"]))
        self.assertEqual(len(disc["titles"]), 1)
        self.assertEqual(calls, [("info", "celltrim")])
        self.assertIn("TCOUNT:1", (self.dir / "makemkv_info.txt").read_text())

    def test_whole_rip_uses_the_mode_that_opened_it(self):
        calls, fake = self.scan({"cellfull": OPENED})
        with mock.patch.object(rip_all, "run_makemkv", fake), mock.patch.object(rip_all.time, "sleep", lambda s: None), \
                mock.patch.object(rip_all, "label_in_drive", lambda dev: "THE_MATRIX"), \
                mock.patch.object(rip_all, "record_disc_metadata", lambda *a: None), \
                mock.patch.object(rip_all, "eject", lambda dev: None):
            try:
                rip_all.rip_disc(self.cfg, self.drive)
            except Exception:
                pass  # the fake rip writes no files; only the MakeMKV runs matter here
        self.assertEqual(calls[:4], [("info", ""), ("info", ""), ("info", "celltrim"), ("info", "cellfull")])
        self.assertIn("mkv", [a for a, _ in calls[4:]])
        self.assertTrue(all(m == "cellfull" for _, m in calls[4:]))

    def test_none_work_says_what_was_tried(self):
        calls, fake = self.scan({})
        with mock.patch.object(rip_all, "run_makemkv", fake), mock.patch.object(rip_all.time, "sleep", lambda s: None), \
                mock.patch.object(rip_all, "label_in_drive", lambda dev: "THE_MATRIX"):
            self.assertEqual(rip_all.rip_disc(self.cfg, self.drive), {})
        self.assertEqual([m for _, m in calls], ["", "", "celltrim", "cellfull"])
        msg = rip_all.STATUS["G:"]["message"]
        self.assertIn("Failed to open disc", msg)
        self.assertIn("CellTrim and CellFull", msg)

    def test_setting_off_or_blu_ray_skips_the_modes(self):
        calls, fake = self.scan({"celltrim": OPENED})
        with mock.patch.object(rip_all, "run_makemkv", fake):
            off = rip_all.try_dvd_modes({**self.cfg, "try_dvd_modes": False}, self.drive, "dev:G:", "120",
                                        self.dir, FAILED, None, 300)
            with mock.patch("discdb.mounted_root", lambda dev: None):
                bd = rip_all.try_dvd_modes(self.cfg, self.drive, "dev:G:", "120", self.dir, FAILED, None, 300)
        self.assertEqual((off[0], bd[0], calls), ("", "", []))

    def test_users_own_mode_isnt_tried_again(self):
        self.conf.parent.mkdir()
        self.conf.write_text('dvd_SPRemoveMethod = "2"\n')  # already CellTrim
        calls, fake = self.scan({"cellfull": OPENED})
        with mock.patch.object(rip_all, "run_makemkv", fake):
            mode = rip_all.try_dvd_modes(self.cfg, self.drive, "dev:G:", "120", self.dir, FAILED, None, 300)[0]
        self.assertEqual((mode, calls), ("cellfull", [("info", "cellfull")]))


if __name__ == "__main__":
    unittest.main()
