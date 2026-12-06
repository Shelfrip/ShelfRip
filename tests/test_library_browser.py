"""Existing media can be browsed without changing files or creating a rip history."""
import http.client
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import discs
TMP = discs.setup_env({})
import app
import identify
import library_browser as browser
import review

ROOT = Path(__file__).resolve().parent.parent


class LibraryBrowser(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = {**identify.DEFAULTS, 'plex_library_root':str(self.root)}
        for name in ('Movies', 'TV Shows', 'Music'):
            (self.root / name).mkdir()

    def file(self, name, text='media'):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_existing_media_metadata_episodes_copies_and_read_only(self):
        for fmt in ('DVD', 'Blu-Ray'):
            self.file(f'Movies/{fmt}/Film (2001) [tmdbid-42]/film.mkv')
        self.file('Movies/Loose (2020).mp4')
        self.file('TV Shows/Example/Season 1/Example S01E02-E03.mkv')
        self.file('TV Shows/Example/Specials/Example S00E01.mkv')
        self.file('TV Shows/Example/tvshow.nfo', '<tvshow><title>Correct title</title><uniqueid type="tvdb">123</uniqueid></tvshow>')
        self.file('Music/Artist/Album/Disc 1/01.flac')
        self.file('Music/Artist/Album/Disc 2/02.mp3')
        self.file('Music/Artist/Album/album.nfo', '<album><title>Record</title><artist>Musician</artist><year>2024</year></album>')
        self.file('Movies/.deletedByTMM/Deleted/movie.mkv')
        self.file('Movies/_Underscore/movie.mkv')
        before = {p.relative_to(self.root):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        data = browser.scan(self.cfg)
        items = {i['title']:i for i in data['items']}
        self.assertEqual(set(items), {'Film','Loose','Correct title','Record','_Underscore'})
        self.assertEqual(len(items['Film']['copies']), 2)
        self.assertEqual(items['Film']['ids'], {'tmdb':'42'})
        show = items['Correct title']
        self.assertEqual(show['seasons'], [0,1])
        episodes = show['copies'][0]['files']
        self.assertEqual([(f['season'],f['episode'],f['episode_end']) for f in episodes], [(1,2,3),(0,1,1)])
        self.assertEqual((items['Record']['artist'],items['Record']['files']), ('Musician',2))
        self.assertEqual(before, {p.relative_to(self.root):p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_explicit_sources_extra_libraries_and_duplicate_paths(self):
        extra = self.root / 'Other'
        extra.mkdir()
        self.file('Other/Movies/Second/film.mkv')
        self.file('SeparateShows/Series/S01E01.mkv')
        self.file('Records/Artist/Album/song.flac')
        self.cfg.update(tv_folder=str(self.root/'SeparateShows'), music_library_root=str(self.root/'Records'),
                        multiple_libraries=True, libraries=[{'name':'Other','path':str(extra)}])
        data = browser.scan(self.cfg)
        self.assertEqual({i['title'] for i in data['items']}, {'Second','Series','Album'})
        self.assertEqual(len([s for s in data['sources'] if s['path']==str(self.root/'Records')]), 1)
        self.assertTrue(any(s['errors'] for s in data['sources']))
        empty = {**identify.DEFAULTS,'plex_library_root':''}
        self.assertEqual(browser.sources(empty), [])
        empty['tv_folder'] = str(self.root/'SeparateShows')
        self.assertEqual([s['kind'] for s in browser.sources(empty)], ['tv'])

    def test_conflicting_provider_ids_are_separate(self):
        for pid in ('1','2'):
            self.file(f'Movies/Same (2000) [tmdbid-{pid}]/film.mkv')
        self.assertEqual(len(browser.scan(self.cfg)['items']), 2)

    def test_search_pages_and_detail_pages(self):
        for n in range(45):
            self.file(f'Movies/Film {n:02}/film.mkv')
        for n in range(105):
            self.file(f'TV Shows/Long Show/Season 1/S01E{n+1:03}.mkv')
        inv = browser.Inventory()
        inv.data = browser.scan(self.cfg)
        inv.state = 'done'
        self.assertEqual(len(inv.view()['items']),40)
        self.assertEqual(len(inv.view(offset=40)['items']),6)
        self.assertEqual(inv.view(query='FILM 04')['total'],1)
        show = inv.view(kind='tv')['items'][0]
        self.assertEqual(show['copies'][0]['files'],105)
        self.assertEqual(len(inv.view(item_id=show['id'])['files']),100)
        self.assertEqual(len(inv.view(item_id=show['id'],file_offset=100)['files']),5)
        for kwargs in ({'kind':'bad'},{'offset':-1},{'item_id':'gone'}):
            with self.assertRaises(ValueError):
                inv.view(**kwargs)

    def test_refresh_deletions_single_worker_and_failure_preserves_inventory(self):
        path = self.file('Movies/Gone/film.mkv')
        inv = browser.Inventory()
        inv.data = browser.scan(self.cfg)
        path.unlink()
        # Run the actual worker deterministically without timing-based polling.
        workers = []
        class Thread:
            def __init__(self, target, **kwargs): workers.append(target)
            def start(self): pass
        with patch.object(browser.threading, 'Thread', Thread):
            inv.start(self.cfg)
            inv.start(self.cfg)
            self.assertEqual(len(workers),1)
            self.assertEqual(inv.view()['total'],1)
            workers.pop()()
            self.assertEqual((inv.state,inv.view()['total']),('done',0))
            inv.start(self.cfg)
            with patch.object(browser,'scan',side_effect=OSError('unavailable')):
                workers.pop()()
            self.assertEqual(inv.state,'error')
            self.assertEqual(inv.view()['total'],0)
            self.assertIn('unavailable', inv.error)

    def test_bad_nfo_and_links(self):
        self.file('TV Shows/Series/S01E01.mkv')
        meta = self.file('TV Shows/Series/tvshow.nfo','<!DOCTYPE x [<!ENTITY a "expanded">]><tvshow><title>&a;</title></tvshow>')
        self.assertEqual(browser.nfo(meta),{})
        meta.write_text('<broken>',encoding='utf-8')
        self.assertEqual(browser.nfo(meta),{})
        try:
            (self.root/'TV Shows'/'Loop').symlink_to(self.root/'TV Shows',target_is_directory=True)
        except OSError:
            self.skipTest('Symlinks unavailable')
        data = browser.scan(self.cfg)
        self.assertEqual(len(data['items']),1)
        self.assertTrue(any('linked folder' in e for s in data['sources'] for e in s['errors']))

    def test_http_refresh_and_query_validation(self):
        self.file('Movies/Example/film.mkv')
        inv = browser.Inventory()
        inv.data = browser.scan(self.cfg)
        inv.state = 'done'
        server = ThreadingHTTPServer(('127.0.0.1',0), app.Handler)
        worker = threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True)
        worker.start()
        try:
            with patch.object(app,'LIBRARY',inv), patch.object(review,'PORT',server.server_port), patch.object(app,'_read_config',return_value=self.cfg), patch.object(inv,'start') as start:
                def request(method,path,origin=None):
                    conn = http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                    try:
                        conn.request(method,path,headers={'Origin':origin} if origin else {})
                        response=conn.getresponse()
                        return response.status,json.loads(response.read())
                    finally:
                        conn.close()
                status,body=request('GET','/api/library?q=EXAMPLE')
                self.assertEqual((status,body['total']),(200,1))
                self.assertEqual(request('GET','/api/library?offset=bad')[0],400)
                self.assertEqual(request('POST','/api/library','https://evil.example')[0],403)
                start.assert_not_called()
                self.assertEqual(request('POST','/api/library')[0],200)
                self.assertEqual(start.call_args.args[0]['plex_library_root'],str(self.root))
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    @unittest.skipUnless(shutil.which('node'),'Node is needed for UI checks')
    def test_ui_escaping_details_and_empty_rip_history(self):
        subprocess.run(['node','-e',r'''
const fs=require('fs'), vm=require('vm'), assert=require('assert');
const html=fs.readFileSync('review.html','utf8');
new Function(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const ctx={};vm.createContext(ctx);
vm.runInContext(html.slice(html.indexOf('const esc ='),html.indexOf('const safe =')),ctx);
vm.runInContext(html.slice(html.indexOf('function libraryItemMarkup('),html.indexOf('async function loadLibraryFiles(')),ctx);
ctx.item={id:'abc',title:'<script>alert(1)</script>',year:'2000',kind:'tv',artist:'',files:1,seasons:[0,1],copies:[{folder:'/media/<show>',library:'Main',format:'DVD'}]};
const markup=vm.runInContext('libraryItemMarkup(item)',ctx);
assert(!markup.includes('<script>'));assert(markup.includes('&lt;script&gt;'));
assert(markup.includes('Specials, Season 1'));assert(markup.includes('/media/&lt;show&gt;'));
ctx.files={files:[{name:'<episode>.mkv',path:'/show/<episode>.mkv',library:'Main',bytes:100,season:0,episode:1,episode_end:2}]};
const detail=vm.runInContext('libraryFilesMarkup(files)',ctx);
assert(detail.includes('Specials · Episode 1–2'));assert(detail.includes('&lt;episode&gt;.mkv'));
const tab={}, shelf={};ctx.PROG=null;ctx.$=(selector)=>selector==='#libraryTab'?tab:selector==='#shelfBox'?shelf:null;
vm.runInContext(html.slice(html.indexOf('function renderShelf('),html.indexOf('// Existing media is a filesystem inventory')),ctx);
vm.runInContext('renderShelf()',ctx);
assert(shelf.innerHTML.includes('Existing media appears in the complete library above'));
assert(html.includes('<div id="existingLibraryBox"></div><div id="shelfBox">'));
'''],cwd=ROOT,check=True)


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP,ignore_errors=True)
