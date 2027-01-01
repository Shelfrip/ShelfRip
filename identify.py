"""
identify.py - Step 2a of the Plex disc pipeline.

For every ripped disc folder in the rip folder that has a disc_info.json (made by
rip_all.py) and no plan yet, this script:

  1. works out whether the disc is a movie or TV and which TMDB entry it is
     (it checks your existing Plex library first, so a show you've already
     started keeps the same folder and TMDB id)
  2. sorts the titles into main feature / episodes / extras / junk
  3. proposes the exact Plex path for each file, matching your library's style
  4. writes plan.json into the disc folder

Nothing is moved or renamed. Step 3 (the review page) shows plan.json, lets you
fix anything, and does the moving.

Usage:
    python identify.py            plan every new disc folder
    python identify.py --redo     re-plan folders that already have a plan
    python identify.py FOLDER     plan one folder
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
from pathlib import Path

# Re-export existing entry points while implementations live in focused modules.
from tmdb import (
    TMDB, own_tmdb_key, shared_tmdb_url, tmdb_for,
)
from library_index import (
    TAG_RE, EP_RE, LIB_DIR_NAMES, _squash,
    _split_abs, clean_lib_dir, is_full_path, lib_path,
    library_dirs, DISC_FORMATS, _same_dir, extra_libraries,
    library_choices, default_library, known_library, library_cfg,
    _under, retarget_library, nfo_tmdb_id, nfo_tmdb_lookup, reuse_library_folder,
    index_library, library_show_match, EXTRA_TAGGED, has_tmdb_id,
    episodes_in_library, episodes_claimed_by_plans, episode_lengths_from_plans, quality_rank,
    other_show_plans, plan_episode_numbers,
    file_rank, FORMAT_OF_RANK, VIDEO_EXT, library_folders,
    library_copies, mark_library_copies,
)

# next to the script, or next to Shelfrip.exe when built with PyInstaller
HERE = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
import naming
from naming import fs_safe, norm
import paths
import applog
CONFIG_PATH = paths.CONFIG_PATH

DEFAULTS = {
    "tmdb_enabled": True,
    "provider_priority_tv": "tmdb,tvdb,anidb",
    "provider_priority_anime": "anidb,tvdb,tmdb",
    "provider_priority_movie": "tmdb,anidb",
    "tvdb_enabled": False,
    "tvdb_api_key": "",
    "tvdb_pin_secret": "",
    "anidb_enabled": False,
    "anidb_client": "",
    "anidb_client_version": 1,
    # Both chosen in the setup step (Settings). plex_library_root is the media library
    # folder for any server; the name is kept so older settings files still work.
    "output_root": "",
    "plex_library_root": "",
    # The Movies and TV Shows folders inside it, as named in your library ("movies", "TVShows",
    # "Video\\Films"...). Empty = use the folder that's already there (any case or spacing), else
    # "Movies" / "TV Shows". See library_dirs().
    "movies_folder": "",
    "tv_folder": "",
    # "Use multiple libraries": other library folders (a separate 4K library, say), each
    # {"name", "path", "formats": ["4k", ...]}. Discs of those formats go there by default, and the
    # Review tab lets you pick the library for each disc. Off = everything goes into plex_library_root.
    "multiple_libraries": False,
    "libraries": [],
    # plex, jellyfin, emby or kodi: how filed files are named (naming.py)
    "media_server": "plex",
    "extras_style": "folders",  # special features in Featurettes\, Trailers\... folders, or "suffix": Name-featurette.mkv
    "episode_style": "lower",  # episode codes in file names: "lower" s01e02, or "upper" S01E02
    # Optional re-encode with HandBrake while filing (handbrake.py). Off: files are filed exactly as ripped.
    "handbrake_enabled": False,
    "handbrake_cli": "",  # HandBrakeCLI.exe (or its folder); empty = the usual install folders
    "handbrake_preset_file": "",  # presets exported from HandBrake; empty = HandBrake's own presets.json
    "handbrake_preset": "",
    "handbrake_scope": "main",  # "main": movies and episodes only; "all": special features too
    "handbrake_keep_tracks": True,  # every audio and subtitle track, not just the ones the preset picks
    # Put each format in its own folder (Movies\Blu-Ray\Title ...)? Off: Movies\Title ...
    "format_folders": False,
    "provider_ids_in_names": True,
    # DVDCompare has no API; looking extras up there means reading its web pages. Off unless you turn it on.
    "use_dvdcompare": False,
    # The shared Shelfrip disc database (community.py): look discs up there, and share what you file.
    "use_community": True,
    "share_discs": True,
    "tmdb_api_key": "",
    # With no TMDB key of your own, ask TMDB through the Shelfrip server, which has a key (see tmdb_for)
    "shared_tmdb": True,
    # Optional second opinion on movies (free key: https://www.omdbapi.com/apikey.aspx)
    "omdb_api_key": "",
    # Format names (and folder names, with format_folders on), exactly as in your library
    "movie_format_folders": {"4k": "4K Blu-Ray", "bluray": "Blu-Ray", "dvd": "DVD"},
    "tv_format_folders": {"4k": "4K Blu Ray", "bluray": "Blu-Ray", "dvd": "DVD"},
    # Extras shorter than this are marked "skip" by default (logos, promos)
    "skip_extras_under_seconds": 45,
    "eject_after_filing": True,
    # MKVToolNix, used to split videos that hold several episodes
    "mkvtoolnix_dir": r"C:\Program Files\MKVToolNix",
    # Optional: after filing, ask Plex to scan and check its matches (see plex.py)
    "plex_url": "",
    "plex_token": "",
    # Music CDs (music.py): cyanrip does the ripping; empty = tools\cyanrip\cyanrip.exe
    "cyanrip_path": "",
    # Each drive's read offset for AccurateRip, e.g. "D:6, E:667" (look your drive up at
    # http://www.accuraterip.com/driveoffsets.htm). 0 if not set.
    "cd_offsets": "",
    # Where albums go; empty = <plex_library_root>\Music
    "music_library_root": "",
    "music_lyrics": True,
}

EXTRA_CATEGORIES = ["Featurettes", "Behind the Scenes", "Deleted Scenes", "Interviews",
                    "Scenes", "Shorts", "Trailers", "Other"]

# words to strip from disc labels / disc names before searching TMDB
# Tokens that are never part of a title: "'17" (a release year), "20THANNIV", "DUB", "BD2", "D1".
NOISE_PATTERNS = (r"'\d{2}", r"\d+(ST|ND|RD|TH)?ANNIV(ERSARY)?", r"ANNIV(ERSARY)?", r"DUB(BED)?", r"SUB(BED|S)?",
                  r"BD\d{1,2}", r"D\d{1,2}")
NOISE_WORDS = {
    "DISC", "DISK", "DVD", "BD", "BLURAY", "BLU", "RAY", "UHD", "4K", "HD", "WS",
    "WIDESCREEN", "FULLSCREEN", "FS", "EDITION", "SPECIAL", "COLLECTORS", "COLLECTOR'S",
    "DIAMOND", "PLATINUM", "ANNIVERSARY", "ULTIMATE", "DELUXE", "LIMITED", "REMASTERED",
    "EXTENDED", "THEATRICAL", "DIRECTORS", "CUT", "SEASON", "SERIES", "VOLUME", "VOL",
    "COMPLETE", "THE COMPLETE", "BONUS", "FEATURES", "NTSC", "PAL", "R1", "US", "UK",
}


NUMBER_WORDS = {w: i for i, w in enumerate(
    "ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN ELEVEN TWELVE THIRTEEN FOURTEEN FIFTEEN "
    "SIXTEEN SEVENTEEN EIGHTEEN NINETEEN TWENTY".split()) if i}


PLANNER_VERSION = 14  # bump when naming improves, so untouched proposals get redone


# Settings you fill in yourself: added to config.json (empty) if they're missing, so you can see where they go
FILL_IN = {"plex_url": "", "plex_token": ""}


def load_config() -> dict:
    """The defaults overlaid with config.json. A settings file that isn't valid JSON is
    reported (raises) rather than silently ignored, since running with defaults would rip and
    file into the wrong folders."""
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        mine = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        missing = {k: v for k, v in FILL_IN.items() if k not in mine}
        if "eject_after_filing" not in mine:  # 2026-11-05: discs stay in the drive until filed
            missing.update(eject_after_filing=True, eject_when_done=False)
        if missing:
            try:
                with paths.CONFIG_LOCK:  # re-read under the lock so a save in between isn't lost
                    fresh = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
                    fresh.update({k: v for k, v in missing.items() if k not in fresh})
                    paths.write_config(fresh)
                mine.update(missing)
            except (OSError, ValueError):
                pass
        cfg.update(mine)
    return cfg


def capital_case(name: str) -> str:
    """'the making of the lion king' -> 'The Making Of The Lion King'.

    Every word (and each part of a hyphenated word) starts with a capital. Words that
    already have capitals inside them (TV, Q&A, McQueen, 3D) are left as they are.
    """
    def word(w: str) -> str:
        if any(c.isupper() for c in w[1:]):
            return w
        m = re.search(r"[A-Za-z]", w)
        if not m or (m.start() and w[m.start() - 1].isdigit()):  # '1st', '3d' stay
            return w
        i = m.start()
        return w[:i] + w[i].upper() + w[i + 1:]
    return " ".join("-".join(word(part) for part in w.split("-")) for w in name.split(" "))


def mmss(seconds: int) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


def parse_label(label: str) -> dict:
    """'TRANSFORMERS_G1_S2_D7' -> {'query': 'Transformers G1', 'season': 2, 'disc': 7}. A label ending in an
    episode range ('SAILOR MOON CRYSTAL 27_32') also gets 'episodes': (27, 32)."""
    label = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", label)        # 'HaikyuDub' -> 'Haikyu Dub'
    label = re.sub(r"(?<=[A-Za-z])(?='\d)", " ", label)        # "Dub'17" -> "Dub '17"
    label = re.sub(r"(?<=\d)(?=(?:BD|DVD)(?:\b|[-_\s\d]))", " ", label, flags=re.I)  # "'17BD-3" -> "'17 BD-3"
    label = re.sub(r"(?<=[A-Za-z]{3})(?=\d{1,2}(?:\b|_))", " ", label)  # 'TRANSFORMERS2' -> 'TRANSFORMERS 2'
    up = label.upper().replace("_", " ").replace("-", " ").replace(".", " ")
    up = re.sub(r"\bS(\d{1,2}) ?D(\d{1,2})\b", r"S\1 D\2", up)  # 'KNIGHT_RIDER_S1D1' -> 'S1 D1'
    # 'Season Two Disc 1' -> 'SEASON 2 DISC 1'
    up = re.sub(r"\b(SEASON|SERIES|DISC|DISK|VOLUME|VOL)\s+(" + "|".join(NUMBER_WORDS) + r")\b",
                lambda m: f"{m.group(1)} {NUMBER_WORDS[m.group(2)]}", up)
    first_ep = last_ep = None
    m = re.search(r"\b(\d{1,3}) (\d{1,3})$", up.strip())  # 'SAILOR MOON CRYSTAL 27_32': episodes 27 to 32
    if m and 2 <= int(m.group(2)) - int(m.group(1)) <= 40:  # "1_2" is more likely season 1, disc 2
        first_ep, last_ep = int(m.group(1)), int(m.group(2))
        up = up.strip()[:m.start()]
    up = re.sub(r"\s(?:DE|SE|CE|UE)\s*$", " ", up)  # Diamond / Special / Collector's / Ultimate Edition
    season = disc = None
    m = re.search(r"\b(?:S|SEASON|SERIES)\s?(\d{1,2})\b", up)
    if m:
        season = int(m.group(1))
    m = re.search(r"\b(?:D|DISC|DISK|DVD|BD)\s?(\d{1,2})\b", up)
    if m:
        disc = int(m.group(1))
    words, prev = [], ""
    for w in up.split():
        if w in NOISE_WORDS:
            prev = w
            continue
        if re.fullmatch(r"(S|D|V|VOL|DISC|DISK|SEASON|SERIES)\d{1,2}", w):
            continue
        if re.fullmatch(r"\d{1,2}", w) and prev in ("S", "D", "DISC", "DISK", "SEASON", "SERIES", "VOL", "VOLUME", "BD"):
            prev = w
            continue  # 'SEASON 4', 'DISC 1': the number belongs to the marker
        prev = w
        if any(re.fullmatch(p, w) for p in NOISE_PATTERNS):
            continue
        words.append(w)
    query = " ".join(words).title()
    query = re.sub(r"\bG1\b", "G1", query, flags=re.I)
    out = {"query": query.strip(), "season": season, "disc": disc}
    if first_ep:
        out["episodes"] = (first_ep, last_ep)
    return out


def disc_number_info(record: dict, label: str = "") -> dict:
    """Display metadata only: never use a correction to renumber episodes or destinations."""
    if record.get("kind") == "music":
        return {}  # music has its own release/track disc numbering
    if "disc_number" in record:
        number = record["disc_number"]
        if number is None or (type(number) is int and 1 <= number <= 999):
            return {"disc_number": number, "disc_number_source": record.get("disc_number_source") or "label",
                    "disc_number_confirmed": record.get("disc_number_confirmed") is True}
    number = parse_label(label or record.get("disc_label") or "").get("disc")
    return {"disc_number": number if number and number > 0 else None,
            "disc_number_source": "label" if number and number > 0 else "",
            "disc_number_confirmed": False}


def database_disc_number(name: str) -> dict:
    """A database disc name is still a parsed guess, even with a fingerprint match."""
    info = disc_number_info({}, name)
    if info["disc_number"] is not None:
        info["disc_number_source"] = "database"
        return info
    return {}


def year_of(date: str | None) -> str:
    return (date or "")[:4]


def disc_format(disc: dict) -> str:
    """"4k", "bluray" or "dvd", from the widest video stream on the disc."""
    width = 0
    for t in disc["titles"]:
        for s in t.get("streams", []):
            m = re.match(r"(\d+)x(\d+)", s.get("resolution", ""))
            if m:
                width = max(width, int(m.group(1)))
    if width >= 3000:
        return "4k"
    if width >= 1200:
        return "bluray"
    return "dvd"


def ripped_titles(folder: Path, disc: dict) -> list[dict]:
    if disc.get("scan_only"):  # read but not ripped (contribute.py): every title, though no file exists
        return [t for t in disc["titles"] if t.get("output_file")]
    out = []
    for t in disc["titles"]:
        f = t.get("output_file")
        if f and (folder / f).exists():
            out.append(t)
    return out


def _different_content(a: dict, b: dict) -> bool:
    """Two titles of the same length that the disc says show different video: a Blu-ray's playlists
    playing different clips, or DVD titles with different cell maps or chapter counts. Short extras
    often run to the same second (GoT S2's history pieces), so length alone doesn't make a copy."""
    import dupes
    ca, cb = dupes._clips(a), dupes._clips(b)
    if ca and cb:
        return ca != cb
    if ca is None and cb is None and dupes._seg(a) and dupes._seg(b):
        return (dupes._seg(a), a.get("chapters")) != (dupes._seg(b), b.get("chapters"))
    return False


def mark_duplicates(titles: list[dict]) -> None:
    """Blu-rays often list the same clip twice (a playlist and its raw .m2ts). Keep the playlist.
    Same length (and size) is a copy unless the disc's segment map shows different video."""
    seen: list[dict] = []
    def prefer(t: dict) -> tuple:
        is_raw_clip = str(t.get("source_file", "")).lower().endswith(".m2ts")
        return (is_raw_clip, t["title_id"])

    for t in sorted(titles, key=prefer):
        d, size = t.get("duration_seconds", 0), t.get("size_bytes", 0)
        twin = next((o for o in seen if abs(o.get("duration_seconds", 0) - d) <= 1 and
                     (not size or not o.get("size_bytes") or
                      abs(o["size_bytes"] - size) <= 0.02 * max(size, o["size_bytes"]))
                     and not _different_content(t, o)), None)
        if twin is not None and d >= 20:
            t["_duplicate_of"] = twin["output_file"]
        else:
            seen.append(t)


def looks_like_tv(titles: list[dict], label_info: dict, lib_show: dict | None) -> bool:
    """Is this a TV disc? Yes if the label names a season or the show is in the library;
    otherwise judged from the run times (several similar episode-length titles, no feature)."""
    if label_info["season"] is not None or label_info.get("episodes") or lib_show:
        return True
    return bool(episode_evidence(titles))


def episode_evidence(titles: list[dict]) -> str:
    """Soft evidence only: distinct episode-length titles, without a competing feature."""
    usable = [t for t in titles if not any(k in t for k in ("_duplicate_of", "skipped_duplicate_of"))
              and t.get("skip_kind") not in ("copy", "scene", "play_all")]
    longs = [t.get("duration_seconds", 0) for t in usable if t.get("duration_seconds", 0) >= 15 * 60]
    if len(longs) < 3 or max(longs) >= 70 * 60:
        return ""
    med = statistics.median(longs)
    similar = [d for d in longs if abs(d - med) <= 0.20 * med]
    if len(similar) < 3 or len(similar) < 0.75 * len(longs):
        return ""
    return f"{len(similar)} similar titles around {round(med / 60)} minutes suggest TV episodes"


# Studios sometimes give each playlist a descriptive name that MakeMKV puts in the file name, e.g.
# "Special Features-SEG_01_BTS_07_Ithaca_t11.mkv" or "SF_02_Trls_03_Trailer1_NCR". Known tags say
# what kind of extra it is; the words left over are its name.
AUTHORED_KIND = {
    "bts": "Behind the Scenes", "behindthescenes": "Behind the Scenes", "making": "Behind the Scenes",
    "trl": "Trailers", "trls": "Trailers", "trailer": "Trailers", "trailers": "Trailers", "teaser": "Trailers",
    "del": "Deleted Scenes", "deleted": "Deleted Scenes", "delscn": "Deleted Scenes",
    "int": "Interviews", "interview": "Interviews", "interviews": "Interviews",
    "fea": "Featurettes", "feat": "Featurettes", "featurette": "Featurettes", "featurettes": "Featurettes",
    "musicvideo": "Other", "gag": "Other", "gagreel": "Other", "bloopers": "Other",
}
AUTHORED_NOISE = {"seg", "sf", "tmpl", "ncr", "uni", "extras", "extra", "bonus", "pl", "mpls", "hd", "uhd", "sdr", "hdr"}


def authored_name(t: dict, disc: dict | None = None) -> tuple[str, str] | None:
    """(name, category) from a playlist name the studio wrote, or None when the file name is just
    the disc's own name (MakeMKV's usual DISC_LABEL_t03.mkv) or says nothing useful."""
    stem = re.sub(r"_t\d+$", "", Path(str(t.get("output_file") or "")).stem)
    part = stem.split("-", 1)[1] if "-" in stem and " " in stem.split("-", 1)[0] else stem
    flat = lambda x: re.sub(r"[^a-z0-9]", "", str(x or "").lower())
    if not part or flat(part) in {flat((disc or {}).get("disc_label")), flat((disc or {}).get("name")), flat((disc or {}).get("volume_label"))}:
        return None
    toks = [x for x in re.split(r"[_\s.]+", part) if x]
    if len(toks) < 2:  # one word, like the disc's own name: no structure to read
        return None
    kind, words = "", []
    for tok in toks:
        low = tok.lower()
        if low in AUTHORED_KIND:
            kind = kind or AUTHORED_KIND[low]
            if low in ("teaser", "trailer", "musicvideo"):
                words.append(tok)
            continue
        if low in AUTHORED_NOISE or re.fullmatch(r"\d+|t\d+", low):
            continue
        words.append(tok)
    marked = any(x.lower() in ("seg", "sf", "extras", "bonus", "tmpl") for x in toks)  # a studio's bonus-menu naming
    if not words or not (kind or marked or any(re.search(r"playall|menu|screensaver", w, re.I) for w in words)):
        return None  # no tag we know: don't guess a name from it
    spaced = lambda w: re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=\d)", " ", w)
    name = " ".join(spaced(w) for w in words)
    name = re.sub(r"\bPlay All\b|\bPlayall\b", "Play All", name, flags=re.I)
    name = re.sub(r"\bScreen Saver\b|\bScreensaver\b", "Screen Saver", name, flags=re.I)
    name = " ".join(w if w.isupper() and len(w) > 1 else w[:1].upper() + w[1:] for w in name.split())
    if kind == "Trailers" and not re.search(r"trailer|teaser", name, re.I):
        name += " Trailer"
    if not kind:
        import extras
        kind = extras.guess_category(name)
    return name, kind


