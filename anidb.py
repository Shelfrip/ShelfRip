"""Optional AniDB HTTP metadata and explicit, reviewed episode assignments."""
from __future__ import annotations
import gzip
import io
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
import xml.etree.ElementTree as ET

import paths

API = 'http://api.anidb.net:9001/httpapi'
TITLES = 'https://anidb.net/api/anime-titles.xml.gz'
LOCK = threading.Lock()
DAY = 86400
LANG = '{http://www.w3.org/XML/1998/namespace}lang'


from metadata_plan import Error, episode_position, episode_names, preview, validate_plan


def validate_settings(cfg):
    if not cfg.get('anidb_enabled'):
        return
    if not re.fullmatch(r'[a-z]{1,16}', str(cfg.get('anidb_client') or '')):
        raise Error('AniDB needs your registered client name (1–16 lowercase letters). See docs/anidb.md.')
    if not re.fullmatch(r'[1-9][0-9]{0,5}', str(cfg.get('anidb_client_version') or '')):
        raise Error('AniDB needs the registered numeric client version.')


def xml(data):
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise Error('AniDB returned unsupported XML declarations.')
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise Error('AniDB returned invalid XML; try again later.') from exc


def titles_of(element):
    titles = element.findall('titles/title') or element.findall('title')
    values = [(e.text or '').strip() for e in titles if (e.text or '').strip()]
    preferred = next(((e.text or '').strip() for e in titles if e.get(LANG)=='en' and (e.text or '').strip()), '')
    preferred = preferred or next(((e.text or '').strip() for e in titles if e.get('type')=='main'), '')
    return preferred or (values[0] if values else ''), list(dict.fromkeys(values))


def parse_anime(data, aid):
    root = xml(data)
    if root.tag == 'error':
        raise Error(f"AniDB error {root.get('code', '')}: {(root.text or '').strip()}")
    if root.tag != 'anime' or root.get('id') != str(aid):
        raise Error('AniDB returned a different anime entry.')
    title, aliases = titles_of(root)
    if not title:
        raise Error('AniDB returned an entry without a title.')
    episodes = []
    for ep in root.findall('episodes/episode'):
        number = ep.find('epno')
        if number is None:
            continue
        code = (number.text or '').strip().upper()
        kind = number.get('type') or ''
        name, _ = titles_of(ep)
        episodes.append({'id':ep.get('id') or '', 'code':code, 'type':kind,
                         'title':name, 'air_date':ep.findtext('airdate') or ''})
    return {'provider':'anidb','id':str(aid),'title':title,'aliases':aliases,
            'year':(root.findtext('startdate') or '')[:4], 'type':root.findtext('type') or '',
            'episodes':episodes}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)


def _read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


class Client:
    def __init__(self, cfg, cache=None):
        if not cfg.get('anidb_enabled'):
            raise Error('Enable AniDB in Settings → Names and lookups and configure a registered client first.')
        validate_settings(cfg)
        self.cfg = cfg
        self.cache = Path(cache) if cache else paths.DATA_DIR / 'anidb-cache'

    def _get(self, key, url, parser, ttl=DAY):
        with LOCK:
            target = self.cache / (key + '.json')
            cached = _read(target)
            if cached.get('data') is not None and time.time() - cached.get('time',0) < ttl:
                return cached['data']
            gate_path = self.cache / 'gate.json'
            gate = _read(gate_path)
            if time.time() < gate.get('blocked_until',0):
                raise Error('AniDB requests are paused after an error or rate limit. Try later; cached entries remain available.')
            if key == 'titles':
                attempt_path = self.cache / 'titles-attempt.json'
                if time.time() - _read(attempt_path).get('time',0) < DAY:
                    raise Error('The AniDB title index was already requested today. Try tomorrow, or enter an anime ID directly.')
                _write(attempt_path, {'time':time.time()})
            time.sleep(max(0, gate.get('last',0) + 2.1 - time.time()))
            _write(gate_path, {'last':time.time()})
            try:
                request = urllib.request.Request(url, headers={'User-Agent':paths.USER_AGENT,'Accept-Encoding':'gzip'})
                with urllib.request.urlopen(request, timeout=30) as response:
                    data = response.read(16 * 1024 * 1024 + 1)
                if len(data) > 16 * 1024 * 1024:
                    raise Error('AniDB response is too large.')
                if data.startswith(b'\x1f\x8b'):
                    with gzip.GzipFile(fileobj=io.BytesIO(data)) as archive:
                        data = archive.read(64 * 1024 * 1024 + 1)
                    if len(data) > 64 * 1024 * 1024:
                        raise Error('AniDB response expands beyond the size limit.')
                result = parser(data)
            except Exception as exc:
                banned = 'banned' in str(exc).lower() or isinstance(exc, urllib.error.HTTPError) and exc.code in (403,429)
                _write(gate_path, {'last':time.time(),'blocked_until':time.time() + (DAY if banned else 60)})
                if isinstance(exc, Error):
                    raise
                raise Error('Could not reach AniDB. Requests are temporarily paused; check the service and client registration.') from exc
            _write(target, {'time':time.time(),'data':result})
            return result

    def anime(self, aid):
        aid = str(aid)
        if not re.fullmatch(r'[1-9][0-9]{0,8}', aid):
            raise Error('Choose a valid AniDB anime ID.')
        query = urllib.parse.urlencode({'request':'anime','aid':aid,'client':self.cfg['anidb_client'],
            'clientver':self.cfg['anidb_client_version'],'protover':1})
        return self._get('anime-' + aid, API + '?' + query, lambda data:parse_anime(data, aid))

    def search(self, query):
        query = str(query).strip().casefold()
        if query.isdigit():
            return [self.anime(query)]
        if len(query) < 2:
            raise Error('Enter at least two letters or an AniDB anime ID.')
        def parse(data):
            root = xml(data)
            if root.tag != 'animetitles':
                raise Error('AniDB did not return its title index.')
            result = []
            for anime in root.findall('anime'):
                title, aliases = titles_of(anime)
                aid = anime.get('aid') or ''
                if title and aid.isdigit():
                    result.append({'provider':'anidb','id':aid,'title':title,'aliases':aliases})
            return result
        entries = self._get('titles', TITLES, parse, 7 * DAY)
        found = [e for e in entries if any(query in a.casefold() for a in e['aliases'])]
        found.sort(key=lambda e:(not any(query==a.casefold() for a in e['aliases']),e['title'].casefold(),e['id']))
        return found[:20]
