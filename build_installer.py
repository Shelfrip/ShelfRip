r"""
build_installer.py - makes the Shelfrip installer you give to other people.

Run "Build Installer.bat" (it runs this). It:
  1. installs PyInstaller (one time),
  2. builds installer\dist\Shelfrip\ : Shelfrip.exe with Python and the whole app inside,
  3. zips that folder as a portable copy, and
  4. if Inno Setup 6 is installed, makes installer\Shelfrip Setup <version>.exe from installer.iss.

Inno Setup is free: https://jrsoftware.org/isdl.php (or: winget install JRSoftware.InnoSetup).
Your settings and any copy you run from the scripts aren't touched.

In a git checkout it builds from the last commit (exported to installer\source), never from files
you've changed but not committed, so a local paths.py with your own defaults isn't bundled.
Add --from-folder to build from the folder exactly as it is.
"""

from __future__ import annotations

import os
import re
import shutil
import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent   # where the sources are read from (see clean_source)
OUT = HERE / "installer"
NAME = "Shelfrip"
MODULES = ["app", "web", "desktop_lifecycle", "updates", "diagnostics", "disc_lookup", "notifications", "rip_progress", "library_reports", "ripper", "settings", "setup_checks",
           "review", "identify", "library_browser", "anidb", "tvdb", "metadata_plan", "rip_all", "split", "music", "plex", "extras", "discdb",
           "catalog", "crosscheck", "naming", "paths", "community", "desktop", "progress", "health", "tidy", "dupes", "trouble", "importer", "ripfiles",
           "subcheck", "epmatch", "refsubs", "handbrake", "processes", "background", "supporting",
           "track_selection", "linux_support", "linux_tray", "linux_keyring", "linux_window", "linux_install", "linux_update",
           "macos_desktop", "macos_keyring", "macos_native", "macos_support"]
PORTABLE_NOTE = ("This file makes Shelfrip portable: it keeps your settings, shelf and disc database in this\r\n"
                 "folder instead of %APPDATA%\\Shelfrip. Delete it to use the same settings as an installed Shelfrip.\r\n")
SHIP = ["README.md", "LICENSE.txt", "THIRD-PARTY-NOTICES.txt", "docs/anidb.md", "docs/tvdb.md"]


def clean_source() -> Path:
    """The last commit, exported to installer\\source, so uncommitted local changes (your own
    paths.py defaults) never end up in the build. The folder itself when it isn't a git checkout."""
    if "--from-folder" in sys.argv or not (HERE / ".git").exists():
        return HERE
    try:
        changed = subprocess.run(["git", "-C", str(HERE), "status", "--porcelain", "--untracked-files=no"],
                                 capture_output=True, text=True, check=True).stdout.split("\n")
        tar = subprocess.run(["git", "-C", str(HERE), "archive", "--format=tar", "HEAD"],
                             capture_output=True, check=True).stdout
        head = subprocess.run(["git", "-C", str(HERE), "log", "-1", "--format=%h %s"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"! couldn't export the last commit with git ({exc}); building from the folder as it is")
        return HERE
    src = OUT / "source"
    shutil.rmtree(src, ignore_errors=True)
    src.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        try:
            t.extractall(src, filter="data")
        except TypeError:  # Python before 3.12
            t.extractall(src)
    print(f"Building from the last commit: {head}")
    changed = [c[3:] for c in changed if c.strip()]
    if changed:
        print("  Not included (changed but not committed): " + ", ".join(changed))
    if (HERE / "icon.ico").exists():
        shutil.copy2(HERE / "icon.ico", src / "icon.ico")
    return src


def version() -> str:
    return re.search(r'APP_VERSION = "([^"]+)"', (HERE / "paths.py").read_text(encoding="utf-8")).group(1)


def run(cmd: list[str]) -> None:
    print(">", " ".join(f'"{c}"' if " " in c else c for c in cmd))
    subprocess.run(cmd, check=True)


def find_iscc() -> str | None:
    found = shutil.which("ISCC") or shutil.which("iscc")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if base and Path(base, "Inno Setup 6", "ISCC.exe").is_file():
            return str(Path(base, "Inno Setup 6", "ISCC.exe"))
    return None


def main() -> int:
    global HERE
    HERE = clean_source()
    ver = version()
    print(f"Building {NAME} {ver}")
    if "--skip-pip" not in sys.argv:
        run([sys.executable, "-m", "pip", "install", "--upgrade", "pyinstaller"])
    dist, work = OUT / "dist", OUT / "work"
    for d in (dist, work):
        shutil.rmtree(d, ignore_errors=True)
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed", "--name", NAME,
           "--distpath", str(dist), "--workpath", str(work), "--specpath", str(work),
           "--paths", str(HERE), "--add-data", f"{HERE / 'review.html'}{os.pathsep}."]
    for m in MODULES:
        cmd += ["--hidden-import", m]
    icon = HERE / "icon.ico"
    if not icon.exists():
        sys.path.insert(0, str(HERE))
        import desktop  # draws the Shelfrip mark
        desktop.write_icon(icon)
    cmd += ["--icon", str(icon)]
    run(cmd + [str(HERE / "launcher.py")])

    app_dir = dist / NAME
    for f in SHIP:
        if (HERE / f).exists():
            (app_dir / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(HERE / f, app_dir / f)
    for tool in ("mkvtoolnix", "cyanrip"):  # empty folders (with how-to) for portable tool copies
        (app_dir / "tools" / tool).mkdir(parents=True, exist_ok=True)
        if (HERE / "tools" / tool / "README.txt").exists():
            shutil.copy2(HERE / "tools" / tool / "README.txt", app_dir / "tools" / tool / "README.txt")
    leftovers = [p.name for p in app_dir.glob("*.py")]
    if leftovers:  # the built-in copy must be the one that runs
        print(f"! unexpected .py files in the build: {leftovers}")
        return 1

    zip_base = OUT / f"{NAME} {ver} (portable)"
    shutil.make_archive(str(zip_base), "zip", dist, NAME)
    with zipfile.ZipFile(f"{zip_base}.zip", "a") as z:  # only the zip is portable, not the installer
        z.writestr(f"{NAME}/portable.txt", PORTABLE_NOTE)
    print(f"Portable copy: {zip_base}.zip")

    if "--no-installer" in sys.argv:
        return 0
    iscc = find_iscc()
    if not iscc:
        print("\nInno Setup 6 isn't installed, so only the portable zip was made.\n"
              "Install it from https://jrsoftware.org/isdl.php (or: winget install JRSoftware.InnoSetup),\n"
              "then run Build Installer.bat again to get the Setup exe.")
        return 0
    run([iscc, f"/DAppVersion={ver}", f"/DSourceDir={app_dir}", f"/DOutputDir={OUT}", str(HERE / "installer.iss")])
    print(f"\nInstaller: {OUT / f'{NAME} Setup {ver}.exe'}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        print(f"\nThe build failed ({exc}). Copy the messages above to Claude.")
        sys.exit(1)
