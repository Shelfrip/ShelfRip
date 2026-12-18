"""Report absent seasons using confirmed metadata, with explicit incomplete-check feedback."""
import datetime as dt
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import discs
TMP = discs.setup_env({})
import app
import library_reports
import identify
import plex
import review

TODAY = dt.date(2026, 12, 6)


class FakeTMDB:
    def __init__(self, episodes=None):
        self.episodes = episodes if episodes is not None else {
            0:[{'episode_number':1,'air_date':'2000-01-01'}],
            1:[{'episode_number':n,'air_date':'2000-01-01'} for n in range(1,4)],
            2:[{'episode_number':n,'air_date':'2001-01-01'} for n in range(1,3)],
            4:[{'episode_number':n,'air_date':'2003-01-01'} for n in range(1,10)],
            5:[{'episode_number':1,'air_date':'2999-01-01'}],
        }
        self.calls = []

    def tv(self, tid):
        self.calls.append(('tv',tid))
        return {'seasons':[{'season_number':s,'episode_count':len(e)} for s,e in self.episodes.items()]}

    def season(self, tid, sn):
        self.calls.append(('season',tid,sn))
        return {'episodes':self.episodes[sn]}


class ReportSeasons(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = {**identify.DEFAULTS,'plex_library_root':str(self.root)}

    def show(self, name='Futurama (1999)', nfo='<tvshow><uniqueid type="tmdb">615</uniqueid></tvshow>'):
        folder = self.root / 'TV Shows' / name
        folder.mkdir(parents=True, exist_ok=True)
        if nfo:
            (folder/'tvshow.nfo').write_text(nfo,encoding='utf-8')
        for n in (1,2,6,7):
            (folder/f'Futurama S04E{n:02}.mkv').touch()
        return folder

    def report(self, tmdb):
        with patch.object(review,'CFG',self.cfg), patch.object(review,'TMDB',tmdb), \
             patch.object(review,'library',side_effect=lambda **kw:identify.index_library(self.root,self.cfg)), \
             patch.object(plex,'audit',return_value={'off':True}):
            app.build_report()
        self.assertEqual(app.REPORT['state'],'done',app.REPORT)
        return app.REPORT['tv']

    def test_nfo_identifies_show_and_reports_absent_seasons(self):
        folder = self.show()
        before = {p.name:p.read_bytes() for p in folder.iterdir()}
        tmdb = FakeTMDB()
        rows = self.report(tmdb)
        self.assertEqual(len(rows),1)
        seasons = {s['season']:s for s in rows[0]['seasons']}
        self.assertEqual(set(seasons),{1,2,4})
        self.assertIsNone(seasons[1]['missing'])
        self.assertEqual((seasons[1]['have'],seasons[1]['total']),(0,3))
        self.assertIsNone(seasons[2]['missing'])
        self.assertEqual(seasons[4]['missing'],[3,4,5,8,9])
        self.assertEqual(rows[0]['notes'],[])
        self.assertIn(('tv',615),tmdb.calls)
        self.assertNotIn(('season',615,0),tmdb.calls)
        self.assertEqual(before,{p.name:p.read_bytes() for p in folder.iterdir()})

    def test_folder_id_takes_precedence_and_rebuild_notices_new_files(self):
        folder = self.show('Futurama (1999) [tmdbid-615]', '<tvshow><tmdbid>999</tmdbid></tvshow>')
        tmdb = FakeTMDB()
        self.report(tmdb)
        self.assertIn(('tv',615),tmdb.calls)
        self.assertNotIn(('tv',999),tmdb.calls)
        for n in range(1,4):
            (folder/f'Futurama S01E{n:02}.mkv').touch()
        self.assertNotIn(1,[s['season'] for s in self.report(tmdb)[0]['seasons']])

    def test_first_last_and_noncontiguous_expected_episode_numbers(self):
        rows = library_reports.report_season_rows({1:{2:{'DVD'},4:{'DVD','Blu-Ray'}}},{1:{1,2,4,6}})
        self.assertEqual(rows[0]['missing'],[1,6])
        self.assertEqual(rows[0]['multi'],[4])
        self.assertEqual(rows[0]['total'],4)

    def test_episode_copies_across_formats_share_the_same_show(self):
        self.show('DVD/Futurama (1999)')
        folder = self.show('Blu-Ray/Futurama (1999) [tmdbid-615]', nfo='')
        for n in (3,4,5,8,9):
            (folder/f'Futurama S04E{n:02}.mkv').touch()
        rows = self.report(FakeTMDB())
        self.assertEqual(len(rows),1)
        season = next(s for s in rows[0]['seasons'] if s['season']==4)
        self.assertEqual(season['missing'],[])
        self.assertEqual(season['have'],9)
        self.assertEqual(season['multi'],[1,2,6,7])

    def test_future_and_unknown_dates_are_not_reported_missing(self):
        tmdb = FakeTMDB({1:[{'episode_number':1,'air_date':'2026-12-05'},
                           {'episode_number':2,'air_date':'2026-12-06'},
                           {'episode_number':3,'air_date':'2026-12-07'},
                           {'episode_number':4,'air_date':None},
                           {'episode_number':5,'air_date':'invalid'}],
                        2:[{'episode_number':1,'air_date':'2027-01-01'}]})
        expected,notes = library_reports.report_expected_episodes(tmdb,'615',TODAY)
        self.assertEqual(expected,{1:{1,2},2:set()})
        self.assertTrue(notes)
        rows = library_reports.report_season_rows({1:{1:{'DVD'}}},expected)
        self.assertEqual([(s['season'],s['missing']) for s in rows],[(1,[2])])

    def test_metadata_failure_and_missing_id_have_visible_limitations(self):
        folder = self.show(nfo='')
        tmdb = FakeTMDB()
        rows = self.report(tmdb)
        self.assertEqual(tmdb.calls,[])
        self.assertIn('No confirmed TMDB ID',rows[0]['notes'][0])
        # With no authoritative episode list, infer only gaps bounded by local files.
        self.assertEqual(rows[0]['seasons'][0]['missing'],[3,4,5])
        (folder/'tvshow.nfo').write_text('<tvshow><tmdbid>615</tmdbid></tvshow>',encoding='utf-8')
        self.assertIn('unavailable',self.report(None)[0]['notes'][0])
        with patch.object(tmdb,'tv',side_effect=OSError('offline')):
            rows = self.report(tmdb)
        self.assertIn('could not be checked',rows[0]['notes'][0])
        self.assertEqual(len(rows[0]['seasons']),1)

    def test_failed_season_fetch_keeps_other_seasons_and_reports_limitation(self):
        tmdb = FakeTMDB()
        original = tmdb.season
        # TMDB.season returns an empty list when its fetch fails.
        with patch.object(tmdb,'season',side_effect=lambda tid,sn: {'episodes':[]} if sn==1 else original(tid,sn)):
            expected,notes = library_reports.report_expected_episodes(tmdb,'615',TODAY)
        self.assertNotIn(1,expected)
        self.assertEqual(expected[2],{1,2})
        self.assertTrue(any('Season 1' in note for note in notes))

    def test_nfo_rejects_invalid_xml_and_entities(self):
        path = self.root/'tvshow.nfo'
        for text in ('broken','<tvshow><tmdbid>not an ID</tmdbid></tvshow>',
                     '<!DOCTYPE tvshow [<!ENTITY id "615">]><tvshow><tmdbid>&id;</tmdbid></tvshow>', 'x'*(1024*1024+1)):
            path.write_text(text,encoding='utf-8')
            self.assertEqual(identify.nfo_tmdb_id(path),'')
        path.write_text('<tvshow><uniqueid type="tvdb">73871</uniqueid><tmdbid>615</tmdbid></tvshow>',encoding='utf-8')
        self.assertEqual(identify.nfo_tmdb_id(path),'615')

    @unittest.skipUnless(shutil.which('node'),'Node is needed for renderer checks')
    def test_ui_shows_missing_seasons_and_escaped_metadata_notes(self):
        subprocess.run(['node','-e',r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync('review.html','utf8');
new Function(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const box={}, button={};
const r={state:'done',built:'now',counts:{movies:0,shows:1},dup_movies:[],plex:{off:true},tv:[{
 title:'<Show>',year:'1999',formats:['DVD'],seasons:[{season:1,missing:null,total:3,have:0,multi:[]}],notes:['<metadata unavailable>']}]};
const ctx={reportTimer:0,clearTimeout,keepView:(root,draw)=>draw(),api:async()=>r,$:(q)=>q==='#mkrep'?button:box};
vm.createContext(ctx);
vm.runInContext(html.slice(html.indexOf('const esc ='),html.indexOf('const safe =')),ctx);
vm.runInContext(html.slice(html.indexOf('async function loadReport('),html.indexOf('// First run:')),ctx);
(async()=>{await vm.runInContext('loadReport(false)',ctx);
 assert(box.innerHTML.includes('whole season missing'));
 assert(box.innerHTML.includes('3 aired episodes on TMDB'));
 assert(box.innerHTML.includes('&lt;metadata unavailable&gt;'));
 assert(!box.innerHTML.includes('<Show>'));
 r.tv[0].seasons=[];await vm.runInContext('loadReport(false)',ctx);
 assert(box.innerHTML.includes('&lt;metadata unavailable&gt;'));
})().catch(e=>{console.error(e);process.exitCode=1;});
'''],cwd=Path(__file__).resolve().parent.parent,check=True)


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP,ignore_errors=True)