def name_copies(items: list[dict]) -> None:
    """"Probably a Copy (1m31s, t12)" becomes "Probably a Copy of Tunnel Scene" once the title it
    copies has a real name, so a skipped copy says what it is."""
    by_src = {it.get("source"): it for it in items}
    for it in items:
        m = re.fullmatch(r"same length as (\S+) \(duplicate\)", str(it.get("note") or ""))
        if not (m and it.get("action") == "skip" and str(it.get("name") or "").startswith("Probably a Copy (")):
            continue
        other = by_src.get(m.group(1)) or {}
        twin = "the Movie" if other.get("role") in ("main", "edition") else str(other.get("name") or "")
        if twin and not PLACEHOLDER.match(twin):
            it["name"] = f"Probably a Copy of {twin}"


def bonus_disc(longest_min: float, film_min: float) -> bool:
    """A disc of special features for a film (a collector's edition's second disc): even its longest
    title is under an hour and less than half the film's length, so none of it is the film."""
    return bool(film_min) and longest_min < 60 and longest_min < 0.5 * film_min


def extra_item(t: dict, idx: int, base_dir: str, cfg: dict, disc: dict | None = None) -> dict:
    """A plan item for a bonus title: "Extra 01 (4m10s)", or a name read from the disc's own
    playlist name. Duplicates and very short clips start as skipped."""
    d = t["duration_seconds"]
    item = {
        "source": t["output_file"], "duration": t.get("duration"), "duration_seconds": d,
        "role": "extra", "category": "Other",
        "name": f"Extra {idx:02d} ({mmss(d)})",
        "action": "move", "note": "",
    }
    # skipped titles still get a name saying what they probably are, so you can tell at a glance
    if t.get("_duplicate_of"):
        item.update(action="skip", name=f"Probably a Copy ({mmss(d)}, t{t['title_id']:02d})",
                    note=f"same length as {t['_duplicate_of']} (duplicate)")
    elif d < cfg["skip_extras_under_seconds"]:
        item.update(action="skip", name=f"Probably a Logo, Warning or Menu ({mmss(d)}, t{t['title_id']:02d})",
                    note="very short: probably a logo, menu or promo")
    else:
        got = authored_name(t, disc)
        if got:
            item.update(name=got[0], category=got[1], note="named from the disc's own playlist name")
    item["dest_dir"] = base_dir
    return item


