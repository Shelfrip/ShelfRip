"""Library locations, indexing, provider identity and existing-copy checks."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import naming
from naming import fs_safe, norm

TAG_RE = re.compile(r"^(?P<title>.+?)\s*(?:\((?P<year>\d{4})\))?\s*(?:" + naming.TAG_PATTERN + r")?\s*$")
EP_RE = re.compile(r"s(\d{1,2})e(\d{1,3})", re.I)


# What existing top-level folders are recognised as, compared without case, spaces, dashes or underscores
LIB_DIR_NAMES = {"movies": ("Movies", ("movies", "movie", "films", "film")),
                 "tv": ("TV Shows", ("tvshows", "tvshow", "tv", "shows", "tvseries", "series", "television"))}


def _squash(name: str) -> str:
    return re.sub(r"[\s_\-.]+", "", name).lower()


def _split_abs(v: str) -> tuple[str, list[str]]:
    """A path as (root, folder names). The root is "D:\\", "\\\\NAS\\Media\\" or (off Windows) "/" for a
    full path, and "" for a path inside the library."""
    v = str(v or "").strip()
    anchor, rest = "", v
    m = re.match(r"^([A-Za-z]:)(?:[\\/]|$)", v)
    u = re.match(r"^[\\/]{2}([^\\/]+)[\\/]+([^\\/]+)(?:[\\/]|$)", v)  # \\server\\share
    if m:
        anchor, rest = m.group(1) + "\\", v[m.end():]
    elif u:
        anchor, rest = f"\\\\{u.group(1)}\\{u.group(2)}\\", v[u.end():]
    elif os.name != "nt" and v.startswith("/"):
        anchor, rest = "/", v
    return anchor, [x for x in re.split(r"[\\/]+", rest) if x.strip()]


def clean_lib_dir(value: str, root: str = "") -> str:
    """A Movies/TV folder setting, tidied ("" if it isn't a usable folder).

    A name ("movies") or a path inside the library ("Video\\Films") stays relative to it, and so
    does a full path inside the library folder (what the Browse button gives), case-insensitively.
    A full path anywhere else ("D:\\Movies", "\\\\NAS\\TV") is kept as a full path."""
    anchor, parts = _split_abs(value)
    if (not anchor and not parts) or any(x.strip() in (".", "..") for x in parts):
        return ""
    if not anchor:
        return "\\".join(parts)
    ra, rparts = _split_abs(root)
    if ra and ra.lower() == anchor.lower() and [x.lower() for x in parts[:len(rparts)]] == [x.lower() for x in rparts] \
            and len(parts) > len(rparts):
        return "\\".join(parts[len(rparts):])  # inside the library: keep it relative
    full = anchor + ("/" if anchor == "/" else "\\").join(parts)
    return full.rstrip("\\") if anchor.startswith("\\\\") else full


def is_full_path(p: str) -> bool:
    return bool(_split_abs(p)[0])


def lib_path(root: Path, rel: str) -> Path:
    """A library path from a plan ("Movies\\Title (Year)", or a full path for folders kept elsewhere),
    with each folder name made safe for Windows."""
    anchor, parts = _split_abs(rel)
    parts = [fs_safe(x) for x in parts]
    return Path(anchor).joinpath(*parts) if anchor else Path(root).joinpath(*parts)


def library_dirs(cfg: dict, root: Path | None = None) -> dict:
    """{"movies": ..., "tv": ...}: the Movies and TV Shows folders, as paths inside the library
    (or full paths, for folders kept somewhere else).

    A folder chosen in Settings wins. Otherwise an existing folder is used whatever its case or spacing
    ("movies", "TVShows", "TV_Shows"), so files land next to what's already there, and a new library
    gets "Movies" and "TV Shows"."""
    lib = str(cfg.get("plex_library_root") or "").strip()
    if root is None and lib:
        root = Path(lib)
    try:  # an unchosen or unreachable library has no folders yet
        existing = [d.name for d in root.iterdir() if d.is_dir()] if root is not None and root.is_dir() else []
    except OSError:
        existing = []
    out = {}
    for kind, key in (("movies", "movies_folder"), ("tv", "tv_folder")):
        default, names = LIB_DIR_NAMES[kind]
        chosen = clean_lib_dir(cfg.get(key, ""), lib)
        if chosen and is_full_path(chosen):
            out[kind] = chosen
            continue
        if chosen:
            # match the case of a folder that's already there, so "movies" typed for "Movies" still lines up
            first = chosen.split("\\")[0]
            same = next((d for d in existing if d.lower() == first.lower()), None)
            out[kind] = (same + chosen[len(first):]) if same else chosen
            continue
        found = None
        for want in names:
            found = next((d for d in sorted(existing) if _squash(d) == want), None)
            if found:
                break
        out[kind] = found or default
    return out


DISC_FORMATS = ("4k", "bluray", "dvd")


def _same_dir(a: str, b: str) -> bool:
    def key(x):
        anchor, parts = _split_abs(x)
        return (anchor.lower(), [p.lower() for p in parts])
    return bool(str(a or "").strip()) and key(a) == key(b)


def extra_libraries(cfg: dict) -> list[dict]:
    """The other libraries chosen in Settings ("Use multiple libraries"), tidied: [{"name", "path",
    "formats"}]. [] when that setting is off. Entries with no folder, or the main library's, are left out."""
    if not cfg.get("multiple_libraries"):
        return []
    main = str(cfg.get("plex_library_root") or "").strip()
    out: list[dict] = []
    for x in cfg.get("libraries") or []:
        if not isinstance(x, dict):
            continue
        path = str(x.get("path") or "").strip()
        path = path if re.fullmatch(r"[A-Za-z]:[\\/]*|[\\/]+", path) else path.rstrip("\\/")
        if not path or _same_dir(path, main) or any(_same_dir(path, o["path"]) for o in out):
            continue
        name = str(x.get("name") or "").strip() or (_split_abs(path)[1] or [path])[-1]
        out.append({"name": name, "path": path,
                    "formats": [f for f in DISC_FORMATS if f in (x.get("formats") or [])]})
    return out


def library_choices(cfg: dict) -> list[dict]:
    """The libraries a disc can be filed into, main first ({"name", "path", "formats", "main"}).
    Just the main library unless "Use multiple libraries" is on and another one is set."""
    main = str(cfg.get("plex_library_root") or "").strip()
    return [{"name": "Main library", "path": main, "formats": [], "main": True}] + extra_libraries(cfg)


def default_library(cfg: dict, fmt: str) -> str:
    """The library a disc of this format ("4k", "bluray", "dvd") goes into by default: the first
    other library set to take that format, else "" (the main library)."""
    return next((x["path"] for x in extra_libraries(cfg) if fmt in x["formats"]), "")


def known_library(cfg: dict, root: str) -> str:
    """root if it's one of the other libraries set now, else "" (the main library)."""
    return next((x["path"] for x in extra_libraries(cfg) if _same_dir(x["path"], root)), "")


def library_cfg(cfg: dict, root: str | Path | None) -> dict:
    """The settings as seen from another library: its folder in place of plex_library_root. A
    Movies/TV folder setting that's a name ("Films") is used inside it too; one kept outside the
    main library (a full path) belongs to the main library only, so the other library's own folder
    (or Movies / TV Shows) is used."""
    main = str(cfg.get("plex_library_root") or "").strip()
    if not root or _same_dir(str(root), main):
        return cfg
    out = dict(cfg, plex_library_root=str(root))
    for key in ("movies_folder", "tv_folder"):
        v = clean_lib_dir(cfg.get(key, ""), main)
        out[key] = "" if v and is_full_path(v) else v
    return out


def _under(path: str, prefix: str) -> str | None:
    """What follows prefix in path ("" if they're the same folder), comparing folder names
    without case; None if path isn't inside prefix."""
    pa, pp = _split_abs(path)
    qa, qp = _split_abs(prefix)
    if pa.lower() != qa.lower() or len(pp) < len(qp) or [x.lower() for x in pp[:len(qp)]] != [x.lower() for x in qp]:
        return None
    return "\\".join(pp[len(qp):])


def retarget_library(plan: dict, cfg: dict, root: str) -> str:
    """Point a plan at another library (root "" = the main one): its show/movie folder moves from the
    old library's Movies/TV folder to the new one's, keeping the format folder and name, and each
    item's folder follows. Returns "" or why it can't be changed."""
    if plan.get("kind") not in ("movie", "tv"):
        return "Music CDs always go into the music folder."
    if plan.get("filing") or any(it.get("filed_to") for it in plan.get("items", [])):
        return "This disc has started filing, so its library can't change now."
    main = str(cfg.get("plex_library_root") or "").strip()
    root = "" if not root or _same_dir(root, main) else root
    old = plan.get("library_root") or ""
    key = "tv" if plan["kind"] == "tv" else "movies"
    old_top = library_dirs(library_cfg(cfg, old or main), Path(old or main) if (old or main) else None)[key]
    new_top = library_dirs(library_cfg(cfg, root or main), Path(root or main) if (root or main) else None)[key]
    old_dir = str(plan.get("library_dir") or "").replace("/", "\\").rstrip("\\")
    rest = _under(old_dir, old_top)
    if rest is None and is_full_path(old_dir) and (old or main):  # a full path inside the old library
        inside = _under(old_dir, old or main)
        rest = _under(inside, old_top) if inside is not None and not is_full_path(old_top) else None
    if rest is None:  # somewhere else (an existing movie's folder): same name in the new library
        rest = (_split_abs(old_dir)[1] or [""])[-1]
    new_dir = "\\".join(x for x in (new_top, rest) if x)
    for it in plan.get("items", []):
        tail = _under(str(it.get("dest_dir") or ""), old_dir)
        it["dest_dir"] = new_dir + ("\\" + tail if tail else "") if tail is not None else new_dir
    plan["library_dir"] = new_dir
    if root:
        plan["library_root"] = root
    else:
        plan.pop("library_root", None)
    plan["warnings"] = [w for w in plan.get("warnings") or [] if not w.startswith("Extras will go into the movie's existing folder")]
    return ""


# TMDB fields that Kodi, Jellyfin, Emby, tinyMediaManager and Sonarr/Radarr write into NFO files
_NFO_TMDB_TYPES = {"tmdb", "themoviedb", "tmdbid"}
_NFO_TMDB_TAGS = {"tmdbid", "tmdb", "tmdb_id", "themoviedb"}
_NFO_OTHER_ID = {"tvdb": "TheTVDB", "tvdbid": "TheTVDB", "imdb": "IMDb", "imdbid": "IMDb",
                 "imdb_id": "IMDb", "anidb": "AniDB", "anidbid": "AniDB"}
_TMDB_URL = re.compile(r"themoviedb\.org/(?:3/)?(?:tv|movie)/(\d+)", re.I)
_TMDB_VALUE = re.compile(r"^(?:tmdb(?:id)?[-_:= ]*)?(\d{1,10})$", re.I)
_TMDB_JSON = re.compile(r'"tmdb"\s*:\s*"?(\d{1,10})"?', re.I)


def _tmdb_value(text: str | None) -> str:
    m = _TMDB_VALUE.match((text or "").strip())
    return m.group(1) if m else ""


def _nfo_tree(data: bytes):
    """The NFO's XML, also when a Kodi-style URL line or other text follows (or precedes) it."""
    import xml.etree.ElementTree as ET
    text = data.decode("utf-8-sig", errors="replace").strip()
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        pass
    m = re.search(r"<(tvshow|movie|episodedetails|musicvideo)\b", text, re.I)
    if m:
        close = text.lower().rfind(f"</{m.group(1).lower()}>")
        if close > m.start():
            try:
                return ET.fromstring(text[m.start():close + len(m.group(1)) + 3])
            except ET.ParseError:
                pass
    return None


def nfo_tmdb_lookup(path: Path) -> tuple[str, str]:
    """(TMDB ID, "") from an existing tvshow.nfo or movie.nfo, or ("", why none was found)."""
    name = path.name
    try:
        if path.stat().st_size > 1024 * 1024:
            return "", f"{name} is over 1 MB, so it wasn't read"
        data = path.read_bytes()
    except FileNotFoundError:
        return "", f"there is no {name}"
    except OSError as exc:
        return "", f"{name} couldn't be read ({exc.strerror or exc})"
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        return "", f"{name} declares a DOCTYPE or entities, so it wasn't read"
    root = _nfo_tree(data)
    others, bad = [], []
    if root is not None:
        found = []
        for el in root:  # not deeper: <actor> and <set> can hold a <tmdbid> of their own
            tag = str(el.tag).split("}")[-1].lower()
            if tag == "uniqueid":
                kind = (el.get("type") or "").strip().lower()
                if kind in _NFO_TMDB_TYPES:
                    found.append(el.text)
                elif kind in _NFO_OTHER_ID and (el.text or "").strip():
                    others.append(f"{_NFO_OTHER_ID[kind]} {el.text.strip()}")
            elif tag in _NFO_TMDB_TAGS:
                found.append(el.text)
            elif tag in _NFO_OTHER_ID and (el.text or "").strip():
                others.append(f"{_NFO_OTHER_ID[tag]} {el.text.strip()}")
            elif tag in ("episodeguide", "url"):  # Kodi: {"tmdb":"615"} or a themoviedb.org address
                blob = "".join(el.itertext())
                m = _TMDB_JSON.search(blob) or _TMDB_URL.search(blob)
                if m:
                    found.append(m.group(1))
        for v in found:
            if _tmdb_value(v):
                return _tmdb_value(v), ""
        bad = [v.strip() for v in found if v and v.strip()]
    text = data.decode("utf-8", errors="replace")
    m = _TMDB_URL.search(text)  # a URL-only NFO, or one after the XML
    if m:
        return m.group(1), ""
    if root is None:
        text = re.sub(r"<(actor|director|credits|producer|set)\b.*?</\1>", "", text, flags=re.I | re.S)
        m = (re.search(r"<uniqueid[^>]*type\s*=\s*[\"']tmdb[\"'][^>]*>\s*(\d{1,10})\s*<", text, re.I)
             or re.search(r"<tmdbid>\s*(\d{1,10})\s*<", text, re.I))
        if m:
            return m.group(1), ""
        return "", f"{name} isn't valid XML and has no TMDB ID or themoviedb.org link"
    if bad:
        return "", f"{name} has a TMDB field, but its value isn't a number ({bad[0][:40]!r})"
    if others:
        return "", f"{name} has no TMDB ID, only " + ", ".join(dict.fromkeys(others))
    return "", f"{name} has no TMDB ID (no <uniqueid type=\"tmdb\"> or <tmdbid>)"


def nfo_tmdb_id(path: Path) -> str:
    """Use an existing NFO's confirmed ID when the folder has no provider tag."""
    return nfo_tmdb_lookup(path)[0]


def reuse_library_folder(generated: str, title: str, year: str, tid: str,
                        entries: list[dict], cfg: dict, warnings: list[str]) -> str:
    """Reuse an unambiguous folder in the chosen format; never merge conflicting IDs."""
    parent = generated.rsplit("\\", 1)[0]
    fmt = parent.rsplit("\\", 1)[-1] if cfg.get("format_folders") else ""
    candidates = [e for e in entries if e.get("format_folder", "").casefold() == fmt.casefold()]
    by_id = [e for e in candidates if tid and e.get("id_src") == "tmdb" and str(e.get("id")) == str(tid)]
    by_name = [e for e in candidates if norm(e["title"]) == norm(title) and str(e.get("year", "")) == str(year)
               and not e.get("id")]
    matches = by_id or by_name
    if len(matches) == 1:
        return parent + "\\" + matches[0]["folder_name"]
    leaf = generated.rsplit("\\", 1)[-1]
    conflicts = [e for e in candidates if e["folder_name"].casefold() == leaf.casefold()]
    if conflicts and tid:
        suffix = naming.id_tag({**cfg, "provider_ids_in_names": True}, tid) or f"[tmdbid-{tid}]"
        alternate = parent + "\\" + fs_safe(f"{title} ({year})" if year else title) + " " + suffix
        warnings.append("The plain folder name is already used or ambiguous. A provider ID was kept to separate this title; check the Folder field before filing.")
        return alternate
    if len(matches) > 1:
        warnings.append("More than one existing folder matches this title. Check the Folder field before filing.")
    return generated


def index_library(root: Path, cfg: dict) -> dict:
    """The movies and shows already in the library (title, year, TMDB id, folder), used to
    spot copies you already have and to number episodes after the ones already there."""
    lib = {"movies": [], "shows": []}
    if not root.exists():
        print(f"  ! Plex library not reachable at {root}. Episode numbering will start at 1.")
        return lib
    tops = library_dirs(cfg, root)
    for kind, top, fmts in (("movies", tops["movies"], cfg["movie_format_folders"]),
                            ("shows", tops["tv"], cfg["tv_format_folders"])):
        base = lib_path(root, top)
        if not base.exists():
            continue
        fmt_names = {v.lower() for v in fmts.values()} | {"4k blu-ray", "4k blu ray", "blu-ray", "bluray", "dvd", "4k"}
        found = []  # (folder, format folder name or "")
        for d in base.iterdir():
            if not d.is_dir():
                continue
            if d.name.lower() in fmt_names:  # Movies\Blu-Ray\Title (Year)
                found += [(item, d.name) for item in d.iterdir() if item.is_dir()]
            else:                            # Movies\Title (Year)
                found.append((d, ""))
        for item, fmt_dir in found:
            m = TAG_RE.match(item.name)
            if not m:
                continue
            provider, provider_id = m.group("src") or m.group("src2") or "", m.group("id") or m.group("id2") or ""
            if not provider_id:
                provider_id = nfo_tmdb_id(item / ("tvshow.nfo" if kind == "shows" else "movie.nfo"))
                provider = "tmdb" if provider_id else ""
            lib[kind].append({
                "folder": item, "folder_name": item.name, "format_folder": fmt_dir,
                "title": m.group("title"), "year": m.group("year") or "",
                "id_src": provider, "id": provider_id,
                "norm": norm(m.group("title")),
            })
    return lib


def library_show_match(lib: dict, query: str) -> dict | None:
    """Longest library show title that the disc label starts with (e.g. 'transformers g1' -> 'Transformers')."""
    q = norm(query)
    best = None
    for s in lib["shows"]:
        n = s["norm"]
        if n and (q == n or q.startswith(n + " ")):
            if best is None or len(n) > len(best["norm"]):
                best = s
    return best


# Extras tagged in the file name, next to the film (Plex/Jellyfin/Emby): "Making Of-featurette.mkv"
EXTRA_TAGGED = re.compile(r"-(?:behindthescenes|deleted|deletedscene|featurette|interview|scene|short|trailer|other|clip|extra)\d*$", re.I)


def has_tmdb_id(entry: dict, tmdb_id: str) -> bool:
    """A numeric ID is only comparable within its provider's namespace."""
    return bool(tmdb_id) and str(entry.get("id_src") or "").lower() == "tmdb" and str(entry.get("id") or "") == str(tmdb_id)


def episodes_in_library(lib: dict, tmdb_id: str, title_norm: str, season: int) -> set[int]:
    """Episode numbers of `season` already filed for this show (matched by TMDB id, else by name)."""
    eps: set[int] = set()
    for s in lib["shows"]:
        if has_tmdb_id(s, tmdb_id) or (not tmdb_id and s["norm"] == title_norm):
            for f in s["folder"].rglob("*"):
                m = EP_RE.search(f.name)
                if m and int(m.group(1)) == season and f.suffix.lower() in (".mkv", ".mp4", ".avi", ".m4v"):
                    eps.add(int(m.group(2)))
    return eps


def episodes_claimed_by_plans(rip_root: Path, this_folder: Path, show_key: str, season: int) -> set[int]:
    """Episode numbers of `season` other discs waiting for review already use, so two discs
    of one season don't both get numbered from 1."""
    eps: set[int] = set()
    for p in rip_root.glob("*/plan.json"):
        if p.parent == this_folder:
            continue
        try:
            plan = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if plan.get("status") == "filed" or plan.get("show_key") != show_key or plan.get("scan_only"):
            continue  # a scan (contribute.py) is often of the very disc you're ripping: it claims nothing
        eps.update(plan_episode_numbers(plan, season))
    return eps


def plan_episode_numbers(plan: dict, season: int) -> set[int]:
    return {int(e) for it in plan.get("items", [])
            if it.get("role") == "episode" and it.get("action") != "skip" and it.get("season") == season
            for e in (it.get("episodes") or [it.get("episode")]) if e}


def other_show_plans(rip_root: Path, this_folder: Path, show_key: str):
    """Other waiting and filed discs of this show."""
    for p in list(rip_root.glob("*/plan.json")) + list(rip_root.glob("_Filed/*/plan.json")):
        if p.parent == this_folder:
            continue
        try:
            plan = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if plan.get("show_key") != show_key or plan.get("scan_only"):
            continue
        yield plan


def episode_lengths_from_plans(plans: list[dict]) -> list[int]:
    """Lengths of single episodes on other discs of the same show."""
    out = []
    for plan in plans:
        out += [int(it["duration_seconds"]) for it in plan.get("items", [])
                if it.get("role") == "episode" and it.get("action") != "skip"
                and not it.get("needs_split") and it.get("season") != 0 and it.get("duration_seconds")]
    return out


def quality_rank(fmt_folder: str, cfg: dict) -> int:
    """DVD 1, Blu-ray 2, 4K 3 (by the library's format folder names); 0 if unknown."""
    order = {"dvd": 1, "bluray": 2, "4k": 3}
    for maps in (cfg["movie_format_folders"], cfg["tv_format_folders"]):
        for k, name in maps.items():
            if name.lower() == (fmt_folder or "").lower():
                return order.get(k, 0)
    return 0


def file_rank(path: Path, fmt_folder: str, cfg: dict, movie: bool) -> int:
    """quality_rank by format folder; without one, guessed from the file name or, for a film, its size."""
    r = quality_rank(fmt_folder, cfg)
    if r:
        return r
    n = path.name.lower()
    if re.search(r"2160p|\b4k\b|uhd", n):
        return 3
    if re.search(r"1080p|blu-?ray|\bbd\b", n):
        return 2
    if re.search(r"480p|576p|\bdvd\b", n):
        return 1
    if movie:
        try:
            gb = path.stat().st_size / 1e9
        except OSError:
            return 0
        return 1 if gb < 12 else 2 if gb < 45 else 3
    return 0


FORMAT_OF_RANK = {1: "DVD", 2: "Blu-ray", 3: "4K"}
VIDEO_EXT = (".mkv", ".mp4", ".avi", ".m4v", ".ts", ".m2ts")


def library_folders(plan: dict, lib: dict) -> list[dict]:
    """Match confirmed IDs first; title/year cannot override conflicting provider identities."""
    if plan.get("metadata_provider") in ("anidb", "tvdb"):
        return [x for x in lib.get("shows" if plan.get("kind") == "tv" else "movies", [])
                if x.get("id_src") == plan["metadata_provider"] and x.get("id") == str(plan.get("provider_id"))]
    tid = str(plan.get("tmdb_id") or "")
    t_norm, year = norm(plan.get("title") or ""), str(plan.get("year") or "")
    return [x for x in lib.get("shows" if plan.get("kind") == "tv" else "movies", [])
            if has_tmdb_id(x, tid)
            or ((not tid or not x.get("id")) and x["norm"] == t_norm
                and (not year or not x["year"] or x["year"] == year))]


def library_copies(plan: dict, lib: dict, cfg: dict) -> dict[str, list[dict]]:
    """What the library already has of each movie / episode in this plan, in any format folder.

    Returns {item source: [{"path", "format", "rank"}]} for main features, other versions and
    episodes. Matches by TMDB id in the folder name, else by title (and year)."""
    tv = plan.get("kind") == "tv"
    # A TVDB folder ID does not prove the existing files use this plan's episode order.
    # Keep exact destination-collision checks, but never auto-skip by episode numbers alone.
    if plan.get("metadata_provider") == "tvdb":
        return {}
    folders = library_folders(plan, lib)
    out: dict[str, list[dict]] = {}
    if not folders:
        return out
    if not tv:
        have = []
        for f in folders:
            try:
                vids = [p for p in f["folder"].iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT
                        and not EXTRA_TAGGED.search(p.stem)]  # "Making Of-featurette.mkv" is an extra, not the film
            except OSError:
                continue
            for v in vids:
                rank = file_rank(v, f["format_folder"], cfg, True)
                have.append({"path": str(v), "format": f["format_folder"] or FORMAT_OF_RANK.get(rank, "unknown"),
                             "rank": rank, "name": v.stem})
        for it in plan["items"]:
            if it.get("role") == "main":
                # an edition file ({edition-...} or "- Extended") isn't the same as the main feature
                out[it["source"]] = [h for h in have if not naming.edition_of(h["name"])]
            elif it.get("role") == "edition":
                ed = naming.edition_of(it.get("name") or "").lower()
                out[it["source"]] = [h for h in have if ed and naming.edition_of(h["name"]).lower() == ed]
        return {k: v for k, v in out.items() if v}
    by_ep: dict[tuple[int, int], list[dict]] = {}
    for f in folders:
        try:
            files = [p for p in f["folder"].rglob("*") if p.suffix.lower() in VIDEO_EXT]
        except OSError:
            continue
        for v in files:
            for m in re.finditer(r"s(\d{1,2})e(\d{1,3})(?:-e(\d{1,3}))?", v.name, re.I):
                s_, a = int(m.group(1)), int(m.group(2))
                for e in range(a, int(m.group(3) or a) + 1):
                    rank = file_rank(v, f["format_folder"], cfg, False)
                    by_ep.setdefault((s_, e), []).append({"path": str(v), "ep": (s_, e), "rank": rank,
                                                          "format": f["format_folder"] or FORMAT_OF_RANK.get(rank, "unknown")})
                break
    for it in plan["items"]:
        if it.get("role") != "episode":
            continue
        eps = it.get("episodes") or [it.get("episode")]
        hits = [h for e in eps if e for h in by_ep.get((it.get("season") or 0, e), [])]
        if hits:
            out[it["source"]] = hits
    return out


def mark_library_copies(plan: dict, lib: dict, cfg: dict) -> None:
    """Skip titles the library already has in the same or better quality; note upgrades."""
    mine = quality_rank(plan.get("format") or "", cfg)
    copies = library_copies(plan, lib, cfg)
    skipped = upgrades = 0
    for it in plan["items"]:
        have = copies.get(it["source"])
        if not have:
            continue
        best = max(have, key=lambda h: h["rank"])
        sp = it.get("split") if it.get("needs_split") else None
        if sp and mine:
            # a video holding several episodes: skip just the episodes Plex already has
            eps = it.get("episodes") or []
            dup = {k for k, e in enumerate(eps) if any(
                h["rank"] >= mine and h.get("ep") == (it.get("season") or 0, e)
                for h in have)}
            if dup and len(dup) < len(eps):
                sp["skip"] = sorted(dup)
                it["note"] = "; ".join(x for x in (", ".join(f"e{eps[k]:02d}" for k in sorted(dup))
                                       + f" already in Plex ({best['format']}, same or better), so not cut out",
                                       it.get("note")) if x)
                skipped += len(dup)
                continue
        what = f"{best['format']} copy" + (f" ({Path(best['path']).name})" if len(have) == 1 else f"s ({len(have)} files)")
        if best["rank"] >= mine and mine:
            it["action"] = "skip"
            it["library_copy"] = {"format": best["format"], "better": best["rank"] > mine}
            it["note"] = "; ".join(x for x in (f"already in Plex as a {what}, "
                                   f"{'better' if best['rank'] > mine else 'same'} quality, so skipped. "
                                   f"Set Keep to add it anyway", it.get("note")) if x)
            skipped += 1
        else:
            it["library_copy"] = {"format": best["format"], "better": False, "upgrade": True}
            it["note"] = "; ".join(x for x in (f"upgrade: Plex has a {what}. Delete the old one after "
                                   f"filing if you don't want both", it.get("note")) if x)
            upgrades += 1
    main = next((it for it in plan["items"] if it.get("role") == "main"), None)
    parent = None
    if plan.get("kind") == "movie" and main and main.get("action") == "skip" and copies.get(main["source"]):
        # the movie stays as it is in Plex; send this disc's extras to that movie's folder
        parent = Path(max(copies[main["source"]], key=lambda h: h["rank"])["path"]).parent
    elif plan.get("kind") == "movie" and plan.get("bonus_disc"):
        # a bonus disc: its extras join the film already in the library (best-quality copy's folder)
        have = sorted(library_folders(plan, lib), key=lambda f: quality_rank(f.get("format_folder") or "", cfg), reverse=True)
        parent = have[0]["folder"] if have else None
    if parent is not None:
        try:
            try:
                rel = str(parent.relative_to(Path(cfg["plex_library_root"]))).replace("/", "\\")
            except ValueError:  # a Movies folder kept outside the media library
                rel = str(parent)
            plan["library_dir"] = rel
            for it in plan["items"]:
                it["dest_dir"] = rel
            if any(it.get("action") == "move" for it in plan["items"]):
                plan.setdefault("warnings", []).append(f"Extras will go into the movie's existing folder ({rel}).")
        except (ValueError, KeyError):
            pass
    if skipped:
        plan.setdefault("warnings", []).append(
            f"{skipped} title(s) are already in Plex in the same or better quality and are set to Skip.")
    if upgrades:
        plan.setdefault("warnings", []).append(
            f"{upgrades} title(s) are in Plex in lower quality. These rips are better, so they'll be added.")
