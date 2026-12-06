"""TheTVDB v4 fixtures: credentials, orders, pagination and explicit Review mappings."""
import copy
import io
import json
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.parse
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import discs
TMP=discs.setup_env({})
import app
import community
import identify
import metadata_plan
import review
import tvdb

CFG={**identify.DEFAULTS,'tvdb_enabled':True,'tvdb_api_key':'fixture-api-secret','tvdb_pin_secret':'fixture-pin-secret'}
DETAIL={'id':42,'name':'Example Show','year':'2001','seasonTypes':[
    {'id':1,'type':'official','name':'Aired Order'}, {'id':2,'type':'dvd','name':'DVD Order'},
    {'id':3,'type':'absolute','name':'Absolute Order'}, {'id':6,'type':'altdvd','name':'Alternate DVD Order'}]}


def episode(eid,season,number,title='Episode'):
    return {'id':eid,'seriesId':42,'seasonNumber':season,'number':number,'name':title,'aired':'2001-01-01'}


def old_plan():
    return {'kind':'tv','title':'Old show','year':'2000','season':4,'tmdb_id':'42','format':'DVD',
            'status':'proposed','disc_label':'TEST','warnings':['Read errors: check playback'],
            'items':[{'source':'a.mkv','name':'Old name','role':'episode','season':4,'episode':10,'episodes':[10],
                      'action':'move','duration_seconds':1440,'audio':[{'name':'My commentary'}]},
                     {'source':'b.mkv','name':'Custom extra','role':'extra','category':'Featurettes',
                      'action':'move','duration_seconds':120}]}


