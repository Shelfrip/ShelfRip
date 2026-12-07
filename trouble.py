r"""
trouble.py - when something fails (a rip, a filing), remember it so the app can offer to send an
error report to Shelfrip's developer. Nothing is sent unless you click Send.

  record(what, label, error)   note a failure (the same failure twice is offered once)
  pending()                    failures not yet sent or dismissed, newest first, each with the
                               exact text that would be sent ("preview")
  send(id, note, contact, cfg) send one through the Feedback channel (community.send_feedback)
  dismiss(id)                  don't offer it again
  gather_logs(cfg, label)      the latest rips' logs (MakeMKV's title list, rip log, names), sent
                               with a problem report only if you leave "Include logs" ticked
"""

from __future__ import annotations

import base64
import datetime as dt
import gzip
import hashlib
import os
import re
import threading
import traceback
from pathlib import Path

LIMIT = 4700          # the feedback server keeps 5000 characters; room for your own note
_LOCK = threading.Lock()
PENDING: dict[str, dict] = {}
DONE: set[str] = set()   # sent or dismissed this session


def _redact(text: str) -> str:
    """Leave out your user name (it's in paths like C:\\Users\\you\\...)."""
    home = str(Path.home())
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    text = text.replace(home, "~").replace(home.replace("\\", "/"), "~")
    if len(user) >= 3:
        # whole words only, so a user called "ann" doesn't turn "channel" into "ch<user>el"
        text = re.sub(r"(?<![A-Za-z0-9])" + re.escape(user) + r"(?![A-Za-z0-9])", "<user>", text, flags=re.I)
    return text


def _log_lines(label: str, n: int = 40) -> list[str]:
    """The latest activity-log lines about this disc."""
    try:
        import rip_all
        lines = list(rip_all.LOG_LINES)
    except Exception:
        return []
    mine = [ln for ln in lines if label and label in ln] if label else []
    return (mine or lines)[-n:]


def record(what: str, label: str, error: str, detail: str = "", with_trace: bool = False) -> str:
    """Remember a failure to offer as an error report. Returns its id."""
    error = str(error or "").strip() or "(no message)"
    key = hashlib.sha1(f"{what}|{label}|{error[:120]}".encode("utf-8", "replace")).hexdigest()[:12]
    trace = traceback.format_exc() if with_trace else ""
    if trace.strip() == "NoneType: None":
        trace = ""
    with _LOCK:
        if key in DONE or key in PENDING:
            return key
        PENDING[key] = {"id": key, "what": what, "label": label, "error": error, "detail": detail,
                        "trace": trace, "log": _log_lines(label),
                        "when": dt.datetime.now().isoformat(timespec="seconds")}
    return key


MAX_LOGS = 1_300_000   # base64 characters; the server takes up to 1.4 million
# per file: (name, bytes kept, keep the end rather than the start)
RIP_FILES = (("makemkv_info.txt", 1_500_000, False), ("rip.log", 400_000, True), ("plan.json", 300_000, False))


def _tail(path: Path, n: int, end: bool) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    if len(data) > n:
        data = (b"[...]\n" + data[-n:]) if end else (data[:n] + b"\n[...]")
    return data.decode("utf-8", "replace")


def rip_folders(cfg: dict, label: str = "", n: int = 2) -> list[Path]:
    """The newest rip folders (waiting for review or filed): this disc's if label is given."""
    root = Path(str(cfg.get("output_root") or ""))
    if not str(root) or not root.is_dir():
        return []
    try:
        found = [d for d in [*root.iterdir(), *(root / "_Filed").glob("*")]
                 if d.is_dir() and (d / "makemkv_info.txt").exists()]
    except OSError:
        return []
    found.sort(key=lambda d: (d / "makemkv_info.txt").stat().st_mtime, reverse=True)
    if label:
        import rip_all
        prefix = rip_all.safe_folder_name(label) + "__"
        mine = [d for d in found if d.name.startswith(prefix)]
        if mine:
            return mine[:1]
    return found[:n]


SECRET_KEYS = ("tmdb_api_key", "omdb_api_key", "plex_token", "opensubtitles_password", "opensubtitles_api_key",
               "fanart_api_key", "brrr_notify_url")
_SECRET_RE = re.compile(r"(?i)(api_key=|apikey=|X-Plex-Token[=:]\s*|Bearer\s+|token=|password=)[^\s&\"',;]+")


