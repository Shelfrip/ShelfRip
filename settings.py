"""Settings schema, validation and persistence. Callers own locking and runtime reloads."""
from __future__ import annotations

import json
import os
from pathlib import Path
import rip_all
import re
import sys

import identify
import track_selection
import naming
import paths
import supporting
from notifications import brrr_url


JOB_DEFAULTS = {**track_selection.DEFAULTS, "choose_tracks": False, "auto_file": True, "auto_file_minutes": 15, "audio_language": "eng", "subtitle_language": "",
                "forced_subtitles": True, "retry_failed_titles": True, "stop_after_read_errors": 0, "try_dvd_modes": True, "job_total_discs": 0,
                "min_free_gb_rips": 60, "app_window": True, "tray_icon": True, "sounds": True,
                "skip_clutter": True, "skip_duplicate_features": False, "choose_titles": False,
                "offer_error_reports": True, "subtitle_check": False, "reference_subtitles": False,
                "reference_subtitles_per_disc": 10}
SECRETS = ("tmdb_api_key", "omdb_api_key", "plex_token", "opensubtitles_password", "opensubtitles_api_key",
           "fanart_api_key", "brrr_notify_url", "tvdb_api_key", "tvdb_pin_secret")
SETTINGS = [  # (key, label, kind)
    ("output_root", "Rip folder (where discs are ripped to before review)", "text"),
    ("plex_library_root", "Media library folder (holds your Movies and TV Shows folders)", "text"),
    ("movies_folder", "Movies folder (inside the media library or anywhere; empty = find it, else Movies)", "text"),
    ("tv_folder", "TV shows folder (inside the media library or anywhere; empty = find it, else TV Shows)", "text"),
    ("multiple_libraries", "Use multiple libraries (pick which library each disc is filed into)", "bool"),
    ("libraries", "Other libraries", "libraries"),
    ("music_library_root", "Music folder (empty = the music folder in the media library, else Music)", "text"),
    ("media_server", "Media server (decides how files are named)", "select"),
    ("provider_ids_in_names", "Include provider IDs in new folder and file names", "bool"),
    ("extras_style", "How special features are filed", "select"),
    ("episode_style", "How episode numbers are written in file names", "select"),
    ("handbrake_enabled", "Re-encode with HandBrake while filing (off = filed exactly as ripped)", "bool"),
    ("handbrake_cli", "HandBrakeCLI.exe (empty = find it)", "text"),
    ("handbrake_preset_file", "HandBrake presets file (empty = HandBrake's own)", "text"),
    ("handbrake_preset", "HandBrake preset name", "text"),
    ("handbrake_scope", "What HandBrake encodes", "select"),
    ("handbrake_keep_tracks", "Keep every audio and subtitle track when encoding", "bool"),
    ("format_folders", "Separate folders per format (Movies\\Blu-Ray\\..., Movies\\DVD\\...)", "bool"),
    ("use_dvdcompare", "Also look up extras names on DVDCompare (reads its web pages)", "bool"),
    ("use_community", "Look discs up in the shared Shelfrip disc database", "bool"),
    ("shared_tmdb", "With no TMDB key of my own, use Shelfrip's shared key (asks TMDB through the Shelfrip server)", "bool"),
    ("anidb_enabled", "Enable AniDB identification in Review", "bool"),
    ("anidb_client", "Registered AniDB client name", "text"),
    ("anidb_client_version", "Registered AniDB client version", "number"),
    ("tvdb_enabled", "Enable TheTVDB identification in Review", "bool"),
    ("tvdb_api_key", "TheTVDB API key", "secret"),
    ("tvdb_pin_secret", "TheTVDB subscriber PIN (when required)", "secret"),
    ("tmdb_enabled", "Enable TMDB lookups", "bool"),
    ("provider_priority_tv", "TV provider priority", "text"),
    ("provider_priority_anime", "Anime provider priority", "text"),
    ("provider_priority_movie", "Movie provider priority", "text"),
    ("share_discs", "Share what I file with the Shelfrip disc database (anonymous: disc fingerprint, title lengths and names only)", "bool"),
    ("makemkvcon_path", "MakeMKV command-line program", "text"),
    ("mkvtoolnix_dir", "MKVToolNix folder", "text"),
    ("plex_url", "Plex address (Plex only, optional: lets the app check what Plex matched)", "text"),
    ("cyanrip_path", "cyanrip for music CDs (leave empty to find automatically)", "text"),
    ("cd_offsets", "CD drive read offsets, e.g. D:6, E:667 (for AccurateRip)", "text"),
    ("music_lyrics", "Save lyrics next to music tracks (.lrc / .txt, from LRCLIB)", "bool"),
    ("min_length_seconds", "Skip titles shorter than (seconds)", "number"),
    ("skip_extras_under_seconds", "Set extras shorter than this to Skip (seconds)", "number"),
    ("skip_clutter", "Set menus, warnings, promos, trailers for other films, unnamed short clips and Play All titles to Skip", "bool"),
    ("watch_poll_seconds", "Check drives every (seconds)", "number"),
    ("eject_after_filing", "Eject each disc once you've filed (or discarded) it", "bool"),
    ("eject_when_done", "Eject each disc as soon as its rip finishes instead", "bool"),
    ("check_plex_before_rip", "Don't rip discs your library already has in the same or better quality", "bool"),
    ("notifications", "Desktop and phone notifications", "bool"),
    ("phone_notify_url", "Phone alerts: ntfy.sh topic address (optional, e.g. https://ntfy.sh/your-topic)", "text"),
    ("brrr_notify_url", "brrr webhook (optional)", "secret"),
    ("auto_rip", "Turn auto-rip on when the app opens", "bool"),
    ("auto_file", "File discs automatically when everything matched with confidence", "bool"),
    ("auto_file_minutes", "…after waiting this many minutes (so you can step in)", "number"),
    ("audio_language", "Default audio language (e.g. eng, jpn)", "text"),
    ("subtitle_language", "Turn on full subtitles in this language (empty = off)", "text"),
    ("forced_subtitles", "Show forced subtitles (foreign-dialogue lines) automatically", "bool"),
    ("retry_failed_titles", "Retry titles that hit read errors once", "bool"),
    ("stop_after_read_errors", "Stop a disc after this many read errors (0 = never)", "number"),
    ("offer_error_reports", "When something fails, offer to send an error report", "bool"),
    ("skip_duplicate_features", "Rip each movie or episode only once (no duplicate copies, scene-by-scene titles or TV Play Alls)", "bool"),
    ("choose_tracks", "Review audio/subtitle preferences before each rip", "bool"),
    ("track_filter_enabled", "Filter audio and subtitle tracks", "bool"),
    ("keep_audio_languages", "Audio languages to keep (empty = all)", "text"),
    ("keep_subtitle_languages", "Subtitle languages to keep (empty = all; none = no full subtitles)", "text"),
    ("keep_forced_tracks", "Always keep known forced subtitles in all languages", "bool"),
    ("keep_commentary_tracks", "Keep commentary audio", "bool"),
    ("keep_description_tracks", "Keep audio description", "bool"),
    ("keep_sdh_tracks", "Keep SDH subtitles", "bool"),
    ("choose_titles", "Let me choose the titles before each rip starts", "bool"),
    ("try_dvd_modes", "When a DVD won't open, try MakeMKV's CellTrim and CellFull DVD opening modes", "bool"),
    ("job_total_discs", "Discs you plan to rip, for a progress bar (0 = no goal)", "number"),
    ("min_free_gb_rips", "Don't start a rip with less than this free in the rip folder (GB)", "number"),
    ("tmdb_api_key", "TMDB key", "secret"),
    ("omdb_api_key", "OMDb key", "secret"),
    ("subtitle_check", "Check episode numbers against what is said in each episode (reads the subtitles)", "bool"),
    ("reference_subtitles", "Compare with each episode's subtitles from OpenSubtitles.com (free account)", "bool"),
    ("opensubtitles_username", "OpenSubtitles.com username", "text"),
    ("opensubtitles_password", "OpenSubtitles.com password", "secret"),
    ("opensubtitles_api_key", "OpenSubtitles API key (optional: replaces Shelfrip's)", "secret"),
    ("reference_subtitles_per_disc", "Most subtitle downloads per disc", "number"),
    ("tesseract_path", "Tesseract OCR, for reading Blu-ray and DVD subtitles", "text"),
    ("thediscdb_scan_path", "TheDiscDB scanner (optional)", "text"),
    ("plex_token", "Plex token (Plex only, optional)", "secret"),
    ("check_updates", "Tell me when a new version of Shelfrip is out", "bool"),
    ("sounds", "Play sounds (a chime when a disc is filed, a fanfare when you level up)", "bool"),
    ("app_window", "Open Shelfrip in its own window (not a browser tab)", "bool"),
    ("tray_icon", "Keep Shelfrip running by the clock when its window is closed (Quit from the icon's menu)", "bool"),
]
CHOICES = {"media_server": [{"value": k, "label": v} for k, v in naming.SERVERS.items()],
           "extras_style": [{"value": "folders", "label": "In folders: Featurettes\\Making Of.mkv"},
                            {"value": "suffix", "label": "Tagged in the name: Making Of-featurette.mkv"}],
           "handbrake_scope": [{"value": "main", "label": "Movies and episodes only"},
                               {"value": "all", "label": "Everything, special features too"}],
           "episode_style": [{"value": "lower", "label": "s01e02 (as in Plex's guide)"},
                             {"value": "upper", "label": "S01E02"}]}
