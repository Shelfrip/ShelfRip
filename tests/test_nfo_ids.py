"""TMDB IDs are read from the NFO files that Kodi, Jellyfin, Emby, tinyMediaManager and Sonarr write (#122)."""
import tempfile
import unittest
from pathlib import Path

import discs
TMP = discs.setup_env({})
import identify
import library_reports


class NfoTmdbIdTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=TMP))
        self.path = self.dir / 'tvshow.nfo'

    def read(self, text, encoding='utf-8'):
        self.path.write_text(text, encoding=encoding)
        return identify.nfo_tmdb_lookup(self.path)

    def test_common_writers(self):
        cases = {
            'kodi uniqueid': '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<tvshow>'
                             '<uniqueid type="tvdb" default="true">73871</uniqueid><uniqueid type="tmdb">615</uniqueid></tvshow>',
            'type in capitals': '<tvshow><uniqueid type="TMDB">615</uniqueid></tvshow>',
            'jellyfin tmdbid': '<tvshow><plot>A show</plot><tmdbid>615</tmdbid><tvdbid>73871</tvdbid></tvshow>',
            'padded value': '<tvshow><tmdbid>\n  615\n</tmdbid></tvshow>',
            'prefixed value': '<tvshow><uniqueid type="tmdb">tmdb-615</uniqueid></tvshow>',
            'kodi episodeguide json': '<tvshow><episodeguide>{"tvdb":"73871","tmdb":"615"}</episodeguide></tvshow>',
            'kodi episodeguide url': '<tvshow><episodeguide><url cache="615-en.json">'
                                     'https://api.themoviedb.org/3/tv/615?api_key=x&amp;language=en</url></episodeguide></tvshow>',
            'url after the xml': '<tvshow><title>Futurama</title></tvshow>\nhttps://www.themoviedb.org/tv/615',
            'url only': 'https://www.themoviedb.org/tv/615-futurama',
            'text before the xml': 'Saved by some tool\n<tvshow><uniqueid type="tmdb">615</uniqueid></tvshow>',
            'unescaped ampersand': '<tvshow><title>Tom & Jerry</title><uniqueid type="tmdb">615</uniqueid></tvshow>',
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(self.read(text), ('615', ''))

    def test_an_actors_id_is_not_the_shows(self):
        actor = '<actor><name>A</name><tmdbid>1234</tmdbid></actor>'
        self.assertEqual(self.read(f'<tvshow><uniqueid type="tvdb">73871</uniqueid>{actor}</tvshow>'),
                         ('', 'tvshow.nfo has no TMDB ID, only TheTVDB 73871'))
        self.assertEqual(self.read(f'<tvshow>{actor}<tmdbid>615</tmdbid></tvshow>'), ('615', ''))
        self.assertEqual(self.read(f'<tvshow><title>Tom & Jerry</title>{actor}</tvshow>')[0], '')
        self.assertEqual(self.read(f'<tvshow><title>Tom & Jerry</title>{actor}<tmdbid>615</tmdbid></tvshow>'), ('615', ''))

    def test_bom(self):
        self.assertEqual(self.read('<tvshow><tmdbid>615</tmdbid></tvshow>', 'utf-8-sig'), ('615', ''))

    def test_reasons_when_there_is_no_id(self):
        self.assertIn('only TheTVDB 73871', self.read('<tvshow><uniqueid type="tvdb">73871</uniqueid></tvshow>')[1])
        self.assertIn("isn't a number", self.read('<tvshow><tmdbid>not an ID</tmdbid></tvshow>')[1])
        self.assertIn("isn't valid XML", self.read('broken')[1])
        self.assertIn('DOCTYPE', self.read('<!DOCTYPE tvshow [<!ENTITY id "615">]><tvshow><tmdbid>&id;</tmdbid></tvshow>')[1])
        self.path.unlink()
        self.assertEqual(identify.nfo_tmdb_lookup(self.path), ('', 'there is no tvshow.nfo'))

    def test_report_note_says_why(self):
        _, notes = library_reports.report_expected_episodes(None, '', why_no_id='tvshow.nfo has no TMDB ID, only TheTVDB 73871')
        self.assertIn('only TheTVDB 73871', notes[0])

    def test_index_uses_relaxed_reader(self):
        root = TMP / 'nfo-122'
        show = root / 'TV Shows' / 'Futurama (1999)'
        show.mkdir(parents=True)
        (show / 'tvshow.nfo').write_text('<tvshow><tmdbid>615</tmdbid></tvshow>\nhttps://www.themoviedb.org/tv/615')
        cfg = dict(identify.DEFAULTS, plex_library_root=str(root))
        item = identify.index_library(root, cfg)['shows'][0]
        self.assertEqual((item['id_src'], item['id']), ('tmdb', '615'))


if __name__ == '__main__':
    unittest.main()
