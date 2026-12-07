"""Provider IDs may stay in metadata without being repeated in filesystem names."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({})
import identify
import naming


class ProviderPathTags(unittest.TestCase):
    def test_server_styles_and_opt_out(self):
        for server, expected in [('plex','{tmdb-46260}'),('jellyfin','[tmdbid-46260]'),('emby','[tmdbid=46260]'),('kodi','')]:
            cfg = {'media_server':server}
            self.assertEqual(naming.id_tag(cfg, '46260'), expected)
            cfg['provider_ids_in_names'] = False
            self.assertEqual(naming.id_tag(cfg, '46260'), '')
            self.assertFalse(naming.page_info(cfg)['provider_ids_in_names'])

    def entry(self, folder, tid='', fmt=''):
        return dict(folder_name=folder,title='Naruto',year='2002',id=tid,id_src='tmdb' if tid else '',format_folder=fmt)

    def test_reuse_both_tagged_and_plain_folders(self):
        for existing in ['Naruto (2002)', 'Naruto (2002) [tmdbid-46260]']:
            warnings = []
            result = identify.reuse_library_folder('shows\\Naruto (2002)', 'Naruto', '2002', '46260',
                       [self.entry(existing, '46260')], {'media_server':'jellyfin'}, warnings)
            self.assertEqual(result, 'shows\\' + existing)
            self.assertEqual(warnings, [])
        result = identify.reuse_library_folder('shows\\Naruto (2002) [tmdbid-46260]', 'Naruto', '2002', '46260',
                   [self.entry('Naruto (2002)')], {}, [])
        self.assertEqual(result, 'shows\\Naruto (2002)')

    def test_conflicting_id_gets_distinct_path(self):
        warnings = []
        result = identify.reuse_library_folder('shows\\Naruto (2002)', 'Naruto', '2002', '46260',
                   [self.entry('Naruto (2002)', '999')], {'media_server':'jellyfin','provider_ids_in_names':False}, warnings)
        self.assertEqual(result, 'shows\\Naruto (2002) [tmdbid-46260]')
        self.assertTrue(warnings)

    def test_other_format_does_not_change_destination(self):
        result = identify.reuse_library_folder('shows\\DVD\\Naruto (2002)', 'Naruto', '2002', '46260',
                   [self.entry('Existing Name', '46260', 'Blu-Ray')], {'format_folders':True}, [])
        self.assertEqual(result, 'shows\\DVD\\Naruto (2002)')

    def test_index_reads_nfo_id_without_renaming(self):
        root = TMP / 'nfo-library'
        show = root / 'shows' / 'Naruto (2002)'
        show.mkdir(parents=True)
        (show / 'tvshow.nfo').write_text('<tvshow><uniqueid type="tmdb">46260</uniqueid></tvshow>')
        cfg = dict(identify.DEFAULTS, plex_library_root=str(root), tv_folder='shows')
        item = identify.index_library(root, cfg)['shows'][0]
        self.assertEqual((item['id_src'],item['id']), ('tmdb','46260'))
        self.assertEqual(item['folder_name'], 'Naruto (2002)')
        self.assertTrue(show.exists())
        (show / 'tvshow.nfo').write_text('<broken')
        self.assertEqual(identify.nfo_tmdb_id(show / 'tvshow.nfo'), '')

    def test_movie_plan_omits_tags_but_keeps_confirmed_id(self):
        class TMDB:
            def movie(self, tid):
                return {"id":tid,"title":"Some Film","release_date":"2001-01-01","runtime":100}
        title = {"title_id":0,"output_file":"t00.mkv","duration_seconds":6000,"duration":"1:40:00"}
        disc = {"disc_label":"SOME_FILM","titles":[title]}
        cfg = dict(identify.DEFAULTS, plex_library_root=str(TMP / 'lib'),
                   media_server='jellyfin', provider_ids_in_names=False, omdb_api_key='')
        label = dict(identify.parse_label('SOME_FILM'), force_id='42')
        plan = identify.plan_movie(TMP / 'rip', disc, [title], label, TMDB(), {'movies':[],'shows':[]}, cfg, [])
        self.assertEqual(plan['tmdb_id'], '42')
        self.assertEqual(plan['library_dir'], 'Movies\\Some Film (2001)')
        self.assertEqual(plan['items'][0]['name'], 'Some Film (2001)')
        self.assertEqual(plan['items'][0]['dest_dir'], plan['library_dir'])

    def test_tv_plan_omits_tags_but_keeps_confirmed_id(self):
        class TMDB:
            def tv(self, tid):
                return {"id":tid,"name":"Naruto","first_air_date":"2002-10-03","episode_run_time":[24]}
            def season(self, tid, season):
                return {"episodes":[{"episode_number":1,"name":"Enter Naruto","runtime":24}]}
        title = {"title_id":0,"output_file":"t00.mkv","duration_seconds":1440,"duration":"0:24:00"}
        disc = {"disc_label":"NARUTO_S1_D1","titles":[title]}
        cfg = dict(identify.DEFAULTS, plex_library_root=str(TMP / 'lib'),
                   media_server='jellyfin',provider_ids_in_names=False,use_tvmaze=False)
        label = dict(identify.parse_label(disc['disc_label']), force_id='46260')
        plan = identify.plan_tv(TMP / 'rip' / 'DISC', TMP / 'rip', disc, [title], label, TMDB(),
                                {'movies':[],'shows':[]}, None, cfg, [])
        self.assertEqual(plan['tmdb_id'], '46260')
        self.assertEqual(plan['library_dir'], 'TV Shows\\Naruto (2002)')
        self.assertEqual(plan['items'][0]['dest_dir'], plan['library_dir'] + '\\Season 1')


if __name__ == '__main__':
    unittest.main()
