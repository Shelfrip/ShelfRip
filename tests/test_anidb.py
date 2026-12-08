"""AniDB protocol fixtures, cache limits, explicit mappings and Review integration."""
import copy
import io
import json
import shutil
import subprocess
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

import discs
TMP = discs.setup_env({})
import anidb
import identify
import review
import community

XML = b'''<anime id="42"><type>TV Series</type><startdate>2001-01-01</startdate><titles>
<title type="main" xml:lang="x-jat">Romanized Name</title><title type="official" xml:lang="en">Example Anime</title>
<title type="synonym" xml:lang="en">Alias</title></titles><episodes>
<episode id="100"><epno type="1">1</epno><title xml:lang="en">First</title></episode>
<episode id="101"><epno type="1">2</epno><title xml:lang="en">Second</title></episode>
<episode id="102"><epno type="2">S1</epno><title xml:lang="en">Special</title></episode>
<episode id="103"><epno type="3">C1</epno><title xml:lang="en">Opening</title></episode>
</episodes></anime>'''
TITLE_XML = b'''<animetitles><anime aid="42"><title type="main" xml:lang="x-jat">Romanized Name</title>
<title xml:lang="en">Example Anime</title><title xml:lang="en">Alias</title></anime></animetitles>'''
CFG = {**identify.DEFAULTS,'anidb_enabled':True,'anidb_client':'fixtureclient','anidb_client_version':1}


def old_plan():
    return {'kind':'tv','title':'Wrong Show','year':'1999','season':4,'tmdb_id':'42','show_key':'42',
            'format':'DVD','status':'proposed','disc_label':'ANIME_D1','warnings':['Old TMDB warning'],
            'community_answer':{'tmdb_id':'42'},'subcheck':{'state':'done'},'items':[
                {'source':'a.mkv','name':'Old episode name','role':'episode','season':4,'episode':10,'episodes':[10],
                 'action':'move','duration_seconds':1440,'duration':'0:24:00','audio':[{'name':'My commentary'}]},
                {'source':'b.mkv','name':'My custom extra','role':'extra','action':'move','duration_seconds':120,'category':'Featurettes'}]}


