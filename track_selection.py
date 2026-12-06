"""Opt-in, lossless audio/subtitle filtering of completed MakeMKV output."""
from __future__ import annotations
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
import split

DEFAULTS = {'track_filter_enabled': False, 'keep_audio_languages': '', 'keep_subtitle_languages': '',
            'keep_forced_tracks': True, 'keep_commentary_tracks': True,
            'keep_description_tracks': True, 'keep_sdh_tracks': True}


def preferences(values: dict) -> dict:
    if not isinstance(values, dict):
        raise ValueError('Track preferences must be an object.')
    result = {}
    for key, default in DEFAULTS.items():
        value = values.get(key, default)
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ValueError(f'{key} must be on or off.')
        else:
            if not isinstance(value, str) or len(value) > 300:
                raise ValueError('Use comma-separated language codes, such as eng,jpn.')
            codes = [split._lang(v) for v in re.split(r'[,\s]+', value.strip()) if v]
            if any(not re.fullmatch('[a-z]{3}', c) for c in codes if c != 'none') or ('none' in codes and len(codes) != 1):
                raise ValueError('Use language codes such as eng,jpn; leave empty for all, or use none for subtitles.')
            if key == 'keep_audio_languages' and 'none' in codes:
                raise ValueError('Keep at least one audio language, or leave empty for all.')
            value = ','.join(dict.fromkeys(codes))
        result[key] = value
    return result


def describe(track: dict, *, container=False) -> dict:
    p = track.get('properties', {}) if container else track
    kind = str(track.get('type', '')).lower()
    kind = 'subtitle' if kind.startswith('subtitle') else kind
    name = p.get('track_name', '') if container else p.get('name', '')
    desc = p.get('desc', '')
    words = f'{name} {desc}'.lower()
    flags = int(p.get('flags') or 0) if not container else 0
    return {'kind':kind, 'language':split._lang(p.get('language') if container else p.get('lang3') or p.get('lang')) or 'und',
            'name':name, 'description':desc or name or track.get('codec', ''),
            'forced':bool(p.get('forced_track')) or 'forced' in words,
            'commentary':bool(p.get('flag_commentary', p.get('commentary'))) or bool(flags & 3) or 'commentary' in words,
            'description_audio':bool(p.get('flag_visual_impaired', p.get('visual_impaired'))) or 'audio description' in words or 'descriptive audio' in words,
            'sdh':bool(p.get('flag_hearing_impaired', p.get('hearing_impaired'))) or bool(re.search(r'\b(sdh|hearing impaired|closed captions)\b', words))}


def keep(track: dict, prefs: dict) -> bool:
    if not prefs['track_filter_enabled']:
        return True
    kind = track['kind']
    if kind not in ('audio', 'subtitle'):
        return True
    if kind == 'subtitle' and track['forced'] and prefs['keep_forced_tracks']:
        return True  # independent of language/SDH rules, including 'none'
    languages = prefs['keep_audio_languages' if kind == 'audio' else 'keep_subtitle_languages'].split(',')
    if languages != [''] and track['language'] not in languages:
        return False
    if kind == 'audio':
        return not ((track['commentary'] and not prefs['keep_commentary_tracks']) or
                    (track['description_audio'] and not prefs['keep_description_tracks']))
    return not (track['sdh'] and not prefs['keep_sdh_tracks'])


def preview(streams: list[dict], prefs: dict) -> list[dict]:
    out = []
    for stream in streams:
        track = describe(stream)
        if track['kind'] in ('audio', 'subtitle'):
            out.append({**track, 'keep': keep(track, prefs)})
    return out


def inspect(tool: str, path: Path) -> dict:
    r = subprocess.run([tool, '-J', str(path)], capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=60, creationflags=split.NOWIN)
    if r.returncode:
        raise RuntimeError(f'Could not inspect tracks in {path.name}: {r.stderr.strip()}')
    return json.loads(r.stdout)


def streams_from(info: dict) -> list[dict]:
    out = []
    for t in info.get('tracks', []):
        p = t.get('properties', {})
        d = describe(t, container=True)
        out.append({'type': 'Subtitles' if d['kind'] == 'subtitle' else d['kind'].title(),
                    'lang3': d['language'], 'name': d['name'], 'codec': t.get('codec', ''),
                    'desc': ' '.join(x for x in (d['language'], t.get('codec', ''), d['name']) if x),
                    'channels': p.get('audio_channels', 0), 'flags': 1 if d['commentary'] else 0})
    return out


