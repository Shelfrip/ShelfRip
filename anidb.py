"""Optional AniDB HTTP metadata and explicit, reviewed episode assignments."""
from __future__ import annotations
import copy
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


class Error(ValueError):
    pass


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


def episode_position(ep):
    code = ep['code']
    if ep['type']=='1' and re.fullmatch(r'[1-9][0-9]*',code):
        return 1,int(code)
    if ep['type']=='2' and re.fullmatch(r'S[1-9][0-9]*',code):
        return 0,int(code[1:])
    return None  # Credits, trailers, parodies and other records remain extras.


def episode_names(plan, season, numbers):
    import identify
    prefix = identify.fs_safe(plan['title'] + (f" ({plan['year']})" if plan.get('year') else ''))
    entries = {episode_position(ep):ep for ep in plan.get('anidb',{}).get('episodes',[]) if episode_position(ep) is not None}
    result = []
    for number in numbers:
        ep = entries.get((season,number))
        if not ep:
            raise Error(f'AniDB has no assigned season {season}, episode {number}. Regular episodes use Season 1 and S-prefixed specials use Season 0.')
        result.append(f'{prefix} - s{season:02d}e{number:02d}' + (f" - {identify.fs_safe(ep['title'])}" if ep['title'] else ''))
    return result


def preview(old, anime, assignments, cfg, kind='tv'):
    """No files are read, moved or saved. Every source receives an explicit mapping."""
    import identify
    if old.get('status')=='filed' or old.get('filing') or any(i.get('filed_to') for i in old.get('items',[])):
        raise Error('AniDB selection is available before filing; existing filed media is left unchanged.')
    if kind not in ('tv','movie'):
        raise Error('Choose TV/anime or movie filing.')
    plan = copy.deepcopy(old)
    # Discard only derived provider metadata; preserve per-file audio edits and split boundaries.
    for key in ('tmdb_candidates','community_answer','proposed','subcheck','discdb_matched','dvdcompare_url','editions','edition','imdb_id','bonus_disc'):
        plan.pop(key,None)
    plan.update(metadata_provider='anidb',provider_id=anime['id'],tmdb_id='',show_key='anidb:'+anime['id'],
        episode_order='anidb',anidb=copy.deepcopy(anime),kind=kind,title=anime['title'],year=anime['year'],
        season=1,edited=True,hold=True,status='proposed',match_source='AniDB (explicitly selected in Review)')
    # Keep read/quality warnings when replacing the previous provider's guesses.
    obsolete = ('tmdb', 'tvmaze', 'omdb', 'season number not in the disc label',
                'no earlier disc of this season', 'already in library:',
                "extras will go into the movie's existing folder", 'this looks like a bonus disc')
    warning = 'AniDB uses its own entry and episode order. Check every mapping before filing.'
    plan['warnings'] = list(dict.fromkeys([w for w in old.get('warnings', [])
        if not any(term in w.lower() for term in obsolete)] + [warning]))
    root = identify.library_dirs(cfg)['tv' if kind=='tv' else 'movies']
    fmt = plan.get('format') or cfg['tv_format_folders' if kind=='tv' else 'movie_format_folders']['dvd']
    prefix = identify.fs_safe(anime['title'] + (f" ({anime['year']})" if anime['year'] else ''))
    folder = prefix + f" [anidbid-{anime['id']}]"
    plan['library_dir'] = '\\'.join(p for p in (root,fmt if cfg.get('format_folders') else '',folder) if p)
    by_code = {e['code']:e for e in anime['episodes']}
    seen, main = set(),0
    if not isinstance(assignments,dict):
        raise Error('Assign the ripped files to AniDB episodes first.')
    for item in plan.get('items',[]):
        source = item['source']
        choice = str(assignments.get(source,'')).strip().upper()
        if not choice:
            raise Error(f'Choose AniDB episode numbers, extra or skip for {source}.')
        for key in ('library_copy','shared_confidence','attach','attach_to'):
            item.pop(key,None)
        if choice=='SKIP':
            item['action']='skip'
            item['anidb_unassigned']=True
            continue
        item.pop('anidb_unassigned',None)
        if choice=='EXTRA':
            if item.get('needs_split'):
                raise Error(f'{source}: resolve the split before keeping it as an extra.')
            item.update(role='extra',action='move',category=item.get('category') or 'Other')
            item['dest_dir']=plan['library_dir'] + ('\\Season 1' if kind=='tv' else '')
            for key in ('episode','episodes','season','attach','attach_to','library_copy','anidb_codes'):
                item.pop(key,None)
            continue
        codes = [v.strip() for v in choice.split(',')]
        if len(set(codes)) != len(codes) or any(code in seen for code in codes):
            raise Error('An AniDB episode was assigned more than once. Skip duplicate rips explicitly.')
        if any(code not in by_code for code in codes):
            raise Error(f'{source}: choose episode codes listed by this AniDB entry.')
        seen.update(codes)
        eps = [by_code[code] for code in codes]
        positions = [episode_position(ep) for ep in eps]
        item.update(action='move',anidb_codes=codes,note='AniDB '+', '.join(codes))
        if any(p is None for p in positions):
            if len(eps)!=1 or item.get('needs_split'):
                raise Error('Credits/trailers/other AniDB records must be mapped individually as extras.')
            item.update(role='extra',category='Other',name=identify.fs_safe(codes[0]+' - '+eps[0]['title']),
                        dest_dir=plan['library_dir'] + ('\\Season 1' if kind=='tv' else ''))
            for key in ('episode','episodes','season'):
                item.pop(key,None)
        elif kind=='movie':
            if len(eps)!=1 or item.get('needs_split') or positions[0][0]!=1:
                raise Error('Movie filing needs one regular AniDB episode for the feature; assign other files as extras or skip.')
            main+=1
            item.update(role='main',name=prefix,dest_dir=plan['library_dir'])
            for key in ('episode','episodes','season'):
                item.pop(key,None)
        else:
            seasons={p[0] for p in positions}
            nums=[p[1] for p in positions]
            if len(seasons)!=1:
                raise Error('Regular episodes and specials cannot share one output file.')
            season=positions[0][0]
            names=episode_names(plan,season,nums)
            if item.get('needs_split'):
                if len(item.get('split',{}).get('starts',[]))!=len(nums):
                    raise Error(f'{source}: provide one AniDB episode per existing split part.')
                item['split']['names']=names
            elif len(nums)>1 and nums!=list(range(nums[0],nums[-1]+1)):
                raise Error('Combined episode files need consecutive episode numbers in order.')
            item.update(role='episode',season=season,episode=nums[0],episodes=nums,name=names[0],
                        dest_dir=plan['library_dir']+('\\Specials' if season==0 else '\\Season 1'))
            if len(nums)>1 and not item.get('needs_split'):
                item['name']=f'{prefix} - s{season:02d}e{nums[0]:02d}-e{nums[-1]:02d}'
    if kind=='movie' and main!=1:
        raise Error('Choose exactly one movie feature; use TV/anime layout for multiple episodes.')
    validate_plan(plan)
    return plan


def validate_plan(plan):
    if plan.get('metadata_provider')!='anidb':
        return
    if plan.get('tmdb_id') or str(plan.get('provider_id'))!=str(plan.get('anidb',{}).get('id')):
        raise Error('AniDB identity is inconsistent. Select the entry again.')
    if plan.get('kind')=='tv' and plan.get('season') != 1:
        raise Error('An AniDB entry uses Season 1 for regular episodes and Season 0 for specials, without a TMDB season mapping.')
    seen=set()
    for item in plan.get('items',[]):
        if item.get('action')=='move' and item.get('anidb_unassigned'):
            raise Error('Map the skipped file to an AniDB episode or extra before keeping it.')
        if item.get('action')!='move' or item.get('role')!='episode':
            continue
        season=item.get('season')
        numbers=item.get('episodes') or [item.get('episode')]
        episode_names(plan,season,numbers)
        for number in numbers:
            if (season,number) in seen:
                raise Error('An AniDB episode is assigned more than once.')
            seen.add((season,number))
        if item.get('episode') != numbers[0]:
            raise Error('AniDB episode fields disagree. Select the episode again.')
        item['anidb_codes']=[('S' if season==0 else '')+str(number) for number in numbers]
