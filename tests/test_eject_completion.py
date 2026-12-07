"""An automatic eject failure must not prevent completed rips from being named/filed."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({})
import music
import processes
import rip_all


class EjectCompletion(unittest.TestCase):
    def test_completed_rips_survive_eject_errors(self):
        for audio in (False, True):
            for error in (OSError('Drive is busy'),
                          subprocess.TimeoutExpired('eject', 30),
                          subprocess.CalledProcessError(1, 'powershell')):
                with self.subTest(audio=audio, error=type(error).__name__), \
                        tempfile.TemporaryDirectory() as root, ExitStack() as stack:
                    cfg = {**rip_all.DEFAULT_CONFIG, 'output_root': root,
                           'eject_when_done': True, 'retry_failed_titles': False,
                           'skip_duplicate_features': False, 'choose_titles': False}
                    drive = {'device': 'E:', 'disc_label': 'TEST', 'drive_name': 'Fixture',
                             'index': 0, 'audio': audio,
                             'toc': {'first': 1, 'last': 1, 'offsets': [150], 'leadout': 4650}}
                    done = Mock()
                    stack.enter_context(patch.object(rip_all, 'STATUS', {}))
                    stack.enter_context(patch.object(rip_all, 'ON_DONE', [done]))
                    eject = stack.enter_context(patch.object(rip_all, 'eject', side_effect=error))
                    log = stack.enter_context(patch.object(rip_all, 'log'))
                    stack.enter_context(patch.object(rip_all, 'record_disc_metadata'))
                    if audio:
                        stack.enter_context(patch('macos_support.media_device', return_value='E:'))
                        stack.enter_context(patch.object(music, 'find_cyanrip', return_value='cyanrip'))
                        stack.enter_context(patch.object(music, 'read_cdtext', return_value={}))
                        stack.enter_context(patch.object(music, 'drive_offset', return_value=0))
                        stack.enter_context(patch.object(music, 'flac_info', return_value={'seconds': 60}))
                        stack.enter_context(patch.object(rip_all, 'end_with_us'))

                        def spawn(args, cwd, **kwargs):
                            (Path(cwd) / 'rip' / '1.flac').write_bytes(b'flac fixture')
                            return Mock(stdout=io.BytesIO(b''), wait=Mock(return_value=0))

                        stack.enter_context(patch.object(processes, 'spawn', side_effect=spawn))
                    else:
                        def makemkv(cfg, args, **kwargs):
                            if args[1] == 'info':
                                return 0, 'TINFO:0,9,0,"0:01:00"\nTINFO:0,27,0,"t00.mkv"'
                            (Path(args[-1]) / 't00.mkv').write_bytes(b'mkv fixture')
                            return 0, '1 titles saved'

                        stack.enter_context(patch.object(rip_all, 'run_makemkv', side_effect=makemkv))
                    disc = rip_all.rip_disc(cfg, drive)
                    self.assertEqual(disc['status'], 'ok')
                    self.assertEqual(disc['titles_saved'], 1)
                    self.assertEqual(rip_all.STATUS['E:']['state'], 'done')
                    eject.assert_called_once_with('E:')
                    done.assert_called_once()
                    result, folder = done.call_args.args
                    self.assertIs(result, disc)
                    self.assertEqual(json.loads((folder / 'disc_info.json').read_text())['status'], 'ok')
                    self.assertTrue(any("couldn't eject after ripping" in call.args[0]
                                        for call in log.call_args_list))


if __name__ == '__main__':
    unittest.main()
