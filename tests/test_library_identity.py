"""Provider namespaces and conflicting IDs must not cause false library matches."""
import shutil
import tempfile
import unittest
from pathlib import Path

import discs
TMP = discs.setup_env({})
import identify


class LibraryIdentity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = {**identify.DEFAULTS,'plex_library_root':str(self.root),'use_omdb':False}

    def entry(self, kind, folder, filename='Some Title S01E01.mkv'):
        path = self.root / ('TV Shows' if kind=='tv' else 'Movies') / 'DVD' / folder
        path.mkdir(parents=True)
        (path/filename).touch()
        return path

    def library(self):
        return identify.index_library(self.root,self.cfg)

    def test_equal_numeric_ids_from_different_providers_are_not_same_show(self):
        self.entry('tv','Other Show (2000) [tvdbid-42]')
        self.entry('tv','Our Show (2000) [tmdbid-42]','Our Show S01E02.mkv')
        self.assertEqual(identify.episodes_in_library(self.library(),'42','our show',1),{2})

    def test_conflicting_ids_override_equal_titles_for_movies_and_shows(self):
        for kind in ('tv','movie'):
            self.entry(kind,'Some Title (2000) [tvdbid-42]')
            self.entry(kind,'Some Title (2000) [tmdbid-99]')
            plan={'kind':kind,'title':'Some Title','year':'2000','tmdb_id':'42'}
            self.assertEqual(identify.library_folders(plan,self.library()),[])

    def test_matching_provider_id_survives_title_and_year_differences(self):
        path = self.entry('tv','Localized Title (1999) [tmdbid-42]')
        plan={'kind':'tv','title':'Original Title','year':'2000','tmdb_id':'42'}
        self.assertEqual([e['folder'] for e in identify.library_folders(plan,self.library())],[path])

    def test_title_fallback_is_kept_for_unidentified_media(self):
        plain = self.entry('tv','Some Title (2000)')
        tagged = self.entry('tv','Some Title (2000) [tvdbid-42]')
        plan={'kind':'tv','title':'Some Title','year':'2000','tmdb_id':'42'}
        self.assertEqual([e['folder'] for e in identify.library_folders(plan,self.library())],[plain])
        plan['tmdb_id']=''
        self.assertEqual({e['folder'] for e in identify.library_folders(plan,self.library())},{plain,tagged})
        self.assertEqual(identify.episodes_in_library(self.library(),'','some title',1),{1})
        plan['year']='2010'
        self.assertEqual(identify.library_folders(plan,self.library()),[])

    def test_false_match_cannot_skip_a_rip_or_redirect_its_extras(self):
        self.entry('movie','Some Title (2000) [tvdbid-42]','Some Title.mkv')
        plan={'kind':'movie','title':'Some Title','year':'2000','tmdb_id':'42','format':'DVD',
              'library_dir':'Movies/Correct','items':[
                  {'source':'main.mkv','role':'main','action':'move','dest_dir':'Movies/Correct','name':'Some Title'},
                  {'source':'extra.mkv','role':'extra','action':'move','dest_dir':'Movies/Correct','name':'Making of'}]}
        identify.mark_library_copies(plan,self.library(),self.cfg)
        self.assertEqual([i['action'] for i in plan['items']],['move','move'])
        self.assertEqual(plan['library_dir'],'Movies/Correct')
        self.assertFalse(plan.get('warnings'))

    def test_movie_planner_does_not_warn_about_unrelated_provider_id(self):
        self.entry('movie','Some Title (2000) [tvdbid-42]','Some Title.mkv')
        class TMDB:
            def movie(self, mid):
                return {'id':42,'title':'Some Title','release_date':'2000-01-01','runtime':90}
        titles=[{'title_id':0,'output_file':'main.mkv','duration_seconds':5400,'duration':'1:30:00'}]
        for provider in ('tvdb','tmdb'):
            lib=self.library()
            lib['movies'][0]['id_src']=provider
            warnings=[]
            identify.plan_movie(self.root,{'disc_label':'SOME_TITLE','titles':titles},titles,
                                {'query':'Some Title','force_id':'42'},TMDB(),lib,self.cfg,warnings)
            self.assertEqual(any(w.startswith('Already in library:') for w in warnings),provider=='tmdb')


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP,ignore_errors=True)
