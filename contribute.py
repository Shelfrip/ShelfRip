"""
contribute.py - tell the shared disc database about a disc without ripping it (issue #86).

For discs you ripped before Shelfrip, or don't have room to rip: "Share without ripping" on a
drive's card has MakeMKV read the disc's title list (no video is saved), which gives the same
fingerprint, lengths, sizes and tracks a rip would. The result waits on the Review tab as a scan:
you check what each title is there, and sharing it sends that to the database and nothing else.
Your library is only ever read. Nothing is filed, moved or renamed.

A scan can't be played, so Shelfrip is careful about which titles it lets you send:

  * a title with the same length (and chapters) as one video in your library, and no other, is
    taken to be that video. This is how discs you've already ripped get their episode numbers;
  * an episode that was only numbered by its place on the disc, and an extra nobody could name,
    start as "Not sure". Those are left out until you say what they are.

The database marks what comes from a scan and counts each title as half a vote, like an answer
somebody clicked through, so scans can't confirm an answer as quickly as real rips.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
from pathlib import Path

import applog

LENGTH_SLACK = 1.5     # seconds: MakeMKV gives whole seconds, MKVToolNix fractions
EPISODE_MIN = 300      # shorter library videos and titles aren't matched as episodes
EXTRA_MIN = 30         # shorter clips (logos, menus) share their length with too many others
MAX_FILES = 400        # library videos read for one disc
_READ: dict[tuple, dict] = {}  # (path, size, mtime) -> what MKVToolNix said, for naming a disc again


# ------------------------------------------------------------------ reading the disc

def scan(cfg: dict, drive: dict) -> Path | None:
    """Read a disc's titles into a new folder in the rip folder, without ripping any. Returns the
    folder, or None when the disc couldn't be read or you cancelled (the drive card says which)."""
    import rip_all
    import ripfiles
    device, label = drive["device"], drive["disc_label"]
    started = dt.datetime.now()
    min_len = int(cfg.get("min_length_seconds") or 0)
    st = rip_all.STATUS[device] = {"label": label, "state": "reading", "pct": 0, "phase": "", "titles": [],
                                   "message": "Reading the disc. Nothing is ripped."}

    def phase(name: str) -> None:
        st["phase"] = name

    rip_all.log(f"{device} [{label}] reading the disc to share it (nothing is ripped)")
    _, info = rip_all.run_makemkv(cfg, [f"--minlength={min_len}", "info", rip_all.makemkv_source(drive)],
                                  device=device, on_phase=phase, timeout=rip_all.scan_timeout(cfg))
    st["phase"] = ""
    if st.pop("cancel", False):
        st.update(state="cancelled", message="cancelled")
        return None
    disc = rip_all.parse_disc_info(info)
    if not disc["titles"]:
        problem = rip_all.makemkv_problem(info)
        st.update(state="check", message="MakeMKV couldn't read any titles" + (f" (it said: {problem})" if problem else "")
                  + ". Clean the disc or try another drive.")
        rip_all.log(f"{device} [{label}] {st['message']}")
        return None
    ripfiles.unclash(disc)
    disc.update({"drive": device, "drive_name": drive.get("drive_name") or "", "disc_label": label,
                 "disc_id": drive.get("disc_id") or "", "ripped_at": started.isoformat(timespec="seconds"),
                 "min_length_seconds": min_len, "scan_only": True, "status": "ok",
                 "titles_saved": 0, "titles_failed": 0})  # 0 saved: a later real rip isn't held back as a repeat
    folder = Path(cfg["output_root"]) / f"{rip_all.safe_folder_name(label)}__scan-{started:%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True)
    try:
        rip_all.record_disc_metadata(cfg, device, disc, folder)
        (folder / "makemkv_info.txt").write_text(info, encoding="utf-8")
        (folder / "disc_info.json").write_text(json.dumps(disc, indent=2), encoding="utf-8")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    st.update(state="scanned", message="Read, not ripped. Check it on the Review tab, then share it.")
    rip_all.log(f"{device} [{label}] {len(disc['titles'])} titles read, ready to check and share")
    return folder