class AniDB(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.anime=anidb.parse_anime(XML,'42')
        self.cfg={**CFG,'plex_library_root':str(self.root/'library')}

    def test_xml_identity_titles_and_episode_categories(self):
        self.assertEqual(self.anime['title'],'Example Anime')
        self.assertIn('Alias',self.anime['aliases'])
        self.assertEqual([anidb.episode_position(e) for e in self.anime['episodes']],[(1,1),(1,2),(0,1),None])
        for data,aid in ((XML,'43'),(b'<!DOCTYPE x><anime/>','42'),(b'broken','42')):
            with self.assertRaises(anidb.Error): anidb.parse_anime(data,aid)

    def test_registration_required_and_disabled_by_default(self):
        for cfg in ({}, {**CFG,'anidb_client':''}, {**CFG,'anidb_client':'another app'}, {**CFG,'anidb_client_version':0}):
            with self.assertRaises(anidb.Error): anidb.Client(cfg,self.root)

    def test_alias_search_cache_and_protocol_parameters(self):
        client=anidb.Client(self.cfg,self.root)
        calls=[]
        def fetch(req,**kwargs):
            calls.append(req.full_url)
            return io.BytesIO(TITLE_XML if req.full_url==anidb.TITLES else XML)
        with patch.object(anidb.urllib.request,'urlopen',side_effect=fetch), patch.object(anidb.time,'sleep') as sleep:
            self.assertEqual(client.search('ALIAS')[0]['id'],'42')
            self.assertEqual(client.search('Romanized')[0]['title'],'Example Anime')
            self.assertEqual(client.anime('42')['id'],'42')
            self.assertEqual(client.anime('42')['id'],'42')
            self.assertEqual(len(calls),2)
            self.assertTrue(any(call.args[0]>0 for call in sleep.call_args_list))
            query=dict(urllib.parse.parse_qsl(urllib.parse.urlparse(calls[-1]).query))
            self.assertEqual(query,{'request':'anime','aid':'42','client':'fixtureclient','clientver':'1','protover':'1'})
        # Cache survives restarting the client and does not require another network request.
        with patch.object(anidb.urllib.request,'urlopen',side_effect=AssertionError('network')):
            self.assertEqual(anidb.Client(self.cfg,self.root).anime('42')['id'],'42')

    def test_ban_pauses_network_but_cached_entries_stay_available(self):
        client=anidb.Client(self.cfg,self.root)
        with patch.object(anidb.urllib.request,'urlopen',side_effect=[io.BytesIO(XML),io.BytesIO(b'<error code="500">Banned</error>')]) as fetch, patch.object(anidb.time,'sleep'):
            client.anime('42')
            with self.assertRaisesRegex(anidb.Error,'Banned'): client.anime('43')
            with self.assertRaisesRegex(anidb.Error,'paused'): anidb.Client(self.cfg,self.root).anime('44')
            self.assertEqual(client.anime('42')['id'],'42')
            self.assertEqual(fetch.call_count,2)
        gate=json.loads((self.root/'gate.json').read_text())
        self.assertGreater(gate['blocked_until']-gate['last'],86000)

    def test_preview_is_explicit_and_preserves_audio_and_original_plan(self):
        old=old_plan()
        old['warnings'].append('Read errors: check the video before filing.')
        old['items'][1]['shared_confidence']='high'
        old['items'][1]['library_copy']='old extra.mkv'
        before=copy.deepcopy(old)
        plan=anidb.preview(old,self.anime,{'a.mkv':'S1','b.mkv':'extra'},self.cfg)
        self.assertEqual(old,before)
        self.assertEqual((plan['tmdb_id'],plan['provider_id'],plan['show_key']),('','42','anidb:42'))
        self.assertNotIn('community_answer',plan)
        self.assertNotIn('subcheck',plan)
        self.assertIn('Read errors: check the video before filing.',plan['warnings'])
        self.assertNotIn('Old TMDB warning',plan['warnings'])
        self.assertNotIn('shared_confidence',plan['items'][1])
        self.assertNotIn('library_copy',plan['items'][1])
        self.assertEqual(plan['items'][0]['audio'],old['items'][0]['audio'])
        self.assertEqual(plan['items'][0]['name'],'Example Anime (2001) - s00e01 - Special')
        self.assertTrue(plan['items'][0]['dest_dir'].endswith('Specials'))
        self.assertEqual(plan['items'][1]['name'],'My custom extra')
        self.assertTrue(plan['hold'])
        self.assertFalse(self.root.joinpath('library').exists())
        for choices in ({},{'a.mkv':'1','b.mkv':'1'},{'a.mkv':'S2','b.mkv':'extra'}, {'a.mkv':'1,S1','b.mkv':'extra'}):
            with self.assertRaises(anidb.Error): anidb.preview(old,self.anime,choices,self.cfg)

    def test_movie_and_credit_filing_and_existing_splits(self):
        plan=anidb.preview(old_plan(),self.anime,{'a.mkv':'1','b.mkv':'C1'},self.cfg,'movie')
        self.assertEqual([i['role'] for i in plan['items']],['main','extra'])
        self.assertEqual(plan['items'][1]['name'],'C1 - Opening')
        split=old_plan()
        split['items'][0].update(needs_split=True,split={'starts':[0,5],'chapters':[1,2],'names':['Old 1','Old 2']})
        plan=anidb.preview(split,self.anime,{'a.mkv':'1,2','b.mkv':'skip'},self.cfg)
        self.assertEqual(plan['items'][0]['split']['starts'],[0,5])
        self.assertEqual(len(plan['items'][0]['split']['names']),2)
        with self.assertRaises(anidb.Error): anidb.preview(split,self.anime,{'a.mkv':'1','b.mkv':'skip'},self.cfg)

    def test_identity_survives_saving_and_is_not_a_tmdb_match(self):
        plan=anidb.preview(old_plan(),self.anime,{'a.mkv':'1','b.mkv':'extra'},self.cfg)
        folder=self.root/'rip';folder.mkdir()
        review.save_plan(folder,plan)
        saved=json.loads((folder/'plan.json').read_text())
        self.assertEqual(saved['anidb']['episodes'],self.anime['episodes'])
        self.assertNotIn('no TMDB match',review.confidence(saved))
        self.assertEqual(identify.split_names(saved,1,[2],None),['Example Anime (2001) - s01e02 - Second'])
        tagged=self.root/'library'/'TV Shows'/'Example Anime (2001) [anidbid-42]'
        tagged.mkdir(parents=True)
        (tagged/'Example Anime S01E01.mkv').touch()
        lib=identify.index_library(self.root/'library',self.cfg)
        self.assertEqual(len(identify.library_folders(saved,lib)),1)
        self.assertEqual(identify.episodes_in_library(lib,'42','example anime',1),set())
        saved['tmdb_id']='42'
        with self.assertRaises(anidb.Error): review.save_plan(folder,saved)
        self.assertEqual(json.loads((folder/'plan.json').read_text())['tmdb_id'],'')

    def test_invalid_renumbering_and_filed_media_are_rejected(self):
        plan=anidb.preview(old_plan(),self.anime,{'a.mkv':'1','b.mkv':'extra'},self.cfg)
        plan['items'][0]['season']=4
        with self.assertRaises(anidb.Error): anidb.validate_plan(plan)
        old=old_plan();old['items'][0]['filed_to']='/existing/file.mkv'
        with self.assertRaises(anidb.Error): anidb.preview(old,self.anime,{'a.mkv':'1','b.mkv':'extra'},self.cfg)
        rec=self.root/'filed'/'disc';rec.mkdir(parents=True)
        plan=anidb.preview(old_plan(),self.anime,{'a.mkv':'1','b.mkv':'extra'},self.cfg)
        (rec/'plan.json').write_text(json.dumps(plan))
        with patch.object(review,'FILED_DIR',rec.parent):
            self.assertIn('unchanged',review.refile_tv('disc','42',1)['error'])
            self.assertIn('unchanged',review.refile_movie('disc','42')['error'])

    def test_http_preview_apply_and_origin_guard(self):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        import app
        folder=self.root/'rip'/'DISC';folder.mkdir(parents=True)
        original=json.dumps(old_plan())
        (folder/'plan.json').write_text(original)
        anime=self.anime
        class Client:
            def __init__(self,cfg): pass
            def anime(self,aid): return anime
            def search(self,q): return [anime]
        server=ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        worker=threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True);worker.start()
        try:
            with patch.object(review,'PORT',server.server_port),patch.object(review,'RIP_ROOT',folder.parent),patch.object(review,'CFG',self.cfg),patch.object(anidb,'Client',Client):
                def request(method,path,body=None,origin=None):
                    conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                    try:
                        conn.request(method,path,body=json.dumps(body) if body is not None else None,
                                     headers={'Origin':origin} if origin else {})
                        response=conn.getresponse()
                        return response.status,json.loads(response.read())
                    finally: conn.close()
                body={'folder':'DISC','id':'42','kind':'tv','plan':old_plan(),'assignments':{'a.mkv':'1','b.mkv':'extra'}}
                self.assertTrue(request('GET','/api/discs')[1]['enabled_providers']['anidb'])
                self.assertEqual(request('GET','/api/anidb/search?q=alias')[1]['results'][0]['id'],'42')
                self.assertEqual(request('POST','/api/anidb/apply',origin='https://evil.example')[0],403)
                self.assertEqual(request('POST','/api/anidb/preview',body)[1]['plan']['provider_id'],'42')
                self.assertEqual((folder/'plan.json').read_text(),original)
                self.assertEqual(request('POST','/api/anidb/apply',body)[0],200)
                self.assertEqual(json.loads((folder/'plan.json').read_text())['metadata_provider'],'anidb')
        finally:
            server.shutdown();server.server_close();worker.join()

    def test_filing_keeps_qualified_identity_and_does_not_overwrite(self):
        from contextlib import ExitStack
        import catalog
        import plex
        import split
        folder=self.root/'rip'/'DISC';folder.mkdir(parents=True)
        (folder/'a.mkv').write_bytes(b'video fixture')
        (folder/'b.mkv').write_bytes(b'extra fixture')
        (folder/'disc_info.json').write_text('{}')
        lib=self.root/'library';lib.mkdir()
        plan=anidb.preview(old_plan(),self.anime,{'a.mkv':'1','b.mkv':'extra'},self.cfg)
        plan['items'][0].pop('audio',None)
        cfg={**self.cfg,'eject_after_filing':False,'share_discs':False,'handbrake_enabled':False}
        class Thread:
            def __init__(self,target,**kw): self.target=target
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
            target=review.dest_for(plan['items'][0],plan)
            target.parent.mkdir(parents=True)
            target.write_bytes(b'existing media')
            problems=review.check_plan(folder,copy.deepcopy(plan))
            self.assertTrue(problems)
            self.assertEqual(target.read_bytes(),b'existing media')
            target.unlink()
            review.JOBS[folder.name]={'state':'running','current':'Starting','note':'','done_bytes':0}
            self.assertEqual(review.check_plan(folder,plan),[])
            review.file_job(folder,plan)
            self.assertEqual(review.JOBS[folder.name]['state'],'done',review.JOBS[folder.name])
            self.assertEqual(target.read_bytes(),b'video fixture')
            saved=json.loads((folder.parent/'_Filed'/'DISC'/'plan.json').read_text())
            self.assertEqual((saved['provider_id'],saved['tmdb_id']),('42',''))
            self.assertIsNone(community.submission(saved,{},cfg))
        review.JOBS.pop(folder.name,None)

    def test_failed_title_index_is_not_retried_within_a_day(self):
        with patch.object(anidb.urllib.request,'urlopen',return_value=io.BytesIO(b'bad xml')) as fetch, patch.object(anidb.time,'time',return_value=1000000),patch.object(anidb.time,'sleep'):
            with self.assertRaises(anidb.Error): anidb.Client(self.cfg,self.root).search('alias')
        with patch.object(anidb.urllib.request,'urlopen') as fetch, patch.object(anidb.time,'time',return_value=1001000):
            with self.assertRaisesRegex(anidb.Error,'already requested today'): anidb.Client(self.cfg,self.root).search('alias')
            fetch.assert_not_called()

    @unittest.skipUnless(shutil.which('node'),'Node is needed for UI checks')
    def test_ui_preview_escaping_and_provider_identity(self):
        subprocess.run(['node','-e',r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync('review.html','utf8');new Function(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const ctx={ENABLED_PROVIDERS:{anidb:true}};vm.createContext(ctx);vm.runInContext(html.slice(html.indexOf('const esc ='),html.indexOf('const safe =')),ctx);
vm.runInContext(html.slice(html.indexOf('function anidbPanel('),html.indexOf('function wireAnidb(')),ctx);
ctx.plan={title:'<Anime>',items:[{source:'<file>.mkv',name:'<old>',role:'episode',action:'move'}]};
ctx.anime={title:'<Anime>',id:'42',type:'TV Series',aliases:['<alias>'],episodes:[{code:'S1',title:'<special>',type:'2'}]};
let h=vm.runInContext('anidbMapping(plan,anime)',ctx);assert(h.includes('&lt;special&gt;'));assert(!h.includes('<file>'));
assert(h.includes('Season 0'));assert(h.includes('Preview names and destinations'));
assert(vm.runInContext('anidbPanel(plan)',ctx).includes('registered client'));
ctx.ENABLED_PROVIDERS={};assert.equal(vm.runInContext('anidbPanel(plan)',ctx),'');
ctx.ENABLED_PROVIDERS={anidb:false};assert.equal(vm.runInContext('anidbPanel(plan)',ctx),'');
ctx.ENABLED_PROVIDERS={anidb:true};assert(vm.runInContext('anidbPanel(plan)',ctx).includes('registered client'));
ctx.p={metadata_provider:'anidb',season:1,items:[{role:'episode',action:'move',season:1,episode:1,episodes:[1]}]};
ctx.renum={};ctx.msg={};ctx.el={};ctx.$=()=>({value:'99'});
ctx.api=async()=>{throw new Error('Unknown AniDB episode');};
vm.runInContext(html.slice(html.indexOf('if (renum) renum.onclick'),html.indexOf('  const ed =')),ctx);
ctx.renum.onclick().then(()=>{
  assert.equal(ctx.p.items[0].episode,1);
  assert.deepEqual(Array.from(ctx.p.items[0].episodes),[1]);
  assert(ctx.msg.textContent.includes('Unknown AniDB episode'));
}).catch(e=>{console.error(e);process.exitCode=1;});
'''],cwd=Path(__file__).resolve().parent.parent,check=True)


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP,ignore_errors=True)
