"""Supporting files in throwaway libraries; no real web requests or media changes."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({})
import supporting as s
import identify
import app
import review
import paths
import refsubs

JPG = b'\xff\xd8\xffimage'
PNG = b'\x89PNG\r\n\x1a\nimage'
SHOW = {'id': 123, 'name': 'Show & 日本語', 'overview': 'A <story>', 'first_air_date': '2002-01-01',
        'poster_path': '/poster.jpg', 'backdrop_path': '/backdrop.jpg', 'genres': [{'name':'Drama'}],
        'vote_average': 8.1, 'vote_count': 12}
EP = {'id': 1001, 'episode_number': 1, 'name': 'First & foremost', 'overview':'Episode plot',
      'air_date': '2002-01-01', 'still_path':'/still.jpg', 'runtime': 24,
      'guest_stars': [{'name':'Actor', 'character':'Guest'}], 'crew':[{'name':'Director','job':'Director'}]}


class FakeTMDB:
    def __init__(self):
        self.calls = []
    def get(self, path, **params):
        self.calls.append((path, params))
        if path == '/tv/123': return copy.deepcopy(SHOW)
        if path.endswith('/external_ids'): return {'tvdb_id': 456, 'imdb_id':'tt123'}
        if path.endswith('/aggregate_credits'): return {'cast':[{'name':'Actor', 'roles':[{'character':'Lead'}]}]}
        if path.endswith('/images'): return {'posters':[{'file_path':'/keyart.jpg','iso_639_1':None}]}
        if '/season/' in path:
            return {'poster_path':'/season.jpg', 'episodes':[copy.deepcopy(EP), dict(EP, id=1002, episode_number=2)]}
        return {}


class Supporting(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=TMP)) / 'Show (2002)'
        self.root.mkdir()
        self.season = self.root / 'Season 01'
        self.season.mkdir()
        self.video = self.season / 'Show - S01E01 - First.mkv'
        self.video.write_bytes(b'video remains unchanged')
        self.cfg = {k:True for k in s.OPTIONS if k != 'support_subtitles'}
        self.tmdb = FakeTMDB()
        def fetch(url, *args):
            if url.endswith('.png'): return PNG
            if url.endswith('.mp3'): return b'ID3theme'
            return JPG
        p = patch.object(s, 'read_url', side_effect=fetch)
        self.fetch = p.start()
        self.addCleanup(p.stop)
        p = patch.object(s.shutil, 'which', return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def writer(self, cfg=None, replace=False):
        writer = s.Writer(self.cfg if cfg is None else cfg, self.tmdb, replace)
        writer.fanart = Mock(return_value={
            key: [{'url':f'https://assets.fanart.tv/{key}.{ext}', 'season':'1', 'lang':'en'}]
            for key, ext in [('tvbanner','jpg'),('tvthumb','jpg'),('hdtvlogo','png'),('hdclearart','png'),
                             ('characterart','png'),('seasonbanner','jpg'),('seasonthumb','jpg'),('showbackground','jpg')]
        })
        return writer

    def test_full_layout_and_nfo_content(self):
        writer = self.writer()
        results = writer.run(self.root, '123')
        expected = {'tvshow.nfo','poster.jpg','fanart.jpg','banner.jpg','thumb.jpg','clearlogo.png',
                    'clearart.png','characterart.png','keyart.jpg','theme.mp3','season01-poster.jpg',
                    'season01-banner.jpg','season01-thumb.jpg','season01-fanart.jpg'}
        self.assertEqual({p.name for p in self.root.iterdir() if p.is_file()}, expected)
        self.assertTrue(all(r['state']=='written' for r in results), results)
        self.assertFalse((self.season / 'poster.jpg').exists())
        self.assertTrue(self.video.with_name(self.video.stem+'-thumb.jpg').exists())
        show = ET.parse(self.root/'tvshow.nfo').getroot()
        self.assertEqual(show.findtext('title'), SHOW['name'])
        self.assertEqual(show.findtext('plot'), SHOW['overview'])
        self.assertEqual(show.findtext('uniqueid[@type="tmdb"]'), '123')
        self.assertEqual(show.findtext('uniqueid[@type="tvdb"]'), '456')
        self.assertEqual(show.findtext('actor/role'), 'Lead')
        ep = ET.parse(self.video.with_suffix('.nfo')).getroot()
        self.assertEqual(ep.findtext('uniqueid[@type="tmdb"]'), '1001')
        self.assertEqual(ep.findtext('episode'), '1')
        self.assertEqual(ep.findtext('season'), '1')
        self.assertEqual(ep.findtext('director'), 'Director')
        self.assertEqual(self.video.read_bytes(), b'video remains unchanged')

    def test_defaults_make_no_requests_and_write_nothing(self):
        self.assertEqual(self.writer({}).run(self.root, '123'), [])
        self.assertEqual(self.tmdb.calls, [])
        self.fetch.assert_not_called()

    def test_preserve_existing_and_explicit_replace(self):
        poster = self.root/'poster.jpg'
        poster.write_bytes(b'my poster')
        self.writer({'support_show_art':True}).run(self.root, '123')
        self.assertEqual(poster.read_bytes(), b'my poster')
        self.assertFalse(any(c.args[0].endswith('/poster.jpg') for c in self.fetch.call_args_list))
        self.writer({'support_show_art':True}, replace=True).run(self.root, '123')
        self.assertEqual(poster.read_bytes(), JPG)
        self.assertEqual(list(self.root.glob('.shelfrip-*')), [])

    def test_failed_replace_keeps_existing_file(self):
        poster = self.root/'poster.jpg'
        poster.write_bytes(b'original')
        self.fetch.side_effect = TimeoutError('credential URL must not be exposed')
        result = self.writer({'support_show_art':True}, True).run(self.root, '123')
        self.assertEqual(poster.read_bytes(), b'original')
        self.assertTrue(any(r['state']=='failed' for r in result))
        self.assertNotIn('credential', json.dumps(result))

    def test_unavailable_art_is_reported_without_placeholder_files(self):
        writer = self.writer({'support_show_art':True})
        writer.fanart.return_value = {}
        results = writer.run(self.root, '123')
        self.assertTrue(any(r['path'].endswith('banner.jpg') and r['state']=='unavailable' for r in results))
        self.assertFalse((self.root/'banner.jpg').exists())
        self.assertTrue((self.root/'poster.jpg').exists())

    def test_disabled_types_do_not_get_written(self):
        self.writer({'support_episode_art':True}).run(self.root, '123')
        self.assertEqual([p.name for p in self.root.iterdir()], ['Season 01'])
        self.assertFalse(self.video.with_suffix('.nfo').exists())
        self.assertEqual(self.fetch.call_count, 1)

    def test_specials_and_multi_episode_files(self):
        specials = self.root/'Specials'
        specials.mkdir()
        special = specials/'Show - S00E01 - Special.mkv'
        special.write_bytes(b'video')
        multi = self.season/'Show - s01e01-e02 - Combined.mkv'
        multi.write_bytes(b'video')
        self.writer({'support_nfo':True,'support_season_art':True}).run(self.root, '123')
        self.assertEqual(ET.parse(special.with_suffix('.nfo')).findtext('season'), '0')
        nodes = ET.fromstring(b'<episodes>'+multi.with_suffix('.nfo').read_bytes()+b'</episodes>')
        self.assertEqual([x.findtext('episode') for x in nodes], ['1','2'])
        self.assertTrue((self.root/'season00-poster.jpg').exists())

    def test_filename_ranges_and_extras(self):
        self.assertEqual(s.episodes(Path('X S01E02-E04.mkv')), (1,[2,3,4]))
        self.assertEqual(s.episodes(Path('X S01E02E03.mkv')), (1,[2,3]))
        self.assertIsNone(s.episodes(Path('X S01E02-featurette.mkv')))
        self.assertIsNone(s.episodes(Path('X S01E02-E9999999.mkv')))

    def test_selected_filed_paths_only_and_mp4_extension(self):
        other = self.season/'Show - S01E02.mp4'
        other.write_bytes(b'video')
        self.writer({'support_nfo':True}).run(self.root,'123',[other])
        self.assertTrue(other.with_suffix('.nfo').exists())
        self.assertFalse(self.video.with_suffix('.nfo').exists())

    def test_invalid_id_does_not_guess_or_request(self):
        result = self.writer().run(self.root, '')
        self.assertEqual(result[0]['state'], 'unavailable')
        self.assertEqual(self.tmdb.calls, [])

    def test_atomic_no_overwrite_and_cleanup(self):
        target = self.root/'poster.jpg'
        self.assertEqual(s.write_file(self.root,target,b'first'), 'written')
        self.assertEqual(s.write_file(self.root,target,b'second'), 'kept')
        with patch.object(s.os,'link',side_effect=OSError('disk full')):
            with self.assertRaises(OSError): s.write_file(self.root,self.root/'banner.jpg',b'data')
        self.assertEqual(target.read_bytes(),b'first')
        self.assertEqual(list(self.root.glob('.shelfrip-*')),[])

    @unittest.skipIf(os.name == 'nt', 'symlink creation needs Windows developer mode')
    def test_symlinks_and_paths_outside_show_are_not_written(self):
        other = Path(tempfile.mkdtemp(dir=TMP))
        original = other/'poster.jpg'
        original.write_bytes(b'keep')
        (self.root/'poster.jpg').symlink_to(original)
        with self.assertRaises(ValueError): s.write_file(self.root,self.root/'poster.jpg',JPG,True)
        with self.assertRaises(ValueError): s.write_file(self.root,other/'new.jpg',JPG)
        self.assertEqual(original.read_bytes(),b'keep')

    def test_unexpected_image_content_does_not_get_saved(self):
        self.fetch.side_effect = lambda *args: b'<html>error</html>'
        result = self.writer({'support_show_art':True,'support_themes':True}).run(self.root,'123')
        self.assertTrue(all(r['state']=='failed' for r in result))
        self.assertFalse((self.root/'poster.jpg').exists())
        self.assertFalse((self.root/'theme.mp3').exists())

    def test_subtitle_language_flags_and_existing_files(self):
        client = Mock()
        client.ready.return_value = ''
        client.find.return_value = {'file_id':1, 'forced':True, 'hearing_impaired':True}
        client.download.return_value = '1\n00:00:01,000 --> 00:00:02,000\nHello\n'
        cfg = {'support_subtitles':True,'support_subtitle_language':'eng'}
        with patch.object(refsubs,'OpenSubtitles',return_value=client):
            self.writer(cfg).run(self.root,'123')
            target = self.video.with_suffix('.eng.forced.sdh.srt')
            self.assertTrue(target.exists())
            client.find.assert_called_once_with('123',1,1,'en')
            client.reset_mock()
            self.writer(cfg).run(self.root,'123')
            client.download.assert_not_called()
            client.find.assert_not_called()

    def test_missing_subtitle_account_is_reported(self):
        client = Mock()
        client.ready.return_value = 'missing login'
        with patch.object(refsubs,'OpenSubtitles',return_value=client):
            result=self.writer({'support_subtitles':True,'support_subtitle_language':'jpn'}).run(self.root,'123')
        self.assertTrue(any(r['state']=='unavailable' for r in result))
        client.find.assert_not_called()

    def test_media_stream_details(self):
        probe = Mock(returncode=0,stdout=json.dumps({'streams':[{'codec_type':'video','codec_name':'h264',
                       'width':1920,'height':1080,'duration':'1440'},
                       {'codec_type':'audio','codec_name':'aac','channels':2,'tags':{'language':'jpn'}}]}).encode())
        with patch.object(s.shutil,'which',return_value='ffprobe'), patch.object(s.subprocess,'run',return_value=probe):
            root=ET.fromstring(s.episode_nfo([EP],SHOW,1,self.video))
        self.assertEqual(root.findtext('fileinfo/streamdetails/video/width'),'1920')
        self.assertEqual(root.findtext('fileinfo/streamdetails/audio/language'),'jpn')

    def test_provider_qualified_library_discovery(self):
        library = Path(tempfile.mkdtemp(dir=TMP))
        tv = library/'shows'
        tv.mkdir()
        for name,nfo in [('Tagged (2000) [tmdbid-123]',''), ('Plain (2002)','<tvshow><tmdbid>123</tmdbid></tvshow>'),
                         ('Unknown (2003)','<tvshow><id>123</id></tvshow>'),
                         ('Conflict (2004) {tmdb-124}','<tvshow><tmdbid>123</tmdbid></tvshow>')]:
            folder=tv/name
            folder.mkdir()
            if nfo: (folder/'tvshow.nfo').write_text(nfo)
        cfg={**identify.DEFAULTS,'plex_library_root':str(library),'tv_folder':'shows'}
        found={p.name:tid for p,tid in s.library_shows(cfg)}
        self.assertEqual(found, {'Tagged (2000) [tmdbid-123]':'123','Plain (2002)':'123',
                                'Unknown (2003)':'','Conflict (2004) {tmdb-124}':''})


class Integration(unittest.TestCase):
    def test_filing_finishes_even_when_supporting_writer_fails(self):
        folder=Path(tempfile.mkdtemp(dir=TMP))
        (folder/'title.mkv').write_bytes(b'video')
        library=Path(tempfile.mkdtemp(dir=TMP))
        plan={'kind':'tv','title':'Test','tmdb_id':'123','library_dir':'Shows\\Test (2002)',
              'library_root':str(library),'items':[{'source':'title.mkv','action':'move','role':'episode',
              'name':'Test - S01E01 - First','dest_dir':'Shows\\Test (2002)\\Season 1'}]}
        review.JOBS[folder.name]={'state':'running','done_bytes':0}
        def place(src,dst,*args):
            dst.parent.mkdir(parents=True,exist_ok=True)
            dst.write_bytes(src.read_bytes())
            return dst
        with patch.object(review,'CFG',{'support_nfo':True,'eject_after_filing':False}), \
             patch.object(review,'_place',side_effect=place), \
             patch.object(review.split,'tag_audio',return_value=''), \
             patch.object(review.split,'set_default_tracks',return_value=''), \
             patch.object(s.Writer,'run',side_effect=OSError('provider failure')) as run, \
             patch('catalog.record'), patch('community.share'), patch('discdb.remember'), \
             patch.object(review,'prepare_contribution',return_value=''), \
             patch.object(review,'library'), patch.object(review.threading,'Thread'):
            review.file_job(folder,plan)
        self.assertEqual(review.JOBS[folder.name]['state'],'done')
        self.assertIn('Supporting files could not be completed',review.JOBS[folder.name]['note'])
        self.assertEqual(Path(plan['items'][0]['filed_to']).read_bytes(),b'video')
        self.assertEqual(run.call_args.args[0],library/'Shows'/'Test (2002)')
        self.assertEqual(run.call_args.args[2],[Path(plan['items'][0]['filed_to'])])
        self.assertEqual(plan['status'],'filed')

    def test_settings_defaults_validation_and_masked_key(self):
        original=app._read_config()
        self.addCleanup(paths.write_config,original)
        paths.write_config({'fanart_api_key':'test-private-key','shared_tmdb':False})
        with patch.object(app,'setup_check',return_value=[]),patch.object(app,'linux_desktop_status',return_value={}):
            settings=app.settings_view()
        values={r['key']:r['value'] for r in settings['settings']}
        self.assertTrue(all(values[k] is False for k in s.OPTIONS))
        self.assertIs(values['fanart_api_key'],True)
        self.assertNotIn('test-private-key',json.dumps(settings))
        app.save_settings({'support_nfo':True,'support_language':'ja','support_subtitle_language':'jpn'})
        self.assertTrue(app._read_config()['support_nfo'])
        with self.assertRaises(ValueError): app.save_settings({'support_language':'invalid'})
        with self.assertRaises(ValueError): app.save_settings({'support_subtitle_language':'invalid'})
        import trouble
        self.assertNotIn('test-private-key',trouble._scrub('test-private-key',app._read_config()))

    def test_refresh_is_asynchronous_and_duplicate_start_is_reused(self):
        old=s.snapshot()
        self.addCleanup(s.STATE.update,old)
        s.STATE.update(state='idle',results=[])
        cfg={'support_nfo':True}
        with patch.object(s.threading,'Thread') as thread,patch.object(s,'library_shows',return_value=[]):
            result=s.start_refresh(cfg,FakeTMDB())
            self.assertEqual(result['state'],'running')
            s.start_refresh(cfg,FakeTMDB())
            thread.assert_called_once()
            thread.return_value.start.assert_called_once()
            thread.call_args.kwargs['target']()
        self.assertEqual(s.snapshot()['state'],'done')
        with self.assertRaises(ValueError): s.start_refresh({},FakeTMDB())

    def test_refresh_continues_when_one_show_cannot_be_processed(self):
        old=s.snapshot()
        self.addCleanup(s.STATE.update,old)
        s.STATE.update(state='idle',results=[])
        missing=Path(TMP)/'missing'
        with patch.object(s.threading,'Thread') as thread, \
             patch.object(s,'library_shows',return_value=[(missing,'123'),(missing,'456')]):
            s.start_refresh({'support_nfo':True},FakeTMDB())
            thread.call_args.kwargs['target']()
        self.assertEqual(s.snapshot()['state'],'done')
        self.assertEqual(len(s.snapshot()['results']),2)

    def test_download_enforces_size_timeout_and_https(self):
        # Use the real downloader here; other tests patch it to avoid network traffic.
        response=Mock()
        response.geturl.return_value='https://assets.fanart.tv/image.jpg'
        response.read.return_value=JPG
        response.__enter__=Mock(return_value=response)
        response.__exit__=Mock(return_value=False)
        with patch.object(s.urllib.request,'urlopen',return_value=response) as request:
            self.assertEqual(s.read_url(response.geturl()),JPG)
            self.assertEqual(request.call_args.kwargs['timeout'],20)
            response.read.return_value=b'x'*11
            with self.assertRaises(ValueError): s.read_url('https://example.org/image.jpg',limit=10)
            response.read.assert_called_with(11)
            response.geturl.return_value='http://example.org/image.jpg'
            with self.assertRaises(ValueError): s.read_url('https://example.org/image.jpg')
        with self.assertRaises(ValueError): s.read_url('file:///etc/passwd')

    def test_subtitle_provider_keeps_forced_and_sdh_metadata(self):
        client=refsubs.OpenSubtitles({},resolve_password=False)
        result={'data':[{'attributes':{'files':[{'file_id':1}], 'foreign_parts_only':True,
                       'hearing_impaired':True,'feature_details':{'season_number':1,'episode_number':2}}}]}
        with patch.object(client,'_call',return_value=result):
            hit=client.find('123',1,2,'en')
        self.assertTrue(hit['forced'])
        self.assertTrue(hit['hearing_impaired'])


    def test_refresh_api_validates_replacement_and_handles_cancel(self):
        handler=Mock()
        handler.headers={}
        handler.path='/api/supporting'
        with patch.object(review,'UPDATING',False), \
             patch.object(s,'start_refresh',return_value={'state':'running','results':[]}) as start, \
             patch.object(s,'cancel_refresh',return_value={'state':'running','results':[]}) as cancel:
            handler.body.return_value={'replace':'false'}
            app.Handler.do_POST(handler)
            self.assertEqual(handler.send.call_args.args[0],400)
            start.assert_not_called()
            handler.body.return_value={'replace':False}
            app.Handler.do_POST(handler)
            self.assertEqual(handler.send.call_args.args[0],200)
            self.assertIs(start.call_args.args[2],False)
            handler.body.return_value={'cancel':True}
            app.Handler.do_POST(handler)
            cancel.assert_called_once()

    def test_cancelled_writer_does_not_publish_download(self):
        root=Path(tempfile.mkdtemp(dir=TMP))
        cancel=False
        def supplier():
            nonlocal cancel
            cancel=True
            return JPG
        writer=s.Writer({'support_show_art':True},FakeTMDB(),cancelled=lambda:cancel)
        with self.assertRaises(s.Cancelled): writer.save(root,root/'poster.jpg',supplier)
        self.assertFalse((root/'poster.jpg').exists())

    def test_no_overwrite_when_another_program_creates_the_file(self):
        root=Path(tempfile.mkdtemp(dir=TMP))
        target=root/'poster.jpg'
        def link(src,dst):
            target.write_bytes(b'other program')
            raise FileExistsError()
        with patch.object(s.os,'link',side_effect=link):
            self.assertEqual(s.write_file(root,target,JPG),'kept')
        self.assertEqual(target.read_bytes(),b'other program')
        self.assertEqual(list(root.glob('.shelfrip-*')),[])

    def test_artwork_language_and_season_are_not_confused(self):
        images=[{'url':'season2','season':'2','lang':'en','likes':100},
                {'url':'french','season':'1','lang':'fr','likes':50},
                {'url':'english','season':'1','lang':'en','likes':1}]
        self.assertEqual(s.choose(images,'en',1)['url'],'english')
        self.assertEqual(s.choose(images,'en',3),{})

    def test_fanart_uses_tvdb_id_and_encodes_private_key(self):
        writer=s.Writer({'fanart_api_key':'private key&value'},FakeTMDB())
        with patch.object(s,'read_url',return_value=b'{"tvbanner":[]}') as fetch:
            self.assertEqual(writer.fanart(456),{'tvbanner':[]})
        from urllib.parse import urlsplit,parse_qs
        url=urlsplit(fetch.call_args.args[0])
        self.assertEqual(url.path,'/v3/tv/456')
        self.assertEqual(parse_qs(url.query)['api_key'],['private key&value'])
        with patch.object(s,'read_url',side_effect=OSError('private key&value')):
            self.assertEqual(writer.fanart(456),{})
        self.assertNotIn('private key',json.dumps(writer.results))

    def test_current_kodi_does_not_receive_legacy_multi_episode_nfo(self):
        root=Path(tempfile.mkdtemp(dir=TMP))
        video=root/'Show - S01E01-E02.mkv'
        video.touch()
        writer=s.Writer({'support_nfo':True,'media_server':'kodi'},FakeTMDB())
        writer.run(root,'123')
        self.assertFalse(video.with_suffix('.nfo').exists())
        self.assertTrue(any('Kodi' in x['detail'] for x in writer.results))

    def test_extras_and_hidden_directories_are_skipped(self):
        root=Path(tempfile.mkdtemp(dir=TMP))
        for name in ('Featurettes','.deletedByTMM'):
            folder=root/name
            folder.mkdir()
            (folder/'Show - S01E01.mkv').touch()
        writer=s.Writer({'support_episode_art':True},FakeTMDB())
        with patch.object(s,'read_url') as fetch:
            writer.run(root,'123')
            fetch.assert_not_called()
        self.assertEqual(list(root.rglob('*.jpg')),[])


if __name__ == '__main__':
    unittest.main()