SETTINGS += [(key, label, "bool") for key, label in supporting.OPTIONS.items()]
SETTINGS += [("support_language", "Metadata and artwork language (e.g. en, ja)", "text"),
             ("support_subtitle_language", "Subtitle language (e.g. eng, jpn)", "text"),
             ("fanart_api_key", "fanart.tv API key (optional, for additional artwork)", "secret")]
JOB_DEFAULTS.update({key: False for key in supporting.OPTIONS})
JOB_DEFAULTS.update(support_language="en", support_subtitle_language="")


def read_config(strict: bool = False) -> dict:
    """The saved settings as a dict ({} when there are none yet).

    With strict=True (used before saving) a settings file that exists but can't be read raises
    instead of returning {}, so a locked or half-written file never gets overwritten with only
    the one value being saved (which would wipe the TMDB key, folders and everything else).
    A file that is there but isn't valid JSON is copied to config.broken.json first.
    """
    path = identify.CONFIG_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except ValueError:
        if strict:
            try:
                import shutil
                shutil.copy2(path, path.with_name("config.broken.json"))
            except OSError as e:
                raise ValueError(f"Your settings file couldn't be read ({e}). Close anything that has it open and try again.")
            return {}  # kept a copy; start from defaults rather than refusing forever
        return {}
    except OSError as e:
        if strict:
            raise ValueError(f"Your settings file couldn't be read ({e}). Close anything that has it open and try again.")
        return {}