def selection_record(path: Path) -> Path:
    return path.with_name('.' + path.name + '.tracks.json')


def needs_rerip(path: Path, prefs: dict) -> bool:
    """A partial rip filtered differently cannot regain excluded streams by remuxing."""
    record = selection_record(path)
    if not record.exists():
        return False
    try:
        saved = json.loads(record.read_text(encoding='utf-8'))
        return saved.get('pending', False) or saved.get('preferences') != prefs
    except (OSError, ValueError, AttributeError):
        return True  # interrupted or unreadable record: obtain all source tracks again


def record_selection(path: Path, prefs: dict, pending: bool) -> None:
    target = selection_record(path)
    fd, name = tempfile.mkstemp(prefix='.track-record-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump({'preferences':prefs, 'pending':pending}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


def filter_file(path: Path, cfg: dict, prefs: dict, *, device='', cancelled=lambda: False) -> list[dict]:
    """Publish only verified output; a failed/cancelled remux preserves the source."""
    tool = split.tool(cfg, 'mkvmerge')
    if not tool:
        raise RuntimeError('Track selection needs MKVToolNix (mkvmerge). Install it or turn track filtering off.')
    before = inspect(tool, path)
    tracks = before.get('tracks', [])
    kept = [t for t in tracks if keep(describe(t, container=True), prefs)]
    if any(t['type'] == 'audio' for t in tracks) and not any(t['type'] == 'audio' for t in kept):
        raise ValueError(f'{path.name}: no audio matches the selected languages/categories. Keep another language or all audio.')
    if not tracks:
        raise RuntimeError(f"{path.name}: no tracks could be read; the original rip was kept.")
    if len(kept) == len(tracks):
        record_selection(path, prefs, False)
        return streams_from(before)
    if shutil.disk_usage(path.parent).free < path.stat().st_size + 16 * 1024 * 1024:
        raise OSError(f'{path.name}: track selection needs temporary space for another copy of this file.')
    import processes
    import rip_all
    with tempfile.TemporaryDirectory(prefix='.tracks-', dir=path.parent) as directory:
        output = Path(directory) / path.name
        args = [tool, '-o', str(output)]
        for kind, flag in [('audio', 'audio'), ('subtitles', 'subtitle')]:
            ids = [str(t['id']) for t in kept if t['type'] == kind]
            args += [f'--{flag}-tracks', ','.join(ids)] if ids else ['--no-audio' if kind == 'audio' else '--no-subtitles']
        args.append(str(path))
        with (Path(directory) / 'remux.log').open('w+b') as log:
            proc = processes.spawn(args, stdout=log, stderr=subprocess.STDOUT, creationflags=split.NOWIN)
            if device:
                rip_all.PROCS[device] = proc
            try:
                rc = proc.wait()
            finally:
                if device and rip_all.PROCS.get(device) is proc:
                    rip_all.PROCS.pop(device, None)
            if cancelled():
                raise RuntimeError('Track selection cancelled; the original rip was kept.')
            if rc not in (0, 1):
                log.seek(0)
                detail = log.read(4096).decode('utf-8', errors='replace')
                raise RuntimeError(f'{path.name}: track selection failed: {detail}')
        after = inspect(tool, output)
        def signature(t):
            p = t.get('properties', {})
            return (t['type'], p.get('codec_id'), p.get('language'), p.get('track_name', ''), bool(p.get('forced_track')))
        from collections import Counter
        if Counter(map(signature, kept)) != Counter(map(signature, after.get('tracks', []))):
            raise RuntimeError(f'{path.name}: selected tracks could not be verified; the original rip was kept.')
        old_duration = before.get('container', {}).get('properties', {}).get('duration', 0)
        duration = after.get('container', {}).get('properties', {}).get('duration', 0)
        if old_duration and abs(duration - old_duration) > 2_000_000_000:
            raise RuntimeError(f'{path.name}: filtered file duration changed; the original rip was kept.')
        if cancelled():
            raise RuntimeError('Track selection cancelled; the original rip was kept.')
        record_selection(path, prefs, True)
        os.replace(output, path)
        record_selection(path, prefs, False)
        return streams_from(after)