def is_scan(folder: Path) -> bool:
    try:
        return bool(json.loads((folder / "disc_info.json").read_text(encoding="utf-8")).get("scan_only"))
    except (OSError, ValueError, AttributeError):
        return False


# ------------------------------------------------------------------ what each title is

def prepare(plan: dict, disc: dict, lib: dict, cfg: dict, tmdb=None) -> None:
    """Turn a freshly named plan into one for sharing: match it to your library and mark what's unsure."""
    plan["scan_only"] = True
    for it in plan["items"]:
        it["needs_split"] = False  # nothing to cut: a long title just holds several episodes
        it.pop("split", None)
    plan["warnings"] = [w for w in plan.get("warnings") or [] if not w.startswith("Contains a long video")]
    try:
        match_library(plan, disc, library_videos(plan, lib, cfg), tmdb)
    except Exception as exc:
        applog.warn("contribute.prepare", "could not compare the disc with the library", title=plan.get("title"), error=exc)
    mark_unsure(plan)


def mark_unsure(plan: dict) -> None:
    import identify
    for it in plan["items"]:
        guess = (it.get("role") == "episode" and not it.get("db_numbered") and not it.get("library_match")
                 or it.get("role") == "extra" and it.get("action") == "move"
                 and bool(identify.PLACEHOLDER.match(str(it.get("name") or ""))))
        if guess:
            it["unsure"] = True
        else:
            it.pop("unsure", None)


def library_videos(plan: dict, lib: dict, cfg: dict) -> list[dict]:
    """The episodes (of this disc's season) and named extras your library has for this show or film,
    with their lengths: {kind, seconds, chapters, season, episodes} or {kind, seconds, chapters, category, name}."""
    import identify
    import importer
    import naming
    import split
    mkvmerge = split.tool(cfg, "mkvmerge")
    if not mkvmerge:
        return []
    tv = plan.get("kind") == "tv"
    categories = {c.lower(): c for c in naming.EXTRA_SUFFIX} | {"extras": "Other"}
    suffixes = {v: k for k, v in naming.EXTRA_SUFFIX.items()}
    files = []
    for f in identify.library_folders(plan, lib):
        for p in sorted(f["folder"].rglob("*")):
            if p.suffix.lower() not in identify.VIDEO_EXT:
                continue
            in_season = next((m for part in p.relative_to(f["folder"]).parts[:-1]
                              for m in [re.fullmatch(r"season (\d+)", part, re.I)] if m), None)
            if tv and in_season and int(in_season.group(1)) != plan.get("season"):
                continue
            tagged = re.search(r"^(.+)-([a-z]+)\d*$", p.stem, re.I)
            suffix = suffixes.get(tagged.group(2).lower()) if tagged else None
            ep = re.search(r"s(\d{1,2})e(\d{1,3})(?:-e(\d{1,3}))?", p.stem, re.I)
            category = categories.get(p.parent.name.lower())
            if category or suffix and not ep:
                files.append((p, {"kind": "extra", "category": category or suffix,
                                  "name": p.stem if category else tagged.group(1)}))
            elif tv and ep and not suffix and int(ep.group(1)) == plan.get("season"):
                first = int(ep.group(2))
                files.append((p, {"kind": "episode", "season": int(ep.group(1)),
                                  "episodes": list(range(first, int(ep.group(3) or first) + 1))}))
    out = []
    for p, what in files[:MAX_FILES]:
        try:
            s = p.stat()
        except OSError:
            continue
        key = (str(p), s.st_size, s.st_mtime)
        if key not in _READ:
            t = importer.read_title(mkvmerge, p)
            _READ[key] = {"seconds": t["duration_seconds"], "chapters": t["chapters"]}
        if _READ[key]["seconds"]:
            out.append({**what, **_READ[key]})
    return out


