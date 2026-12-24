"""Desktop and phone notification delivery; no application runtime is started on import."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import urllib.request

import desktop
import paths
import progress
from pathlib import Path
import applog


def brrr_url(value: str) -> str:
    """Accept only a shared or device webhook copied from the brrr app."""
    url = value.strip()
    if not re.fullmatch(r"https://api\.brrr\.now/v1/[A-Za-z0-9_-]+", url) or url.endswith("/send"):
        raise ValueError("Paste the full webhook from the brrr app: https://api.brrr.now/v1/your-secret")
    return url


def notify(title: str, text: str, cfg: dict, *, tray) -> None:
    """A desktop notification and optional ntfy/brrr pushes. Delivery runs in the background."""
    if not cfg.get("notifications", True):
        return

    def run():
        current_tray = tray()
        if current_tray and current_tray.notify(title, text):
            pass
        elif os.name == "nt":
            esc = lambda x: str(x).replace("'", "''").replace("&", "and").replace("<", "").replace(">", "")
            ps = (
                "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
                "$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
                f"$t = $x.GetElementsByTagName('text'); $t.Item(0).AppendChild($x.CreateTextNode('{esc(title)}')) > $null;"
                f"$t.Item(1).AppendChild($x.CreateTextNode('{esc(text)}')) > $null;"
                "$n = [Windows.UI.Notifications.ToastNotification]::new($x);"
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
                "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($n)")
            try:
                import subprocess
                subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception as exc:
                applog.warn("notifications.notify", "Windows desktop notification failed", error=type(exc).__name__)
        elif sys.platform.startswith("linux") or sys.platform == "darwin":
            desktop.notify(title, text)
        url = (cfg.get("phone_notify_url") or "").strip()
        if url.startswith("https://"):
            try:
                req = urllib.request.Request(url, data=text.encode("utf-8"), method="POST",
                                             headers={"Title": title.encode("ascii", "ignore").decode()})
                urllib.request.urlopen(req, timeout=15).close()
            except Exception as exc:
                # Never Log The Notification Address, It Can Hold A Private Topic
                applog.warn("notifications.notify", "phone notification failed",
                            status=getattr(exc, "code", ""), error=type(exc).__name__)
        brrr = cfg.get("brrr_notify_url") or ""
        if brrr:
            try:
                req = urllib.request.Request(brrr_url(brrr), method="POST",
                                             data=json.dumps({"title": title, "message": text}).encode("utf-8"),
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=15).close()
            except Exception as exc:
                # Delivery Is Best Effort; Never Log The Secret Webhook
                applog.warn("notifications.notify", "brrr notification failed",
                            status=getattr(exc, "code", ""), error=type(exc).__name__)
    threading.Thread(target=run, daemon=True).start()


def weekly_recap(cfg: dict, notify) -> None:
    """Sunday evening: a notification with your week (once a week, only if you filed something)."""
    import datetime as _dt
    now = _dt.datetime.now()
    if now.weekday() != 6 or now.hour < 18:
        return
    state_path = paths.DATA_DIR / "recap.json"
    try:
        sent = json.loads(state_path.read_text(encoding="utf-8")).get("sent")
    except Exception:
        sent = None
    week = (now.date() - _dt.timedelta(days=6)).isoformat()
    if sent == week:
        return
    if not cfg.get("output_root"):
        return
    w = progress.compute(Path(cfg["output_root"]), int(cfg.get("job_total_discs") or 0))["week"]["this"]
    state_path.write_text(json.dumps({"sent": week}), encoding="utf-8")
    if w["discs"]:
        last = progress.compute(Path(cfg["output_root"]), int(cfg.get("job_total_discs") or 0))["week"]["last"]
        more = f" That's {w['discs'] - last['discs']} more than last week." if w["discs"] > last["discs"] else ""
        notify("Your week on the shelf", f"You filed {w['discs']} disc{'s' if w['discs'] != 1 else ''}: "
               f"{w['hours']:g} hours and {w['extras']} extras, for {w['xp']:,} XP.{more}")