class TVDB(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.cfg={**CFG,'plex_library_root':str(self.root/'library')}
        self.client=tvdb.Client(self.cfg,self.root/'cache')
        tvdb.TOKENS.clear();self.calls=[]

    def response(self,path,query):
        if path=='/login': return {'data':{'token':'fixture-bearer-secret'}}
        if path=='/search': return {'data':[{'tvdb_id':'42','name':'Example Show','year':'2001','type':'series'}]}
        if path=='/series/42/extended': return {'data':copy.deepcopy(DETAIL)}
        season=int(query['season'][0]);page=int(query['page'][0])
        if season==0: rows=[episode(900,0,1,'Special')];next_page=None
        elif page==0: rows=[episode(100,season,1,'DVD first')];next_page='untrusted-next-url'
        else: rows=[episode(101,season,2,'DVD second')];next_page=None
        return {'data':{'series':{'id':42},'episodes':rows},'links':{'next':next_page}}

    def network(self,callback=None):
        outer=self
        class Opener:
            def open(self,request,timeout):
                outer.calls.append(request)
                url=urllib.parse.urlparse(request.full_url)
                result=(callback or outer.response)(url.path.removeprefix('/v4'),urllib.parse.parse_qs(url.query))
                return io.BytesIO(json.dumps({'status':'success',**result}).encode())
        return patch.object(tvdb.urllib.request,'build_opener',return_value=Opener())

    def entry(self,season=2,order='dvd'):
        with self.network(): return self.client.series('42',order,season)

    def test_disabled_and_credentials_required(self):
        for cfg in ({},{**CFG,'tvdb_enabled':False},{**CFG,'tvdb_api_key':''}):
            with self.assertRaises(tvdb.Error): tvdb.Client(cfg,self.root)

    def test_protocol_search_order_pagination_cache_and_secret_boundaries(self):
        with self.network():
            self.assertEqual(self.client.search('alias')[0]['id'],'42')
            self.assertEqual([o['id'] for o in self.client.orders('42')],['official','dvd','absolute','altdvd'])
            entry=self.client.series('42','dvd',2)
            self.assertEqual([e['code'] for e in entry['episodes']],['S02E01','S02E02','S00E01'])
            count=len(self.calls)
            self.assertEqual(self.client.series('42','dvd',2),entry)
            self.assertEqual(len(self.calls),count)
        self.assertEqual(json.loads(self.calls[0].data),{'apikey':CFG['tvdb_api_key'],'pin':CFG['tvdb_pin_secret']})
        self.assertTrue(all(r.full_url.startswith(tvdb.BASE+'/') for r in self.calls))
        self.assertTrue(any('page=1' in r.full_url for r in self.calls))
        self.assertTrue(all(r.get_header('Authorization')=='Bearer fixture-bearer-secret' for r in self.calls[1:]))
        cached=''.join(p.read_text() for p in self.root.rglob('*.json'))
        for secret in ('fixture-api-secret','fixture-pin-secret','fixture-bearer-secret'): self.assertNotIn(secret,cached)
        with patch.object(tvdb.urllib.request,'build_opener',side_effect=AssertionError('network')):
            self.assertEqual(tvdb.Client(self.cfg,self.root/'cache').series('42','dvd',2),entry)

    def test_pin_omitted_when_not_required_and_redirects_are_rejected(self):
        client=tvdb.Client({**CFG,'tvdb_pin_secret':''},self.root/'other')
        with self.network(): client.search('Example')
        self.assertEqual(json.loads(self.calls[0].data),{'apikey':CFG['tvdb_api_key']})
        self.assertIsNone(tvdb.NoRedirect().redirect_request(None,None,302,'',{},'https://evil.example'))

    def test_expired_session_refreshes_once_and_bad_credentials_are_redacted(self):
        failed=False
        def reply(path,q):
            nonlocal failed
            if path=='/search' and not failed:
                failed=True
                raise urllib.error.HTTPError(tvdb.BASE+path,401,'fixture-api-secret',{},io.BytesIO(b'fixture-pin-secret'))
            return self.response(path,q)
        with self.network(reply): self.client.search('Example')
        self.assertEqual(sum(r.full_url.endswith('/login') for r in self.calls),2)
        tvdb.TOKENS.clear()
        def denied(path,q):
            raise urllib.error.HTTPError(tvdb.BASE+path,401,'fixture-api-secret',{},None)
        with self.network(denied),self.assertRaises(tvdb.Error) as caught:
            self.client.search('different')
        self.assertNotIn('fixture-api-secret',str(caught.exception))

    def test_rate_limit_persists_and_cached_records_remain_available(self):
        with self.network(): self.client.search('Example')
        def limited(path,q): raise urllib.error.HTTPError(tvdb.BASE+path,429,'limit',{'Retry-After':'120'},None)
        with self.network(limited),self.assertRaisesRegex(tvdb.Error,'rate limit'): self.client.search('other')
        with patch.object(tvdb.urllib.request,'build_opener',side_effect=AssertionError('network')):
            client=tvdb.Client(self.cfg,self.root/'cache')
            with self.assertRaisesRegex(tvdb.Error,'paused'): client.search('third')
            self.assertEqual(client.search('Example')[0]['id'],'42')

    def test_unavailable_orders_and_incomplete_or_ambiguous_numbering_fail(self):
        with self.network(),self.assertRaisesRegex(tvdb.Error,'not advertised'): self.client.series('42','regional')
        def empty(path,q):
            if '/episodes/' in path: return {'data':{'series':{'id':42},'episodes':[]}}
            return self.response(path,q)
        with self.network(empty),self.assertRaisesRegex(tvdb.Error,'no episodes'): self.client.series('42','altdvd')
        for index,malformed in enumerate([episode(100,1,1),episode(100,2,0),{**episode(100,2,1),'seriesId':99}]):
            client=tvdb.Client(CFG,self.root/f'invalid-{index}')
            def reply(path,q):
                if '/episodes/' in path: return {'data':{'series':{'id':42},'episodes':[malformed]}}
                return self.response(path,q)
            with self.network(reply),self.assertRaisesRegex(tvdb.Error,'ambiguous'): client.series('42','dvd',2)

    def test_selected_order_controls_names_and_no_tmdb_identity_leaks(self):
        old=old_plan();before=copy.deepcopy(old)
        plan=metadata_plan.preview(old,self.entry(),{'a.mkv':'S02E01','b.mkv':'extra'},self.cfg)
        self.assertEqual(old,before)
        self.assertEqual((plan['metadata_provider'],plan['provider_id'],plan['tmdb_id'],plan['episode_order']),('tvdb','42','','dvd'))
        self.assertEqual(plan['season'],2)
        self.assertEqual(plan['items'][0]['name'],'Example Show (2001) - s02e01 - DVD first')
        self.assertTrue(plan['items'][0]['dest_dir'].endswith('Season 2'))
        self.assertEqual(plan['items'][0]['audio'],old['items'][0]['audio'])
        self.assertEqual(plan['items'][1]['name'],'Custom extra')
        self.assertIn('Read errors: check playback',plan['warnings'])
        self.assertFalse((self.root/'library').exists())
        self.assertIsNone(community.submission(plan,{},self.cfg))
        for choices in ({'a.mkv':'S01E01','b.mkv':'extra'},{'a.mkv':'S02E01','b.mkv':'S02E01'},{}):
            with self.assertRaises(tvdb.Error): metadata_plan.preview(old,self.entry(),choices,self.cfg)

    def test_specials_splits_and_snapshot_validation(self):
        old=old_plan();old['items'][0].update(needs_split=True,split={'starts':[0,4],'chapters':[1,2,3,4,5],'names':['old1','old2']})
        plan=metadata_plan.preview(old,self.entry(),{'a.mkv':'S02E01,S02E02','b.mkv':'S00E01'},self.cfg)
        self.assertEqual(plan['items'][0]['split']['starts'],[0,4])
        self.assertTrue(plan['items'][1]['dest_dir'].endswith('Specials'))
        self.assertEqual(identify.split_names(plan,2,[2],None),['Example Show (2001) - s02e02 - DVD second'])
        for change in ({'episode_order':'official'},{'tmdb_id':'42'},{'season':1}):
            with self.assertRaises(tvdb.Error): metadata_plan.validate_plan({**plan,**change})
        with self.assertRaises(tvdb.Error):
            metadata_plan.preview(old,self.entry(),{'a.mkv':'S02E01','b.mkv':'skip'},self.cfg)

    def test_library_identity_and_saved_snapshot(self):
        plan=metadata_plan.preview(old_plan(),self.entry(),{'a.mkv':'S02E01','b.mkv':'extra'},self.cfg)
        folder=self.root/'rip';folder.mkdir();review.save_plan(folder,plan)
        saved=json.loads((folder/'plan.json').read_text())
        self.assertEqual(saved['tvdb'],plan['tvdb'])
        lib={'shows':[{'id':'42','id_src':'tmdb'},{'id':'42','id_src':'anidb'},{'id':'42','id_src':'tvdb'}]}
        self.assertEqual(identify.library_folders(saved,lib),[lib['shows'][2]])
        # Same series/episode numbers could identify different content in another order.
        self.assertEqual(identify.library_copies(saved,lib,self.cfg),{})
        self.assertNotIn('no TMDB match',review.confidence(saved))

    def test_settings_and_fixture_exports_mask_key_and_pin(self):
        with patch.object(app,'_read_config',return_value=CFG),patch.object(app,'setup_check',return_value=[]):
            shown=json.dumps(app.settings_view())
        for secret in ('fixture-api-secret','fixture-pin-secret'): self.assertNotIn(secret,shown)
        exported=discs.fixture_config(CFG)
        self.assertNotIn('tvdb_api_key',exported)
        self.assertNotIn('tvdb_pin_secret',exported)

    def test_http_preview_apply_and_stale_metadata_guard(self):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        folder=self.root/'rip'/'DISC';folder.mkdir(parents=True)
        original=json.dumps(old_plan());(folder/'plan.json').write_text(original)
        entry=self.entry()
        class Client:
            def __init__(self,cfg): pass
            def series(self,*args): return entry
            def orders(self,aid): return [{'id':'dvd','name':'DVD Order'}]
            def search(self,q): return [{'id':'42','title':'Example Show'}]
        server=ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        worker=threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True);worker.start()
        try:
            with patch.object(review,'PORT',server.server_port),patch.object(review,'RIP_ROOT',folder.parent),patch.object(review,'CFG',self.cfg),patch.object(tvdb,'Client',Client):
                def request(method,path,body=None,origin=None):
                    conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                    try:
                        conn.request(method,path,json.dumps(body) if body else None,{'Origin':origin} if origin else {})
                        response=conn.getresponse();return response.status,json.loads(response.read())
                    finally: conn.close()
                body={'folder':'DISC','plan':old_plan(),'id':'42','kind':'tv','order':'dvd','season':2,
                      'assignments':{'a.mkv':'S02E01','b.mkv':'extra'}}
                self.assertEqual(request('GET','/api/tvdb/orders?id=42')[1]['orders'][0]['id'],'dvd')
                self.assertEqual(request('POST','/api/tvdb/apply',body,origin='https://evil.example')[0],403)
                code,preview=request('POST','/api/tvdb/preview',body)
                self.assertEqual(code,200)
                self.assertEqual((folder/'plan.json').read_text(),original)
                self.assertEqual(request('POST','/api/tvdb/apply',body)[0],409)
                body['signature']=preview['signature']
                entry['episodes'][0]['title']='Changed by provider'
                self.assertEqual(request('POST','/api/tvdb/apply',body)[0],409)
                self.assertEqual((folder/'plan.json').read_text(),original)
                body['signature']=request('POST','/api/tvdb/preview',body)[1]['signature']
                self.assertEqual(request('POST','/api/tvdb/apply',body)[0],200)
                saved=json.loads((folder/'plan.json').read_text())
                self.assertEqual(saved['episode_order'],'dvd')
                self.assertIn('Changed by provider',saved['items'][0]['name'])
        finally:
            server.shutdown();server.server_close();worker.join()

    @unittest.skipUnless(shutil.which('node'),'Node required for UI interaction tests')
    def test_ui_search_order_preview_apply_and_invalidation(self):
        subprocess.run(['node',str(Path(__file__).with_name('tvdb_ui.cjs'))],check=True)

    def test_actual_filing_retains_tvdb_snapshot_without_overwriting(self):
        import split,plex,catalog
        folder=self.root/'rip'/'DISC';folder.mkdir(parents=True)
        for name in ('a.mkv','b.mkv'): (folder/name).write_bytes(b'video fixture')
        (folder/'disc_info.json').write_text('{}')
        lib=self.root/'library';lib.mkdir()
        plan=metadata_plan.preview(old_plan(),self.entry(),{'a.mkv':'S02E01','b.mkv':'extra'},self.cfg)
        plan['items'][0].pop('audio')
        cfg={**self.cfg,'share_discs':False,'eject_after_filing':False,'handbrake_enabled':False}
        class Thread:
            def __init__(self,target,**kwargs): self.target=target
            def start(self): self.target()
        with ExitStack() as stack:
            for key,value in [('CFG',cfg),('LIB_ROOT',lib),('RIP_ROOT',folder.parent),('FILED_DIR',folder.parent/'_Filed')]:
                stack.enter_context(patch.object(review,key,value))
            stack.enter_context(patch.object(split,'tag_audio',return_value=''))
            stack.enter_context(patch.object(split,'set_default_tracks',return_value=''))
            stack.enter_context(patch.object(review.threading,'Thread',Thread))
            stack.enter_context(patch.object(plex,'scan_and_check',return_value=None))
            stack.enter_context(patch.object(catalog,'record',return_value=None))
            review.save_plan(folder,plan)
            target=review.dest_for(plan['items'][0],plan);target.parent.mkdir(parents=True)
            target.write_bytes(b'existing media')
            self.assertTrue(review.check_plan(folder,copy.deepcopy(plan)))
            self.assertEqual(target.read_bytes(),b'existing media');target.unlink()
            self.assertEqual(review.check_plan(folder,plan),[])
            review.JOBS[folder.name]={'state':'running','current':'Starting','note':'','done_bytes':0}
            review.file_job(folder,plan)
            self.assertEqual(review.JOBS[folder.name]['state'],'done',review.JOBS[folder.name])
            self.assertEqual(target.read_bytes(),b'video fixture')
            saved=json.loads((folder.parent/'_Filed'/'DISC'/'plan.json').read_text())
            self.assertEqual(saved['tvdb']['order'],'dvd')
            self.assertEqual(saved['items'][0]['tvdb_codes'],['S02E01'])
            self.assertEqual(saved['tmdb_id'],'')
        review.JOBS.pop(folder.name,None)


if __name__=='__main__':
    try: unittest.main()
    finally: shutil.rmtree(TMP,ignore_errors=True)
