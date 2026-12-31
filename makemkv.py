"""MakeMKV robot protocol parsing and subprocess execution."""
from __future__ import annotations

import csv
import os
import subprocess
import sys
import threading
from pathlib import Path
import applog

# MakeMKV attribute ids (from makemkvcon's robot-mode "-r" output)
AP_NAME = 2
AP_CHAPTER_COUNT = 8
AP_DURATION = 9
AP_DISK_SIZE = 10
AP_DISK_SIZE_BYTES = 11
AP_SOURCE_FILE = 16
AP_SEGMENTS_MAP = 26
AP_OUTPUT_FILE = 27
AP_LANG_CODE = 28
AP_VOLUME_NAME = 32
AP_STREAM_TYPE = 1
AP_CODEC_SHORT = 6
AP_RESOLUTION = 19

DRIVE_LOADED = 2  # DRV state value meaning "disc inserted and readable"



def split_robot_line(line: str) -> tuple[str, list[str]]:
    """'TINFO:0,2,0,"Name, with comma"' -> ('TINFO', ['0','2','0','Name, with comma'])"""
    if ":" not in line:
        return "", []
    kind, rest = line.split(":", 1)
    fields = next(csv.reader([rest], skipinitialspace=False), [])
    return kind.strip(), fields


def parse_drives(output: str) -> list[dict]:
    """Drives from MakeMKV's robot output (DRV lines): device letter, drive name, disc label,
    and whether a disc is loaded."""
    drives = []
    for line in output.splitlines():
        kind, f = split_robot_line(line)
        if kind != "DRV" or len(f) < 7:
            continue
        index, state = int(f[0]), int(f[1])
        drive_name, disc_label, device = f[4], f[5], f[6]
        if not drive_name and not device:
            continue  # empty slot
        drives.append({
            "index": index,
            "loaded": state == DRIVE_LOADED,
            "drive_name": drive_name,
            "disc_label": disc_label,
            "device": device.rstrip("\\"),  # "D:" on Windows
        })
    return drives


def hms_to_seconds(s: str) -> int:
    parts = [int(p) for p in s.split(":") if p.isdigit()]
    total = 0
    for p in parts:
        total = total * 60 + p
    return total


def parse_disc_info(output: str) -> dict:
    """Titles, lengths, sizes, chapters, playlists and streams from `makemkvcon info` robot
    output (CINFO / TINFO / SINFO lines), as the dict saved in disc_info.json."""
    disc: dict = {"titles": {}}
    for line in output.splitlines():
        kind, f = split_robot_line(line)
        if kind == "CINFO" and len(f) >= 3:
            attr, value = int(f[0]), f[2]
            if attr == AP_NAME:
                disc["name"] = value
            elif attr == AP_VOLUME_NAME:
                disc["volume_label"] = value
        elif kind == "TINFO" and len(f) >= 4:
            tid, attr, value = int(f[0]), int(f[1]), f[3]
            t = disc["titles"].setdefault(tid, {"title_id": tid, "streams": []})
            if attr == AP_NAME:
                t["name"] = value
            elif attr == AP_CHAPTER_COUNT:
                t["chapters"] = int(value or 0)
            elif attr == AP_DURATION:
                t["duration"] = value
                t["duration_seconds"] = hms_to_seconds(value)
            elif attr == AP_DISK_SIZE:
                t["size"] = value
            elif attr == AP_DISK_SIZE_BYTES:
                t["size_bytes"] = int(value or 0)
            elif attr == AP_SOURCE_FILE:
                t["source_file"] = value  # e.g. 00800.mpls - useful for matching extras
            elif attr == AP_SEGMENTS_MAP:
                t["segments"] = value
            elif attr == AP_OUTPUT_FILE:
                t["output_file"] = value
        elif kind == "SINFO" and len(f) >= 5:
            tid, sid, attr, value = int(f[0]), int(f[1]), int(f[2]), f[4]
            t = disc["titles"].setdefault(tid, {"title_id": tid, "streams": []})
            while len(t["streams"]) <= sid:
                t["streams"].append({})
            s = t["streams"][sid]
            if attr == AP_STREAM_TYPE:
                s["type"] = value
            elif attr == 2:
                s["name"] = value          # e.g. "Surround 5.1", or a commentary title
            elif attr == 3:
                s["lang3"] = value         # e.g. "eng"
            elif attr == 4:
                s["lang_name"] = value
            elif attr == 13:
                s["bitrate"] = value
            elif attr == 14:
                s["channels"] = int(value or 0) if str(value).isdigit() else 0
            elif attr == 22:
                s["flags"] = int(value or 0) if str(value).isdigit() else 0   # 1/2 = director's comments
            elif attr == 30:
                s["desc"] = value          # e.g. "DTS-HD MA Surround 5.1 English"
            elif attr == AP_CODEC_SHORT:
                s["codec"] = value
            elif attr == AP_LANG_CODE:
                s["lang"] = value
            elif attr == AP_RESOLUTION:
                s["resolution"] = value
    disc["titles"] = [disc["titles"][k] for k in sorted(disc["titles"])]
    return disc


_JOB = None


