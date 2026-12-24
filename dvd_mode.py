"""MakeMKV's DVD opening mode (Preferences > DVD > "DVD opening mode"), for discs Auto can't open.

Some DVDs (The Matrix, issue #119) make MakeMKV say "Failed to open disc" in its default Auto
mode, yet open fine in CellTrim or CellFull. makemkvcon has no command-line option for this: it
reads the same `dvd_SPRemoveMethod` setting the MakeMKV window saves, from the registry
(HKCU\\Software\\MakeMKV) on Windows and from ~/.MakeMKV/settings.conf elsewhere.

So for such a disc Shelfrip sets the mode, starts makemkvcon, and puts the user's own setting back
as soon as MakeMKV has opened the disc. A lock keeps other drives from starting MakeMKV while the
mode is changed, so their discs still open in the user's mode. A note in the data folder records
the user's setting until it is put back, so a crash in between can't leave MakeMKV changed.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

import paths

KEY = "dvd_SPRemoveMethod"
# The values in the order of MakeMKV's menu. CellTrim = "2" is what MakeMKV itself writes;
# the others follow the menu order (Auto, CellWalk, CellTrim, CellFull).
MODES = {"auto": "0", "cellwalk": "1", "celltrim": "2", "cellfull": "3"}
NAMES = {"auto": "Auto", "cellwalk": "CellWalk", "celltrim": "CellTrim", "cellfull": "CellFull"}
FALLBACKS = ("celltrim", "cellfull")  # tried in turn when Auto can't open a DVD
REG_PATH = r"Software\MakeMKV"
NOTE = "makemkv_dvd_mode.json"

REGISTRY = os.name == "nt"  # Windows MakeMKV keeps its settings in the registry
LOCK = threading.Lock()  # held from changing the mode until MakeMKV has opened the disc


def settings_file() -> Path:
    return Path.home() / ".MakeMKV" / "settings.conf"


def note_path() -> Path:
    return paths.DATA_DIR / NOTE


def read_value() -> str | None:
    """The saved dvd_SPRemoveMethod, or None when the user never changed it (Auto)."""
    if REGISTRY:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as key:
                value, _ = winreg.QueryValueEx(key, KEY)
                return str(value)
        except OSError:
            return None
    try:
        text = settings_file().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(rf'^\s*{KEY}\s*=\s*"?([^"\r\n]*)"?\s*$', text, re.M)
    return m.group(1).strip() if m else None


def write_value(value: str | None) -> None:
    """Save dvd_SPRemoveMethod; None removes it again (MakeMKV then uses Auto)."""
    if REGISTRY:
        import winreg
        if value is None:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, KEY)
            except FileNotFoundError:
                pass
            return
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_PATH) as key:  # MakeMKV saves strings
            winreg.SetValueEx(key, KEY, 0, winreg.REG_SZ, value)
        return
    path = settings_file()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        lines = []
    pattern = re.compile(rf"^\s*{KEY}\s*=")
    kept = [line for line in lines if not pattern.match(line)]
    if value is not None:
        kept.append(f'{KEY} = "{value}"')
    if value is None and not path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".shelfrip")
    tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    os.replace(tmp, path)


def recover() -> None:
    """Put back the user's mode if Shelfrip stopped before it could (the note is still there).
    Call with LOCK held, or before any rip starts."""
    note = note_path()
    try:
        saved = json.loads(note.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    try:
        write_value(saved.get("original") if isinstance(saved, dict) else None)
        note.unlink()
    except OSError:
        pass


class Applied:
    """The changed mode for one makemkvcon start. release() puts the user's mode back (once)."""

    def __init__(self, mode: str):
        self.mode = mode
        self.released = threading.Event()
        self.original: str | None = None
        self._once = threading.Lock()

    def apply(self) -> None:
        LOCK.acquire()
        try:
            recover()
            self.original = read_value()
            note_path().parent.mkdir(parents=True, exist_ok=True)
            note_path().write_text(json.dumps({"original": self.original, "mode": self.mode}), encoding="utf-8")
            write_value(MODES[self.mode])
        except BaseException:
            self._restore()
            LOCK.release()
            self.released.set()
            raise

    def _restore(self) -> None:
        try:
            write_value(self.original)
            note_path().unlink(missing_ok=True)
        except OSError:
            pass

    def release(self) -> None:
        with self._once:
            if self.released.is_set():
                return
            self.released.set()
        self._restore()
        LOCK.release()


def wait_turn() -> None:
    """A normal MakeMKV start waits while another drive has the mode changed."""
    with LOCK:
        recover()


# makemkvcon has opened the disc and read its titles once it prints these
OPENED = ("TCOUNT:", "TINFO:", "CINFO:")


def opened(line: str, saving: bool) -> bool:
    return saving or line.startswith(OPENED)


def is_dvd(info_text: str, root: str | None) -> bool:
    """Whether the disc is a DVD: from its VIDEO_TS folder, else from what MakeMKV said."""
    if root:
        r = Path(root)
        if (r / "BDMV").is_dir():
            return False
        if (r / "VIDEO_TS").is_dir():
            return True
    return bool(re.search(r"\bDVD\b", info_text)) and not re.search(r"Blu-ray|BD-ROM|\bBDMV\b", info_text, re.I)

