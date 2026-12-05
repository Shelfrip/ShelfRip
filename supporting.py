"""Optional TV library sidecars. Never rename media or replace files unless requested.

TMDB supplies metadata/stills; fanart.tv supplies additional artwork; Plex's public
TVDB-keyed theme service supplies theme clips. All I/O runs on filing/refresh workers.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import threading
import shutil
import subprocess
import urllib.parse
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET

import identify
import paths

OPTIONS = {
    'support_nfo': 'Show and episode NFO metadata',
    'support_show_art': 'Show artwork',
    'support_season_art': 'Season artwork',
    'support_episode_art': 'Episode thumbnails',
    'support_themes': 'Theme audio',
    'support_subtitles': 'External subtitles from OpenSubtitles',
}
LOCK = threading.RLock()
STATE_LOCK = threading.Lock()
STATE = {'state': 'idle', 'results': []}
CANCEL = threading.Event()
MAX_DOWNLOAD = 25 * 1024 * 1024
VIDEO = {'.mkv', '.mp4', '.m4v', '.avi'}
EPISODE = re.compile(r's(\d+)e(\d+)((?:(?:-?e)\d+)*)', re.I)
EXTRAS = {'extras', 'featurettes', 'deleted scenes', 'behind the scenes', 'interviews', 'trailers',
          'scenes', 'shorts', 'other', 'samples'}


class Cancelled(Exception):
    pass


def enabled(cfg):
    return any(cfg.get(k, False) for k in OPTIONS)


def episodes(path):
    m = EPISODE.search(path.stem)
    if not m or identify.EXTRA_TAGGED.search(path.stem):
        return None
    season, first = int(m[1]), int(m[2])
    more = [int(n) for n in re.findall(r'e(\d+)', m[3], re.I)]
    if more and m[3].lower().startswith('-e') and not first <= more[0] < first + 100:
        return None
    numbers = list(range(first, more[0] + 1)) if m[3].lower().startswith('-e') and len(more) == 1 else [first] + more
    if len(numbers) > 100 or not numbers or any(n < 1 for n in numbers):
        return None
    return season, numbers


def nfo_id(folder):
    """Read only a provider-qualified show ID, never an episode ID or a bare legacy <id>."""
    p = folder / 'tvshow.nfo'
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_size > 2_000_000:
            return ''
        raw = p.read_bytes()
        if b'<!DOCTYPE' in raw.upper():
            return ''
        root = ET.fromstring(raw)
        if root.tag != 'tvshow':
            return ''
        value = root.findtext('uniqueid[@type="tmdb"]') or root.findtext('tmdbid') or ''
        return value.strip() if value.strip().isdigit() else ''
    except (OSError, ET.ParseError):
        return ''


def library_shows(cfg):
    """Discover existing shows without guessing identities from their titles."""
    seen = set()
    for library in identify.library_choices(cfg):
        if not library['path']:
            continue
        root = Path(library['path'])
        local = identify.library_cfg(cfg, str(root))
        for show in identify.index_library(root, local)['shows']:
            folder = show['folder']
            if folder.name.startswith('.') or folder.is_symlink() or folder.resolve() in seen:
                continue
            seen.add(folder.resolve())
            tid = str(show['id']) if show['id_src'] == 'tmdb' else ''
            metadata_id = nfo_id(folder)
            if tid and metadata_id and tid != metadata_id:
                tid = ''  # conflicting IDs need a human correction, not another guess
            else:
                tid = tid or metadata_id
            yield folder, tid


def read_url(url, limit=MAX_DOWNLOAD):
    """Bound both time and response size; error messages never include credential URLs."""
    if urllib.parse.urlsplit(url).scheme != 'https':
        raise ValueError('HTTPS is required')
    req = urllib.request.Request(url, headers={'User-Agent': paths.USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as response:
        if urllib.parse.urlsplit(response.geturl()).scheme != 'https':
            raise ValueError('Insecure redirect')
        data = response.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError('Empty or oversized download')
    return data


def write_file(root, target, data, replace=False):
    """Publish a complete file atomically, preserving existing files and symlinks by default."""
    root = root.resolve()
    if target.is_symlink() or not target.parent.resolve().is_relative_to(root):
        raise ValueError('Unsafe supporting-file destination')
    if target.exists() and not replace:
        return 'kept'
    if not data:
        raise ValueError('Empty supporting file')
    fd, tmp = tempfile.mkstemp(prefix='.shelfrip-', suffix='.tmp', dir=target.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        os.chmod(tmp, 0o644)  # media-server users must be able to read the sidecar too
        if replace:
            os.replace(tmp, target)
        else:
            try:
                os.link(tmp, target)  # create-if-absent, including concurrent refreshes
            except FileExistsError:
                return 'kept'
        return 'written'
    finally:
        Path(tmp).unlink(missing_ok=True)


def image_url(path):
    return 'https://image.tmdb.org/t/p/original' + path if path and re.fullmatch(r'/[\w.-]+\.(?:jpg|png)', path) else ''


def choose(images, language='en', season=None, textless=False):
    rows = [x for x in images if season is None or str(x.get('season')) == str(season)]
    if textless:
        rows = [x for x in rows if x.get('iso_639_1', x.get('lang')) in (None, '', '00')]
    def rank(x):
        lang = x.get('iso_639_1', x.get('lang'))
        return (0 if lang == language else 1 if lang in (None, '', '00') else 2,
                -float(x.get('likes') or x.get('vote_average') or 0))
    return sorted(rows, key=rank)[0] if rows else {}


def xml(tag, values):
    node = ET.Element(tag)
    for key, value in values.items():
        if value is not None and value != '':
            ET.SubElement(node, key).text = str(value)
    return node


def metadata(details, kind, show=None, season=None):
    show = show or details
    node = xml('tvshow' if kind == 'show' else 'episodedetails', {
        'title': details.get('name'), 'originaltitle': details.get('original_name'),
        'plot': details.get('overview'), 'premiered': details.get('first_air_date'),
        'year': (details.get('first_air_date') or details.get('air_date') or '')[:4],
        'runtime': details.get('runtime') or next(iter(details.get('episode_run_time') or []), None),
        'status': details.get('status'),
    })
    if details.get('id'):
        ET.SubElement(node, 'uniqueid', {'type': 'tmdb', 'default': 'true'}).text = str(details['id'])
        ET.SubElement(node, 'tmdbid').text = str(details['id'])
    if kind == 'episode':
        for key, val in {'showtitle': show.get('name'), 'season': season,
                         'episode': details.get('episode_number'), 'aired': details.get('air_date')}.items():
            if val is not None:
                ET.SubElement(node, key).text = str(val)
    for provider in ('tvdb', 'imdb'):
        value = (details.get('external_ids') or {}).get(provider + '_id')
        if value:
            ET.SubElement(node, 'uniqueid', {'type': provider}).text = str(value)
    if details.get('vote_count'):
        ratings = ET.SubElement(node, 'ratings')
        rating = ET.SubElement(ratings, 'rating', {'name': 'tmdb', 'max': '10', 'default': 'true'})
        ET.SubElement(rating, 'value').text = str(details.get('vote_average', 0))
        ET.SubElement(rating, 'votes').text = str(details['vote_count'])
    for value in details.get('genres') or []:
        ET.SubElement(node, 'genre').text = value['name']
    for value in details.get('networks') or []:
        ET.SubElement(node, 'studio').text = value['name']
    for value in details.get('origin_country') or []:
        ET.SubElement(node, 'country').text = value
    for value in details.get('seasons') or []:
        if value.get('season_number') is not None:
            if value.get('name'):
                ET.SubElement(node, 'namedseason', {'number': str(value['season_number'])}).text = value['name']
            if value.get('overview'):
                ET.SubElement(node, 'seasonplot', {'season': str(value['season_number'])}).text = value['overview']
    for person in (details.get('credits') or {}).get('cast', []) + (details.get('guest_stars') or []):
        actor = xml('actor', {'name': person.get('name'), 'role': person.get('character'),
                              'thumb': image_url(person.get('profile_path'))})
        node.append(actor)
    for person in details.get('crew') or []:
        if person.get('job') in ('Director', 'Writer', 'Screenplay'):
            ET.SubElement(node, 'director' if person['job'] == 'Director' else 'credits').text = person.get('name') or ''
    return ET.tostring(node, encoding='utf-8') + b'\n'


def episode_nfo(details, show, season, video):
    """Include stream details when ffprobe is available; metadata does not depend on it."""
    streams = []
    probe = shutil.which('ffprobe')
    if probe:
        try:
            result = subprocess.run([probe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(video)],
                                    capture_output=True, timeout=20,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if result.returncode == 0:
                streams = json.loads(result.stdout).get('streams', [])
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    nodes = []
    for episode in details:
        node = ET.fromstring(metadata(episode, 'episode', show, season))
        if streams:
            info = ET.SubElement(ET.SubElement(node, 'fileinfo'), 'streamdetails')
            for stream in streams:
                kind = stream.get('codec_type')
                if kind not in ('audio', 'video', 'subtitle'):
                    continue
                child = xml(kind, {'codec': stream.get('codec_name'), 'width': stream.get('width'),
                                   'height': stream.get('height'), 'channels': stream.get('channels'),
                                   'language': (stream.get('tags') or {}).get('language'),
                                   'durationinseconds': stream.get('duration') if kind == 'video' else None})
                info.append(child)
        nodes.append(ET.tostring(node, encoding='utf-8'))
    # Legacy multi-episode NFO convention: one episodedetails block per episode.
    return b'\n'.join(nodes) + b'\n'


class Writer:
    def __init__(self, cfg, tmdb, replace=False, progress=lambda message: None, cancelled=lambda: False):
        self.cfg, self.tmdb, self.replace, self.progress = cfg, tmdb, replace, progress
        self.cancelled = cancelled
        self.results = []
        self.language = str(cfg.get('support_language') or 'en').strip()
        self.subtitles = None

    def check(self):
        if self.cancelled():
            raise Cancelled()

    def note(self, path, state, detail=''):
        self.results.append({'path': str(path), 'state': state, 'detail': detail})
        self.progress(f'{path.name}: {state}' + (f' ({detail})' if detail else ''))

    def save(self, root, target, supplier, detail='Not available from the configured sources'):
        self.check()
        try:
            if target.exists() and not self.replace:
                self.note(target, 'kept')
                return
            data = supplier()
            self.check()
            if data is None:
                self.note(target, 'unavailable', detail)
                return
            self.note(target, write_file(root, target, data, self.replace))
        except Cancelled:
            raise
        except urllib.error.HTTPError as exc:
            self.note(target, 'unavailable' if exc.code == 404 else 'failed', f'HTTP {exc.code}')
        except Exception as exc:
            self.note(target, 'failed', type(exc).__name__)  # no API keys/credential URLs

    def picture(self, root, filename, url):
        def download():
            if not url:
                return None
            data = read_url(url)
            valid = data.startswith(b'\x89PNG\r\n\x1a\n') if filename.endswith('.png') else data.startswith(b'\xff\xd8\xff')
            if not valid:
                raise ValueError('Unexpected image format')
            return data
        self.save(root, root / filename, download)

    def get(self, path, **params):
        self.check()
        self.progress('Fetching metadata')
        try:
            return self.tmdb.get(path, **params) if self.tmdb else {}
        except Exception as exc:
            self.note(Path('TMDB'), 'failed', type(exc).__name__)
            return {}

    def fanart(self, tvdb):
        key = str(self.cfg.get('fanart_api_key') or '').strip()
        if not tvdb or not str(tvdb).isdigit() or not key:
            self.note(Path('fanart.tv'), 'unavailable', 'Requires a fanart.tv API key and a TVDB show ID')
            return {}
        try:
            url = f'https://webservice.fanart.tv/v3/tv/{tvdb}?' + urllib.parse.urlencode({'api_key': key})
            return json.loads(read_url(url, 2_000_000))
        except Exception as exc:
            self.note(Path('fanart.tv'), 'failed', type(exc).__name__)
            return {}

    def run(self, root, tid, videos=None):
        """Write only for a confirmed TMDB ID; discover episode numbers from final file names."""
        if not enabled(self.cfg):
            return []
        with LOCK:
            self.check()
            if not root.is_dir() or root.is_symlink():
                self.note(root, 'failed', 'Show folder is unavailable or is a symbolic link')
                return self.results
            if not str(tid).isdigit() or int(tid) <= 0:
                self.note(root, 'unavailable', 'Needs a confirmed TMDB show ID in its folder name or tvshow.nfo')
                return self.results
            tid = str(int(tid))
            base = f'/tv/{tid}'
            show = self.get(base, language=self.language)
            if not show.get('id') or str(show['id']) != tid:
                self.note(root, 'unavailable', 'TMDB show metadata unavailable; no files changed')
                return self.results
            show = dict(show, external_ids=self.get(base + '/external_ids'))
            if self.cfg.get('support_nfo'):
                credits = self.get(base + '/aggregate_credits')
                show['credits'] = {'cast': [dict(p, character=', '.join(r.get('character', '') for r in p.get('roles', [])))
                                             for p in credits.get('cast', [])]}
                self.save(root, root / 'tvshow.nfo', lambda: metadata(show, 'show'))
            art = self.fanart(show['external_ids'].get('tvdb_id')) if self.cfg.get('support_show_art') or self.cfg.get('support_season_art') else {}
            images = self.get(base + '/images') if self.cfg.get('support_show_art') else {}
            ft = lambda key, season=None, textless=False: choose(art.get(key, []), self.language.split('-')[0], season, textless).get('url', '')
            tm = lambda key, textless=False: image_url(choose(images.get(key, []), self.language.split('-')[0], textless=textless).get('file_path'))
            if self.cfg.get('support_show_art'):
                choices = {
                    'poster.jpg': image_url(show.get('poster_path')) or ft('tvposter'),
                    'fanart.jpg': image_url(show.get('backdrop_path')) or ft('showbackground'),
                    'banner.jpg': ft('tvbanner'), 'thumb.jpg': ft('tvthumb'),
                    'clearlogo.png': ft('hdtvlogo') or ft('clearlogo') or tm('logos'),
                    'clearart.png': ft('hdclearart') or ft('clearart'), 'characterart.png': ft('characterart'),
                    'keyart.jpg': tm('posters', textless=True) or ft('tvposter', textless=True),
                }
                for name, url in choices.items():
                    self.picture(root, name, url)
            if self.cfg.get('support_themes'):
                tvdb = show['external_ids'].get('tvdb_id')
                def theme():
                    if not tvdb or not str(tvdb).isdigit():
                        return None
                    data = read_url(f'https://tvthemes.plexapp.com/{tvdb}.mp3')
                    if not (data.startswith(b'ID3') or (len(data) > 1 and data[0] == 255 and data[1] & 224 == 224)):
                        raise ValueError('Unexpected theme format')
                    return data
                self.save(root, root / 'theme.mp3', theme, 'No TVDB ID for the theme service')
            found = []
            for video in videos if videos is not None else root.rglob('*'):
                if video.suffix.lower() not in VIDEO or not video.is_file() or video.is_symlink():
                    continue
                if not video.resolve().is_relative_to(root.resolve()) or any(p.startswith('.') for p in video.relative_to(root).parts):
                    continue
                if any(p.lower() in EXTRAS for p in video.relative_to(root).parts[:-1]):
                    continue
                numbers = episodes(video)
                if numbers:
                    found.append((video, *numbers))
            for season in sorted({s for _, s, _ in found}):
                details = self.get(f'{base}/season/{season}', language=self.language)
                if self.cfg.get('support_season_art'):
                    for kind, url in {
                        'poster': image_url(details.get('poster_path')) or ft('seasonposter', season),
                        'banner': ft('seasonbanner', season), 'thumb': ft('seasonthumb', season),
                        'fanart': ft('showbackground', season),
                    }.items():
                        self.picture(root, f'season{season:02d}-{kind}.jpg', url)
                by_number = {e['episode_number']: e for e in details.get('episodes', [])}
                for video, s, numbers in found:
                    if s != season:
                        continue
                    eps = [by_number.get(n) for n in numbers]
                    if self.cfg.get('support_nfo'):
                        compatible = not (self.cfg.get('media_server') == 'kodi' and len(numbers) > 1)
                        self.save(root, video.with_suffix('.nfo'),
                                  lambda: episode_nfo(eps, show, season, video) if all(eps) and compatible else None,
                                  'Split multi-episode files for current Kodi NFO support' if not compatible else
                                  'Episode metadata unavailable for the confirmed numbering')
                    if self.cfg.get('support_episode_art'):
                        filename = str(video.with_name(video.stem + '-thumb.jpg').relative_to(root))
                        self.picture(root, filename, image_url((eps[0] or {}).get('still_path')))
                    if self.cfg.get('support_subtitles'):
                        self.subtitle(root, video, tid, season, numbers)
            return self.results

    def subtitle(self, root, video, tid, season, numbers):
        import refsubs
        lang = str(self.cfg.get('support_subtitle_language') or '').strip().lower()
        if lang not in refsubs.LANG:
            self.note(video, 'unavailable', 'Choose a supported three-letter subtitle language in Settings')
            return
        target = video.with_suffix(f'.{lang}.srt')
        existing = [p for p in video.parent.iterdir() if p.name.startswith(video.stem + '.' + lang + '.')
                    and p.suffix.lower() == '.srt']
        if existing and not self.replace:
            for p in existing:
                self.note(p, 'kept')
            return
        if len(numbers) != 1:
            self.note(target, 'unavailable', 'Subtitles for multi-episode files need manual synchronization')
            return
        if self.subtitles is None:
            self.subtitles = refsubs.OpenSubtitles(self.cfg, paths.APP_VERSION)
        if self.subtitles.ready():
            self.note(target, 'unavailable', 'Configure the OpenSubtitles account in Settings')
            return
        try:
            hit = self.subtitles.find(tid, season, numbers[0], refsubs.LANG[lang])
            if not hit:
                self.note(target, 'unavailable', 'No matching OpenSubtitles result')
                return
            flags = ('.forced' if hit.get('forced') else '') + ('.sdh' if hit.get('hearing_impaired') else '')
            target = video.with_suffix(f'.{lang}{flags}.srt')
            def download():
                text = self.subtitles.download(hit['file_id'])
                if not re.search(r'\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->\s*\d{2}:\d{2}:\d{2}[,.]\d{3}', text):
                    raise ValueError('Invalid SRT subtitle')
                return text.encode('utf-8')
            self.save(root, target, download)
        except Cancelled:
            raise
        except Exception as exc:
            self.note(target, 'failed', type(exc).__name__)


def snapshot():
    with STATE_LOCK:
        return {**STATE, 'results': list(STATE['results'])}


def cancel_refresh():
    CANCEL.set()
    return snapshot()


def start_refresh(cfg, tmdb, replace=False):
    if not enabled(cfg):
        raise ValueError('Choose supporting files in Settings first.')
    with STATE_LOCK:
        if STATE['state'] == 'running':
            return {**STATE, 'results': list(STATE['results'])}
        CANCEL.clear()
        STATE.update(state='running', results=[], current='', error='')
    def work():
        try:
            for root, tid in library_shows(cfg):
                with STATE_LOCK:
                    STATE['current'] = root.name
                writer = Writer(cfg, tmdb, replace, cancelled=CANCEL.is_set)
                try:
                    writer.run(root, tid)
                except Cancelled:
                    raise
                except Exception as exc:
                    writer.note(root, 'failed', type(exc).__name__)
                finally:
                    with STATE_LOCK:
                        STATE['results'].extend(writer.results)
            with STATE_LOCK:
                STATE['state'] = 'done'
        except Cancelled:
            with STATE_LOCK:
                STATE['state'] = 'cancelled'
        except Exception as exc:
            with STATE_LOCK:
                STATE.update(state='error', error=type(exc).__name__)
    threading.Thread(target=work, daemon=True).start()
    return snapshot()
