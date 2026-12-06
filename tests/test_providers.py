"""Provider priority, remembered choices and preview-only TMDB changes."""
import copy
import http.client
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import discs
TMP=discs.setup_env({})
import app
import health
import identify
import providers
import review
import tvdb
import anidb


def plan():
    return {'kind':'tv','title':'Naruto','season':1,'tmdb_id':'42','disc_label':'NARUTO_S1_D1','status':'proposed',
            'library_dir':'Shows/Naruto','items':[{'source':'a.mkv','name':'Manual episode','role':'episode','episode':1,'episodes':[1],
                'season':1,'action':'move','dest_dir':'Shows/Naruto/Season 1','audio':[{'name':'Commentary'}]}]}


class Providers(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.saved=self.root/'provider_preferences.json'
        patcher=patch.object(providers,'PREFERENCES',self.saved);patcher.start();self.addCleanup(patcher.stop)
        self.cfg={**identify.DEFAULTS,'tvdb_enabled':True,'anidb_enabled':True,'provider_priority_tv':'tvdb,anidb,tmdb'}

    def test_priority_validation_and_profiles(self):
        self.assertEqual(providers.priority({},'anime'),['anidb','tvdb','tmdb'])
        self.assertEqual(providers.priority({'provider_priority_tv':' TVDB, tmdb '},'tv'),['tvdb','tmdb'])
        self.assertEqual(providers.priority({'provider_priority_tv':''},'tv'),[])
        for cfg in ({'provider_priority_tv':'tmdb,TMDB'},{'provider_priority_movie':'tvdb'},{'provider_priority_anime':'unknown'},{'provider_priority_tv':[]}):
            with self.assertRaises(ValueError): providers.validate_settings(cfg)
        self.assertIsNone(identify.tmdb_for({'tmdb_enabled':False,'tmdb_api_key':'should-not-be-used'}))

    def test_search_stops_at_first_provider_with_results(self):
        calls=[]
        class TV:
            def __init__(self,cfg): pass
            def search(self,q): calls.append('tvdb');return []
        class Anime:
            def __init__(self,cfg): pass
            def search(self,q): calls.append('anidb');return [{'id':'42','title':'Naruto'}]
        class TM:
            def search(self,*args): raise AssertionError('unnecessary fallback')
        with patch.object(tvdb,'Client',TV),patch.object(anidb,'Client',Anime):
            result=providers.search(self.cfg,TM(),'Naruto','tv')
        self.assertEqual(calls,['tvdb','anidb'])
        self.assertEqual(result['results'][0]['provider'],'anidb')
        self.assertEqual([a['state'] for a in result['attempts']],['empty','found'])

    def test_errors_are_redacted_disabled_providers_skipped_and_manual_override_scoped(self):
        class TM:
            def search(self,kind,q): return [{'id':42,'name':'Example','first_air_date':'2001-01-01'}]
        with patch.object(tvdb,'Client',side_effect=ValueError('key=super-secret')):
            result=providers.search({**self.cfg,'anidb_enabled':False},TM(),'Example','tv')
        self.assertEqual([a['state'] for a in result['attempts']],['error','disabled','found'])
        self.assertNotIn('super-secret',json.dumps(result))
        result=providers.search(self.cfg,TM(),'Example','tv','tmdb')
        self.assertEqual(len(result['attempts']),1)
        self.assertEqual(providers.search(self.cfg,TM(),'Example','movie','tvdb')['attempts'][0]['state'],'unsupported')
        with patch.object(anidb,'Client',side_effect=AssertionError('disabled')):
            result=providers.search({**self.cfg,'anidb_enabled':False},TM(),'Example','anime','anidb')
        self.assertEqual(result['results'],[])

    def test_numeric_ids_and_provider_namespaces(self):
        class TM:
            def tv(self,ident): return {'id':ident,'name':'Show'}
            def movie(self,ident): return {'id':ident,'title':'Movie'}
        self.assertEqual(providers.search(self.cfg,TM(),'42','tv','tmdb')['results'][0]['title'],'Show')
        self.assertEqual(providers.search(self.cfg,TM(),'42','movie','tmdb')['results'][0]['title'],'Movie')
        with self.assertRaises(ValueError): providers.search(self.cfg,TM(),'Show','tv','unknown')

    def test_remember_is_scoped_to_label_family_and_does_not_mutate_plan(self):
        original=plan();before=copy.deepcopy(original)
        row=providers.remember(original,'anime')
        self.assertEqual(original,before)
        self.assertEqual((row['provider'],row['id'],row['profile']),('tmdb','42','anime'))
        following={**original,'disc_label':'NARUTO_S2_D3','tmdb_id':'999','items':copy.deepcopy(original['items'])}
        providers.annotate(following,self.cfg)
        self.assertEqual(following['provider_preference']['id'],'42')
        self.assertTrue(following['hold'])
        self.assertEqual(following['tmdb_id'],'999')
        self.assertEqual(following['items'],before['items'])
        other={**original,'disc_label':'BLEACH_D3'};providers.annotate(other,identify.DEFAULTS)
        self.assertNotIn('provider_preference',other)

    def test_unicode_and_unknown_families_do_not_collide(self):
        self.assertNotEqual(providers.family({'disc_label':'進撃_D1'})['key'],providers.family({'disc_label':'別_D1'})['key'])
        self.assertEqual(providers.family({'disc_label':'DISC_1'})['key'],'')
        with self.assertRaises(ValueError): providers.remember({**plan(),'disc_label':'DISC_1'},'tv')

    def test_order_and_provider_identity_persist_and_forget_does_not_change_files(self):
        p=plan();p.update(metadata_provider='tvdb',provider_id='42',tmdb_id='',episode_order='dvd')
        p['tvdb']={'id':'42','order':'dvd','season':1,'episodes':[{'provider':'tvdb','season':1,'number':1,'title':'Episode','code':'S01E01'}]}
        providers.remember(p,'anime')
        row=providers.view(p)['preference']
        self.assertEqual((row['provider'],row['id'],row['order']),('tvdb','42','dvd'))
        following=plan();providers.annotate(following,self.cfg)
        self.assertTrue(following['hold']) # Equal numeric TMDB ID is not this TVDB identity.
        providers.forget(row['key'])
        self.assertEqual(providers.view()['preferences'],[])

    def test_corrupt_preferences_are_not_overwritten_and_block_automatic_filing(self):
        self.saved.write_text('broken')
        with self.assertRaises(ValueError): providers.remember(plan(),'tv')
        with self.assertRaises(ValueError): providers.forget('naruto')
        self.assertEqual(self.saved.read_text(),'broken')
        p=plan();providers.annotate(p,self.cfg)
        self.assertTrue(p['hold']);self.assertIn('could not be read',p['provider_notice'])

    def test_nondefault_priority_holds_new_plans_but_default_and_filed_plans_are_untouched(self):
        p=plan();providers.annotate(p,identify.DEFAULTS);self.assertNotIn('hold',p)
        providers.annotate(p,self.cfg);self.assertTrue(p['hold'])
        filed={**plan(),'status':'filed'};before=copy.deepcopy(filed);providers.annotate(filed,self.cfg)
        self.assertEqual(filed,before)

    def test_backup_contains_preferences(self):
        providers.remember(plan(),'tv')
        archive=health.backup(self.root,None)
        with zipfile.ZipFile(archive) as z:
            self.assertEqual(json.loads(z.read('provider_preferences.json'))['sets']['naruto']['id'],'42')

    def test_explicit_aliases_share_updates_without_copying_episode_assignments(self):
        providers.remember(plan(),'tv')
        other={**plan(),'disc_label':'NARUTO_SHIPPUDEN_S2_D1','tmdb_id':'999','season':2}
        before=copy.deepcopy(other)
        linked=providers.link(other,'naruto',providers.view()['revision'])
        self.assertEqual(linked['id'],'42')
        self.assertEqual(other,before)
        state=providers.view(other)
        self.assertEqual(len(state['choices']),1)
        self.assertEqual({a['key'] for a in state['preference']['aliases']},{'naruto','naruto shippuden'})
        providers.remember(other,'anime',state['revision'])
        for row in providers.view()['preferences']:
            self.assertEqual((row['id'],row['profile']),('999','anime'))
            self.assertNotIn('items',row);self.assertNotIn('season',row);self.assertNotIn('library_dir',row)
        following={**plan(),'disc_label':'NARUTO_S3_D2'}
        providers.annotate(following,self.cfg)
        self.assertEqual(following['provider_preference']['id'],'999')
        self.assertTrue(following['hold'])
        self.assertEqual(following['items'],before['items'])

    def test_matching_ids_or_titles_do_not_implicitly_link_preferences(self):
        providers.remember(plan(),'tv')
        other={**plan(),'disc_label':'ANOTHER_RELEASE_D1'}
        providers.remember(other,'tv')
        self.assertEqual(len(providers.view()['choices']),2)
        providers.remember({**other,'tmdb_id':'999'},'anime')
        self.assertEqual(providers.view(plan())['preference']['id'],'42')
        # Movies and shows also have separate namespaces, even within TMDB.
        movie={**plan(),'kind':'movie','disc_label':'MOVIE_COLLECTION_D1'}
        providers.link(movie,'naruto',providers.view()['revision'])
        providers.annotate(movie,identify.DEFAULTS)
        self.assertTrue(movie['hold'])
        self.assertEqual(movie['kind'],'movie')

    def test_forgetting_one_alias_keeps_the_choice_and_recreated_label_independent(self):
        providers.remember(plan(),'tv')
        other={**plan(),'disc_label':'ALTERNATE_D1'}
        third={**plan(),'disc_label':'THIRD_RELEASE_D1'}
        providers.link(other,'naruto',providers.view()['revision'])
        providers.link(third,'alternate',providers.view()['revision'])
        providers.forget('naruto')
        self.assertEqual(len(providers.view()['choices']),1)
        providers.remember({**plan(),'tmdb_id':'888'},'tv')
        self.assertEqual(len(providers.view()['choices']),2)
        providers.remember({**other,'tmdb_id':'999'},'anime',providers.view()['revision'])
        self.assertEqual(providers.view(third)['preference']['id'],'999')
        self.assertEqual(providers.view(plan())['preference']['id'],'888')

    def test_alias_conflicts_invalid_labels_and_stale_edits_leave_preferences_intact(self):
        providers.remember(plan(),'tv')
        other={**plan(),'disc_label':'ALTERNATE_D1'}
        stale=providers.view()['revision']
        providers.link(other,'naruto',stale)
        before=self.saved.read_bytes()
        for revision in (None,stale):
            with self.assertRaisesRegex(ValueError,'choices changed'):
                providers.remember({**other,'tmdb_id':'999'},'tv',revision)
        with self.assertRaisesRegex(ValueError,'choices changed'):
            providers.link({**plan(),'disc_label':'THIRD_D1'},'naruto',stale)
        with self.assertRaisesRegex(ValueError,'no longer exists'):
            providers.link(other,'missing',providers.view()['revision'])
        with self.assertRaisesRegex(ValueError,'no usable'):
            providers.link({**plan(),'disc_label':'DISC_1'},'naruto',providers.view()['revision'])
        self.assertEqual(self.saved.read_bytes(),before)
        unlinked={**plan(),'disc_label':'UNRELATED_D1'}
        providers.remember(unlinked,'tv')
        before=self.saved.read_bytes()
        with self.assertRaisesRegex(ValueError,'already has a saved choice'):
            providers.link(unlinked,'naruto',providers.view()['revision'])
        self.assertEqual(self.saved.read_bytes(),before)

    def test_existing_independent_rows_can_be_linked_without_rewriting_on_read(self):
        row=providers.remember(plan(),'tv')
        row.pop('choice_group')
        self.saved.write_text(json.dumps({'version':1,'sets':{'naruto':row}}))
        before=self.saved.read_bytes();state=providers.view()
        self.assertEqual(self.saved.read_bytes(),before)
        other={**plan(),'disc_label':'ALTERNATE_D1'}
        providers.link(other,'naruto',state['revision'])
        providers.forget('naruto')
        providers.remember({**plan(),'tmdb_id':'888'},'tv')
        self.assertEqual(len(providers.view()['choices']),2)
        self.assertEqual(providers.view(other)['preference']['id'],'42')

    def test_inconsistent_group_is_rejected_without_overwriting_it(self):
        providers.remember(plan(),'tv')
        providers.link({**plan(),'disc_label':'ALTERNATE_D1'},'naruto',providers.view()['revision'])
        data=json.loads(self.saved.read_text());data['sets']['alternate']['id']='999'
        self.saved.write_text(json.dumps(data));before=self.saved.read_bytes()
        with self.assertRaisesRegex(ValueError,'could not be read'): providers.view()
        with self.assertRaises(ValueError): providers.forget('alternate')
        self.assertEqual(self.saved.read_bytes(),before)

    def test_http_preferences_and_tmdb_preview_do_not_replace_saved_plan(self):
        folder=self.root/'rip'/'DISC';folder.mkdir(parents=True)
        original=plan();before=json.dumps(original);(folder/'plan.json').write_text(before)
        rebuilt=copy.deepcopy(original);rebuilt.update(title='Correct show',tmdb_id='99');rebuilt['items'][0]['name']='Correct s01e01'
        rebuilt['items'][0]['audio']=[{'name':'Generated track name'}]
        server=ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        worker=threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True);worker.start()
        try:
            with patch.object(review,'PORT',server.server_port),patch.object(review,'RIP_ROOT',folder.parent),patch.object(review,'plan_disc',side_effect=lambda *a,**kw:copy.deepcopy(rebuilt)):
                def request(method,path,body=None,origin=None):
                    conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                    try:
                        conn.request(method,path,json.dumps(body) if body else None,{'Origin':origin} if origin else {})
                        response=conn.getresponse();return response.status,json.loads(response.read())
                    finally: conn.close()
                self.assertEqual(request('POST','/api/providers/remember',{'folder':'DISC','profile':'tv'},'https://evil.example')[0],403)
                self.assertEqual(request('POST','/api/providers/remember',{'folder':'DISC','profile':'tv'})[0],200)
                self.assertEqual(request('GET','/api/providers/preferences?folder=DISC')[1]['preference']['id'],'42')
                body={'folder':'DISC','kind':'tv','tmdb_id':'99','preview':True,'plan':original}
                with patch.object(review,'TMDB',None):
                    code,result=request('POST','/api/rematch',body)
                    self.assertEqual(code,400)
                    self.assertIn('Enable and configure TMDB',result['error'])
                    self.assertEqual((folder/'plan.json').read_text(),before)
                with patch.object(review,'TMDB',object()):
                    code,result=request('POST','/api/rematch',body)
                self.assertEqual(code,200)
                self.assertEqual((folder/'plan.json').read_text(),before)
                self.assertEqual(result['plan']['items'][0]['audio'],original['items'][0]['audio'])
                self.assertEqual(result['plan']['items'][0]['name'],'Correct s01e01')
                self.assertEqual(request('POST','/api/providers/forget',{'key':'naruto'})[0],200)
                self.assertEqual(request('GET','/api/providers/preferences')[1]['preferences'],[])
        finally:
            server.shutdown();server.server_close();worker.join()

    @unittest.skipUnless(shutil.which('node'),'Node required for UI interaction tests')
    def test_ui_search_preview_and_remember(self):
        subprocess.run(['node',str(Path(__file__).with_name('providers_ui.cjs'))],check=True)

    def test_http_link_uses_saved_label_and_rejects_stale_filed_and_foreign_requests(self):
        providers.remember(plan(),'tv')
        folder=self.root/'rip'/'DISC';folder.mkdir(parents=True)
        original={**plan(),'disc_label':'ALTERNATE_D1','tmdb_id':'999'}
        before=json.dumps(original);(folder/'plan.json').write_text(before)
        server=ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        worker=threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True);worker.start()
        try:
            with patch.object(review,'PORT',server.server_port),patch.object(review,'RIP_ROOT',folder.parent),patch.object(review,'JOBS',{}):
                def request(body,origin=None):
                    conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                    try:
                        conn.request('POST','/api/providers/link',json.dumps(body),{'Origin':origin} if origin else {})
                        response=conn.getresponse();return response.status,json.loads(response.read())
                    finally: conn.close()
                body={'folder':'DISC','source_key':'naruto','revision':providers.view()['revision'],
                      'plan':{**original,'disc_label':'SPOOFED_D1'}}
                self.assertEqual(request(body,'https://evil.example')[0],403)
                self.assertEqual(request({**body,'revision':'stale'})[0],400)
                self.assertIsNone(providers.view(original)['preference'])
                code,result=request(body)
                self.assertEqual(code,200);self.assertEqual(result['preference']['key'],'alternate')
                self.assertEqual((folder/'plan.json').read_text(),before)
                self.assertFalse((folder/'plan.json').parent.joinpath('a.mkv').exists())
                state=self.saved.read_bytes();body['revision']=providers.view()['revision']
                review.JOBS['DISC']={'state':'running'}
                self.assertEqual(request(body)[0],400)
                review.JOBS.clear()
                for update in ({'filing':True},{'status':'filed'}):
                    (folder/'plan.json').write_text(json.dumps({**original,**update}))
                    self.assertEqual(request(body)[0],400)
                self.assertEqual(self.saved.read_bytes(),state)
        finally:
            server.shutdown();server.server_close();worker.join()


if __name__=='__main__':
    try: unittest.main()
    finally: shutil.rmtree(TMP,ignore_errors=True)
