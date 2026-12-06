"""Eject immediately invalidates the drive card without touching queued reviews."""
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({})
import app
import rip_all


class EjectRefresh(unittest.TestCase):
    def setUp(self):
        self.r = object.__new__(app.Ripper)
        self.disc = {'device':'/dev/sr0','loaded':True,'disc_label':'DISC','audio':False}
        self.other = {'device':'/dev/sr1','loaded':True,'disc_label':'OTHER'}
        self.r.drives = [self.disc, self.other]
        self.r.recent_ejects = {}
        self.r.finished = {'/dev/sr0':'DISC'}
        self.r.match = {'/dev/sr0':{'label':'DISC'}}
        self.r.held = {}
        self.r.wake = threading.Event()

    def test_success_clears_only_ejected_drive_and_wakes_scan(self):
        with patch.object(app.time, 'monotonic', return_value=10):
            self.r.after_eject('/dev/sr0')
            self.assertFalse(self.r.drives[0]['loaded'])
            self.assertEqual(self.r.drives[1], self.other)
            self.assertTrue(self.r.wake.is_set())
            self.assertNotIn('/dev/sr0', self.r.match)
            self.assertFalse(self.r.after_eject_scan([self.disc])[0]['loaded'])
            new = {**self.disc, 'disc_label':'NEW DISC'}
            self.assertEqual(self.r.after_eject_scan([new]), [new])

    def test_stale_suppression_expires(self):
        with patch.object(app.time, 'monotonic', return_value=10):
            self.r.after_eject('/dev/sr0')
        with patch.object(app.time, 'monotonic', return_value=16):
            self.assertEqual(self.r.after_eject_scan([self.disc]), [self.disc])
        self.assertFalse(self.r.recent_ejects)

    def test_unplug_stops_fast_polling(self):
        self.r.after_eject('/dev/sr0')
        self.assertEqual(self.r.after_eject_scan([]), [])
        self.assertFalse(self.r.recent_ejects)

    def test_failed_eject_does_not_clear_snapshot(self):
        import linux_support
        with patch.object(rip_all.sys, 'platform', 'linux'), \
             patch.object(rip_all, 'ON_EJECT', [self.r.after_eject]), \
             patch.object(linux_support, 'eject', side_effect=OSError('Drive is busy')):
            with self.assertRaises(OSError):
                rip_all.eject('/dev/sr0')
        self.assertTrue(self.r.drives[0]['loaded'])
        self.assertFalse(self.r.wake.is_set())


if __name__ == '__main__':
    unittest.main()