def _scrub(text: str, cfg: dict) -> str:
    """Leave out your user name, your keys and tokens (as saved in Settings, and anything that
    looks like one in a web address or header)."""
    for k in SECRET_KEYS:
        v = str(cfg.get(k) or "").strip()
        if len(v) >= 6:
            text = text.replace(v, f"<{k}>")
    return _SECRET_RE.sub(lambda m: m.group(1) + "<hidden>", _redact(text))


def _parts(cfg: dict, label: str = "", setup: list | None = None) -> list[tuple[str, str]]:
    """(name, text) of everything a report's logs hold, most useful first."""
    parts = []
    if setup:
        parts.append(("setup check", "\n".join(f"{'ok  ' if r.get('ok') else 'NOT '} {r.get('name')}: {r.get('detail') or ''}"
                                               for r in setup)))
    try:
        import rip_all
        if rip_all.LOG_LINES:
            parts.append(("activity log", "\n".join(list(rip_all.LOG_LINES)[-200:])))
    except Exception:
        pass
    for d in rip_folders(cfg, label):
        for name, n, end in RIP_FILES:
            if (d / name).exists():
                parts.append((f"{d.name}/{name}", _tail(d / name, n, end)))
    try:
        import desktop
        if desktop.LOG_PATH.exists():
            parts.append(("shelfrip.log", _tail(desktop.LOG_PATH, 300_000, True)))
    except Exception:
        pass
    return parts


def _join(parts: list[tuple[str, str]], cfg: dict) -> str:
    return _scrub("".join(f"===== {name} =====\n{body}\n\n" for name, body in parts), cfg)


def logs_text(cfg: dict, label: str = "", setup: list | None = None) -> str:
    """The logs a report would carry, as plain text (for "See what's sent")."""
    parts = _parts(cfg, label, setup)
    while parts:  # the same cut as gather_logs
        text = _join(parts, cfg)
        if len(base64.b64encode(gzip.compress(text.encode("utf-8")))) <= MAX_LOGS:
            return text
        parts.pop()
    return ""


def gather_logs(cfg: dict, label: str = "", setup: list | None = None) -> str:
    """The setup check, the activity log, the latest rips' MakeMKV title lists, rip logs and
    proposed names, and Shelfrip's own log, as one text (user name, keys and tokens left out),
    gzip-compressed and base64-encoded for a report. '' when there's nothing to send. Too big:
    the least useful files are left out."""
    text = logs_text(cfg, label, setup)
    return base64.b64encode(gzip.compress(text.encode("utf-8"))).decode("ascii") if text else ""


def compose(item: dict, note: str = "") -> str:
    """The report's text, as it would be sent (cut to fit, keys and your user name left out)."""
    parts = [f"What failed: {item['what']}" + (f" ({item['label']})" if item.get("label") else ""),
             f"When: {item['when']}", f"Error: {item['error']}"]
    if item.get("detail"):
        parts.append(f"Details: {item['detail']}")
    if note.strip():
        parts.append(f"What I was doing: {note.strip()}")
    head = _redact("\n".join(parts))
    tail = ""
    if item.get("trace"):
        tail += "\n\nTraceback (last lines):\n" + "\n".join(item["trace"].strip().splitlines()[-12:])
    if item.get("log"):
        tail += "\n\nActivity log:\n" + "\n".join(item["log"])
    tail = _redact(tail)
    room = LIMIT - len(head)
    if len(tail) > room:  # keep the newest lines: they're nearest the failure
        tail = "\n…" + tail[-(room - 2):]
    return (head + tail)[:LIMIT]


def pending() -> list[dict]:
    with _LOCK:
        items = sorted(PENDING.values(), key=lambda x: x["when"], reverse=True)
    return [{**{k: v for k, v in it.items() if k not in ("trace", "log")}, "preview": compose(it)} for it in items]


def dismiss(key: str) -> None:
    with _LOCK:
        PENDING.pop(key, None)
        DONE.add(key)


def send(key: str, note: str, contact: str, cfg: dict) -> dict:
    with _LOCK:
        item = PENDING.get(key)
    if not item:
        return {"error": "That report was already sent or dismissed."}
    import community
    title = f"Error report: {item['what']}" + (f" ({item['label']})" if item.get("label") else "")
    r = community.send_feedback({"kind": "problem", "title": title[:200], "body": compose(item, note),
                                 "contact": contact, "logs": True, "label": item.get("label") or ""}, cfg)
    if r.get("ok"):
        dismiss(key)
    return r
