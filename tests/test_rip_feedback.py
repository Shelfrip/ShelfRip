"""A manual rip request explains every admitted or skipped drive."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({})
import rip_all


class RipFeedback(unittest.TestCase):
    def test_mixed_drives(self):
        drives = [dict(device=f'/dev/sr{i}', loaded=True, disc_label=f'DISC{i}') for i in range(7)]
        drives[0]['loaded'] = False
        drives[1]['access_error'] = 'No read/write access. Grant optical-drive access.'
        results = []
        busy = {'/dev/sr2'}
        finished = {}
        with patch.object(rip_all, 'scan_drives', return_value=drives), \
             patch.object(rip_all, 'already_ripped', side_effect=lambda c,l,d=None: l == 'DISC3'), \
             patch.object(rip_all, 'low_space', side_effect=lambda c,d: 'Free more space.' if d['device'] == '/dev/sr4' else ''), \
             patch.object(rip_all, 'same_disc_elsewhere', return_value=False), \
             patch.object(rip_all, 'acquire_lock', side_effect=lambda c,d: None if d['device'] == '/dev/sr5' else Mock()), \
             patch.object(rip_all.threading, 'Thread') as thread:
            jobs = rip_all.rip_loaded({}, busy, finished, outcomes=results)
        self.assertEqual([r['state'] for r in results], ['skipped','failed','skipped','skipped','failed','skipped','started'])
        self.assertEqual(len(jobs), 1)
        thread.return_value.start.assert_called_once()
        self.assertIn('optical-drive', results[1]['message'])
        self.assertEqual(rip_all.STATUS['/dev/sr1']['label'], 'DISC1')
        self.assertIn('/dev/sr6', busy)

    def test_no_drives(self):
        results = []
        with patch.object(rip_all, 'scan_drives', return_value=[]):
            self.assertEqual(rip_all.rip_loaded({}, set(), {}, outcomes=results), [])
        self.assertEqual(results, [])


if __name__ == '__main__':
    unittest.main()
