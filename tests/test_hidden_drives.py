"""Drives hidden on the Home page are never ripped from, and can be shown again (issue #110)."""
from contextlib import ExitStack
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({})
import identify
import linux_support
import music
import rip_all
import ripper
import web

ISO, REAL = "/dev/sr0", "/dev/sr1"


def drives():
    return [{"index": 0, "device": ISO, "loaded": True, "disc_label": "WINDOWS_ISO"},
            {"index": 1, "device": REAL, "loaded": True, "disc_label": "A_FILM"}]


class HiddenDrives(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("ON_TITLES", "ON_EJECT", "ON_DONE", "ON_LOW_SPACE", "ON_CHOOSE", "ON_ERROR"):
            self.stack.enter_context(patch.object(rip_all, name, []))
        identify.CONFIG_PATH.write_text(json.dumps({"tmdb_api_key": "keep me", "offer_error_reports": False}), encoding="utf-8")
        with patch.object(ripper.threading, "Thread"):
            self.ripper = ripper.Ripper(
                review=SimpleNamespace(RIP_ROOT=TMP / "rip", JOBS={}, UPDATING=False, list_plans=Mock(return_value=[])),
                notify=Mock(), weekly_recap=Mock(), setup_check=Mock(return_value=[]),
                job_stats=Mock(return_value={}), rips_in_progress=Mock(return_value=[]))
        self.ripper.cfg = {"output_root": str(TMP / "rip")}
        self.ripper.drives = drives()

    def config(self):
        return json.loads(identify.CONFIG_PATH.read_text(encoding="utf-8"))

    def shown(self):
        s = self.ripper.state()
        return [d["device"] for d in s["drives"]], [d["device"] for d in s["hidden_drives"]]

    def test_hide_and_show_again(self):
        self.assertEqual(self.shown(), ([ISO, REAL], []))
        self.assertEqual(self.ripper.hide_drive(ISO, True), "")
        self.assertEqual(self.shown(), ([REAL], [ISO]))
        self.assertEqual(self.config()["hidden_drives"], [ISO])
        self.assertEqual(self.config()["tmdb_api_key"], "keep me")
        self.assertEqual(self.ripper.cfg["hidden_drives"], [ISO])
        self.ripper.hide_drive(ISO, True)  # twice (a double click) saves it once
        self.assertEqual(self.config()["hidden_drives"], [ISO])
        self.assertEqual(self.ripper.hide_drive(ISO, False), "")
        self.assertEqual(self.shown(), ([ISO, REAL], []))
        self.assertEqual(self.config()["hidden_drives"], [])
        self.assertEqual(rip_all.DEFAULT_CONFIG["hidden_drives"], [])

    def test_ripping_drive_stays_in_view(self):
        self.ripper.busy.add(ISO)
        self.assertIn("ripping", self.ripper.hide_drive(ISO, True))
        self.assertNotIn("hidden_drives", self.config())
        self.ripper.drives[0]["hidden"] = True  # hidden just as its rip was starting
        self.assertEqual(self.shown(), ([ISO, REAL], []))

    def test_unknown_drive_is_refused(self):
        self.assertIn("isn't connected", self.ripper.hide_drive("/dev/sr9", True))
        self.assertNotIn("hidden_drives", self.config())

    def test_scan_marks_hidden_drives_without_reading_them(self):
        found = drives()
        found[0]["audio"] = found[1]["audio"] = True
        with patch.object(rip_all.sys, "platform", "linux"), patch.object(rip_all.os, "name", "posix"), \
                patch.object(linux_support, "scan_drives", return_value=found), \
                patch.object(music, "label_drive") as read:
            got = rip_all.scan_drives({"hidden_drives": [ISO]})
        self.assertEqual([bool(d.get("hidden")) for d in got], [True, False])
        self.assertEqual([c.args[0]["device"] for c in read.call_args_list], [REAL])

    def test_windows_letters_match_however_they_are_written(self):
        with patch.object(rip_all.os, "name", "nt"):
            self.assertTrue(rip_all.same_device("e:\\", "E:"))
            self.assertFalse(rip_all.same_device("E:", "F:"))

    def test_hidden_drive_is_never_ripped(self):
        found, outcomes, busy = drives(), [], set()
        found[0]["hidden"] = True
        with patch.object(rip_all, "scan_drives", return_value=found), \
                patch.object(rip_all, "already_ripped", return_value=False), \
                patch.object(rip_all, "low_space", return_value=""), \
                patch.object(rip_all, "same_disc_elsewhere", return_value=False), \
                patch.object(rip_all, "acquire_lock", return_value=Mock()) as lock, \
                patch.object(rip_all.threading, "Thread"):
            rip_all.rip_loaded({}, busy, {}, outcomes=outcomes, force={ISO})
        self.assertEqual(busy, {REAL})
        self.assertEqual([o["device"] for o in outcomes], [REAL])
        lock.assert_called_once()

    def test_page_actions(self):
        services = SimpleNamespace(lifecycle=SimpleNamespace(ripper=self.ripper))
        def post(action, device):
            handler = object.__new__(web.make_handler(services))
            handler.path, handler.headers, handler.send = "/api/rip", {}, Mock()
            handler.body = lambda: {"action": action, "device": device}
            handler.do_POST()
            return handler.send.call_args.args[1]
        r = post("hide_drive", ISO)
        self.assertTrue(r["ok"])
        self.assertEqual(r["hidden_drives"], [{"device": ISO, "loaded": True, "label": "WINDOWS_ISO"}])
        self.assertEqual(post("show_drive", ISO)["hidden_drives"], [])
        self.assertIn("error", post("hide_drive", "/dev/sr9"))

    @unittest.skipUnless(shutil.which("node"), "Node required for UI regression tests")
    def test_page(self):
        subprocess.run(["node", str(Path(__file__).with_name("hidden_drives_ui.cjs"))], check=True)


if __name__ == "__main__":
    unittest.main()
