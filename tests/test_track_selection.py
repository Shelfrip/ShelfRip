"""Retention rules, API selection, and atomic remux failures without optical hardware."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({})
import track_selection as tracks
import rip_all


def track(i, kind, language, name='', **props):
    return {'id':i,'type':kind,'codec': 'AAC' if kind == 'audio' else 'SubRip',
            'properties':{'language':language,'track_name':name,'codec_id':kind,**props}}


def info(items):
    return {'tracks':items,'container':{'properties':{'duration':10_000_000_000}}}


class Rules(unittest.TestCase):
    def test_opt_in_and_aliases(self):
        t = tracks.describe(track(1,'audio','jpn'), container=True)
        self.assertTrue(tracks.keep(t, tracks.preferences({})))
        p = tracks.preferences({'track_filter_enabled':True,'keep_audio_languages':'English,ja,deu'})
        self.assertEqual(p['keep_audio_languages'],'eng,jpn,ger')
        self.assertTrue(tracks.keep(t,p))
        self.assertFalse(tracks.keep(tracks.describe(track(2,'audio','spa'),container=True),p))

    def test_forced_priority_and_explicit_removal(self):
        p = tracks.preferences({'track_filter_enabled':True,'keep_subtitle_languages':'none','keep_sdh_tracks':False})
        t = tracks.describe(track(2,'subtitles','jpn','SDH', forced_track=True),container=True)
        self.assertTrue(tracks.keep(t,p))
        p['keep_forced_tracks'] = False
        self.assertFalse(tracks.keep(t,p))
        self.assertFalse(tracks.keep(tracks.describe(track(3,'subtitles','eng'),container=True),p))

    def test_special_track_flags(self):
        p = tracks.preferences({'track_filter_enabled':True,'keep_commentary_tracks':False,
                                'keep_description_tracks':False,'keep_sdh_tracks':False})
        for kind, flag in [('audio','flag_commentary'),('audio','flag_visual_impaired'),('subtitles','flag_hearing_impaired')]:
            self.assertFalse(tracks.keep(tracks.describe(track(1,kind,'eng',**{flag:True}),container=True),p))
        self.assertTrue(tracks.keep(tracks.describe(track(1,'audio','eng'),container=True),p))

    def test_validation(self):
        for p in [None,[],{'keep_audio_languages':'none'},{'keep_subtitle_languages':'none,eng'},
                  {'keep_audio_languages':'eng;--no-video'},{'keep_forced_tracks':'false'}]:
            with self.subTest(p=p), self.assertRaises(ValueError):
                tracks.preferences(p)

    def test_choice_validation_keeps_worker_waiting(self):
        state = {'track_preferences':tracks.preferences({})}
        event = threading.Event()
        disc = {'titles':[{'title_id':0,'streams':[{'type':'Audio','lang3':'eng'},{'type':'Subtitles','lang3':'jpn','name':'Forced'}]}]}
        with patch.dict(rip_all.PICKS, {'drive':{'event':event,'ids':None,'disc':disc}}, clear=True), \
             patch.dict(rip_all.STATUS, {'drive':state}, clear=True):
            with self.assertRaises(ValueError):
                rip_all.choose('drive',[0],{'keep_audio_languages':'none'})
            self.assertFalse(event.is_set())
            prefs = {'track_filter_enabled':True,'keep_subtitle_languages':'none'}
            self.assertTrue(rip_all.update_track_options('drive',prefs))
            self.assertFalse(event.is_set())
            self.assertTrue(state['titles'][0]['track_preview'][1]['keep'])
            self.assertTrue(rip_all.choose('drive',[0],prefs))
            self.assertTrue(event.is_set())


class Remux(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'source.mkv'
        self.path.write_bytes(b'original')
        self.items = [track(0,'video','und'),track(1,'audio','eng'),track(2,'audio','jpn'),
                      track(3,'subtitles','eng','Forced',forced_track=True),track(4,'subtitles','jpn','SDH')]
        self.prefs = tracks.preferences({'track_filter_enabled':True,'keep_audio_languages':'eng','keep_subtitle_languages':'none'})

    def run_filter(self, after, code=0, cancelled=lambda:False):
        import processes
        commands = []
        def spawn(args, **kw):
            commands.append(args)
            Path(args[args.index('-o')+1]).write_bytes(b'filtered')
            return Mock(wait=Mock(return_value=code))
        with patch.object(tracks.split,'tool',return_value='mkvmerge'), \
             patch.object(tracks,'inspect',side_effect=[info(self.items), after]), \
             patch.object(processes,'spawn',side_effect=spawn):
            result = tracks.filter_file(self.path,{},self.prefs,cancelled=cancelled)
        return result, commands

    def test_selected_track_ids_and_metadata(self):
        result, commands = self.run_filter(info([self.items[i] for i in [0,1,3]]))
        self.assertEqual(self.path.read_bytes(),b'filtered')
        command = commands[0]
        self.assertEqual(command[command.index('--audio-tracks')+1],'1')
        self.assertEqual(command[command.index('--subtitle-tracks')+1],'3')
        self.assertEqual([s['lang3'] for s in result if s['type']=='Audio'], ['eng'])
        self.assertEqual({p.name for p in self.path.parent.iterdir()}, {self.path.name, tracks.selection_record(self.path).name})

    def test_failure_preserves_original(self):
        for code, output, cancelled in [(2,info([]),lambda:False),(0,info(self.items),lambda:False),(0,info([]),lambda:True)]:
            with self.subTest(code=code), self.assertRaises(RuntimeError):
                self.run_filter(output,code,cancelled)
            self.assertEqual(self.path.read_bytes(),b'original')
            self.assertEqual(list(self.path.parent.iterdir()),[self.path])

    def test_changed_selection_requires_rereading_partial_rip(self):
        self.run_filter(info([self.items[i] for i in [0,1,3]]))
        self.assertFalse(tracks.needs_rerip(self.path,self.prefs))
        self.assertTrue(tracks.needs_rerip(self.path,dict(self.prefs,keep_audio_languages='')))
        self.assertTrue(tracks.needs_rerip(self.path,dict(self.prefs,track_filter_enabled=False)))
        tracks.record_selection(self.path,self.prefs,True)
        self.assertTrue(tracks.needs_rerip(self.path,self.prefs))

    def test_no_matching_audio_is_actionable(self):
        self.prefs['keep_audio_languages'] = 'spa'
        with patch.object(tracks.split,'tool',return_value='mkvmerge'), patch.object(tracks,'inspect',return_value=info(self.items)):
            with self.assertRaisesRegex(ValueError,'no audio matches'):
                tracks.filter_file(self.path,{},self.prefs)
        self.assertEqual(self.path.read_bytes(),b'original')

    def test_no_matching_subtitles_uses_no_subtitles_option(self):
        self.prefs['keep_forced_tracks'] = False
        result, commands = self.run_filter(info(self.items[:2]))
        self.assertIn('--no-subtitles',commands[0])
        self.assertNotIn('--no-audios',commands[0])


if __name__ == '__main__':
    unittest.main()
