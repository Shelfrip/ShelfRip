"""Redacted diagnostic archives for support requests."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

import desktop
import health
import paths


def make_problem_report(cfg: dict, rip_root: Path, *, installed: bool, setup_check, drive_state) -> Path:
    """A zip of the logs and settings (keys removed) to send when asking for help."""
    import platform
    import zipfile
    secret = ("key", "token", "secret", "password", "notify_url", "install_id")
    safe_cfg = {k: ("(removed)" if any(s in k.lower() for s in secret) and v else v) for k, v in cfg.items()}
    out_dir = paths.DATA_DIR / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / f"Shelfrip report {time.strftime('%Y-%m-%d %H%M')}.zip"
    info = [f"Shelfrip {paths.APP_VERSION}", f"Python {platform.python_version()} on {platform.platform()}",
            f"Frozen: {bool(getattr(sys, 'frozen', False))}, installed: {installed}", "", "Setup:"]
    try:
        info += [f"  {x['name']}: {'ok' if x['ok'] else 'NOT OK'} ({x['detail']})" for x in setup_check()]
    except Exception as exc:
        info.append(f"  couldn't check: {exc}")
    try:
        state = drive_state()
        info += ["", "Drives:"] + [f"  {d['device']} {d.get('label') or '(empty)'}: {d.get('state') or ''} "
                                   f"{d.get('message') or ''} {d.get('stuck') or ''}" for d in state["drives"]]
        info += [f"  {d['device']} hidden" for d in state.get("hidden_drives") or []]
    except Exception:
        pass
    try:
        info += ["", "Rip folder:"] + [f"  {d.name}  {sum(f.stat().st_size for f in d.rglob('*') if f.is_file()) / 1e9:.1f} GB"
                                       for d in sorted(rip_root.iterdir()) if d.is_dir() and not d.name.startswith("_")]
    except Exception:
        pass
    try:
        info += ["", f"MakeMKV window open: {health.makemkv_window_open()}; "
                     f"makemkvcon left over from before: {len(health.leftovers())}"]
    except Exception:
        pass
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("about.txt", "\n".join(info))
        z.writestr("config (keys removed).json", json.dumps(safe_cfg, indent=2))
        try:  # MakeMKV's own output for the latest rips: what it read, and any error it gave
            recent = sorted([d for d in rip_root.iterdir() if d.is_dir() and (d / "makemkv_info.txt").exists()]
                            + [d for d in (rip_root / "_Filed").glob("*") if (d / "makemkv_info.txt").exists()],
                            key=lambda d: (d / "makemkv_info.txt").stat().st_mtime, reverse=True)[:3]
            for d in recent:
                for name in ("rip.log", "makemkv_info.txt", "disc_info.json"):
                    f = d / name
                    if f.exists():
                        z.writestr(f"rips/{d.name}/{name}", f.read_bytes()[-3_000_000:])
        except OSError:
            pass
        for f, name in ((desktop.LOG_PATH, "shelfrip.log"), (desktop.LOG_PATH.with_suffix(".old.log"), "shelfrip.old.log"),
                        (rip_root / "disc_ripper.log", "disc_ripper.log"), (rip_root / "rip_history.csv", "rip_history.csv"),
                        (rip_root / "damaged_discs.json", "damaged_discs.json")):
            try:
                if f.exists():
                    data = f.read_bytes()
                    z.writestr(name, data[-3_000_000:])
            except OSError:
                pass
    return dst
