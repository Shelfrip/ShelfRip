"""Read-only inventory of configured movie, TV and music folders."""
from __future__ import annotations
import hashlib
import copy
import os
import re
import threading
import time
from pathlib import Path
import xml.etree.ElementTree as ET
import identify
import music

VIDEO = set(identify.VIDEO_EXT) | {'.mov','.webm','.wmv','.mpg','.mpeg','.iso'}
AUDIO = {'.flac','.mp3','.m4a','.aac','.ogg','.opus','.wav','.aiff','.aif','.alac','.wma','.ape'}
EPISODE = re.compile(r's(\d{1,3})e(\d{1,4})(?:(?:-?e?)(\d{1,4}))?', re.I)


def nfo(path: Path) -> dict:
    try:
        if path.stat().st_size > 1024 * 1024:
            return {}
        raw = path.read_bytes()
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            return {}
        root = ET.fromstring(raw)
        ids = {x.get('type','').lower(): (x.text or '').strip() for x in root.findall('uniqueid') if x.get('type') and x.text}
        for provider in ('tmdb','tvdb','imdb'):
            if root.findtext(provider + 'id'):
                ids.setdefault(provider, root.findtext(provider + 'id').strip())
        return {'title':root.findtext('title') or '', 'year':root.findtext('year') or '',
                'artist':root.findtext('artist') or '', 'ids':ids}
    except (OSError, ET.ParseError):
        return {}


def sources(cfg: dict) -> list[dict]:
    result, seen = [], set()
    for library in identify.library_choices(cfg):
        root = library['path']
        local = identify.library_cfg(cfg, root)
        tops = identify.library_dirs(local)
        for kind, value in [('movie',tops['movies']),('tv',tops['tv']),('music',str(music.music_root(local)))]:
            if not root and not (local.get({'movie':'movies_folder','tv':'tv_folder','music':'music_library_root'}[kind]) and identify.is_full_path(value)):
                continue
            path = Path(value) if kind == 'music' else identify.lib_path(Path(root), value)
            key = (kind, str(path.resolve()))
            if key in seen:
                continue
            seen.add(key)
            result.append({'kind':kind,'path':str(path),'library':library['name']})
    return result


