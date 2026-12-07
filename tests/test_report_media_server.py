"""A Jellyfin library report must not request Plex credentials or contact Plex."""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import discs
discs.setup_env({})
import app
import plex

class ReportMediaServer(unittest.TestCase):
    def test_non_plex_server_does_not_call_plex_even_with_old_credentials(self):
        for server,label in [('jellyfin','Jellyfin'),('emby','Emby'),('kodi','Kodi')]:
            with self.subTest(server=server),patch.object(plex,'audit') as audit:
                result=app.report_media_server({'media_server':server,'plex_url':'https://old.test','plex_token':'old'})
                self.assertEqual(result,{'unsupported':True,'server_name':label})
                audit.assert_not_called()
    def test_plex_still_reports_missing_setup_and_audit_results(self):
        for result in ({'off':True},{'movies':[],'shows':[]}):
            with patch.object(plex,'audit',return_value=result):
                self.assertEqual(app.report_media_server({'media_server':'plex'}),result)
    def test_plex_failure_is_reported_without_losing_library_report(self):
        with patch.object(plex,'audit',side_effect=OSError('unreachable')):
            self.assertEqual(app.report_media_server({'media_server':'plex'}),{'error':'unreachable'})
if __name__=='__main__': unittest.main()
