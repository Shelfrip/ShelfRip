r"""
rip_all.py - Step 1 of the Plex disc pipeline.

Rips every disc currently loaded in your drives AT THE SAME TIME using
MakeMKV's command-line tool (makemkvcon). For each disc it:

  * creates  <output_root>\<DISC_LABEL>__<YYYYMMDD-HHMMSS>\
  * saves    disc_info.json   (titles, run times, chapters, sizes, source playlists)
             makemkv_info.txt (raw MakeMKV scan, kept for troubleshooting)
             rip.log          (raw MakeMKV rip output)
  * rips     every title at least `min_length_seconds` long to .mkv (no transcoding);
             with "skip_duplicate_features" on, duplicate copies (of a feature or an episode),
             scene-by-scene titles (the movie cut into pieces) and TV "Play All" titles whose
             episodes are on the disc too are left out (dupes.py)
  * ejects   the disc when it's finished
  * appends  a line to <output_root>\rip_history.csv

Step 2 (naming/splitting) reads disc_info.json, so don't delete it.

Usage (or just double-click "Rip Discs.bat"):
    python rip_all.py            rip whatever is loaded now, then stop
    python rip_all.py --watch    keep running: rip each new disc as soon as you insert it
    python rip_all.py --list     only show which drives have discs
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import shutil
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

# Re-export existing entry points while implementations live in focused modules.
import drive_locks
from drive_locks import LOCK_HEARTBEAT, LOCK_STALE
from makemkv import (
    AP_NAME, AP_CHAPTER_COUNT, AP_DURATION, AP_DISK_SIZE,
    AP_DISK_SIZE_BYTES, AP_SOURCE_FILE, AP_SEGMENTS_MAP, AP_OUTPUT_FILE,
    AP_LANG_CODE, AP_VOLUME_NAME, AP_STREAM_TYPE, AP_CODEC_SHORT,
    AP_RESOLUTION, DRIVE_LOADED,
)
from makemkv import (
    split_robot_line, parse_drives, hms_to_seconds, parse_disc_info,
)
from makemkv import end_with_us, SAVE_PHASES
import makemkv
from drive_locks import (
    lock_path, drive_locked, clear_stale_locks, acquire_lock,
    heartbeat,
)

# next to the script, or next to Shelfrip.exe when built with PyInstaller
HERE = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
import dvd_mode
import paths
CONFIG_PATH = paths.CONFIG_PATH

DEFAULT_CONFIG = {
    # Where MakeMKV is installed. 64-bit is used if it exists.
    "makemkvcon_path": r"C:\Program Files (x86)\MakeMKV\makemkvcon64.exe" if os.name == "nt" else "",
    "output_root": "",   # chosen in the setup step (Settings)
    # Titles shorter than this are skipped (menus, logos, FBI warnings).
    # 30s keeps short extras like trailers; raise it if you get junk.
    "min_length_seconds": 30,
    # Eject right after ripping. Off by default: the app ejects once you've filed the disc,
    # so you can still look at the disc while reviewing names.
    "eject_when_done": False,
    "eject_after_filing": True,
    # Optional: restrict to these drive letters, e.g. ["D:", "F:", "G:"]. Empty = all.
    "drives": [],
    # Drives hidden on the Home page: never ripped from or read (a virtual ISO drive, say).
    "hidden_drives": [],
    # --watch mode: seconds between checks for newly inserted discs.
    "watch_poll_seconds": 15,
    # Optional: TheDiscDB's scan tool, to make an upload-ready disc manifest while the disc
    # is mounted. Supply a native scanner implementing the CLI below.
    "thediscdb_scan_path": "",
}

# A drive is "in use" while its lock file in output_root is fresh. The rip that
# owns it touches the file every LOCK_HEARTBEAT seconds; a lock older than
# LOCK_STALE (e.g. left by a crashed or closed window) is ignored.


print_lock = threading.Lock()

# Live state for the Shelfrip app (app.py): recent log lines, what each drive is doing,
# the running MakeMKV processes (so a rip can be cancelled) and callbacks run after each rip.
from collections import deque
import applog
LOG_LINES: deque = deque(maxlen=300)
STATUS: dict[str, dict] = {}
PROCS: dict[str, subprocess.Popen] = {}
PICKS: dict[str, dict] = {}  # drives waiting for you to choose titles: {device: {"event", "ids"}}
ON_TITLES: list = []  # (device, label, titles), after duplicate detection
ON_DONE: list = []


LOG_FILE: Path | None = None   # app.py sets this to <rip folder>\disc_ripper.log


def log(msg: str) -> None:
    line = f"[{dt.datetime.now():%H:%M:%S}] {msg}"
    with print_lock:
        LOG_LINES.append(line)
        if LOG_FILE:
            try:
                with open(LOG_FILE, "a", encoding="utf-8") as f:
                    f.write(f"{dt.datetime.now():%Y-%m-%d} {line}\n")
            except OSError:
                pass
        try:
            print(line, flush=True)
        except (OSError, ValueError):  # no console (pythonw)
            pass


# Send Warnings From Every Module To This Log
applog.SINK = log


class SetupError(Exception):
    pass


def load_config(exit_on_error: bool = True) -> dict:
    """Defaults overlaid with config.json, plus MakeMKV's location. Raises SetupError (or exits,
    when run from the command line) if there's no rip folder, no MakeMKV, or the file is unreadable."""
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            mine = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            # don't rip with default folders when the real settings are there but unreadable
            msg = f"Your settings file ({CONFIG_PATH}) couldn't be read: {exc}. Open Settings and save them again."
            if exit_on_error:
                sys.exit(msg)
            raise SetupError(msg)
        if isinstance(mine, dict):
            cfg.update(mine)
    else:
        paths.write_config(DEFAULT_CONFIG)
        log(f"Created default settings file: {CONFIG_PATH}")
    if not str(cfg.get("output_root") or "").strip():
        msg = "Choose a rip folder in Settings (where ripped discs are saved) before ripping."
        if exit_on_error:
            sys.exit(msg)
        raise SetupError(msg)
    exe = find_makemkv(cfg)
    if not exe:
        msg = (f"MakeMKV isn't installed (or isn't where the settings say). Download it from "
               f"{MAKEMKV_URL} and install it, or set its location in Settings.")
        if exit_on_error:
            sys.exit(msg)
        raise SetupError(msg)
    cfg["makemkvcon_path"] = exe
    return cfg


MAKEMKV_URL = "https://www.makemkv.com/download/"


def find_makemkv(cfg: dict) -> str | None:
    """makemkvcon: where the settings say, else the usual install folders, else on PATH.

    The setting can point at MakeMKV's own window program (makemkv.exe) or its folder by
    mistake. Running makemkv.exe opens the MakeMKV window instead of ripping (issue #39),
    so only a makemkvcon program counts: from a wrong file, its folder's makemkvcon is used."""
    cands = []
    if cfg.get("makemkvcon_path"):
        p = Path(str(cfg["makemkvcon_path"]).strip().strip('"'))
        folder = p if p.is_dir() else p.parent
        if not p.is_dir() and p.name.lower().startswith("makemkvcon"):
            cands.append(p)
        cands += [folder / "makemkvcon64.exe", folder / "makemkvcon.exe", folder / "makemkvcon"]
    for base in (r"C:\Program Files (x86)\MakeMKV", r"C:\Program Files\MakeMKV"):
        cands += [Path(base) / "makemkvcon64.exe", Path(base) / "makemkvcon.exe"]
    if sys.platform == "darwin":
        cands += [root / "MakeMKV.app/Contents/MacOS/makemkvcon" for root in (Path("/Applications"), Path.home() / "Applications")]
    for c in cands:
        if c.is_file():
            return str(c)
    return shutil.which("makemkvcon64") or shutil.which("makemkvcon")


def run_makemkv(cfg: dict, args: list[str], logfile: Path | None = None,
                on_progress=None, device: str = "", on_phase=None, timeout: float = 0,
                on_line=None, dvd_mode: str = "") -> tuple[int, str]:
    return makemkv.run_makemkv(cfg, args, logfile, on_progress, device, on_phase, timeout,
                               processes_by_device=PROCS, attach_process=end_with_us, on_line=on_line,
                               dvd_mode=dvd_mode)


def windows_drives() -> list[dict] | None:
    """Ask Windows (not MakeMKV) which optical drives have a disc.

    This doesn't spin up or open the drives, so it's safe to call while other
    drives are mid-rip. Returns None if PowerShell isn't available.
    """
    ps = ("Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=5' | "
          "Select-Object DeviceID,VolumeName,VolumeSerialNumber,Size | ConvertTo-Json -Compress")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(r.stdout or "[]")
    except Exception:
        return None
    if isinstance(data, dict):
        data = [data]
    return [{
        "index": i,
        "loaded": bool(d.get("Size")),  # Size is empty when no disc is readable
        "drive_name": "",
        "disc_label": d.get("VolumeName") or "",
        "disc_id": volume_id(d.get("VolumeSerialNumber"), d.get("Size")),
        "device": (d.get("DeviceID") or "").rstrip("\\"),
    } for i, d in enumerate(data)]


