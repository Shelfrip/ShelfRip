"""Disc identity remains separate from episode numbering and file destinations."""
import copy
import http.client
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import discs
TMP = discs.setup_env({})
import app
import identify
import review


class DiscNumbers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / 'NARUTO_D2'
        self.folder.mkdir()
        self.plan = {'kind':'tv','title':'Naruto','season':1,'disc_label':'Naruto_D2',
                     'status':'proposed','library_dir':'Shows/Naruto', 'items':[
                         {'source':'t00.mkv','name':'Custom s01e06','season':1,'episode':6,'episodes':[6],
                          'role':'episode','action':'move','dest_dir':'Shows/Naruto/Season 1'}]}
        self.path = self.folder / 'plan.json'
        self.path.write_text(json.dumps(self.plan))
        (self.folder / 't00.mkv').write_bytes(b'video fixture')

    def test_label_guesses_are_not_invented_from_seasons_or_years(self):
        for label, expected in [('Naruto_D2',2),('SHOW_S1D3',3),('SHOW_DISC_TWO',2),
                                ('FILM_2001',None),('SHOW_S4',None),('',None),('SHOW_D0',None)]:
            info = identify.disc_number_info({},label)
            self.assertEqual(info['disc_number'],expected,label)
            self.assertFalse(info['disc_number_confirmed'])
        self.assertEqual(identify.disc_number_info({'kind':'music','disc':2},'ALBUM_D2'),{})

    def test_database_names_have_distinct_provenance_and_unknown_falls_back(self):
        info = identify.database_disc_number('Disc 3')
        self.assertEqual(info['disc_number'],3)
        self.assertEqual(info['disc_number_source'],'database')
        self.assertFalse(info['disc_number_confirmed'])
        self.assertEqual(identify.disc_number_info(identify.database_disc_number('Blu-ray'),'SHOW_D2')['disc_number'],2)

    def test_correction_only_changes_identity_and_review_hold(self):
        result = review.set_disc_number(self.folder,'3')
        saved = json.loads(self.path.read_text())
        self.assertEqual(result,{'disc_number':3,'disc_number_source':'user','disc_number_confirmed':True})
        self.assertTrue(saved['hold'])
        self.assertTrue(saved['edited'])
        for key,value in self.plan.items(): self.assertEqual(saved[key],value,key)
        self.assertEqual((self.folder / 't00.mkv').read_bytes(),b'video fixture')
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),['plan.json','t00.mkv'])

    def test_explicit_unknown_survives_saving_reloading_and_rematching(self):
        review.set_disc_number(self.folder,None)
        saved = json.loads(self.path.read_text())
        self.assertIsNone(identify.disc_number_info(saved)['disc_number'])
        rematched = copy.deepcopy(self.plan)
        review.keep_disc_number(saved,rematched)
        review.save_plan(self.folder,rematched)
        self.assertIsNone(json.loads(self.path.read_text())['disc_number'])
        self.assertEqual(rematched['items'],self.plan['items'])

    def test_invalid_values_do_not_write_and_active_or_filed_media_is_rejected(self):
        before = self.path.read_bytes()
        for value in [0,-1,1000,1.5,True,'2.0','<script>',{},'']:
            with self.assertRaises(ValueError): review.set_disc_number(self.folder,value)
            self.assertEqual(self.path.read_bytes(),before)
        with patch.dict(review.JOBS,{self.folder.name:{'state':'running'}}):
            with self.assertRaises(ValueError): review.set_disc_number(self.folder,2)
        for changed in ({'status':'filed'},{'filing':{'started':1}}, {'kind':'music'},
                        {'items':[{'filed_to':'existing/video.mkv'}]}):
            self.path.write_text(json.dumps({**self.plan,**changed}))
            before = self.path.read_bytes()
            with self.assertRaises(ValueError): review.set_disc_number(self.folder,2)
            self.assertEqual(self.path.read_bytes(),before)

    def test_old_plans_are_exposed_with_a_guess_without_rewriting(self):
        before = self.path.read_bytes()
        with patch.object(review,'RIP_ROOT',self.folder.parent),patch.object(review,'season_files',return_value=[]):
            plans = review.list_plans()
        self.assertEqual(plans[0]['disc_number'],2)
        self.assertFalse(plans[0]['disc_number_confirmed'])
        self.assertEqual(self.path.read_bytes(),before)

    def test_drive_state_uses_saved_correction_and_retains_it_after_filing(self):
        ripper = app.Ripper.__new__(app.Ripper)
        ripper.drives = [{'device':'fixture-drive','loaded':True,'disc_label':'Naruto_D2'}]
        ripper.busy = {}; ripper.finished = {}; ripper.match = {}; ripper.auto = False; ripper.error = ''
        ripper.rip_request = {}
        plan = {**self.plan,'folder':self.folder.name,'disc_number':4,
                'disc_number_source':'user','disc_number_confirmed':True}
        with ExitStack() as stack:
            plans = stack.enter_context(patch.object(review,'list_plans',return_value=[plan]))
            stack.enter_context(patch.object(review,'filing_status',return_value=None))
            stack.enter_context(patch.object(app,'setup_check',return_value=[]))
            stack.enter_context(patch.object(app,'rips_in_progress',return_value=[]))
            stack.enter_context(patch.object(app,'job_stats',return_value={}))
            stack.enter_context(patch.object(app,'_LEFT',{'t':time.time(),'n':0,'gui':False}))
            stack.enter_context(patch.object(app.trouble,'pending',return_value=[]))
            state = ripper.state()['drives'][0]
            self.assertEqual(state['disc_number'],4)
            self.assertTrue(state['disc_number_confirmed'])
            plans.return_value = []
            self.assertEqual(ripper.state()['drives'][0]['disc_number'],4)
            ripper.drives[0]['loaded'] = False
            ripper.drives[0]['disc_label'] = ''
            self.assertNotIn('disc_number',ripper.state()['drives'][0])

    def test_http_correction_and_origin_guard(self):
        server = ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        worker = threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True)
        worker.start()
        try:
            with patch.object(review,'PORT',server.server_port),patch.object(review,'RIP_ROOT',self.folder.parent):
                def request(number,origin=None):
                    conn = http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                    try:
                        conn.request('POST','/api/discnumber',json.dumps({'folder':self.folder.name,'number':number}),
                                     {'Origin':origin} if origin else {})
                        response = conn.getresponse()
                        return response.status,json.loads(response.read())
                    finally: conn.close()
                self.assertEqual(request(3,'https://evil.example')[0],403)
                code,body = request(3)
                self.assertEqual(code,200)
                self.assertEqual(body['disc_number_info']['disc_number'],3)
                self.assertEqual(json.loads(self.path.read_text())['items'],self.plan['items'])
                self.assertGreaterEqual(request('invalid')[0],400)
        finally:
            server.shutdown();server.server_close();worker.join()

    @unittest.skipUnless(shutil.which('node'),'Node required for UI regression tests')
    def test_actual_ui_renderers_and_correction_handler(self):
        subprocess.run(['node',str(Path(__file__).with_name('disc_number_ui.cjs'))],check=True)


if __name__ == '__main__':
    try: unittest.main()
    finally: shutil.rmtree(TMP,ignore_errors=True)