def number_repeats(items: list[dict]) -> None:
    """Extras named from the disc's playlist names can repeat (a studio's "Ithaca" segment in
    three parts drops its numbers). Two files with one name can't be filed into the same folder,
    so repeats become "Name (Part 1)", "Name (Part 2)", in disc order."""
    groups: dict[tuple, list[dict]] = {}
    for it in items:
        if it.get("role") == "extra" and it.get("action") == "move":
            groups.setdefault((it.get("dest_dir"), it.get("category"), it["name"].lower()), []).append(it)
    for same in groups.values():
        if len(same) > 1:
            for k, it in enumerate(same, 1):
                it["name"] = f"{it['name']} (Part {k})"


def name_editions(items: list[dict], base: str, tmdb_min: int, label: str, warnings: list[str],
                  cfg: dict | None = None) -> None:
    """Name the film's cuts for Plex ({edition-Theatrical}, {edition-Extended}, ...) when a disc
    holds more than one. The cut whose length matches TMDB's runtime is the theatrical one; the
    disc label can say what the other is (Director's Cut, Unrated, Extended)."""
    cuts = [it for it in items if it["role"] == "main"] + \
           [it for it in items if it["role"] == "edition" and it["action"] == "move"]
    if len(cuts) < 2:
        return
    up = label.upper().replace("_", " ")
    other = ("Director's Cut" if "DIRECTOR" in up else "Unrated" if "UNRATED" in up else
             "Extended" if "EXTENDED" in up else "Extended")
    mins = lambda it: it["duration_seconds"] / 60
    theatrical = None
    if tmdb_min:
        close = sorted(cuts, key=lambda it: abs(mins(it) - tmdb_min))
        if abs(mins(close[0]) - tmdb_min) <= 3:
            theatrical = close[0]
    sure = theatrical is not None and len(cuts) == 2 and theatrical is not cuts[0]
    if theatrical is None:  # no runtime to go by: the longest is the extended cut
        theatrical = min(cuts, key=mins)
    names = {}
    for it in cuts:
        if it is theatrical:
            names[id(it)] = "Theatrical"
        elif mins(it) > mins(theatrical) and other not in names.values():
            names[id(it)] = other
        else:
            names[id(it)] = "Alternate"
    for it in cuts:
        it["name"] = naming.edition_name(cfg or {}, base, names[id(it)])
        it["edition"] = names[id(it)]
        it["note"] = f"{names[id(it)]} cut ({hms(it['duration_seconds'])})" + (
            ", matches TMDB's runtime" if it is theatrical and sure else "")
    if sure:  # the theatrical cut matches TMDB, so the longer main feature isn't a wrong match
        warnings[:] = [w for w in warnings if not w.startswith("Runtime doesn't match")]
    else:
        warnings.append("Disc has " + " and ".join(f"{names[id(it)]} ({hms(it['duration_seconds'])})" for it in cuts)
                        + " cuts of the film, named by length. Check the edition names.")