def match_library(plan: dict, disc: dict, videos: list[dict], tmdb=None) -> int:
    """Name titles after the library video of the same length. Only pairs where the title fits one
    video and the video fits one title count; for episodes, at least half of the disc's have to
    match, as one or two lengths agreeing by chance says nothing. Returns how many were matched."""
    import identify
    if plan.get("discdb_matched"):
        return 0  # a disc database already knows this exact disc
    chapters = {t.get("output_file"): t.get("chapters") or 0 for t in disc.get("titles", [])}

    def fits(it: dict, v: dict) -> bool:
        secs, ch = it.get("duration_seconds") or 0, chapters.get(it["source"], 0)
        return (secs >= (EPISODE_MIN if v["kind"] == "episode" else EXTRA_MIN)
                and abs(secs - v["seconds"]) <= LENGTH_SLACK
                and (not ch or not v["chapters"] or abs(ch - v["chapters"]) <= 1))  # MakeMKV can drop a last empty one

    # one video per episode: the DVD and the Blu-ray of an episode are two files but one answer
    answers: dict[tuple, list[dict]] = {}
    for v in videos:
        key = ("episode", v["season"], *v["episodes"]) if v["kind"] == "episode" else ("extra", v["category"], v["name"])
        answers.setdefault(key, []).append(v)
    items = [it for it in plan["items"] if it.get("role") in ("episode", "extra")
             and not str(it.get("name") or "").startswith("Probably a Copy")]
    found = {id(it): [k for k, vs in answers.items() if any(fits(it, v) for v in vs)] for it in items}
    used: dict[tuple, int] = {}
    for keys in found.values():
        for k in keys:
            used[k] = used.get(k, 0) + 1
    pairs = [(it, found[id(it)][0]) for it in items if len(found[id(it)]) == 1 and used[found[id(it)][0]] == 1]
    episodes = [it for it in items if it.get("role") == "episode"]
    if 2 * sum(k[0] == "episode" for _, k in pairs) < max(1, len(episodes)):
        pairs = [(it, k) for it, k in pairs if k[0] != "episode"]
    if any(k[0] == "episode" for _, k in pairs):  # the numbers come from your library now, not the disc's
        plan["warnings"] = [w for w in plan.get("warnings") or [] if not w.startswith("Episodes are numbered from")]
    for it, k in pairs:
        it["library_match"] = True
        it["action"] = "move"
        if k[0] == "extra":
            it.pop("episode", None)
            it.pop("episodes", None)
            it.pop("season", None)
            it.update(role="extra", category=k[1], name=k[2], note="same length as this extra in your library")
            continue
        season, eps = k[1], list(k[2:])
        names = identify.split_names(plan, season, eps, tmdb)
        it.pop("category", None)
        it.update(role="episode", season=season, episode=eps[0], episodes=eps,
                  name=names[0] if len(eps) == 1 else re.sub(r"(s\d+e\d+).*$", rf"\1-e{eps[-1]:02d}", names[0], count=1, flags=re.I),
                  dest_dir=plan["library_dir"] + ("\\Specials" if season == 0 else f"\\Season {season}"),
                  note=f"same length as s{season:02d}e{eps[0]:02d} in your library")
    return len(pairs)


# ------------------------------------------------------------------ sharing it

def finish(folder: Path, plan: dict, disc: dict, cfg: dict) -> dict:
    """Send a checked scan to the database, then clear its folder. Returns {ok, message} or {error};
    after an error the scan stays on the Review tab to try again."""
    import community
    import discdb
    res = community.contribute(plan, disc, cfg)
    if res.get("error"):
        return res
    label = plan.get("disc_label") or ""
    try:  # the next disc of the set is recognised; its episodes aren't counted on from this one
        if not discdb.learned(label):
            discdb.remember(label, {**plan, "items": []})
    except Exception as exc:
        applog.warn("contribute.finish", "could not remember the disc's label", label=label, error=exc)
    shutil.rmtree(folder, ignore_errors=True)
    message = ("You'd already shared this disc from a real rip, so that answer was kept." if res.get("kept") else
               f"Shared {res['titles']} title{'' if res['titles'] == 1 else 's'} with the disc database. Nothing was ripped or filed.")
    note_drive(disc, "shared", message)
    return {"ok": True, "message": message}


def note_drive(disc: dict, state: str, message: str) -> None:
    """Say on the drive's card what became of its scan, if that disc is still the one it shows."""
    import rip_all
    st = rip_all.STATUS.get(disc.get("drive") or "")
    if st and st.get("label") == disc.get("disc_label") and st.get("state") in ("scanned", "shared"):
        st.update(state=state, message=message)