def volume_id(serial, size) -> str:
    """A short id for the disc in a drive, from what the OS reports without reading the disc:
    the volume's serial number (or creation time) and its size. Discs in a set often share
    a label (many DVDs are just DVDVIDEO), but almost never both of these. '' when unknown."""
    parts = [str(v).strip().replace(" ", "_") for v in (serial, size) if v not in (None, "")]
    return " ".join(p for p in parts if p)


def same_id(a: str, b: str) -> bool:
    """Do two volume ids (volume_id) fit the same disc? An id the OS gave only part of (no
    serial yet, say) fits a full one with the same size: only a real difference says no."""
    pa, pb = set((a or "").split()), set((b or "").split())
    return not pa or not pb or pa <= pb or pb <= pa


def disc_key(drive: dict) -> str:
    """What tells this disc from the one that was in the drive before: its label, plus its
    volume id when the OS gives one (disc 1 and disc 2 of a set can share a label)."""
    label = drive.get("disc_label") or ""
    ident = drive.get("disc_id") or ""
    return f"{label}|{ident}" if ident else label


def same_key(a: str | None, b: str | None) -> bool:
    """Do two disc_key values name the same disc?"""
    if a is None or b is None:
        return False
    la, _, ia = a.partition("|")
    lb, _, ib = b.partition("|")
    return la == lb and same_id(ia, ib)