def end_with_us(proc: subprocess.Popen) -> None:
    """Windows: make this MakeMKV process end when Shelfrip closes. Otherwise closing the window
    leaves makemkvcon ripping in the background, holding the drive, with nothing watching it."""
    global _JOB
    if os.name != "nt":
        return
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        if _JOB is None:
            class Basic(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32),
                            ("SchedulingClass", ctypes.c_uint32)]

            class Extended(ctypes.Structure):
                _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]

            job = k32.CreateJobObjectW(None, None)
            info = Extended()
            info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not job or not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                _JOB = 0
                applog.warn("makemkv.end_with_us", "Windows refused the job object, so MakeMKV may keep running if Shelfrip crashes",
                            once=True, error_code=ctypes.GetLastError() if hasattr(ctypes, "GetLastError") else "")
                return
            _JOB = job  # the handle stays open while we run; Windows closes it (and the job) when we exit
        if _JOB:
            k32.AssignProcessToJobObject(_JOB, ctypes.c_void_p(int(proc._handle)))  # type: ignore[attr-defined]
    except Exception as exc:
        applog.warn("makemkv.end_with_us", "could not tie MakeMKV to Shelfrip, so it may keep running if Shelfrip crashes",
                    once=True, error=exc)


DVD_MODE_HOLD = 600  # seconds the other drives wait at most for a disc opening in another DVD mode
SAVE_PHASES = {5024, 5017}  # PRGT "Saving all titles to MKV files" / PRGC "Saving to MKV file"


def run_makemkv(cfg: dict, args: list[str], logfile: Path | None = None,
                on_progress=None, device: str = "", on_phase=None, timeout: float = 0, *, processes_by_device: dict, attach_process=end_with_us,
                on_line=None, dvd_mode: str = "") -> tuple[int, str]:
    """Run makemkvcon in robot mode. on_progress(fraction) gets the saving progress only: before it
    saves, every `mkv` run opens and analyses the whole disc again, and MakeMKV's progress bar runs
    through that too (that's how a rip could sit at 83% with nothing written). on_phase(name) gets
    what MakeMKV is doing meanwhile ("Opening Blu-ray disc", "Analyzing seamless segments", ...).
    on_line(line, proc) sees every other line as it arrives (used to stop a disc early on read errors).
    dvd_mode ("celltrim", "cellfull") opens a DVD in that MakeMKV DVD opening mode (dvd_mode.py):
    the user's own mode is put back as soon as MakeMKV has opened the disc."""
    cmd = [cfg["makemkvcon_path"], "-r", "--progress=-same"] + args
    import dvd_mode as dvdmode
    import processes
    applied = None
    if dvd_mode and dvd_mode != "auto":
        applied = dvdmode.Applied(dvd_mode)
        applied.apply()
    elif "disc:9999" not in args:  # listing the drives opens no disc, so it needn't wait
        dvdmode.wait_turn()
    try:
        proc = processes.spawn(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except BaseException:
        if applied:
            applied.release()
        raise
    attach_process(proc)
    release_cap = None
    if applied:  # a disc that never opens mustn't keep the other drives waiting
        release_cap = threading.Timer(DVD_MODE_HOLD, applied.release)
        release_cap.daemon = True
        release_cap.start()
    if timeout:  # e.g. listing the drives: don't wait forever on a drive that's stuck on a bad disc
        # POSIX owns the rip through a supervisor: let it stop the whole process group.
        stop = proc.terminate if sys.platform.startswith("linux") or sys.platform == "darwin" else proc.kill
        killer = threading.Timer(timeout, lambda: proc.poll() is None and stop())
        killer.daemon = True
        killer.start()
    if device:
        processes_by_device[device] = proc
    lines = []
    phase = {"seen": False, "saving": False}
    fh = open(logfile, "a", encoding="utf-8") if logfile else None
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.rstrip("\r\n")
            if applied and dvdmode.opened(line, phase["saving"]):
                applied.release()
            if line.startswith(("PRGT:", "PRGC:")):
                _, f = split_robot_line(line)
                try:
                    code = int(f[0])
                except (ValueError, IndexError):
                    code = 0
                name = f[2] if len(f) > 2 else ""
                if line.startswith("PRGT:"):
                    phase["seen"] = True
                    phase["saving"] = code in SAVE_PHASES or "saving" in name.lower()
                elif code in SAVE_PHASES:
                    phase["saving"] = True
                if on_phase:
                    on_phase("" if phase["saving"] else name)
            if line.startswith("PRGV:"):
                if on_progress and (phase["saving"] or not phase["seen"]):
                    _, f = split_robot_line(line)
                    try:
                        cur, total, mx = (int(x) for x in f[:3])
                        on_progress(total / mx if mx else 0)
                    except ValueError:
                        pass
                continue  # don't bloat logs with progress ticks
            lines.append(line)
            if fh:
                fh.write(line + "\n")
            if on_line:
                on_line(line, proc)
    finally:
        if timeout:
            killer.cancel()
        proc.wait()
        if applied:
            release_cap.cancel()
            applied.release()
        proc.stdout.close()
        if device:
            processes_by_device.pop(device, None)
        if fh:
            fh.close()
    return proc.returncode, "\n".join(lines)