def hms(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def plan_movie(folder: Path, disc: dict, titles: list[dict], label_info: dict,
               tmdb: TMDB | None, lib: dict, cfg: dict, warnings: list[str]) -> dict:
    main = max(titles, key=lambda t: t["duration_seconds"])
    main_min = main["duration_seconds"] / 60

    # identify on TMDB, preferring the candidate whose runtime matches the main feature
    queries = []
    disc_name = disc.get("name") or ""
    if disc_name and norm(disc_name) != norm(disc.get("disc_label", "")):
        queries.append(parse_label(disc_name)["query"])
    queries.append(label_info["query"])
    candidates: list[dict] = []
    manual = label_info.get("manual")
    if manual is not None:
        pass  # named by hand: nothing to look up
    elif tmdb and label_info.get("force_id"):
        candidates = [tmdb.movie(int(label_info["force_id"]))]
    elif tmdb:
        for q in dict.fromkeys(q for q in queries if q):
            words, found = q.split(), []
            while words and not found:  # 'Transformers: Revenge Of The Fallen Bse' -> '... Fallen'
                found = tmdb.search("movie", " ".join(words))[:6]
                if found or len(words) <= 2 or candidates:  # shorten only while nothing at all is found
                    break
                words = words[:-1]
            for r in found:
                if all(c["id"] != r["id"] for c in candidates):
                    candidates.append(r)
        # A label with the spaces squeezed out ("RATRACE") finds the wrong film, or none. If nothing
        # found has the disc's length, also try it split into two words ("Rat Race").
        lone = re.sub(r"[^A-Za-z]", "", label_info.get("query") or "")
        if lone and " " not in (label_info.get("query") or "").strip() and 5 <= len(lone) <= 16 \
                and not any(c.get("id") == label_info.get("force_id") for c in candidates):
            have_len = False
            for r in candidates[:6]:
                try:
                    rt = tmdb.movie(r["id"]).get("runtime") or 0
                except Exception:
                    rt = 0
                r["_runtime"] = rt
                have_len = have_len or (rt and abs(rt - main_min) <= 6)
            if not have_len:
                for k in range(2, len(lone) - 1):
                    q = f"{lone[:k]} {lone[k:]}"
                    try:
                        found = tmdb.search("movie", q)[:3]
                    except Exception:
                        continue
                    for r in found:
                        if norm(r.get("title") or "").replace(" ", "") == lone.lower() and \
                                all(c["id"] != r["id"] for c in candidates):
                            candidates.insert(0, r)
        scored = []
        for r in candidates[:8]:
            if "_runtime" in r:
                runtime = r.pop("_runtime")
            else:
                try:
                    runtime = tmdb.movie(r["id"]).get("runtime") or 0
                except Exception:
                    runtime = 0
            diff = abs(runtime - main_min) if runtime else 999
            scored.append((diff, -r.get("popularity", 0), r, runtime))
        scored.sort(key=lambda x: (x[0] > 6, x[1] if x[0] <= 6 else x[0]))
        candidates = [dict(s[2], runtime=s[3]) for s in scored]
    match = candidates[0] if candidates else None
    if manual is not None:
        title, year, tid = label_info["query"], manual["year"], ""
    elif not match:
        warnings.append("No TMDB match found. Pick the right one on Review, or name it yourself if it isn't on TMDB.")
        title, year, tid = label_info["query"] or disc.get("disc_label", "Unknown"), "", ""
    else:
        title, year, tid = match["title"], year_of(match.get("release_date")), str(match["id"])
        if bonus_disc(main_min, match.get("runtime") or 0):
            warnings.append(f"This looks like a bonus disc: its longest title is {main_min:.0f} min and the film is "
                            f"{match['runtime']} min, so everything on it is treated as extras.")
        elif match.get("runtime") and abs(match["runtime"] - main_min) > 6:
            warnings.append(f"Possibly the wrong movie: the disc's movie is {main_min:.0f} min, but TMDB says "
                            f"{match['title']} ({year}) is {match['runtime']} min. Check the cover, or pick the right one.")
        elif not match.get("runtime") and not label_info.get("force_id"):
            warnings.append(f"TMDB doesn't list a length for {match['title']} ({year}), so Shelfrip couldn't check "
                            "it's the right movie. Check the cover.")

    # OMDb (IMDb data) as a second opinion on run time and year
    checked = ""
    if tid and cfg.get("omdb_api_key") and "paste" not in cfg.get("omdb_api_key", ""):
        try:
            import crosscheck
            imdb_id = (tmdb.movie(int(tid)).get("imdb_id") if tmdb else "") or ""
            om = crosscheck.omdb_movie(cfg["omdb_api_key"], imdb_id, title, year)
        except Exception as exc:
            om = None
            print(f"    (OMDb check skipped: {exc})")
        if om:
            checked = "TMDB, checked with OMDb"
            tmdb_warn = [w for w in warnings if w.startswith("Runtime doesn't match")]
            if om["runtime"]:
                fits = abs(om["runtime"] - main_min) <= 6
                if fits and tmdb_warn:
                    warnings[:] = [w for w in warnings if w not in tmdb_warn]
                    checked += f" (its {om['runtime']} min matches the disc)"
                elif not fits and tmdb_warn:
                    warnings[warnings.index(tmdb_warn[0])] += (
                        f" OMDb also says {om['runtime']} min, so this may be a different cut or the wrong movie.")
                elif not fits:
                    warnings.append(f"OMDb says {om['runtime']} min but the disc's movie is {main_min:.0f} min. "
                                    "Check it's the right movie or version.")
            if om["year"].isdigit() and str(year).isdigit() and abs(int(om["year"]) - int(year)) > 1:
                warnings.append(f"OMDb dates this film {om['year']}, TMDB says {year}. Check the match.")

    fmt_folder = cfg["movie_format_folders"][disc_format(disc)]
    base_name = fs_safe(f"{title} ({year})" if year else title)
    tag = (" " + naming.id_tag(cfg, tid)) if naming.id_tag(cfg, tid) else ""
    top = library_dirs(cfg)["movies"]
    movie_dir = (f"{top}\\{fmt_folder}\\" if cfg.get("format_folders") else f"{top}\\") + f"{base_name}{tag}"
    movie_dir = reuse_library_folder(movie_dir, title, year, tid, lib["movies"], cfg, warnings)
    for m in lib["movies"]:
        if has_tmdb_id(m, tid):
            warnings.append("Already in library: " + "\\".join(x for x in (m["format_folder"], m["folder_name"]) if x))

    bonus = bool(match) and bonus_disc(main_min, match.get("runtime") or 0)
    items = [] if bonus else [{
        "source": main["output_file"], "duration": main.get("duration"),
        "duration_seconds": main["duration_seconds"], "role": "main",
        "dest_dir": movie_dir, "name": f"{base_name}{tag}", "action": "move", "note": "main feature",
    }]
    n = 0
    for t in sorted(titles, key=lambda t: t["title_id"]):
        if t is main and not bonus:
            continue
        d = t["duration_seconds"]
        if not bonus and d >= 0.9 * main["duration_seconds"]:
            same = abs(d - main["duration_seconds"]) <= 60
            items.append({
                "source": t["output_file"], "duration": t.get("duration"), "duration_seconds": d,
                "role": "edition", "dest_dir": movie_dir,
                "name": naming.edition_name(cfg, f"{base_name}{tag}", "Alternate"),
                "action": "skip" if same else "move",
                "note": ("almost identical length to the main feature: usually a different "
                         "language or sing-along version" if same else
                         "another cut of the film: set the edition name"),
            })
            continue
        item = extra_item(t, n + 1, movie_dir, cfg, disc)
        n += item["action"] != "skip"
        items.append(item)
    name_editions(items, f"{base_name}{tag}", (match or {}).get("runtime") or 0,
                  f"{disc.get('disc_label', '')} {disc.get('name', '')}", warnings, cfg)
    number_repeats(items)
    return {
        "kind": "movie", "title": title, "year": year, "tmdb_id": tid,
        "format": fmt_folder, "library_dir": movie_dir, "items": items,
        **({"bonus_disc": True} if bonus else {}),
        **({"match_source": checked} if checked else {}),
        **({"match_source": "named by hand (not on TMDB)"} if manual is not None else {}),
        "tmdb_candidates": [{"id": c["id"], "title": c.get("title"), "year": year_of(c.get("release_date")),
                             "runtime": c.get("runtime")} for c in candidates[:6]],
    }


def plan_tv(folder: Path, rip_root: Path, disc: dict, titles: list[dict], label_info: dict,
            tmdb: TMDB | None, lib: dict, lib_show: dict | None, cfg: dict,
            warnings: list[str]) -> dict:
    season = label_info["season"] or 1
    ep_range = label_info.get("episodes")
    if label_info["season"] is None and not ep_range:
        warnings.append("Season number not in the disc label. Assumed Season 1.")

    # identify the show
    candidates: list[dict] = []
    manual = label_info.get("manual")
    if label_info.get("force_id"):
        fid = str(label_info["force_id"])
        lib_show = next((s for s in lib["shows"] if s["id_src"] == "tmdb" and s["id"] == fid), None)
        if not lib_show and tmdb:
            candidates = [tmdb.tv(int(fid))]
    if lib_show and lib_show["id_src"] == "tmdb":
        title, year, tid = lib_show["title"], lib_show["year"], lib_show["id"]
        show_dir_name = lib_show["folder_name"]
        source = f"existing library folder ({lib_show['format_folder']})"
    elif lib_show:
        title, year, tid = lib_show["title"], lib_show["year"], ""
        show_dir_name = lib_show["folder_name"]
        source = "existing library folder"
        if disc.get("scan_only") and tmdb:  # the shared database goes by TMDB ids, so sharing it needs one
            same = [c for c in tmdb.search("tv", title)[:6] if norm(c.get("name") or "") == lib_show["norm"]
                    and (not year or year_of(c.get("first_air_date")) == year)]
            if len(same) == 1:
                tid, year = str(same[0]["id"]), year or year_of(same[0].get("first_air_date"))
                source += ", found on TMDB"
    elif manual is not None:
        title, year, tid = label_info["query"], manual["year"], ""
        show_dir_name = fs_safe(f"{title} ({year})" if year else title)
        source = "named by hand (not on TMDB)"
        warnings.append("Named by hand, with no TMDB entry: the episodes are numbered in order but have no titles. "
                        "Type their names in if you want them.")
    else:
        if tmdb and not candidates:
            q = label_info["query"]
            words = q.split()
            while words and not candidates:  # 'Transformers G1' -> 'Transformers'
                candidates = tmdb.search("tv", " ".join(words))[:6]
                words = words[:-1]
        if candidates:
            c = candidates[0]
            title, year, tid = c["name"], year_of(c.get("first_air_date")), str(c["id"])
        else:
            title, year, tid = label_info["query"] or "Unknown Show", "", ""
            warnings.append("No TMDB match found. Pick the right one on Review, or name it yourself if it isn't on TMDB.")
        id_tag = naming.id_tag(cfg, tid)
        show_dir_name = fs_safe(f"{title} ({year})" if year else title) + (f" {id_tag}" if id_tag else "")
        source = "TMDB search"

    # A label with an episode range ('SAILOR MOON CRYSTAL 27_32') counts across the whole show:
    # find the season it falls in from TMDB's episode counts.
    first_ep = None
    if ep_range:
        first_ep = ep_range[0]
        counts = []
        if tmdb and tid:
            try:
                counts = [(x["season_number"], x.get("episode_count") or 0) for x in tmdb.tv(int(tid)).get("seasons", [])
                          if x.get("season_number")]
            except Exception:
                counts = []
        here = dict(counts).get(season, 0)
        if counts and (label_info["season"] is None or first_ep > here):
            before = 0
            for n, cnt in sorted(counts):
                if first_ep <= before + cnt:
                    season, first_ep = n, first_ep - before
                    break
                before += cnt
        if label_info["season"] is None and not counts:
            warnings.append("Season number not in the disc label. Assumed Season 1.")
        source_range = (f"; episodes {ep_range[0]}-{ep_range[1]} from the disc label"
                        + (f" (season {season}, e{first_ep:02d} on)" if first_ep != ep_range[0] or season != 1 else ""))

    fmt_folder = cfg["tv_format_folders"][disc_format(disc)]
    top = library_dirs(cfg)["tv"]
    show_dir = (f"{top}\\{fmt_folder}\\" if cfg.get("format_folders") else f"{top}\\") + show_dir_name
    show_dir = reuse_library_folder(show_dir, title, year, tid, lib["shows"], cfg, warnings)
    season_dir = f"{show_dir}\\Season {season}"
    file_prefix = fs_safe(f"{title} ({year})" if year else title)
    show_key = tid or norm(title)

    # TMDB episode list for names and runtimes
    tmdb_eps: dict[int, dict] = {}
    if tmdb and tid:
        for e in tmdb.season(int(tid), season).get("episodes", []):
            tmdb_eps[e["episode_number"]] = e

    # TVmaze as a second opinion on episode names, count and length
    maze_eps: dict[int, dict] = {}
    if cfg.get("use_tvmaze", True) and (tid or title):
        try:
            import crosscheck
            maze = crosscheck.tvmaze_season(tmdb, tid, title, year, season)
            maze_eps = (maze or {}).get("episodes", {})
        except Exception as exc:
            print(f"    (TVmaze check skipped: {exc})")
    if tmdb_eps and maze_eps and len(maze_eps) != len(tmdb_eps):
        warnings.append(f"TMDB lists {len(tmdb_eps)} episodes in season {season} but TVmaze lists "
                        f"{len(maze_eps)}. The two may number episodes differently, so check against the disc case.")

    # which titles are episodes?
    # Episodes run 10 minutes or more. A show named by hand is often a collection of old shorts
    # (6-minute cartoons, issue #112), so there anything from 3 minutes can be an episode.
    shortest = 3 * 60 if manual is not None else 10 * 60
    longs = [t for t in titles if t["duration_seconds"] >= shortest]
    total_long = sum(t["duration_seconds"] for t in longs)
    play_all = set()
    for t in longs:
        others = total_long - t["duration_seconds"]
        if len(longs) > 2 and others and abs(t["duration_seconds"] - others) <= 0.03 * others:
            play_all.add(t["output_file"])
    singles = [t["duration_seconds"] for t in longs if t["output_file"] not in play_all]

    # Episode length, best source first: episodes on other discs of this show you've
    # ripped; TMDB's runtimes for this season (unless this disc clearly disagrees: old
    # shows often list the 30-minute slot instead of the real 22 minutes); this disc.
    tol = lambda base: max(0.15 * base, 180)
    other_plans = list(other_show_plans(rip_root, folder, show_key))
    peers = episode_lengths_from_plans(other_plans)
    runtimes = sorted({e["runtime"] * 60 for e in tmdb_eps.values() if e.get("runtime")})
    if not runtimes and tmdb and tid:
        try:
            runtimes = sorted({m * 60 for m in tmdb.tv(int(tid)).get("episode_run_time") or [] if m})
        except Exception as exc:
            applog.warn("identify.plan_tv", "could not read the show's episode run time from TMDB",
                        tmdb_id=tid, error=exc)
    db_src = "TMDB"
    if not runtimes:
        runtimes = sorted({e["runtime"] * 60 for e in maze_eps.values() if e.get("runtime")})
        db_src = "TVmaze"
    fits = lambda d, refs: any(abs(d - r) <= tol(r) for r in refs)
    if runtimes and len(singles) >= 3 and sum(fits(d, runtimes) for d in singles) * 2 < len(singles):
        runtimes = []
        warnings.append(f"Episode lengths on the disc don't match {db_src}'s runtimes, so the disc's own lengths were used.")
    length_src = db_src if runtimes else "the other episodes"
    typical = 0
    if len(peers) >= 3:
        # other discs give the usual length, but keep TMDB's runtimes too: a longer finale (GoT s02e10,
        # 64 min against a usual 54) still counts as an episode
        typical = statistics.median(peers)
        runtimes = sorted({r for r in runtimes if abs(r - typical) <= 0.3 * typical} | {typical})
        length_src = "other discs of this show"
    if not runtimes and singles:
        med = statistics.median(singles)
        cluster = [d for d in singles if abs(d - med) <= tol(med)]
        runtimes = [statistics.median(cluster)] if cluster else [med]
    typical = typical or (statistics.median(runtimes) if runtimes else 0)

    episode_titles, items, notes, odd = [], [], {}, {}
    for t in sorted(titles, key=lambda t: t["title_id"]):
        d = t["duration_seconds"]
        if d < shortest or not typical:
            continue
        if t["output_file"] in play_all:
            notes[t["output_file"]] = "'Play All' title: same as the episodes combined"
            continue
        if fits(d, runtimes):
            episode_titles.append(t)
            continue
        k = round(d / typical)
        if k >= 2 and abs(d - k * typical) <= k * tol(typical):
            notes[t["output_file"]] = f"long video: probably {k} episodes in one"
            t["_multi"] = k
            episode_titles.append(t)
            continue
        odd[t["output_file"]] = (f"{mmss(d)} doesn't fit an episode (about {round(typical / 60)} min per "
                                 f"{length_src}), so it's treated as an extra. Change the Type if it is an episode.")

    # a scan (contribute.py) is usually of a disc your library already has: don't number past it
    have = set() if disc.get("scan_only") else episodes_in_library(lib, tid, norm(title), season)
    claimed = episodes_claimed_by_plans(rip_root, folder, show_key, season)
    next_ep = max(have | claimed | {0}) + 1
    if have:
        source += f"; library already has S{season:02d} up to e{max(have):02d}"
    if claimed:
        source += f"; other ripped discs claim up to e{max(claimed):02d}"

    n_here = sum(t.get("_multi", 1) for t in episode_titles)
    disc_no = label_info.get("disc") or 0
    from_label = False
    continuation = label_info.get("continue_from")
    earlier = set()
    numbered_season = disc_no > 0 and label_info["season"] is not None
    if numbered_season:
        # Use the original labels. User-edited disc numbers are display metadata only.
        for plan in other_plans:
            number = parse_label(plan.get("disc_label") or "").get("disc")
            if not number:
                continue
            numbers = plan_episode_numbers(plan, season)
            if number < disc_no:
                earlier.update(numbers)
            elif plan.get("status") == "filed" and continuation in numbers:
                # The remembered last episode can come from a later disc filed first.
                continuation = None
    if continuation:
        prior = earlier if numbered_season else claimed
        next_ep = max(prior | {continuation}) + 1
        source += f"; continues after e{next_ep - 1:02d} from an earlier disc of this set"
    elif first_ep:  # the label says which episodes these are
        next_ep = first_ep
        source += source_range
        from_label = True
    elif earlier:
        next_ep = max(earlier) + 1
        source += f"; continues after e{next_ep - 1:02d} from an earlier disc of this season"
    elif disc_no > 0 and n_here and (
            numbered_season or (disc_no > 1 and not have and not claimed)) and (
            not tmdb_eps or disc_no == 1 or min(tmdb_eps) + disc_no * n_here - 1 <= max(tmdb_eps)):
        # Disc order, not rip/review order, determines the episode block. This is
        # only a guess: editions with unequal episode counts need confirmation.
        next_ep = (min(tmdb_eps) if tmdb_eps else 1) + (disc_no - 1) * n_here
        source += f"; first episode guessed from the disc number (disc {disc_no}, {n_here} a disc)"
        warnings.append(f"Episodes are numbered from e{next_ep:02d}, guessed from the disc number "
                        f"(disc {disc_no} with {n_here} episodes). This assumes each earlier disc has "
                        f"{n_here} episodes. Check the first episode on the disc case.")
        from_label = True
    # Box-set seasons (e.g. Funimation's "Season 2 Part 5") often don't match TMDB's seasons.
    # If this disc continues past the end of TMDB's season, move on to TMDB's next season. That
    # holds when carrying on from an earlier disc or part too: a part ending on a season's last
    # episode is followed by e01 of the next season, not e15 of a 14-episode one (PR #52 review).
    if not from_label and tmdb and tid and tmdb_eps and episode_titles and next_ep > max(tmdb_eps):
        nxt = {e["episode_number"]: e for e in tmdb.season(int(tid), season + 1).get("episodes", [])}
        if nxt:
            last = max(tmdb_eps)
            absolute = min(nxt) > 1          # e.g. One Piece: season 3 runs e78-e91
            start = next_ep if absolute else max(1, next_ep - last)
            # carry on after what the library and other waiting discs already have of that season,
            # so the next box-set part doesn't start again at e01 (Fairy Tail Part 6, 2026-11-27)
            have_new = set() if disc.get("scan_only") else episodes_in_library(lib, tid, norm(title), season + 1)
            claimed_new = episodes_claimed_by_plans(rip_root, folder, show_key, season + 1)
            if have_new or claimed_new:
                start = max(start, max(have_new | claimed_new) + 1)
            if have_new:
                source += f"; library already has S{season + 1:02d} up to e{max(have_new):02d}"
            warnings.append(f"TMDB's season {season} ends at e{last:02d}, so the disc label's season numbering "
                            f"doesn't match TMDB's. Numbered as TMDB season {season + 1} from e{start:02d}: check the "
                            f"first episode on the disc case and set Season and First episode if it's wrong.")
            source += f"; moved to TMDB season {season + 1}"
            season, tmdb_eps, maze_eps, next_ep = season + 1, nxt, {}, start
            season_dir = f"{show_dir}\\Season {season}"

    for t in episode_titles:
        count = t.get("_multi", 1)
        eps = list(range(next_ep, next_ep + count))
        next_ep += count
        if count == 1:
            e = eps[0]
            t_name = tmdb_eps.get(e, {}).get("name", "")
            m_name = maze_eps.get(e, {}).get("name", "")
            generic = re.fullmatch(r"(episode|ep\.?)\s*\d+", t_name.strip(), re.I) is not None
            ep_title = fs_safe(t_name)  # TMDB is always the source for episode names and numbers
            name = f"{file_prefix} - s{season:02d}e{e:02d}" + (f" - {ep_title}" if ep_title else "")
            notes_e = []
            src_eps = tmdb_eps if length_src == "TMDB" else maze_eps if length_src == "TVmaze" else {}
            rt = src_eps.get(e, {}).get("runtime")
            if rt and abs(rt * 60 - t["duration_seconds"]) > tol(rt * 60):
                notes_e.append(f"length {mmss(t['duration_seconds'])} vs {length_src} {rt} min: check the episode number")
            if e not in tmdb_eps and tmdb_eps:
                notes_e.append(f"TMDB lists only {len(tmdb_eps)} episodes in season {season}")
            if e not in maze_eps and maze_eps:
                notes_e.append(f"TVmaze lists only {len(maze_eps)} episodes in season {season}")
            import crosscheck
            if m_name and (generic or not t_name or not crosscheck.same_name(t_name, m_name)):
                notes_e.append(f"TVmaze calls this episode \"{m_name}\"")
            note = "; ".join(notes_e)
        else:
            name = f"{file_prefix} - s{season:02d}e{eps[0]:02d}-e{eps[-1]:02d}"
            note = notes.get(t["output_file"], "")
        items.append({
            "source": t["output_file"], "duration": t.get("duration"),
            "duration_seconds": t["duration_seconds"], "role": "episode",
            "season": season, "episode": eps[0], "episodes": eps,
            "needs_split": count > 1, "dest_dir": season_dir, "name": name,
            "action": "move", "note": note,
        })

    if tmdb_eps:  # numbered past the end of TMDB's season: often a special (OVA) that belongs in Season 0
        beyond = sorted({e for i in items if i.get("role") == "episode" for e in i["episodes"] if e not in tmdb_eps})
        if beyond:
            warnings.append(f"TMDB's season {season} has {len(tmdb_eps)} episodes, so "
                            + ", ".join(f"e{e:02d}" for e in beyond) + (" has no TMDB title. It may be a special"
                            if len(beyond) == 1 else " have no TMDB titles. They may be specials")
                            + " (Season 0) or the episodes may be numbered wrong: check before filing.")

    ep_files = {i["source"] for i in items}
    n = 0
    for t in sorted(titles, key=lambda t: t["title_id"]):
        if t["output_file"] in ep_files:
            continue
        if t["output_file"] in notes:
            items.append({"source": t["output_file"], "duration": t.get("duration"),
                          "duration_seconds": t["duration_seconds"], "role": "play_all",
                          "dest_dir": season_dir, "name": "", "action": "skip",
                          "note": notes[t["output_file"]]})
            continue
        item = extra_item(t, n + 1, season_dir, cfg, disc)
        if t["output_file"] in odd:
            item["category"] = "Featurettes"
            item["note"] = odd[t["output_file"]]
        n += item["action"] != "skip"
        items.append(item)

    number_repeats(items)
    if not episode_titles:
        warnings.append("No episode-length titles found. This may be a bonus disc.")
    if any(i.get("needs_split") for i in items):
        warnings.append("Contains a long video holding several episodes. Check where each episode starts "
                        "(under that row) before filing; it is cut into separate files while filing.")

    return {
        "kind": "tv", "title": title, "year": year, "tmdb_id": tid, "show_key": show_key,
        "season": season, "format": fmt_folder, "library_dir": show_dir, "items": items,
        "match_source": source,
        "tmdb_candidates": [{"id": c["id"], "title": c.get("name"), "year": year_of(c.get("first_air_date"))}
                            for c in candidates[:6]],
    }


# What people skip, learned from real filings: menus, warnings and logos; clips too short to be
# anything that nobody could name; and "Play All" titles whose pieces are kept anyway.
CLUTTER = re.compile(r"\b(menu|copyright|fbi|piracy|warning|(disc|bonus features?) credits|easter egg|digital copy|"
                     r"sneak peeks?|previews|promo|disneyparks(\.com)?|logo|screen ?saver)\b", re.I)
# Names Shelfrip made up itself: "Extra 03 (4m10s)", and the guesses given to skipped titles
# ("Probably Play All (12m30s)"). They're never sent to the shared database as real names.
PLACEHOLDER = re.compile(r"^(?:(?:Extra \d+|Unused clip) \(|Probably )", re.I)
PLAY_ALL = re.compile(r"play all|\((all|play all)\)|\s-\s+all\b", re.I)


def _sums_others(it: dict, extras: list[dict]) -> bool:
    """A run of 3+ neighbouring extras adds up to this one's length: it plays them all."""
    d = int(it.get("duration_seconds") or 0)
    lens = [int(o.get("duration_seconds") or 0) for o in extras if o is not it]
    slack = 2  # seconds
    for i in range(len(lens)):
        total = 0
        for j in range(i, len(lens)):
            total += lens[j]
            if total > d + slack:
                break
            if j > i + 1 and abs(total - d) <= slack:
                return True
    return False


OWN_TRAILER = re.compile(r"\b(trailers?|teasers?|tv spots?|spots?|promos?)\b", re.I)
TITLE_STOP = {"the", "and", "movie", "film", "season", "part", "with", "from", "edition", "collection"}


def _title_words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", re.sub(r"[-']", "", title.lower())) if len(w) >= 4 and w not in TITLE_STOP}


def _same_length_run(it, extras) -> bool:
    """3 or more unnamed clips of the same length (within a second), 30 s to 3 min: a reel of trailers."""
    d = int(it.get("duration_seconds") or 0)
    if not 30 <= d <= 180:
        return False
    same = [o for o in extras if PLACEHOLDER.match(str(o.get("name") or "")) and abs(int(o.get("duration_seconds") or 0) - d) <= 1]
    return len(same) >= 3


def skip_clutter(items: list[dict], title: str = "") -> None:
    """Set extras that look like menus, warnings, promos or ads for other films to Skip (with a
    note saying why), so only real special features get filed."""
    extras = [it for it in items if it.get("role") == "extra" and it.get("action") == "move"]
    own = _title_words(title)
    for it in extras:
        name, d = str(it.get("name") or ""), int(it.get("duration_seconds") or 0)
        why, guess = "", ""
        if CLUTTER.search(name):
            why = "looks like a menu, warning or promo"
        elif PLACEHOLDER.match(name) and d < 45:
            why, guess = "short, and nothing could name it", "Probably a Logo, Warning or Menu"
        elif PLACEHOLDER.match(name) and _sums_others(it, extras):
            why, guess = "about as long as the other extras together: probably a Play All", "Probably Play All"
        elif PLACEHOLDER.match(name) and _same_length_run(it, extras):
            why, guess = ("one of several unnamed clips of the same length: probably trailers for other titles",
                          "Probably a Trailer")
        elif (it.get("category") == "Trailers" and own and not OWN_TRAILER.search(name)
              and not PLACEHOLDER.match(name) and not (_title_words(name) & own)):
            why = "looks like a trailer for another title"
        elif PLAY_ALL.search(name):
            parts = sum(int(o.get("duration_seconds") or 0) for o in extras
                        if o is not it and o.get("action") == "move" and not PLAY_ALL.search(str(o.get("name") or ""))
                        and (o.get("category") or "") == (it.get("category") or "") and (o.get("duration_seconds") or 0) < d)
            if parts >= 0.7 * d:
                why = "its pieces are kept separately"
        if why:
            it["action"] = "skip"
            it["note"] = "; ".join(x for x in (f"skipped: {why}. Set Keep to add it anyway", it.get("note")) if x)
            if guess and re.match(r"Extra \d+ \(", name):
                it["name"] = f"{guess} ({mmss(d)})"


def skip_extra_play_alls(items: list[dict], titles: list[dict]) -> None:
    """A Blu-ray "Play All" of extras (GoT S2 D4's Character Profiles, Deleted Scenes, Histories &
    Lore) plays clips that are also titles of their own. When every one of its clips is in an extra
    that's kept, it's set to Skip: nothing is lost, and the extras are filed one by one."""
    import dupes
    by_src = {it.get("source"): it for it in items}
    clips_of = {}
    for t in titles:
        it = by_src.get(t.get("output_file"))
        c = dupes._clips(t)
        if it is not None and c:
            clips_of[t["output_file"]] = (c, t)
    for src, (clips, t) in clips_of.items():
        it = by_src[src]
        if it.get("role") not in ("extra", "play_all") or it.get("action") != "move" or len(set(clips)) < 2:
            continue
        mine = set(clips)
        pieces = [by_src[s2] for s2, (c2, _t2) in clips_of.items() if s2 != src and set(c2) < mine
                  and by_src[s2].get("role") == "extra" and by_src[s2].get("action") == "move"]
        covered = {c for o in pieces for c in clips_of[o["source"]][0]}
        if len(pieces) < 2 or covered != mine:
            continue
        total = sum(clips_of[o["source"]][1].get("duration_seconds", 0) for o in pieces)
        d = t.get("duration_seconds", 0)
        if total < 0.9 * d - 5:  # the pieces must add up to it (they may overlap a little, never fall short)
            continue
        it["action"] = "skip"
        it["note"] = f"a Play All of {len(pieces)} extras that are kept as titles of their own"
        if PLACEHOLDER.match(str(it.get("name") or "")):
            it["name"] = f"Probably Play All ({mmss(d)})"


def skip_scenes(plan: dict, titles: list[dict]) -> None:
    """Movie discs that also list every scene as its own title: set those unnamed scene titles to Skip.
    Everything in them is in the feature being filed. Same rules as dupes.scene_pieces (used before ripping)."""
    if plan.get("kind") != "movie":
        return
    import dupes
    by_file = {t.get("output_file"): t for t in titles}
    feats, trusted = [], set()
    for it in plan["items"]:
        t = by_file.get(it.get("source"))
        if t is None or it.get("action") == "skip" or t.get("duration_seconds", 0) < dupes.FEATURE_MIN_SECONDS:
            continue
        feats.append(t)
        if it.get("role") in ("main", "edition"):
            trusted.add(t["title_id"])
    if not feats:
        return
    open_extras = {it["source"]: it for it in plan["items"] if it.get("role") == "extra" and it.get("action") == "move"
                   and PLACEHOLDER.match(str(it.get("name") or ""))}
    # titles you'd keep under a real name are never scenes (and end a run of DVD scenes)
    kept = {it["source"] for it in plan["items"] if it.get("action") != "skip" and it["source"] not in open_extras}
    named = {t["title_id"] for t in titles if t.get("output_file") in kept}
    pieces = dupes.scene_pieces(titles, feats, trusted, keep=named - {f["title_id"] for f in feats})
    names = {t["title_id"]: next((it.get("name") for it in plan["items"] if it.get("source") == t["output_file"]), "")
             for t in feats}
    for tid, (fid, _why) in pieces.items():
        it = open_extras.get(next((t["output_file"] for t in titles if t["title_id"] == tid), None))
        if it is None:
            continue
        it["action"] = "skip"
        if re.match(r"Extra \d+ \(", str(it.get("name") or "")):
            it["name"] = f"Probably a Scene From the Movie ({mmss(int(it.get('duration_seconds') or 0))})"
        it["note"] = "; ".join(x for x in (f"skipped: a scene from {names.get(fid) or f'title {fid}'}, which has all of it. "
                                           "Set Keep to add it anyway", it.get("note")) if x)


def plan_folder(folder: Path, rip_root: Path, tmdb: TMDB | None, lib: dict, cfg: dict,
                override: dict | None = None) -> dict | None:
    """override (from the review page): {"kind": "movie"|"tv", "tmdb_id": "123", "season": 2}. A disc that
    isn't on TMDB is named as typed: {"kind": "tv", "title": "Old Cartoons", "year": "1950", "season": 1}."""
    info_path = folder / "disc_info.json"
    if not info_path.exists():
        return None
    disc = json.loads(info_path.read_text(encoding="utf-8"))
    titles = ripped_titles(folder, disc)
    if not titles:
        return None
    mark_duplicates(titles)
    label = disc.get("disc_label") or folder.name.split("__")[0]
    label_info = parse_label(label)
    lib_show = library_show_match(lib, label_info["query"])
    warnings: list[str] = []
    override = override or {}
    if override.get("tmdb_id"):
        label_info["force_id"] = str(override["tmdb_id"])
    if override.get("season"):
        label_info["season"] = int(override["season"])
    if override.get("kind") in ("movie", "tv") and str(override.get("title") or "").strip() and not override.get("tmdb_id"):
        # named by hand (not on TMDB): use that name, look nothing up, and file in its own folder
        # (or the library's folder of that name, so the next disc of the set goes with it)
        label_info["query"] = re.sub(r"\s+", " ", str(override["title"])).strip()
        label_info["manual"] = {"year": re.sub(r"\D", "", str(override.get("year") or ""))[:4]}
        lib_show = library_show_match(lib, label_info["query"]) if override["kind"] == "tv" else None
        if lib_show and lib_show["norm"] != norm(label_info["query"]):
            lib_show = None  # 'Old Cartoons Vol 2' is its own show, not 'Old Cartoons'

    # recognise the disc before guessing: TheDiscDB, then labels you've filed before
    known, known_source = None, ""
    if not override.get("kind") and not override.get("tmdb_id"):
        import discdb
        try:
            import catalog
            known = catalog.lookup(disc, titles)
        except Exception as exc:
            print(f"    (disc catalog lookup failed: {exc})")
        if not known:
            try:
                import community
                known = community.lookup(disc, titles, cfg)
            except Exception as exc:
                print(f"    (Shelfrip disc database lookup failed: {exc})")
        if not known and cfg.get("use_thediscdb", True):
            known = discdb.lookup(disc, titles)
        if known and known["tmdb_id"]:
            known_source = known["source"]
            label_info["force_id"] = known["tmdb_id"]
            override = {"kind": known["kind"]}
            seasons = discdb.tdb_seasons(known)
            if known["kind"] == "tv" and seasons and label_info["season"] is None:
                label_info["season"] = min(seasons)
        else:
            known = None
            prev = discdb.learned(label)
            part_before = None
            if not prev:
                prev = part_before = discdb.learned_previous_part(label)
            if prev and prev.get("tmdb_id"):
                label_info["force_id"] = str(prev["tmdb_id"])
                override = {"kind": prev.get("kind") or "movie"}
                if prev.get("season") is not None and label_info["season"] is None:
                    label_info["season"] = int(prev["season"])
                if prev.get("last_episode"):
                    label_info["continue_from"] = int(prev["last_episode"])
                known_source = (f"{'the previous part of this set' if part_before else 'an earlier disc with the same label'}"
                                f" ({prev.get('title')}"
                                f"{' ' + str(prev['year']) if prev.get('year') else ''})")
                if prev.get("kind") == "tv":
                    lib_show = None  # use the remembered show, not a fuzzy library match

    is_tv = override["kind"] == "tv" if override.get("kind") else looks_like_tv(titles, label_info, lib_show)
    if is_tv and not override.get("kind") and label_info["season"] is None and not label_info.get("episodes") and not lib_show:
        evidence = episode_evidence(titles)
        if evidence:
            warnings.append(evidence + ". This is a guess: check the show, season and episode order before filing.")
    if is_tv:
        plan = plan_tv(folder, rip_root, disc, titles, label_info, tmdb, lib, lib_show, cfg, warnings)
    else:
        plan = plan_movie(folder, disc, titles, label_info, tmdb, lib, cfg, warnings)
    plan.update({
        "status": "proposed", "disc_label": label, "disc_folder": str(folder),
        "disc_id": disc.get("disc_id") or "",
        "planner_version": PLANNER_VERSION,
        "warnings": warnings, "search_query": label_info["query"],
    })
    plan.update(disc_number_info(plan))
    if known and known.get("disc_name"):
        number = database_disc_number(known["disc_name"])
        if number.get("disc_number") is not None:
            plan.update(number)
    if known_source:
        plan["match_source"] = known_source + (f"; {plan['match_source']}" if plan.get("match_source") else "")
    if known:
        apply_discdb(plan, known, tmdb)
        if known.get("community"):  # remembered, so a correction can be reported back
            plan["community_answer"] = {"kind": known["kind"], "tmdb_id": known["tmdb_id"], "season": known.get("season"),
                                        "title": known.get("title"),
                                        "sources": sorted(known.get("pairs") or {})}  # titles the database knew
        if known.get("community") and not known.get("confirmed"):
            plan["warnings"].append("Only one person has shared this disc with the Shelfrip disc database so far: "
                            "check the names before filing.")
    if plan["kind"] == "tv" and not disc.get("scan_only"):
        attach_splits(plan, folder, tmdb, cfg)
    try:
        if not disc.get("scan_only"):
            mark_library_copies(plan, lib, cfg)
    except Exception as exc:
        print(f"    (couldn't check the library for copies: {exc})")
    if tmdb and cfg.get("name_extras", True):
        try:
            import extras
            extras.name_extras(plan, disc, warnings, use_dvdcompare=bool(cfg.get("use_dvdcompare")))
        except Exception as exc:
            print(f"    (couldn't look up extras names: {exc})")
    for it in plan["items"]:
        if it.get("role") == "extra" and it.get("name") and not PLACEHOLDER.match(it["name"]):
            it["name"] = capital_case(it["name"])
    name_copies(plan["items"])  # Shelfrip's own "Probably a Copy (…, t03)" stays as written
    if cfg.get("skip_clutter", True):
        skip_clutter(plan["items"], plan.get("title") or "")
        try:
            skip_extra_play_alls(plan["items"], titles)
        except Exception as exc:
            print(f"    (couldn't check for Play Alls of extras: {exc})")
        try:
            skip_scenes(plan, titles)
        except Exception as exc:
            print(f"    (couldn't check for scene-by-scene titles: {exc})")
    try:
        attach_audio(plan, folder, disc)
    except Exception as exc:
        print(f"    (couldn't read the audio tracks: {exc})")
    if disc.get("skipped_duplicates"):
        n = disc["skipped_duplicates"]
        plan["warnings"].append(f"{n} duplicate cop{'y' if n == 1 else 'ies'} (the same video and tracks as another title, or a "
                                f"decoy of the feature) {'was' if n == 1 else 'were'} "
                                "left out before ripping (Settings, Ripping: Rip each movie or episode only once). "
                                "Use Rip again with that setting off if something is missing.")
    if disc.get("skipped_scenes"):
        n = disc["skipped_scenes"]
        plan["warnings"].append(f"{n} scene-by-scene title{'' if n == 1 else 's'} (the movie cut into separate scenes) "
                                f"{'was' if n == 1 else 'were'} left out before ripping, as the main feature has all of "
                                "it (Settings, Ripping: Rip each movie or episode only once).")
    if disc.get("skipped_play_alls"):
        n = disc["skipped_play_alls"]
        plan["warnings"].append(f"{n} 'Play All' title{'' if n == 1 else 's'} (every episode in one video) "
                                f"{'was' if n == 1 else 'were'} left out before ripping, as the episodes are ripped on their own "
                                "(Settings, Ripping: Rip each movie or episode only once).")
    if disc.get("read_errors") or disc.get("titles_failed"):
        bits = [f"{disc['read_errors']} read error(s)" if disc.get("read_errors") else "",
                f"{disc['titles_failed']} title(s) failed" if disc.get("titles_failed") else ""]
        plan["warnings"].append("The disc had " + " and ".join(b for b in bits if b) +
                                " (scratched or dirty?). Play the files to check them before filing.")
    if disc.get("scan_only"):
        import contribute
        contribute.prepare(plan, disc, lib, cfg, tmdb)
    if plan.get("community_answer"):
        import community
        community.note_shown(plan, disc)  # so filing it unchanged counts as half a vote
    if not override.get("kind") and not override.get("tmdb_id"):
        try:
            import community
            community.note_proposed(plan, disc)  # what you change in review is told apart when filing
        except Exception as exc:
            applog.warn("identify.plan_folder", "could not note the proposed match for the shared disc database",
                        folder=folder, error=exc)
    return plan


def split_names(plan: dict, season: int, eps: list[int], tmdb: TMDB | None) -> list[str]:
    """Plex names for episodes `eps` of `season`, names from TMDB."""
    if plan.get("metadata_provider") in ("anidb", "tvdb"):
        import metadata_plan
        return metadata_plan.episode_names(plan, season, eps)
    prefix = fs_safe(f"{plan['title']} ({plan['year']})" if plan.get("year") else plan["title"])
    names = {}
    if tmdb and plan.get("tmdb_id"):
        names = {x["episode_number"]: x.get("name") or "" for x in
                 tmdb.season(int(plan["tmdb_id"]), season).get("episodes", [])}
    out = []
    for e in eps:
        t = fs_safe(names.get(e, ""))
        out.append(f"{prefix} - s{season:02d}e{e:02d}" + (f" - {t}" if t else ""))
    return out


def _shift_later_episodes(plan: dict, after: dict, season: int, from_ep: int, delta: int) -> None:
    """Renumber episodes that come after `after` when its episode count changed."""
    seen = False
    for it in plan["items"]:
        if it is after:
            seen = True
            continue
        if not seen or it.get("role") != "episode" or (it.get("season") or 0) != season:
            continue
        eps = it.get("episodes") or [it.get("episode")]
        if not eps or not eps[0] or eps[0] < from_ep:
            continue
        new = [e + delta for e in eps]
        it["episodes"], it["episode"] = new, new[0]
        code = f"s{season:02d}e{new[0]:02d}" + (f"-e{new[-1]:02d}" if len(new) > 1 else "")
        it["name"] = re.sub(r"s\d+e\d+(?:-e\d+)?", code, it.get("name") or "", count=1, flags=re.I)


def attach_splits(plan: dict, folder: Path, tmdb: TMDB | None, cfg: dict) -> None:
    """For each video holding several episodes, read its chapters and propose the cuts."""
    import split
    try:
        segs = {t.get("output_file"): t.get("segments") or "" for t in
                json.loads((folder / "disc_info.json").read_text(encoding="utf-8")).get("titles", [])}
    except Exception:
        segs = {}
    for it in plan["items"]:
        eps = it.get("episodes") or []
        if not it.get("needs_split") or len(eps) < 2:
            continue
        if not split.available(cfg):
            it["note"] = "; ".join(x for x in (it.get("note"), "install MKVToolNix to split this into episodes "
                                   "(or set mkvtoolnix_dir in config.json)") if x)
            continue
        try:
            chapters, total = split.read_chapters(folder / it["source"], cfg)
        except Exception as exc:
            it["note"] = "; ".join(x for x in (it.get("note"), f"couldn't read its chapters ({exc})") if x)
            continue
        if not total:
            total = float(it.get("duration_seconds") or 0)
        if len(chapters) < len(eps):
            it["note"] = "; ".join(x for x in (it.get("note"), f"only {len(chapters)} chapter(s), so it can't be "
                                   f"split by chapter. Set it to Skip, or change the Type") if x)
            continue
        # DVDs often store each episode as its own run of chapters: MakeMKV's segment map shows it
        sp = split.propose_from_segments(chapters, total, segs.get(it["source"], ""))
        if sp and len(sp["starts"]) != len(eps):
            season, old = it.get("season") or 0, len(eps)
            eps = list(range(eps[0], eps[0] + len(sp["starts"])))
            _shift_later_episodes(plan, it, season, eps[0] + old, len(eps) - old)
            it["episodes"], it["episode"] = eps, eps[0]
            it["name"] = re.sub(r"s\d+e\d+(?:-e\d+)?", f"s{season:02d}e{eps[0]:02d}-e{eps[-1]:02d}",
                                it.get("name") or "", count=1, flags=re.I)
        layout = bool(sp)
        if not sp:
            sp = split.propose(chapters, total, len(eps))
        sp["names"] = split_names(plan, it.get("season") or 0, eps, tmdb)
        it["split"] = sp
        how = {"high": "the cuts look even", "medium": "check the cuts", "low": "check the cuts carefully"}
        it["note"] = (f"{len(eps)} episodes in one video, split where the disc itself divides them"
                      if layout else f"{len(eps)} episodes in one video, split by chapter ({how[sp['confidence']]})")
        if tmdb and plan.get("tmdb_id") and not any(" - " in n.split(f"e{e:02d}", 1)[-1] for n, e in zip(sp["names"], eps)):
            it["note"] += f"; TMDB has no names for s{(it.get('season') or 0):02d}e{eps[0]:02d}-e{eps[-1]:02d}, so check the season"


def attach_audio(plan: dict, folder: Path, disc: dict) -> None:
    """List each kept feature's audio tracks and spot commentary tracks, so they can be named.

    Sure: the disc marks the track as director's comments, or its name says commentary.
    Guessed: when DVDCompare lists commentaries, extra stereo tracks in the film's language
    after the main surround track. Track-retention preferences are applied before this step."""
    by_file = {t.get("output_file"): t for t in disc.get("titles", [])}
    if any(t.get("streams") and not any("desc" in s for s in t["streams"]) for t in by_file.values()):
        try:  # older rips: re-read MakeMKV's scan for the track details
            import rip_all
            fresh = rip_all.parse_disc_info((folder / "makemkv_info.txt").read_text(encoding="utf-8", errors="replace"))
            by_id = {t["title_id"]: t for t in fresh["titles"]}
            for t in by_file.values():
                if t.get("title_id") in by_id:
                    t["streams"] = by_id[t["title_id"]].get("streams", [])
        except FileNotFoundError:
            pass  # Imported folders have no MakeMKV scan to re-read, which is normal.
        except Exception as exc:
            applog.warn("identify.attach_audio", "could not re-read MakeMKV's scan for track details",
                        folder=folder, error=exc)
    names = list(plan.get("commentaries") or [])
    for it in plan["items"]:
        shared = it.pop("shared_audio", None) or []  # from the Shelfrip disc database (apply_discdb)
        if it.get("role") not in ("main", "edition", "episode"):
            continue
        source = by_file.get(it["source"]) or {}
        streams = [s for s in source.get("retained_streams", source.get("streams", [])) if s.get("type") == "Audio"]
        if not streams:
            continue
        audio = []
        for k, st in enumerate(streams, 1):
            label = st.get("desc") or " ".join(x for x in (st.get("lang_name"), st.get("name")) if x) or f"Track {k}"
            flags = int(st.get("flags") or 0)
            sure = bool(flags & 3) or "comment" in f"{st.get('name', '')} {st.get('desc', '')}".lower()
            audio.append({"i": k, "desc": label, "lang": st.get("lang3") or "", "channels": st.get("channels") or 0,
                          "derived": bool(flags & 2048), "commentary": sure, "guessed": False, "name": ""})
        want = len(names) if it.get("role") in ("main", "edition") else 0
        have = sum(a["commentary"] for a in audio)
        first = audio[0]
        if want > have and first["channels"] > 2:
            for a in audio[1:]:
                if have >= want:
                    break
                if (not a["commentary"] and not a["derived"] and a["lang"] == first["lang"]
                        and 0 < a["channels"] <= 2):
                    a.update(commentary=True, guessed=True)
                    have += 1
        same_layout = len(shared) == len(audio) and all(
            str(x.get("lang") or "") == a["lang"] and int(x.get("ch") or 0) == a["channels"] for x, a in zip(shared, audio))
        n = 0
        for a in audio:
            if a["commentary"]:
                a["name"] = names[n] if n < len(names) else ("Commentary" if have == 1 else f"Commentary {n + 1}")
                n += 1
        from_db = False
        if same_layout:  # the same tracks as people who filed this disc: go with what they said
            for x, a in zip(shared, audio):
                if x.get("commentary") and x.get("name"):
                    a.update(commentary=True, guessed=False, name=str(x["name"]))
                    from_db = True
                elif not x.get("commentary") and a["guessed"]:
                    a.update(commentary=False, guessed=False, name="")
            n = sum(a["commentary"] for a in audio)
        it["audio"] = audio
        if n:
            g = any(a["guessed"] for a in audio)
            note = f"{n} commentary track(s) will be named" + (" (guessed from DVDCompare: check under Audio)" if g else
                                                               " (names from the Shelfrip disc database)" if from_db else "")
            it["note"] = "; ".join(x for x in (it.get("note"), note) if x)


def apply_discdb(plan: dict, known: dict, tmdb: TMDB | None) -> None:
    """Use per-title info from TheDiscDB or your own catalog: which title is the movie,
    episode numbers, extras' names (and, from your catalog, what you skipped last time)."""
    import extras
    pairs = known["pairs"]
    local = bool(known.get("local"))
    src = "your catalog" if local else known.get("src_name") or "TheDiscDB"
    plan["discdb_matched"] = True
    typ = lambda it: (pairs.get(it["source"], {}).get("itemType") or "").lower().replace(" ", "")

    if plan["kind"] == "movie":
        # TheDiscDB may know the main feature better than "longest title" (e.g. 3D vs 2D)
        main = next((it for it in plan["items"] if it["role"] == "main"), None)
        real = next((it for it in plan["items"] if typ(it) == "mainmovie" and it["role"] != "main"), None)
        if main and real and typ(main) != "mainmovie":
            for k in ("role", "name", "note", "action"):
                main[k], real[k] = real[k], main[k]
            real.pop("category", None)
            real["note"] = f"main feature (per {src})"
            if main["role"] == "extra":
                main["category"] = "Other"

    prefix = fs_safe(f"{plan['title']} ({plan['year']})" if plan.get("year") else plan["title"])
    ep_names: dict[int, dict] = {}
    for it in plan["items"]:
        r = pairs.get(it["source"])
        if not r:
            continue
        if known.get("community"):
            if r.get("confidence") is not None:
                it["shared_confidence"] = int(r["confidence"])  # shown on the review page
            if isinstance(r.get("tracks"), dict):
                it["shared_audio"] = r["tracks"].get("audio") or []  # commentary names, used by attach_audio
        t = typ(it)
        desc = (r.get("description") or "").strip()
        if plan["kind"] == "tv" and t == "episode" and str(r.get("season")).isdigit() and str(r.get("episode")).isdigit():
            s, e = int(r["season"]), int(r["episode"])
            if s not in ep_names:
                ep_names[s] = {}
                if tmdb and plan.get("tmdb_id"):
                    ep_names[s] = {x["episode_number"]: x for x in
                                   tmdb.season(int(plan["tmdb_id"]), s).get("episodes", [])}
            # TMDB stays the source for episode names; the database only says which title is which
            ep_title = fs_safe(ep_names[s].get(e, {}).get("name", ""))
            note = f"numbered by {src}"
            if ep_names[s] and e not in ep_names[s]:
                note += f"; TMDB has no s{s:02d}e{e:02d}, so check the number" + (f" ({src} calls it \"{desc}\")" if desc else "")
            last = int(r["episode_last"]) if str(r.get("episode_last") or "").isdigit() else e
            eps = list(range(e, max(e, last) + 1))
            if len(eps) > 1:  # one title holding two episodes, e.g. a double-length pilot
                ep_title = fs_safe(ep_names[s].get(e, {}).get("name", "")) if ep_names[s] else ep_title
            it.update(role="episode", season=s, episode=e, episodes=eps, needs_split=False,
                      dest_dir=plan["library_dir"] + ("\\Specials" if s == 0 else f"\\Season {s}"),
                      name=f"{prefix} - s{s:02d}e{e:02d}" + (f"-e{eps[-1]:02d}" if len(eps) > 1 else "")
                           + (f" - {ep_title}" if ep_title else ""),
                      action="move", note=note, db_numbered=True)
            it.pop("category", None)
        elif it["role"] in ("extra", "play_all") and desc and t not in ("", "mainmovie", "episode"):
            dup = it.get("note", "").startswith("same length as")
            it.update(role="extra", name=desc,
                      category=r.get("category") or extras.THEDISCDB_TYPES.get(t) or extras.guess_category(desc),
                      action="skip" if dup else "move", note=f"named by {src}")
        elif (local or known.get("community")) and r.get("kept") is False and it["role"] in ("extra", "play_all", "edition"):
            it.update(action="skip", note="you skipped this title last time (your catalog)" if local
                      else f"skipped by people who filed this disc ({src})")
            if desc and it["role"] in ("extra", "play_all"):  # what it was called, so you know what's skipped
                it.update(role="extra", name=desc, category=r.get("category") or extras.guess_category(desc))
    numbered = [i for i in plan["items"] if i.get("db_numbered")]
    seen_eps: set = set()
    for i in numbered:
        key = (i["season"], i["episode"])
        if key in seen_eps:
            i.update(action="skip", name=f"Probably a Copy of s{key[0]:02d}e{key[1]:02d}",
                     note=f"another copy of s{key[0]:02d}e{key[1]:02d} (per {src})")
        seen_eps.add(key)
    for i in plan["items"]:
        odd = i["role"] == "extra" and "doesn't fit an episode" in (i.get("note") or "")
        twin = next((n for n in numbered if abs(i["duration_seconds"] - n["duration_seconds"]) <= 1), None) \
            if (i["role"] == "episode" or odd) and not i.get("db_numbered") else None
        if twin:
            # named after the episode it copies, not the next episode number it was given before
            i.update(action="skip", name=f"Probably a Copy of s{twin['season']:02d}e{twin['episode']:02d}",
                     note=f"same length as an episode {src} identified: probably a copy")
            i.pop("category", None)
    if plan["kind"] == "tv" and numbered:
        plan["warnings"] = [w for w in plan["warnings"]
                            if "Assumed Season 1" not in w and not w.startswith("No episode-length titles")]


def main() -> None:
    ap = argparse.ArgumentParser(description="Propose Plex names for ripped discs.")
    ap.add_argument("folders", nargs="*", help="specific disc folders (default: all new ones)")
    ap.add_argument("--redo", action="store_true", help="re-plan folders that already have plan.json")
    args = ap.parse_args()

    cfg = load_config()
    rip_root = Path(cfg["output_root"])
    tmdb = tmdb_for(cfg)
    if not tmdb:
        print("! No TMDB key in config.json and the shared key is off. Titles will come from disc labels only.")
    print(f"Reading Plex library at {cfg['plex_library_root']} ...")
    lib = index_library(Path(cfg["plex_library_root"]), cfg)
    print(f"  {len(lib['movies'])} movies, {len(lib['shows'])} shows")

    folders = [Path(f) for f in args.folders] or sorted(
        (p for p in rip_root.iterdir() if p.is_dir()), key=lambda p: p.name)
    done = 0
    for folder in folders:
        plan_path = folder / "plan.json"
        if plan_path.exists() and not args.redo:
            continue
        if plan_path.exists():
            old = json.loads(plan_path.read_text(encoding="utf-8"))
            if old.get("status") == "filed":
                continue
        try:
            plan = plan_folder(folder, rip_root, tmdb, lib, cfg)
        except Exception as exc:
            print(f"\n{folder.name}: ERROR {exc}")
            continue
        if not plan:
            continue
        plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        done += 1
        print_plan(folder, plan)
    print(f"\nPlanned {done} disc(s). Nothing has been moved yet.")


def print_plan(folder: Path, plan: dict) -> None:
    kind = "TV" if plan["kind"] == "tv" else "Movie"
    print(f"\n=== {folder.name}  ->  {kind}: {plan['title']} ({plan['year']}) "
          f"{{tmdb-{plan['tmdb_id']}}}  [{plan['format']}]")
    if plan.get("match_source"):
        print(f"    matched via {plan['match_source']}")
    for w in plan["warnings"]:
        print(f"    ! {w}")
    for it in plan["items"]:
        dest = f"{it['dest_dir']}\\" + (f"{it['category']}\\" if it.get("category") else "") + f"{it['name']}.mkv"
        flag = "SKIP" if it["action"] == "skip" else "    "
        print(f"  {flag} {it['source']:<42} {it['duration'] or '':>8}  {dest if it['action'] != 'skip' else ''}")
        if it.get("note"):
            print(f"         {'':42}           ({it['note']})")


if __name__ == "__main__":
    main()