def same_disc(folder: Path, drive: dict | None, info: dict | None = None) -> bool:
    """Could this rip folder be of the disc in this drive? Only says no when the folder
    recorded the disc's volume id (or fingerprint) and the disc in the drive has a different
    one; older rips without either are taken to be the same disc, as before."""
    if not drive:
        return True
    ident = drive.get("disc_id") or ""
    if info is None:
        try:
            info = json.loads((folder / "disc_info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
    if not info:  # an unfinished rip: started with disc_id.txt
        try:
            info = {"disc_id": (folder / "disc_id.txt").read_text(encoding="utf-8").strip()}
        except OSError:
            return True
    if ident and info.get("disc_id"):
        return same_id(info["disc_id"], ident)
    if info.get("content_hash") and not drive.get("audio"):
        fp = drive_fingerprint(drive)
        if fp:
            return info["content_hash"] in (fp.get("content_hash"), fp.get("legacy_hash"))
    return True


def drive_fingerprint(drive: dict) -> dict | None:
    """The disc's TheDiscDB fingerprint (file sizes on the disc), worked out once per drive dict."""
    if "_fingerprint" not in drive:
        fp = None
        try:
            import discdb
            root = discdb.mounted_root(drive["device"])
            fp = discdb.fingerprint(root) if root else None
        except Exception:
            fp = None
        drive["_fingerprint"] = fp
    return drive["_fingerprint"]


_LINUX_AUDIO_DRIVES: dict[str, dict] = {}
_LAST_WINDOWS_DRIVES: list[dict] | None = None


def same_device(a: str, b: str) -> bool:
    """Do two device names (D:, d:\\, /dev/sr0) mean the same drive?"""
    normal = (lambda d: d.upper().rstrip("\\")) if os.name == "nt" else os.path.realpath
    return normal(str(a)) == normal(str(b))


def scan_drives(cfg: dict) -> list[dict]:
    """Optical drives and their media, using the OS's cached information when available.
    Falls back to MakeMKV's drive list when native discovery is unavailable.
    Drives you've hidden are listed too, marked "hidden", but their discs aren't read."""
    global _LAST_WINDOWS_DRIVES
    drives = None
    if os.name == "nt":
        drives = windows_drives()
        if drives is None:  # PowerShell can be slow while drives are busy; try once more
            drives = windows_drives()
        if drives is not None:
            _LAST_WINDOWS_DRIVES = [dict(d) for d in drives]
        elif _LAST_WINDOWS_DRIVES is not None:
            # Windows answered before: keep its last list rather than asking MakeMKV, which opens
            # every drive (and can sit waiting on a busy one) and lists a drive whose letter is
            # hidden for a moment as \\Device\\CdRom0, a drive that doesn't exist
            drives = [dict(d) for d in _LAST_WINDOWS_DRIVES]
    elif sys.platform.startswith("linux"):
        import linux_support
        drives = linux_support.scan_drives()
    elif sys.platform == "darwin":
        import macos_support
        drives = macos_support.scan_drives()
    if drives is None:
        _, out = run_makemkv(cfg, ["--cache=1", "info", "disc:9999"], timeout=120)
        drives = parse_drives(out)
        if os.name == "nt" and any(re.fullmatch(r"[A-Za-z]:", d["device"]) for d in drives):
            drives = [d for d in drives if re.fullmatch(r"[A-Za-z]:", d["device"])]
    if cfg.get("drives"):
        drives = [d for d in drives if any(same_device(d["device"], w) for w in cfg["drives"])]
    for d in drives:
        if any(same_device(d["device"], h) for h in cfg.get("hidden_drives") or []):
            d["hidden"] = True
    if os.name == "nt":
        try:  # audio CDs get a label from their MusicBrainz disc id ("Audio CD" isn't unique)
            import music
            for d in drives:
                if not d.get("hidden"):
                    music.label_drive(d)
        except Exception as exc:
            log(f"couldn't check for audio CDs: {exc}")
    elif sys.platform.startswith("linux") or sys.platform == "darwin":
        import music
        for d in drives:
            dev = d["device"]
            if d.get("access_error") or d.get("hidden"):
                continue
            if d.get("audio"):
                if dev in PROCS or (cfg.get("output_root") and drive_locked(cfg, dev)):
                    previous = _LINUX_AUDIO_DRIVES.get(dev, {})
                    d["disc_label"] = previous.get("disc_label", "Audio CD")
                    if "toc" in previous:
                        d["toc"] = previous["toc"]
                else:
                    music.label_drive(d)
                    _LINUX_AUDIO_DRIVES[dev] = dict(d)
            else:
                _LINUX_AUDIO_DRIVES.pop(dev, None)
        present = {d["device"] for d in drives}
        for dev in list(_LINUX_AUDIO_DRIVES):
            if dev not in present:
                _LINUX_AUDIO_DRIVES.pop(dev, None)
    return drives


def makemkv_source(drive: dict) -> str:
    """Use the device path/drive letter when known, otherwise MakeMKV's drive index."""
    dev = drive["device"]
    if re.fullmatch(r"[A-Za-z]:", dev):
        return f"dev:{dev.upper()}"
    if sys.platform == "darwin" and (dev.startswith("macos:") or dev.startswith("/dev/")):
        import macos_support
        return "dev:" + macos_support.media_device(dev)
    if sys.platform.startswith("linux") and dev.startswith("/dev/"):
        return f"dev:{dev}"
    return f"disc:{drive['index']}"


def same_disc_elsewhere(cfg: dict, drive: dict, busy: set) -> bool:
    return drive_locks.same_disc_elsewhere(cfg, drive, busy, STATUS)


# How long reading a disc's titles may take. A clean disc takes seconds to a few minutes (a big
# Blu-ray with hundreds of playlists can take 10); one that holds MakeMKV longer than this is
# scratched or unreadable, and waiting more only ties up the drive (one sat for 19 hours).
SCAN_TIMEOUT_MINUTES = 30


def scan_timeout(cfg: dict) -> float:
    try:
        mins = float(cfg.get("scan_timeout_minutes", SCAN_TIMEOUT_MINUTES))
    except (TypeError, ValueError):
        mins = SCAN_TIMEOUT_MINUTES
    return max(0.0, mins) * 60


def label_in_drive(device: str) -> str | None:
    """The volume label of the disc in a drive right now ('' when it's empty), or None when that
    can't be told without opening the drive (no native drive list here)."""
    try:
        if os.name == "nt":
            drives = windows_drives()
        elif sys.platform.startswith("linux"):
            import linux_support
            drives = linux_support.scan_drives()
        else:
            return None
    except Exception:
        return None
    if drives is None:
        return None
    for d in drives:
        if str(d.get("device", "")).upper().rstrip("\\") == str(device).upper().rstrip("\\"):
            return (d.get("disc_label") or "") if d.get("loaded", True) else ""
    return None


def scan_stuck(cfg: dict, drive: dict, out_dir: Path, started: dt.datetime, secs: float) -> dict:
    """MakeMKV couldn't list the disc's titles within the time limit: stop, say so, list the disc
    as damaged and open the tray, so the drive is free for the next disc."""
    device, label = drive["device"], drive["disc_label"]
    msg = (f"Nothing was ripped: MakeMKV was still trying to read the disc after {secs / 60:.0f} min, "
           f"so it was stopped. The disc is probably scratched or dirty: clean it (or try another drive), "
           f"then put it back in.")
    log(f"{device} [{label}] {msg}")
    note_damaged(cfg, label, out_dir, 0, 0, [], problem="Couldn't read the disc's titles (timed out)")
    append_history(cfg, {
        "finished": dt.datetime.now().isoformat(timespec="seconds"), "drive": device, "disc_label": label,
        "folder": str(out_dir), "titles_saved": 0, "titles_failed": 0,
        "minutes": int((dt.datetime.now() - started).total_seconds() // 60), "status": "check",
    })
    STATUS.setdefault(device, {}).update(state="check", pct=0, message=msg, phase="", cancel=False)
    try:
        eject(device)
    except Exception as exc:
        log(f"{device} couldn't open the tray ({exc})")
    return {}


def safe_folder_name(label: str) -> str:
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", label or "UNKNOWN_DISC").strip(" .")
    return label or "UNKNOWN_DISC"


ON_EJECT: list = []  # observers notified only after a successful eject command


def eject(device: str) -> None:
    """Open the tray of a drive given as a Windows drive letter like "E:".

    The letter goes into a PowerShell command, so anything that isn't a plain drive letter is
    ignored rather than passed through (a drive name comes from MakeMKV and config files).
    """
    if sys.platform == "darwin":
        import macos_support
        macos_support.eject(device)
        return
    if sys.platform.startswith("linux"):
        import linux_support
        linux_support.eject(device)
        for cb in ON_EJECT:
            cb(device)
        return
    m = re.fullmatch(r"\s*([A-Za-z]):?\\?\s*", str(device or ""))
    if not m:
        log(f"Not ejecting {device!r}: that isn't a drive letter")
        return
    ps = (f"(New-Object -ComObject Shell.Application).Namespace(17)"
          f".ParseName('{m.group(1).upper()}:').InvokeVerb('Eject')")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=60, check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise OSError(f"{m.group(1).upper()}: the drive didn't answer the eject within a minute") from None
    for cb in ON_EJECT:
        cb(device)


def append_history(cfg: dict, row: dict) -> None:
    path = Path(cfg["output_root"]) / "rip_history.csv"
    new = not path.exists()
    with print_lock, open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


def claim_new_file(out_dir: Path, t: dict, since: float, disc: dict) -> None:
    """After ripping one title on its own: if MakeMKV wrote it under another name than the scan gave
    (its file name template, see ripfiles.py), give the new file the title's own name."""
    want = out_dir / t["output_file"]
    if want.exists() and want.stat().st_mtime >= since:
        return
    others = {o.get("output_file") for o in disc.get("titles", []) if o is not t}
    try:
        new = [p for p in out_dir.glob("*.mkv") if p.stat().st_mtime >= since and p.name != want.name
               and p.name not in others]
    except OSError:
        return
    if len(new) == 1:
        try:
            want.unlink(missing_ok=True)
            new[0].rename(want)
            log(f"title {t['title_id']}: MakeMKV saved it as {new[0].name}, renamed to {want.name}")
        except OSError as exc:
            log(f"title {t['title_id']}: couldn't rename {new[0].name} ({exc})")


def partial_rip(cfg: dict, label: str, drive: dict | None = None) -> Path | None:
    """An unfinished rip of this disc (no disc_info.json yet, nothing written for 10 minutes).
    A folder started for another disc with the same label (disc 1 of the set) is left alone."""
    root, prefix = Path(cfg["output_root"]), safe_folder_name(label) + "__"
    try:
        for d in sorted(root.iterdir(), reverse=True):
            if (d.is_dir() and d.name.startswith(prefix) and not (d / "disc_info.json").exists()
                    and ((d / "makemkv_info.txt").exists() or (d / "rip").is_dir())  # rip/ = music CD
                    and same_disc(d, drive, {})):
                newest = max([f.stat().st_mtime for f in [*d.iterdir(), *d.glob("rip/*")]] or [0])
                if time.time() - newest > 600:
                    return d
    except OSError:
        pass
    return None


def bytes_kept(out_dir: Path, rewriting: list[dict]) -> int:
    """Bytes of the MKVs in out_dir this pass won't rewrite (titles finished earlier).

    The progress bar counts every MKV in the folder, so on a resume or retry these are taken
    off; otherwise it would start near 100% and sit at 99% for the whole pass.
    """
    again = {t.get("output_file") for t in rewriting}
    total = 0
    for p in out_dir.glob("*.mkv"):
        if p.name not in again:
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def title_complete(cfg: dict, path: Path, title: dict) -> bool:
    """Is this ripped file finished? Its length must match the disc's (MKVToolNix), or failing
    that its size must be close to MakeMKV's estimate."""
    if not path.exists() or path.stat().st_size == 0:
        return False
    try:
        import split
        mkvmerge = split.tool(cfg, "mkvmerge")
    except Exception:
        mkvmerge = None
    if mkvmerge:
        try:
            r = subprocess.run([mkvmerge, "-J", str(path)], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            got = (json.loads(r.stdout or "{}").get("container", {}).get("properties", {}).get("duration") or 0) / 1e9
            want = title.get("duration_seconds") or 0
            if got and want:
                # A rip cut short by a read error is minutes short. A few seconds either way is normal
                # (DVD lengths are rounded, cells get trimmed), and retrying those wasted a full re-read.
                return got >= want - max(10, 0.02 * want)
        except Exception as exc:
            applog.warn("rip_all.title_complete", "could not compare the rip length with the disc, checking file size instead",
                        file=path, error=exc)
    want = title.get("size_bytes") or 0
    # Only used without MKVToolNix. MakeMKV's estimate can be several percent high, and a 3% margin
    # re-read whole discs for nothing (tester reports, PR #12); a rip cut short by a read error is
    # usually far more than 10% short.
    return bool(want) and path.stat().st_size >= 0.9 * want


# MakeMKV's own read speed, roughly, for deciding how to rip (measured: about 17 MB/s from a
# Blu-ray, a third of that from a DVD)
READ_SPEED = {"dvd": 6e6, "bluray": 17e6}


def rip_all_cheaper(cfg: dict, disc: dict, todo: list[dict], listed: list[dict], scan_secs: float,
                    out_dir: Path) -> bool:
    """With some titles left out, makemkvcon has to be run once per title, and every run opens and
    analyses the whole disc again first (a few minutes on a big Blu-ray). When there are many titles
    to rip and the left-out ones are small, ripping everything in one pass and deleting the extras
    afterwards is far quicker: a disc with 27 short extras spent over an hour just re-reading."""
    if len(todo) <= 1:
        return False
    extra = sum(t.get("size_bytes") or 0 for t in listed if t not in todo)
    layout = str(disc.get("disc_layout") or "").lower()
    speed = READ_SPEED["dvd"] if layout == "dvd" else READ_SPEED["bluray"]
    rescans = (len(todo) - 1) * max(scan_secs, 20)
    if extra / speed >= rescans:
        return False
    try:  # the extra copies need room until they're deleted
        free = shutil.disk_usage(out_dir).free
        if free < sum(t.get("size_bytes") or 0 for t in listed) * 1.05 + float(cfg.get("min_free_gb_rips", 60)) * 1e9 / 2:
            return False
    except OSError:
        pass
    return True


def wait_for_picks(device: str, label: str, st: dict, disc: dict | None = None) -> set[int] | None:
    """Wait until you choose this disc's titles on its drive card (choose(device, ids)). Returns
    the title ids to rip, or None if the rip was cancelled meanwhile."""
    ev = threading.Event()
    PICKS[device] = {"event": ev, "ids": None, "disc": disc}
    st.update(state="choosing", message="Choose the titles to rip, then press Rip", phase="")
    log(f"{device} [{label}] waiting for you to choose the titles to rip")
    for cb in ON_CHOOSE:
        try:
            cb(device, label)
        except Exception as exc:
            applog.warn("rip_all.wait_for_picks", "a choose-titles callback failed",
                        device=device, label=label, callback=getattr(cb, "__name__", cb), error=exc)
    try:
        while not ev.wait(1):
            if st.get("cancel"):
                return None
        if st.get("cancel"):
            return None
        return set(PICKS[device]["ids"] or [])
    finally:
        PICKS.pop(device, None)


def choose(device: str, ids, track_options: dict | None = None) -> bool:
    """The titles you ticked on a drive that's waiting for them. False if it isn't waiting."""
    pick = PICKS.get(device)
    if not pick:
        return False
    if track_options is not None:
        update_track_options(device, track_options)
    pick["ids"] = [int(i) for i in ids]
    pick["event"].set()
    return True


def update_track_options(device: str, values: dict) -> bool:
    import track_selection
    prefs = track_selection.preferences(values)
    pick = PICKS.get(device)
    if not pick:
        return False
    STATUS[device]["track_preferences"] = prefs
    if pick.get("disc"):
        STATUS[device]["titles"] = title_summary(pick["disc"], prefs)
    return True


def apply_picks(disc: dict, picked: set[int]) -> int:
    """Rip exactly the titles you ticked: one Shelfrip would have left out comes back in, and an
    unticked one is left out like a copy ("you left it out"). Returns how many are left out."""
    out = 0
    for t in disc["titles"]:
        if t.get("title_id") in picked:
            for k in ("skipped_duplicate_of", "skip_reason", "skip_kind"):
                t.pop(k, None)
            continue
        if "skipped_duplicate_of" not in t:
            t.update(skipped_duplicate_of=None, skip_reason="you left it out", skip_kind="chosen")
        out += 1
    return out


def title_summary(disc: dict, prefs: dict | None = None) -> list[dict]:
    """Each title MakeMKV found, with its length, size and tracks, for the drive card."""
    import track_selection
    prefs = prefs or track_selection.preferences({})
    out = []
    for t in disc.get("titles") or []:
        streams = t.get("streams") or []
        kind = lambda s: str(s.get("type") or "").lower()
        video = next((s for s in streams if kind(s).startswith("video")), {})
        audio = [s for s in streams if kind(s).startswith("audio")]
        subs = [s for s in streams if kind(s).startswith("subtitle")]
        name = lambda s: " ".join(x for x in (s.get("lang_name") or s.get("lang3") or "",
                                              s.get("codec") or "", s.get("name") or "") if x).strip()
        out.append({
            "id": t.get("title_id"), "length": t.get("duration") or "", "size": t.get("size_bytes") or 0,
            "chapters": t.get("chapters") or 0, "source": t.get("source_file") or "",
            "video": " ".join(x for x in (video.get("codec") or "", video.get("resolution") or "") if x),
            "track_preview": track_selection.preview(streams, prefs),
            "audio": [name(s) for s in audio], "subtitles": [s.get("lang_name") or s.get("lang3") or "" for s in subs],
            "skip": t.get("skip_reason") or ("a copy of the feature" if "skipped_duplicate_of" in t else ""),
        })
    return out


def makemkv_problem(text: str) -> str:
    """The last error MakeMKV reported in its output, in its own words, else ''."""
    found = ""
    for line in text.splitlines():
        kind, f = split_robot_line(line)
        if kind != "MSG" or len(f) < 4:
            continue
        msg = f[3]
        if f[0] in ("4004", "3307", "3025", "3028", "5005", "5004"):  # worked-around glitches, counts
            continue
        if re.search(r"fail|error|can't|cannot|unable|denied|not enough|too long|invalid", msg, re.I):
            found = msg
    return found[:300]


def drive_lost(text: str) -> bool:
    """MakeMKV couldn't open the drive at all (it disconnected, or the disc was taken out): retrying
    the titles can't help, unlike read errors on a scratched disc."""
    for line in text.splitlines():
        kind, f = split_robot_line(line)
        if kind == "MSG" and f and f[0] in ("2024", "5010"):
            return True
    return bool(re.search(r"Unknown device|Failed to open disc", text, re.I))


DISC_SCAN_TIMEOUT = 300


def disc_scanner(cfg: dict) -> str | None:
    """An explicit executable takes precedence; otherwise discover the native CLI."""
    configured = str(cfg.get("thediscdb_scan_path") or "").strip()
    if configured:
        return shutil.which(configured)
    name = "thediscdb-scan.exe" if os.name == "nt" else "thediscdb-scan"
    return shutil.which(str(HERE / "tools" / name)) or shutil.which(name)


def scan_manifest(scanner: str, root: str, out_dir: Path, device: str) -> None:
    """Run the optional scanner under the rip's cancellation/shutdown ownership.

    Publish only a successful JSON manifest. Failed scans leave no partial upload
    candidate and never prevent normal ripping.
    """
    import processes
    import tempfile
    proc = None
    st = STATUS.setdefault(device, {})
    if st.get("cancel"):
        return
    try:
        with tempfile.TemporaryDirectory(prefix=".disc-scan-", dir=out_dir) as tmp:
            output = Path(tmp) / "disc.odm.json"
            proc = processes.spawn([scanner, root, "--output", str(output), "--force", "--quiet"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            end_with_us(proc)
            PROCS[device] = proc
            try:
                if st.get("cancel"):
                    proc.terminate()
                code = proc.wait(timeout=DISC_SCAN_TIMEOUT)
                if st.get("cancel"):
                    return
                if code:
                    raise ValueError(f"scanner exited with status {code}")
                manifest = json.loads(output.read_text(encoding="utf-8-sig"))
                if not isinstance(manifest, dict) or not isinstance(manifest.get("disc"), dict):
                    raise ValueError("scanner did not produce a disc manifest")
                output.replace(out_dir / "disc.odm.json")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                if PROCS.get(device) is proc:
                    PROCS.pop(device, None)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        log(f"{device} TheDiscDB scan skipped ({exc})")


def record_disc_metadata(cfg: dict, device: str, disc: dict, out_dir: Path) -> None:
    import discdb
    root = discdb.mounted_root(device)
    if not root:
        if sys.platform.startswith("linux") or sys.platform == "darwin":
            log(f"{device} has no accessible mounted disc. Fingerprinting and TheDiscDB scanning skipped; "
                "mount the disc in your file manager to enable them. Ripping can continue.")
        return
    fp = discdb.fingerprint(root)
    if fp:
        disc.update(content_hash=fp["content_hash"], disc_layout=fp["layout"])
        if fp.get("legacy_hash"):
            disc["legacy_hash"] = fp["legacy_hash"]
    scanner = disc_scanner(cfg)
    if scanner:
        scan_manifest(scanner, root, out_dir, device)
    elif cfg.get("thediscdb_scan_path"):
        log(f"{device} TheDiscDB scan skipped: configured scanner was not found or is not executable.")


def try_dvd_modes(cfg: dict, drive: dict, src: str, min_len: str, out_dir: Path, info: str,
                  phase, scan_limit: float) -> tuple[str, str, dict, list[str]]:
    """A DVD that MakeMKV couldn't open in its usual DVD opening mode: try CellTrim (MakeMKV
    Preferences > DVD), which opens some discs Auto can't (The Matrix, issue #119).
    Returns (the mode that worked or "", MakeMKV's output, the disc's titles, the modes tried)."""
    disc = parse_disc_info(info)
    tried: list[str] = []
    if not cfg.get("try_dvd_modes", True):
        return "", info, disc, tried
    device, label = drive["device"], drive["disc_label"]
    import discdb
    if not dvd_mode.is_dvd(info, discdb.mounted_root(device)):
        return "", info, disc, tried
    st = STATUS.setdefault(device, {})
    own = dvd_mode.read_value()
    for mode in dvd_mode.FALLBACKS:
        if st.get("cancel") or own == dvd_mode.MODES[mode]:
            continue  # cancelled, or that's the mode that just failed
        name = dvd_mode.NAMES[mode]
        tried.append(name)
        log(f"{device} [{label}] MakeMKV couldn't open this DVD; trying its {name} DVD opening mode")
        st["message"] = f"Couldn't open the DVD, trying MakeMKV's {name} mode"
        started = time.time()
        _, out = run_makemkv(cfg, [f"--minlength={min_len}", "info", src], device=device, on_phase=phase,
                             timeout=scan_limit, dvd_mode=mode)
        (out_dir / f"makemkv_info_{mode}.txt").write_text(out, encoding="utf-8")
        found = parse_disc_info(out)
        if found["titles"]:
            log(f"{device} [{label}] {name} mode opened the DVD ({len(found['titles'])} titles); ripping "
                f"in {name} mode. Your MakeMKV setting is left as it was.")
            (out_dir / "makemkv_info.txt").write_text(out, encoding="utf-8")
            return mode, out, found, tried
        if scan_limit and time.time() - started >= scan_limit - 5:
            break  # MakeMKV sat on the disc for the whole limit: don't hold the drive longer
    return "", info, disc, tried


def rip_disc(cfg: dict, drive: dict) -> dict:
    """Rip one disc: read its titles, leave out duplicates and scene-by-scene copies, rip the
    rest (resuming an interrupted rip), retry titles that came out short, and save
    disc_info.json. Returns the disc info with status ok / check / cancelled."""
    if drive.get("audio"):  # music CD: ripped to FLAC by cyanrip (music.py)
        import music
        return music.rip_cd(cfg, drive)
    device, label = drive["device"], drive["disc_label"]
    started = dt.datetime.now()
    resume = partial_rip(cfg, label, drive)
    out_dir = resume or Path(cfg["output_root"]) / f"{safe_folder_name(label)}__{started:%Y%m%d-%H%M%S}"
    paths.make_folder(out_dir, "this disc's rip folder")
    if drive.get("disc_id") and not resume:  # so a resume picks this folder only for this disc
        (out_dir / "disc_id.txt").write_text(drive["disc_id"], encoding="utf-8")
    src = makemkv_source(drive)
    min_len = str(int(cfg["min_length_seconds"]))
    log(f"{device} [{label}] scanning disc -> {out_dir}")
    st = STATUS.setdefault(device, {})
    st.update(label=label, state="scanning", pct=0, folder=out_dir.name, started=started.isoformat(timespec="seconds"),
              message="Reading the disc", phase="", titles=[], bytes_total=0, bytes_base=0)

    # 1. scan titles
    def phase(name: str) -> None:
        st["phase"] = name

    scan_limit = scan_timeout(cfg)
    scan_start = time.time()
    rc, info = run_makemkv(cfg, [f"--minlength={min_len}", "info", src], device=device, on_phase=phase,
                           timeout=scan_limit)
    scan_secs = time.time() - scan_start
    (out_dir / "makemkv_info.txt").write_text(info, encoding="utf-8")
    if st.get("cancel"):
        st.update(state="cancelled", message="cancelled", cancel=False)
        log(f"{device} [{label}] cancelled while reading the disc")
        return {}
    disc = parse_disc_info(info)
    if not disc["titles"] and scan_limit and scan_secs >= scan_limit - 5:
        # MakeMKV sat on the disc for the whole limit: a badly scratched or unreadable disc. A
        # Gilmore Girls DVD once held a drive for 19 hours like this. Give the drive back.
        return scan_stuck(cfg, drive, out_dir, started, scan_secs)
    if not disc["titles"] and cfg.get("retry_failed_titles", True) and not st.get("cancel"):
        # couldn't read the disc at all (often a drive timeout on a dirty or slow disc): try once more
        log(f"{device} [{label}] couldn't read the disc's titles, trying again in 20 seconds")
        st["message"] = "Couldn't read the disc, trying again"
        time.sleep(20)
        now = label_in_drive(device)
        if now is not None and now != label:
            # The disc was swapped while MakeMKV was stuck on it: the new one isn't this rip
            # (Disc 5 once got ripped under Disc 4's name). Let the drive watcher start it afresh.
            log(f"{device} [{label}] the disc was changed (now {now or 'empty'}): not retrying; "
                f"the new disc is ripped on its own")
            st.update(state="idle", pct=0, message="", phase="", cancel=False)
            return {}
        scan_start = time.time()
        rc, info = run_makemkv(cfg, [f"--minlength={min_len}", "info", src], device=device, on_phase=phase,
                               timeout=scan_limit)
        scan_secs = time.time() - scan_start
        (out_dir / "makemkv_info.txt").write_text(info, encoding="utf-8")
        disc = parse_disc_info(info)
        if not disc["titles"] and scan_limit and scan_secs >= scan_limit - 5 and not st.get("cancel"):
            return scan_stuck(cfg, drive, out_dir, started, scan_secs)  # the second read got stuck
    open_mode, tried_modes = "", []  # MakeMKV's DVD opening mode for this disc ("" = the user's own)
    if not disc["titles"] and not st.get("cancel"):
        open_mode, info, disc, tried_modes = try_dvd_modes(cfg, drive, src, min_len, out_dir, info, phase, scan_limit)
    if not disc["titles"] and not st.get("cancel"):
        # nothing to rip: stop here rather than start MakeMKV on a disc it couldn't open
        problem = makemkv_problem(info)
        msg = ("Nothing was ripped: MakeMKV couldn't read any titles"
               + (f" (it said: {problem})" if problem else "")
               + (f", also in its {' and '.join(tried_modes)} DVD opening mode{'s' * (len(tried_modes) > 1)}" if tried_modes else "")
               + ". Clean the disc or try another drive, then rip it again.")
        log(f"{device} [{label}] {msg}")
        append_history(cfg, {
            "finished": dt.datetime.now().isoformat(timespec="seconds"), "drive": device, "disc_label": label,
            "folder": str(out_dir), "titles_saved": 0, "titles_failed": 0,
            "minutes": int((dt.datetime.now() - started).total_seconds() // 60), "status": "check",
        })
        st.update(state="check", pct=0, message=msg, phase="", cancel=False)
        return {}
    import ripfiles
    if ripfiles.unclash(disc):
        log(f"{device} [{label}] MakeMKV's file name template gives several titles the same file name; "
            f"Shelfrip tells them apart itself (MakeMKV Preferences > Advanced > Default output file name "
            f"template: keep {{_t:N2}} at the end)")
    disc.update({
        "drive": device,
        "drive_name": drive["drive_name"],
        "disc_label": label,
        "disc_id": drive.get("disc_id") or "",
        "ripped_at": started.isoformat(timespec="seconds"),
        "min_length_seconds": int(min_len),
    })
    mode_arg = {"dvd_mode": open_mode} if open_mode else {}  # every MakeMKV run opens the disc again
    if open_mode:
        disc["dvd_opening_mode"] = dvd_mode.NAMES[open_mode]
    record_disc_metadata(cfg, device, disc, out_dir)
    n_titles = len(disc["titles"])
    total_min = sum(t.get("duration_seconds", 0) for t in disc["titles"]) // 60
    log(f"{device} [{label}] {n_titles} titles, {total_min} min total. Ripping...")
    st.update(state="ripping", message=f"{n_titles} titles, {total_min} min")

    # 1b. optional: rip each feature or episode only once (dupes.py)
    skipped: dict = {}
    if cfg.get("skip_duplicate_features") and not st.get("cancel"):
        try:
            import dupes
            st["message"] = "Checking for duplicate copies"
            skipped = dupes.plan(disc, cfg, log=log)
        except Exception as exc:
            log(f"{device} [{label}] couldn't check for duplicate copies ({exc}), ripping everything")
            skipped = {}
            for t in disc["titles"]:
                t.pop("skipped_duplicate_of", None)
                t.pop("skip_reason", None)
                t.pop("skip_kind", None)
        kinds = {t["title_id"]: t.get("skip_kind") for t in disc["titles"]}
        for tid, (keep, why) in sorted(skipped.items()):
            log(f"{device} [{label}] not ripping title {tid}: "
                + (why if kinds.get(tid) in ("scene", "play_all") else f"a copy of title {keep} ({why})"))
        if skipped:
            saved_min = sum(t.get("duration_seconds", 0) for t in disc["titles"] if t["title_id"] in skipped) // 60
            saved_gb = sum(t.get("size_bytes") or 0 for t in disc["titles"] if t["title_id"] in skipped) / 1e9
            n_scenes = sum(1 for tid in skipped if kinds.get(tid) == "scene")
            n_plays = sum(1 for tid in skipped if kinds.get(tid) == "play_all")
            n_copies = len(skipped) - n_scenes - n_plays
            if n_copies:
                disc["skipped_duplicates"] = n_copies
            if n_scenes:
                disc["skipped_scenes"] = n_scenes
            if n_plays:
                disc["skipped_play_alls"] = n_plays
            plural = lambda n, one, many: f"{n} {one if n == 1 else many}"
            bits = [plural(n_copies, "duplicate copy", "duplicate copies") if n_copies else "",
                    plural(n_scenes, "scene-by-scene title", "scene-by-scene titles") if n_scenes else "",
                    plural(n_plays, "Play All", "Play Alls") if n_plays else ""]
            what = ", ".join(b for b in bits if b)
            st["message"] = f"{n_titles - len(skipped)} titles to rip ({what} left out)"
            log(f"{device} [{label}] {what} left out ({saved_min} min of video, {saved_gb:.1f} GB)")

    # 1c. optional: wait for you to choose the titles on the drive card (pre-ticked from the plan above)
    import track_selection
    prefs = track_selection.preferences(cfg)
    st["track_preferences"] = prefs
    st["titles"] = title_summary(disc, prefs)  # what's on the disc, for the drive card
    for cb in ON_TITLES:
        try:
            cb(device, label, disc["titles"])
        except Exception as exc:
            log(f"{device}: couldn't update the disc guess ({exc})")
    if (cfg.get("choose_titles") or cfg.get("choose_tracks")) and disc["titles"] and not st.get("cancel"):
        picked = wait_for_picks(device, label, st, disc)
        if picked is None:
            st.update(state="cancelled", message="cancelled", cancel=False, phase="")
            log(f"{device} [{label}] cancelled while choosing titles")
            return {}
        prefs = track_selection.preferences(st["track_preferences"])
        n_out = apply_picks(disc, picked)
        st["titles"] = title_summary(disc, prefs)
        st.update(state="ripping", message=f"{n_titles - n_out} titles to rip ({n_out} left out)")
        log(f"{device} [{label}] ripping {n_titles - n_out} of {n_titles} titles you chose")

    disc["track_preferences"] = prefs
    if prefs["track_filter_enabled"]:
        import split
        if not split.tool(cfg, "mkvmerge"):
            raise RuntimeError("Track selection needs MKVToolNix (mkvmerge). Install it or turn track filtering off.")

    # 2. rip the titles
    last_pct = [-10]
    limit, seen = read_error_limit(cfg), [0]

    def watch(line: str, proc) -> None:
        """Your read-error limit: stop MakeMKV as soon as this disc reaches it."""
        if st.get("stopped_early") or not read_error(line):
            return
        seen[0] += 1
        if seen[0] >= limit:
            e = read_error(line)
            st["stopped_early"] = {"limit": limit, "errors": seen[0], "trigger": e["message"],
                                   "kind": READ_ERROR_KINDS[e["kind"]][0]}
            log(f"{device} [{label}] stopping: {seen[0]} read errors reached your limit of {limit} "
                f"(last: {e['message']})")
            try:
                proc.terminate()
            except (ProcessLookupError, OSError):
                pass

    ripping = {"on_line": watch} if limit else {}
    st.pop("stopped_early", None)

    def progress(frac: float) -> None:
        pct = int(frac * 100)
        st["pct"] = pct
        if pct >= last_pct[0] + 10:
            last_pct[0] = pct - pct % 10
            log(f"{device} [{label}] {last_pct[0]}%")

    def rip_each(titles: list[dict]) -> tuple[int, str]:
        """One makemkvcon run per title. Each run opens and analyses the whole disc again first, so
        progress is weighed by size and a run's own scan doesn't count."""
        total = sum(t.get("size_bytes") or 0 for t in titles) or 1
        rc, outs, before = 0, [], 0
        for t in titles:
            if st.get("cancel") or st.get("stopped_early"):
                break
            try:
                (out_dir / t["output_file"]).unlink(missing_ok=True)  # an unfinished copy
            except OSError:
                pass
            share = (t.get("size_bytes") or 0) / total
            began = time.time() - 2
            r, o = run_makemkv(cfg, [f"--minlength={min_len}", "mkv", src, str(t["title_id"]), str(out_dir)],
                               logfile=out_dir / "rip.log", device=device, on_phase=phase,
                               on_progress=lambda f, b=before / total, s=share: progress(b + f * s), **ripping, **mode_arg)
            claim_new_file(out_dir, t, began, disc)
            before += t.get("size_bytes") or 0
            rc, outs = rc or r, outs + [o]
        return rc, "\n".join(outs)

    # titles already ripped completely by an earlier, interrupted rip are kept, not ripped again
    listed = [t for t in disc["titles"] if t.get("output_file")]
    wanted = [t for t in listed if "skipped_duplicate_of" not in t]
    todo = list(wanted)
    if resume:
        ripfiles.match_files(out_dir, disc, cfg)
        done = [t for t in todo if not track_selection.needs_rerip(out_dir / t["output_file"], prefs)
                and title_complete(cfg, out_dir / t["output_file"], t)]
        todo = [t for t in todo if t not in done]
        log(f"{device} [{label}] continuing an unfinished rip: {len(done)} title(s) already done, "
            f"{len(todo)} to rip")
        st["message"] = f"continuing: {len(done)} done, {len(todo)} to rip"
    one_pass = len(todo) == len(listed) or (not resume and rip_all_cheaper(cfg, disc, todo, listed, scan_secs, out_dir))
    st["bytes_total"] = sum(t.get("size_bytes") or 0 for t in (listed if one_pass else todo))
    st["bytes_base"] = bytes_kept(out_dir, listed if one_pass else todo)
    if one_pass:
        if len(todo) != len(listed):
            log(f"{device} [{label}] ripping every title in one pass and deleting the "
                f"{len(listed) - len(todo)} left out afterwards: quicker than re-reading the disc "
                f"({scan_secs / 60:.1f} min) before each of {len(todo)} titles")
        rc, rip_out = run_makemkv(
            cfg, [f"--minlength={min_len}", "mkv", src, "all", str(out_dir)],
            logfile=out_dir / "rip.log", on_progress=progress, device=device, on_phase=phase, **ripping, **mode_arg,
        )
        if ripfiles.match_files(out_dir, disc, cfg):
            log(f"{device} [{label}] matched the ripped files to their titles by length")
        keep = {t["output_file"] for t in wanted}
        for t in listed:
            if t["output_file"] not in keep:
                try:
                    (out_dir / t["output_file"]).unlink(missing_ok=True)
                except OSError as exc:
                    log(f"{device} [{label}] couldn't delete left-out title {t['title_id']} ({exc})")
        if len(todo) != len(listed):
            rip_out = re.sub(r"\d+ titles? saved(?:, \d+ failed)?", "", rip_out)  # counted below from the files
    else:
        rc, rip_out = rip_each(todo)
        rip_out = re.sub(r"\d+ titles? saved(?:, \d+ failed)?", "", rip_out)  # counted below from the files
    cancelled = st.get("cancel")
    stopped = st.pop("stopped_early", None)
    if stopped:
        # Your read-error limit stopped it: no retry (it would only hit the same errors). What was
        # saved stays for Review; the title MakeMKV was in the middle of is left out of the count.
        disc["stopped_early"] = stopped

    # 2b. a scratched or dirty disc: rip the titles that didn't come out whole once more
    lost = not cancelled and drive_lost(rip_out) and not any(out_dir.glob("*.mkv"))
    if lost:
        log(f"{device} [{label}] MakeMKV couldn't open the {device} drive: it disconnected or the disc was "
            f"taken out. Not retrying; put the disc back in and rip it again")
    if not cancelled and not lost and not stopped and cfg.get("retry_failed_titles", True):
        bad = [t for t in wanted if not title_complete(cfg, out_dir / t["output_file"], t)]
        if bad and read_errors(out_dir / "rip.log")["count"] == 0 and not makemkv_problem(rip_out):
            # MakeMKV saved them without a single read error: a DVD often lists a last cell it then
            # leaves out ("Cells 7-7 were removed from title end"), so the file is shorter than the
            # disc said. Re-reading gives the same file and wasted 24 minutes on a clean disc.
            clean = [t for t in bad if (out_dir / t["output_file"]).exists()
                     and (out_dir / t["output_file"]).stat().st_size > 0]
            if clean:
                log(f"{device} [{label}] {len(clean)} title(s) came out a little shorter than the disc lists, "
                    f"but MakeMKV reported no read errors: kept as they are, not re-read")
                bad = [t for t in bad if t not in clean]
        if bad:
            log(f"{device} [{label}] {len(bad)} title(s) didn't rip cleanly, trying them once more")
            st["message"] = f"retrying {len(bad)} title(s) that had read errors"
            last_pct[0] = -10
            st["bytes_total"] = sum(t.get("size_bytes") or 0 for t in bad)
            st["bytes_base"] = bytes_kept(out_dir, bad)
            _, again = rip_each(bad)
            cancelled = st.get("cancel")
            still = [t for t in bad if not title_complete(cfg, out_dir / t["output_file"], t)]
            rip_out = re.sub(r"\d+ titles? saved(?:, \d+ failed)?", "", rip_out + "\n" + again)
            disc["retried_titles"] = [t["title_id"] for t in bad]
            stopped = st.pop("stopped_early", None)  # the limit counts the retry's read errors too
            if stopped:
                disc["stopped_early"] = stopped
            log(f"{device} [{label}] retry: {len(bad) - len(still)} of {len(bad)} now complete"
                + (f"; {len(still)} still came out shorter than the disc says (read errors in the same "
                   f"place), kept as they are: check them in Review" if still else ""))
    errs = read_errors(out_dir / "rip.log")
    disc["read_errors"], disc["damaged_files"] = errs["count"], errs["files"]
    disc["read_error_kinds"] = errs["kinds"]

    if not cancelled and prefs["track_filter_enabled"]:
        for title in wanted:
            path = out_dir / title["output_file"]
            if path.is_file():
                st.update(state="filtering", message=f"Keeping selected tracks in {path.name}")
                title["retained_streams"] = track_selection.filter_file(
                    path, cfg, prefs, device=device, cancelled=lambda: bool(st.get("cancel")))
        cancelled = st.get("cancel")

    # 3. record what actually landed on disk
    mkvs = {p.name: p.stat().st_size for p in out_dir.glob("*.mkv")}
    for t in disc["titles"]:
        name = t.get("output_file")
        t["ripped"] = bool(name and name in mkvs)
    m = re.search(r"(\d+) titles? saved(?:, (\d+) failed)?", rip_out)
    saved = int(m.group(1)) if m else len(mkvs)
    # Titles left out on purpose (copies, Play Alls, and ones you unticked in the title picker) carry
    # "skipped_duplicate_of"; only a wanted title with no file failed. Counting from dupes.plan's
    # skips alone made every unticked title a "failure" and sent false error reports (12-2026).
    left_out = sum(1 for t in disc["titles"] if "skipped_duplicate_of" in t)
    failed = int(m.group(2) or 0) if m else max(0, n_titles - max(left_out, len(skipped)) - len(mkvs))
    if stopped and not cancelled:  # never "ok": titles after the stop were never ripped
        saved = sum(1 for t in wanted if title_complete(cfg, out_dir / t["output_file"], t))
        failed = len(wanted) - saved
    status = "cancelled" if cancelled else "ok" if rc == 0 and failed == 0 and mkvs and not stopped else "check"
    disc.update({"status": status, "titles_saved": saved, "titles_failed": failed,
                 "finished_at": dt.datetime.now().isoformat(timespec="seconds")})
    problem = "" if status == "ok" else makemkv_problem(rip_out)
    if stopped and not cancelled:
        problem = (f"Stopped early by your read-error limit: {stopped['errors']} read errors reached the limit "
                   f"of {stopped['limit']}. The last one: {stopped['trigger']}")
    if lost:
        problem = (f"MakeMKV couldn't open the {device} drive, so nothing was saved: it may have disconnected, "
                   f"or the disc was taken out. Put the disc back in and rip it again (a USB drive may need a "
                   f"powered hub or another port).")
        disc["drive_lost"] = True
    if problem:
        disc["makemkv_error"] = problem
    if not cancelled:  # a cancelled rip gets no disc_info.json, so it isn't named or filed
        (out_dir / "disc_info.json").write_text(json.dumps(disc, indent=2), encoding="utf-8")

    mins = int((dt.datetime.now() - started).total_seconds() // 60)
    if status == "ok":
        log(f"{device} [{label}] DONE: {saved} titles in {mins} min")
    else:
        log(f"{device} [{label}] FINISHED WITH PROBLEMS: {saved} saved, {failed} failed "
            f"(see {out_dir / 'rip.log'})" + (f". {problem}" if stopped else f". MakeMKV said: {problem}"
                                              if problem else ""))

    append_history(cfg, {
        "finished": disc["finished_at"], "drive": device, "disc_label": label,
        "folder": str(out_dir), "titles_saved": saved, "titles_failed": failed,
        "minutes": mins, "status": status,
    })
    st.update(state="done" if status == "ok" else status, pct=100 if status == "ok" else st.get("pct", 0),
              message=(f"{saved} titles ripped in {mins} min" if status == "ok" else
                       "cancelled" if cancelled else f"{saved} saved, {failed} not ripped. {problem}"
                       if stopped else f"{saved} saved, {failed} failed"
                       + (f". MakeMKV said: {problem}" if problem else ": check rip.log")),
              cancel=False, phase="")
    if not cancelled and not lost and (failed or disc["read_errors"]):  # a lost drive isn't a damaged disc
        note_damaged(cfg, label, out_dir, disc["read_errors"], failed, disc["damaged_files"], problem,
                     disc["read_error_kinds"], disc.get("stopped_early"))
    if cfg.get("eject_when_done", True) and not cancelled:
        try:
            eject(device)
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"{device} couldn't eject after ripping: {exc}")
    for cb in ON_DONE:
        try:
            cb(disc, out_dir)
        except Exception as exc:
            log(f"after-rip step failed: {exc}")
    return disc


# What MakeMKV reports when a read fails, by the drive's own error class (its SCSI sense key, or
# the operating system's error). The label says what was reported; the hint is only a likely
# cause, never proof: a "medium error" is often a scratch, but a worn drive gives them too.
READ_ERROR_KINDS = {
    "medium": ("Medium error", "The drive couldn't read part of the disc. Often a scratch, smudge or disc rot; "
                               "sometimes a dirty or worn drive."),
    "hash": ("Hash check failed", "The data that was read doesn't match the disc's own checksum: part of the file "
                                  "is damaged. Usually the disc."),
    "hardware": ("Drive hardware error", "The drive reported a fault of its own. More likely the drive (or its cable "
                                         "or USB power) than the disc."),
    "illegal_request": ("Drive refused the read", "The drive wouldn't read that sector, often a protected or "
                                                  "unreadable area. Can be the disc, the drive's firmware or copy protection."),
    "not_ready": ("Drive not ready", "The drive stopped answering for a moment: it may have spun down, been "
                                     "disconnected or had the disc moved."),
    "aborted": ("Read aborted", "The drive gave up on the read. Often a timeout on a hard-to-read spot."),
    "os": ("System read error", "The operating system reported the read as failed (an I/O error), without saying why."),
    "other": ("Other read error", "MakeMKV's own words are shown below; Shelfrip couldn't sort this one."),
}
_SENSE_KINDS = (("MEDIUM ERROR", "medium"), ("HARDWARE ERROR", "hardware"), ("ILLEGAL REQUEST", "illegal_request"),
                ("NOT READY", "not_ready"), ("ABORTED COMMAND", "aborted"))
_DISC_FILE = re.compile(r"'?(/?[^'\s,]+\.(?:m2ts|vob|ifo|mpls|bup|ssif|clpi))'?", re.I)


def read_error(line: str) -> dict | None:
    """One read error MakeMKV logged while reading this disc's files, sorted into a kind
    ({kind, detail, file, message}), else None. MakeMKV also logs errors from other drives it
    probes (a music CD in another drive), which name the drive instead of a file: those are left out."""
    kind, f = split_robot_line(line)
    msg = f[3] if kind == "MSG" and len(f) >= 4 else line
    hashed = re.search(r"hash check failed", msg, re.I)
    if not (hashed or line.startswith("MSG:2003,") or re.search(r"occurred while reading|MEDIUM ERROR", msg, re.I)):
        return None
    if hashed:
        m = _DISC_FILE.search(msg)
        if not m:
            return None
    elif not re.search(r"while reading '/", msg):
        return None
    else:
        m = re.search(r"while reading '([^']+)'", msg)
    file = m.group(1) if m else ""
    said = re.search(r"Error '([^']*)'", msg)
    said = said.group(1) if said else msg
    detail, kind = "", "other"
    if hashed:
        kind = "hash"
    else:
        for key, k in _SENSE_KINDS:
            if key in said.upper():
                kind = k
                detail = said.upper().split(key, 1)[1].lstrip(" :-").strip()
                break
        else:
            if re.search(r"OS error|Posix error|I/O (device )?error|Input/output error", said, re.I):
                kind = "os"
                detail = re.sub(r"^\s*(OS|Posix) error\s*-\s*", "", said, flags=re.I).strip()
    return {"kind": kind, "detail": detail[:120], "file": file, "message": msg[:300]}


def read_errors(log_path: Path) -> dict:
    """Read errors MakeMKV reported in rip.log: {count, files, kinds}. kinds has one entry per kind
    of error, most common first: {kind, label, hint, count, files, details, examples}, with
    MakeMKV's own words in examples so an error Shelfrip couldn't sort still says what happened."""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"count": 0, "files": [], "kinds": []}
    found = [e for e in map(read_error, text.splitlines()) if e]
    files, kinds = [], {}
    for e in found:
        f = e["file"]
        if re.search(r"\.(?:m2ts|vob|ifo|mpls)$", f, re.I) and f not in files:
            files.append(f)
        label, hint = READ_ERROR_KINDS[e["kind"]]
        k = kinds.setdefault(e["kind"], {"kind": e["kind"], "label": label, "hint": hint, "count": 0,
                                         "files": [], "details": [], "examples": []})
        k["count"] += 1
        if f and f not in k["files"] and len(k["files"]) < 10:
            k["files"].append(f)
        if e["detail"] and e["detail"] not in k["details"] and len(k["details"]) < 5:
            k["details"].append(e["detail"])
        if e["message"] not in k["examples"] and len(k["examples"]) < 3:
            k["examples"].append(e["message"])
    order = sorted(kinds.values(), key=lambda k: (-k["count"], k["kind"] == "other"))
    return {"count": len(found), "files": files[:20], "kinds": order}


def read_error_limit(cfg: dict) -> int:
    """Stop a disc once this many read errors come up while ripping it (0 = never, the default)."""
    try:
        return max(0, int(cfg.get("stop_after_read_errors") or 0))
    except (TypeError, ValueError):
        return 0


DAMAGED = "damaged_discs.json"


def note_damaged(cfg: dict, label: str, folder: Path, errors: int, failed: int, files: list[str],
                 problem: str = "", kinds: list[dict] | None = None, stopped: dict | None = None) -> None:
    """Remember a disc that had read errors, for the list on the Drives tab: how many, of which
    kinds (read_errors), and whether your read-error limit stopped it early."""
    p = Path(cfg["output_root"]) / DAMAGED
    try:
        rows = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        rows = []
    rows = [r for r in rows if r.get("label") != label]
    rows.append({"label": label, "folder": folder.name, "when": dt.datetime.now().isoformat(timespec="minutes"),
                 "read_errors": errors, "titles_failed": failed, "files": files, "problem": problem,
                 "error_kinds": kinds or [], "stopped_early": stopped or None})
    try:
        p.write_text(json.dumps(rows[-200:], indent=2), encoding="utf-8")
    except OSError:
        pass


def cancel(device: str) -> bool:
    """Stop the rip running on a drive. Its partial folder is left for you to delete."""
    proc = PROCS.get(device)
    if not proc:
        if STATUS.get(device, {}).get("state") == "filtering":
            STATUS[device]["cancel"] = True
            return True
        if device in PICKS:  # waiting for you to choose titles: nothing is running yet
            STATUS.setdefault(device, {})["cancel"] = True
            PICKS[device]["event"].set()
            log(f"{device} rip cancelled")
            return True
        return False
    STATUS.setdefault(device, {})["cancel"] = True
    try:
        proc.terminate()
    except ProcessLookupError:
        pass
    log(f"{device} rip cancelled")
    return True


def already_ripped(cfg: dict, label: str, drive: dict | None = None) -> str:
    """Folder name of an earlier rip of this disc that's waiting for review (or filed), else ''.

    A rip that saved nothing (the drive dropped out, every title failed) doesn't count, so
    putting the disc back in rips it again instead of saying it's already done. Neither does
    a rip of another disc with the same label (disc 1 when disc 2 is in the drive).
    """
    root = Path(cfg["output_root"])
    prefix = safe_folder_name(label) + "__"
    for base in (root, root / "_Filed"):
        try:
            for d in base.iterdir():
                if d.is_dir() and d.name.startswith(prefix) and (d / "disc_info.json").exists():
                    if saved_nothing(d) or not same_disc(d, drive):
                        continue
                    return d.name
        except OSError:
            pass
    return ""


def saved_nothing(folder: Path) -> bool:
    """True when this rip folder's disc_info.json says no title was saved and no MKV is there."""
    try:
        info = json.loads((folder / "disc_info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False  # can't tell: treat as a real rip, the safe side for "don't rip twice"
    if info.get("stopped_early"):
        return False  # your read-error limit stopped it: rip it again only when you click Rip again
    return info.get("titles_saved") == 0 and not any(folder.glob("*.mkv"))


ON_LOW_SPACE: list = []   # app.py: alert when a rip is held back for space
ON_CHOOSE: list = []      # app.py: a disc is waiting for you to choose its titles, (device, label)
ON_ERROR: list = []       # app.py: a rip that crashed, (device, label, error), to offer an error report


def low_space(cfg: dict, d: dict) -> str:
    """A sentence if the rip folder's drive is too full to start this disc, else ''."""
    need_gb = 2 if d.get("audio") else float(cfg.get("min_free_gb_rips", 60))
    try:
        free = shutil.disk_usage(cfg["output_root"]).free / 1e9
    except OSError:
        return ""
    if free < need_gb:
        return (f"Not ripped yet: only {free:.0f} GB free in {cfg['output_root']} (keeps {need_gb:.0f} GB free). "
                f"File or discard some rips and it starts by itself.")
    return ""


def rip_loaded(cfg: dict, busy: set[str], finished: dict[str, str],
               notify_locked: bool = True, force: set[str] | None = None,
               skip=None, outcomes: list[dict] | None = None) -> list[threading.Thread]:
    """Start a rip on every loaded drive that isn't already busy.

    Drives being ripped by another window (fresh lock file) are left alone, and so are
    drives you've hidden.

    `finished` remembers which disc each drive last ripped (its disc_key), so a disc that
    didn't eject isn't ripped twice. It's cleared once the drive is empty, and a different
    disc with the same label doesn't match it.
    """
    threads = []
    def report(d, state, message):
        if outcomes is not None:
            outcomes.append({"device": d["device"], "label": d.get("disc_label", ""),
                             "state": state, "message": message})
    for d in scan_drives(cfg):
        dev = d["device"]
        if d.get("hidden"):
            continue
        if not d["loaded"]:
            finished.pop(dev, None)
            report(d, "skipped", "No disc loaded.")
            continue
        if d.get("access_error"):
            log(d["access_error"])
            STATUS[dev] = {"label": d["disc_label"], "state": "error", "message": d["access_error"]}
            report(d, "failed", d["access_error"])
            continue
        key = disc_key(d)
        if dev in busy or same_key(finished.get(dev), key):
            report(d, "skipped", "Already ripping." if dev in busy else "Already handled; use Rip again to retry.")
            continue
        forced = force is not None and dev in force
        checks = None if forced else skip
        if not forced and already_ripped(cfg, d["disc_label"], d):  # still in the drive while you review it
            finished[dev] = key
            report(d, "skipped", "Already ripped; open Review or use Rip again.")
            continue
        short = low_space(cfg, d)
        if short:  # leave it in the drive; it's ripped once there's room again
            st = STATUS.setdefault(dev, {})
            if st.get("state") != "low_space" or st.get("label") != d["disc_label"]:
                log(f"{dev} [{d['disc_label']}] {short}")
                for cb in ON_LOW_SPACE:
                    cb(short)
            STATUS[dev] = {"label": d["disc_label"], "state": "low_space", "message": short}
            report(d, "failed", short)
            continue
        if same_disc_elsewhere(cfg, d, busy):
            # a busy drive can briefly lose its letter and show up again as \\Device\\CdRom0:
            # that's the same disc, already being ripped, not a new drive
            if not same_key(finished.get(dev), key):
                log(f"{dev} [{d['disc_label']}] is the disc already being ripped in another drive, skipping.")
            finished[dev] = key
            report(d, "skipped", "This disc is already ripping in another drive.")
            continue
        lock = acquire_lock(cfg, d)
        if lock is None:
            if notify_locked:
                log(f"{dev} [{d['disc_label']}] is already being ripped by another window, skipping.")
            finished[dev] = key
            report(d, "skipped", "Already ripping in another window.")
            continue
        busy.add(dev)
        finished[dev] = key

        def worker(drive=d, lock=lock, checks=checks):
            stop = threading.Event()
            threading.Thread(target=heartbeat, args=(lock, stop), daemon=True).start()
            try:
                # The check before ripping (e.g. "is it in Plex already?") reads the disc, which can
                # be slow, so it runs here: one slow drive doesn't hold up the others.
                if checks:
                    STATUS[drive["device"]] = {"label": drive["disc_label"], "state": "scanning",
                                               "message": "Checking the disc"}
                    if checks(drive):
                        return
                rip_disc(cfg, drive)
            except Exception as exc:  # keep the other drives going
                import traceback
                log(f"{drive['device']} ERROR: {exc}\n" + traceback.format_exc())
                STATUS.setdefault(drive["device"], {}).update(state="error", message=str(exc))
                for cb in ON_ERROR:
                    try:
                        cb(drive["device"], drive["disc_label"], str(exc))
                    except Exception as cb_exc:
                        applog.warn("rip_all.worker", "a rip-failed callback failed",
                                    device=drive["device"], label=drive["disc_label"], callback=getattr(cb, "__name__", cb), error=cb_exc)
            finally:
                stop.set()
                try:
                    lock.unlink()
                except OSError:
                    pass
                busy.discard(drive["device"])

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        threads.append(t)
        report(d, "started", "Started checking the disc; follow its drive card for progress.")
    return threads


def main() -> None:
    ap = argparse.ArgumentParser(description="Rip all loaded discs with MakeMKV.")
    ap.add_argument("--watch", action="store_true",
                    help="keep running and rip each new disc as it's inserted")
    ap.add_argument("--list", action="store_true", help="just list drives and discs")
    args = ap.parse_args()

    cfg = load_config()
    paths.make_folder(cfg["output_root"], "the rip folder")

    if args.list:
        for d in scan_drives(cfg):
            state = f"disc: {d['disc_label']}" if d["loaded"] else "empty"
            if d["loaded"] and drive_locked(cfg, d["device"]):
                state += "  (ripping now)"
            if d.get("hidden"):
                state += "  (hidden: not ripped from)"
            print(f"{d['device']:4} {d['drive_name']:40} {state}")
        return

    busy: set[str] = set()
    finished: dict[str, str] = {}
    if not args.watch:
        threads = rip_loaded(cfg, busy, finished)
        if not threads:
            log("No new discs to rip (drives are empty or already being ripped by another window).")
            return
        log(f"Ripping {len(threads)} disc(s) in parallel...")
        for t in threads:
            t.join()
        log("All done.")
        return

    log("Watch mode: insert discs any time. Press Ctrl+C to stop.")
    try:
        while True:
            rip_loaded(cfg, busy, finished)
            time.sleep(cfg["watch_poll_seconds"])
    except KeyboardInterrupt:
        if busy:
            log(f"Stopping. Still ripping: {', '.join(sorted(busy))} (those rips will be cut off).")
        else:
            log("Stopped.")


if __name__ == "__main__":
    main()