def scan(cfg: dict) -> dict:
    items, source_states, seen_files = {}, [], set()
    formats = {v.casefold() for mapping in ('movie_format_folders','tv_format_folders') for v in cfg.get(mapping, {}).values()}
    formats |= {'dvd','bluray','blu-ray','4k','4k blu-ray','4k blu ray'}
    for source in sources(cfg):
        base = Path(source['path'])
        status = {**source,'files':0,'errors':[]}
        source_states.append(status)
        if not base.is_dir():
            status['errors'].append('Folder is unavailable or does not exist.')
            continue
        def error(exc):
            if len(status['errors']) < 20:
                status['errors'].append(str(exc))
        extensions = AUDIO if source['kind'] == 'music' else VIDEO
        metadata_cache = {}
        resolved_base = base.resolve()
        for directory, dirs, files in os.walk(base, followlinks=False, onerror=error):
            parent = Path(directory)
            dirs[:] = sorted(d for d in dirs if not d.startswith('.'))
            for d in list(dirs):
                if (parent / d).is_symlink():
                    dirs.remove(d)
                    if len(status['errors']) < 20:
                        status['errors'].append(f'Skipped linked folder: {parent / d}. Configure it as a library source to include it.')
            for filename in sorted(files):
                path = parent / filename
                if filename.startswith('.') or path.suffix.lower() not in extensions:
                    continue
                try:
                    resolved = path.resolve()
                    if not resolved.is_relative_to(resolved_base):
                        error(OSError(f'Skipped file outside this library source: {path}'))
                        continue
                    unique = (source['kind'],str(resolved))
                    if unique in seen_files:
                        continue
                    size = path.stat().st_size
                    seen_files.add(unique)
                except OSError as exc:
                    error(exc)
                    continue
                relative = path.relative_to(base)
                parts = relative.parts
                fmt, offset = ('',0)
                if source['kind'] != 'music' and len(parts) > 2 and parts[0].casefold() in formats:
                    fmt, offset = parts[0], 1
                if source['kind'] == 'music':
                    # Artist/Album[/Disc N]/track, with a visible fallback for loose tracks.
                    depth = min(2,len(parts)-1)
                    folder = base.joinpath(*parts[:depth])
                    title = folder.name if depth else 'Loose music files'
                    artist = parts[0] if depth > 1 else ''
                    year, ids = '', {}
                    metadata_path = folder / 'album.nfo'
                else:
                    folder = base.joinpath(*parts[:offset+1]) if len(parts) > offset+1 else parent
                    name = parts[offset] if len(parts) > offset+1 else path.stem
                    match = identify.TAG_RE.match(name)
                    title = match.group('title') if match else name
                    year = (match.group('year') or '') if match else ''
                    provider = (match.group('src') or match.group('src2') or '') if match else ''
                    pid = (match.group('id') or match.group('id2') or '') if match else ''
                    ids = {provider:pid} if pid else {}
                    artist = ''
                    metadata_path = folder / ('tvshow.nfo' if source['kind']=='tv' else 'movie.nfo')
                    if len(parts) == offset+1:
                        metadata_path = path.with_suffix('.nfo')
                if metadata_path not in metadata_cache:
                    metadata_cache[metadata_path] = nfo(metadata_path)
                meta = metadata_cache[metadata_path]
                title, year, artist = meta.get('title') or title, meta.get('year') or year, meta.get('artist') or artist
                ids = {**meta.get('ids',{}), **ids}
                identity = '|'.join([source['kind'],identify.norm(title),year,artist.casefold(),repr(sorted(ids.items()))])
                key = hashlib.sha256(identity.encode()).hexdigest()[:24]
                item = items.setdefault(key, {'id':key,'kind':source['kind'],'title':title,'year':year,'artist':artist,'ids':ids,'copies':{}})
                copykey = (str(folder),source['library'])
                copy = item['copies'].setdefault(copykey, {'folder':str(folder),'library':source['library'],'format':fmt,'files':[],'bytes':0})
                episode = EPISODE.search(filename) if source['kind']=='tv' else None
                detail = {'name':filename,'path':str(path),'relative':str(path.relative_to(folder)), 'bytes':size}
                if episode:
                    first, last = int(episode[2]), int(episode[3] or episode[2])
                    detail.update(season=int(episode[1]), episode=first, episode_end=max(first,last))
                copy['files'].append(detail)
                copy['bytes'] += size
                status['files'] += 1
    result = []
    for item in items.values():
        item['copies'] = sorted(item['copies'].values(), key=lambda c:(c['library'].casefold(),c['folder'].casefold()))
        item['files'] = sum(len(c['files']) for c in item['copies'])
        item['bytes'] = sum(c['bytes'] for c in item['copies'])
        item['seasons'] = sorted({f['season'] for c in item['copies'] for f in c['files'] if 'season' in f})
        result.append(item)
    result.sort(key=lambda i:(i['title'].casefold(),i['year'],i['kind'],i['artist'].casefold(),i['id']))
    return {'items':result,'sources':source_states,'built':time.strftime('%Y-%m-%d %H:%M:%S')}


class Inventory:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = 'none'
        self.error = ''
        self.data = {'items':[],'sources':[],'built':''}

    def start(self, cfg: dict) -> None:
        cfg = copy.deepcopy(cfg)
        with self.lock:
            if self.state == 'running':
                return
            self.state, self.error = 'running', ''
        def work():
            try:
                data = scan(cfg)
                with self.lock:
                    self.data, self.state = data, 'done'
            except Exception as exc:
                with self.lock:
                    self.error, self.state = str(exc), 'error'
        threading.Thread(target=work, daemon=True).start()

    def view(self, query='', kind='', offset=0, item_id='', file_offset=0) -> dict:
        with self.lock:
            data, state, error = self.data, self.state, self.error
        if kind not in ('','movie','tv','music') or offset < 0 or file_offset < 0:
            raise ValueError('Choose a valid media type and page.')
        result = {'state':state,'error':error,'built':data['built'],'sources':data['sources'],
                  'counts':{k:sum(i['kind']==k for i in data['items']) for k in ('movie','tv','music')}}
        if item_id:
            item = next((i for i in data['items'] if i['id']==item_id),None)
            if not item:
                raise ValueError('This item is no longer in the inventory. Refresh the library.')
            files = [{**f,'library':c['library'],'format':c['format']} for c in item['copies'] for f in c['files']]
            result.update(item=self.summary(item),files=files[file_offset:file_offset+100],file_offset=file_offset,file_total=len(files))
            return result
        q = query[:200].casefold()
        items = [i for i in data['items'] if (not kind or i['kind']==kind) and
                 (not q or q in ' '.join([i['title'],i['year'],i['artist'], *i['ids'].values()]).casefold())]
        result.update(items=[self.summary(i) for i in items[offset:offset+40]],total=len(items),offset=offset)
        return result

    @staticmethod
    def summary(item):
        return {**item,'copies':[{k:v for k,v in c.items() if k!='files'} | {'files':len(c['files'])} for c in item['copies']]}