def clean_libraries(v, main: str) -> list[dict]:
    """The "Other libraries" list from the Settings page, checked: [{"name", "path", "formats"}].
    A row still being filled in (no folder yet) is kept so it isn't lost while you type."""
    if not isinstance(v, list):
        raise ValueError("Couldn't read that list of libraries.")
    out = []
    for x in v[:20]:
        if not isinstance(x, dict):
            continue
        path = str(x.get("path") or "").strip().strip('"')
        if path and not identify.is_full_path(path):
            raise ValueError(f"{path} isn't a full folder path. Pick the folder with Browse.")
        if path and identify._same_dir(path, main):
            raise ValueError("That's your main media library already. Pick the other library's folder.")
        out.append({"name": str(x.get("name") or "").strip()[:60], "path": path,
                    "formats": [f for f in identify.DISC_FORMATS if f in (x.get("formats") or [])]})
    return out


def save_values(values: dict) -> None:
    raw = read_config(strict=True)
    if any(k in values for k in track_selection.DEFAULTS):
        track_selection.preferences({**raw, **values})
    previous_password = raw.get("opensubtitles_password") or ""
    password_changed = False
    if values.get("setup_done"):
        raw["setup_done"] = True
    if "setup_step" in values:  # which first-time setup screen you were on, so quitting halfway resumes there
        try:
            raw["setup_step"] = max(0, min(20, int(values["setup_step"])))
        except (TypeError, ValueError):
            pass
    kinds = {k: kind for k, _, kind in SETTINGS}
    for key, v in values.items():
        kind = kinds.get(key)
        if not kind:
            continue
        if kind == "secret":
            if isinstance(v, str) and v.strip():  # empty = keep the current key
                if key == "brrr_notify_url":
                    v = brrr_url(v)
                raw[key] = v if key == "opensubtitles_password" else v.strip()
                if key == "opensubtitles_password":
                    password_changed = True
            elif v is None:
                raw[key] = ""
                if key == "opensubtitles_password":
                    password_changed = True
            continue
        if key == "support_language" and v and not re.fullmatch(r"[a-z]{2}(?:-[A-Z]{2})?", str(v).strip()):
            raise ValueError("Use a metadata language such as en, ja or en-US.")
        if key == "support_subtitle_language" and v:
            import refsubs
            if str(v).strip().lower() not in refsubs.LANG:
                raise ValueError("Use a supported three-letter subtitle language, such as eng or jpn.")
        if kind == "libraries":
            v = clean_libraries(v, str(values.get("plex_library_root", raw.get("plex_library_root")) or ""))
            raw[key] = v
            continue
        if kind == "number":
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
        elif kind == "bool":
            v = bool(v)
        elif kind == "select":
            v = str(v)
            if v not in {c["value"] for c in CHOICES.get(key, [])}:
                continue
        else:
            v = str(v).strip()
        if key in ("movies_folder", "tv_folder") and v:
            lib = str(values.get("plex_library_root", raw.get("plex_library_root")) or "").strip()
            rel = identify.clean_lib_dir(v, lib)
            if not rel:
                raise ValueError("That isn't a folder Shelfrip can use. Pick one with Browse.")
            v = rel
        raw[key] = v
    import anidb
    anidb.validate_settings(raw)
    import tvdb
    tvdb.validate_settings(raw)
    import providers
    providers.validate_settings(raw)
    if password_changed and raw.get("opensubtitles_password"):
        import refsubs
        raw["opensubtitles_password"] = refsubs.protect(raw["opensubtitles_password"])
    try:
        paths.write_config(raw)
    except OSError as e:
        if password_changed and (sys.platform.startswith("linux") or sys.platform == "darwin"):
            if sys.platform == "darwin":
                import macos_keyring as keyring
            else:
                import linux_keyring as keyring
            keyring.cleanup(raw.get("opensubtitles_password") or "")
        raise ValueError(f"Couldn't save settings ({e}). Another program may have config.json open: try again in a moment.")
    if password_changed and (sys.platform.startswith("linux") or sys.platform == "darwin"):
        if sys.platform == "darwin":
            import macos_keyring as keyring
        else:
            import linux_keyring as keyring
        keyring.cleanup(previous_password)


def set_drive_hidden(device: str, hidden: bool) -> list[str]:
    """Add a drive to the hidden ones, or take it off again. Returns the hidden drives now saved."""
    raw = read_config(strict=True)
    drives = [d for d in raw.get("hidden_drives") or [] if not rip_all.same_device(d, device)]
    if hidden:
        drives.append(device)
    raw["hidden_drives"] = drives
    try:
        paths.write_config(raw)
    except OSError as e:
        raise ValueError(f"Couldn't save settings ({e}). Another program may have config.json open: try again in a moment.")
    return drives


def settings_view(raw: dict, *, setup_check, update: dict, tray, desktop_status: dict) -> dict:
    """Every setting for the Settings page and setup wizard: saved value or default, label,
    kind and choices. Secrets are never sent back, only whether one is saved."""
    merged = {"check_plex_before_rip": True, "notifications": True, "check_updates": True, **JOB_DEFAULTS}
    merged.update(rip_all.DEFAULT_CONFIG)
    merged.update(identify.DEFAULTS)
    merged.update(raw)
    out = []
    for key, label, kind in SETTINGS:
        v = merged.get(key, "")
        if kind == "secret":  # never send a key back to the page
            v = bool(v) and "paste" not in str(v).lower()
        row = {"key": key, "label": label, "kind": kind, "value": v}
        if kind == "select":
            row["choices"] = CHOICES.get(key, [])
        out.append(row)
    lib = str(merged.get("plex_library_root") or "").strip()
    found = identify.library_dirs(merged)
    for row in out:  # what an empty Movies/TV folder setting means right now
        kind = {"movies_folder": "movies", "tv_folder": "tv"}.get(row["key"])
        if kind:
            name = found[kind]
            there = (bool(lib) or identify.is_full_path(name)) and identify.lib_path(Path(lib), name).is_dir()
            row["placeholder"] = f"{name} ({'found in your library' if there else 'made when the first disc is filed'})"
            row["value"] = identify.clean_lib_dir(row["value"], lib) or row["value"]
        elif row["key"] in ("handbrake_cli", "handbrake_preset_file", "handbrake_preset"):
            import handbrake
            if row["key"] == "handbrake_cli":
                row["placeholder"] = handbrake.cli(merged) or "not found: download HandBrakeCLI from handbrake.fr"
            elif row["key"] == "handbrake_preset_file":
                f = handbrake.preset_file(merged)
                row["placeholder"] = str(f) if f else "export your preset from HandBrake (Presets > Export)"
            else:
                names = [p["PresetName"] for p in handbrake.presets(merged)]
                row["placeholder"] = ("for example " + ", ".join(names[:4])) if names else "the name of your saved preset"
                row["presets"] = names
        elif row["key"] == "music_library_root" and lib:
            import music
            mr = str(music.music_root(merged))
            row["placeholder"] = f"{mr} ({'found in your library' if os.path.isdir(mr) else 'made when the first CD is filed'})"
    password_storage = {}
    if sys.platform == "darwin":
        import macos_keyring
        password_storage = macos_keyring.status()
    if sys.platform.startswith("linux"):
        import linux_keyring
        password_storage = linux_keyring.status()
    return {"settings": out, "path": str(identify.CONFIG_PATH), "setup": setup_check(), "version": update,
            "password_storage": password_storage,
            "desktop": {"tray_active": bool(tray and tray.ok),
                        "tray_error": getattr(tray, "error", "") if tray else "Tray is disabled.",
                        **desktop_status,
                        "background": "--background" in sys.argv},
            "platform": sys.platform, "first_run": not raw.get("setup_done") and not raw.get("migrated_from"),
            "setup_step": raw.get("setup_step") or 0}
