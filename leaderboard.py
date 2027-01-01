r"""
leaderboard.py - the opt-in public leaderboard on shelfrip.com.

Off until you press Join. Then the app sends your nickname and the totals My shelf shows (XP and
discs filed, all time and this month) to the Shelfrip server, at most once a day. Nothing else: no
titles, no file names, no app version, and not the install id that disc sharing uses. Your entry
belongs to a random key made when you join, so the server can't look up which discs are yours.

Each update replaces the last one, so sending twice can't add up. Leaving deletes the entry; if the
server can't be reached, the key is kept here and the app asks again until it's told it's gone.

What's remembered is in leaderboard.json in your data folder. The server side is
server/leaderboard.js.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import urllib.error
from pathlib import Path

import applog
import community
import paths
import progress

STATE_PATH = paths.DATA_DIR / "leaderboard.json"
PAGE_URL = "https://shelfrip.com/leaderboard"
DAY = 86400
CHECK_IN = 30 * DAY      # sent this often even when nothing changed: silent entries go after a year
RETRY = 3600             # after a failed update
TICK = 900
OFFLINE = "Couldn't reach the Shelfrip server. Check your internet connection and try again."

_LOCK = threading.Lock()  # one change at a time, so a daily update can't cross with leaving


class Problem(Exception):
    """Something to tell the person."""


def _state() -> dict:
    """{"entry": {key, name, status, rank...}, "leaving": [keys to delete]}"""
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        applog.warn("leaderboard", "leaderboard.json couldn't be read", once=True, path=STATE_PATH, error=exc)
        raise Problem("Shelfrip couldn't read its leaderboard file. Close anything that has it open and try again.")
    if not isinstance(data, dict):
        data = {}
    entry = data.get("entry")
    return {"entry": entry if isinstance(entry, dict) and entry.get("key") else None,
            "leaving": [k for k in data.get("leaving") or [] if isinstance(k, str)]}


def _save(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write(json.dumps(state, indent=1))
        os.replace(tmp, STATE_PATH)
    except OSError as exc:
        raise Problem(f"Couldn't save your leaderboard entry on this PC ({exc}).")


def totals(cfg: dict) -> dict | None:
    """What would be sent, or None when the records of your filed discs can't be read right now
    (a rip drive that's unplugged must not publish a score of zero)."""
    root = str(cfg.get("output_root") or "")
    if not root or not Path(root).is_dir():
        return None
    p = progress.compute(Path(root), int(cfg.get("job_total_discs") or 0))
    m = p["month"]
    return {"xp": p["xp"], "discs": p["counts"]["discs"], "month": m["month"], "month_xp": m["xp"], "month_discs": m["discs"]}


def _post(cfg: dict, path: str, body: dict) -> dict:
    base = community.base_url(cfg)
    if not base:
        raise Problem("There's no Shelfrip server set up in this copy.")
    return community._http(base + "/v1/leaderboard" + path, body)


def message(exc: urllib.error.HTTPError) -> str:
    try:
        said = str(json.loads(exc.read().decode("utf-8")).get("error") or "")
    except Exception:
        said = ""
    if exc.code in (409, 422) and said:
        return said
    if exc.code == 429:
        return "That's enough leaderboard changes for today. Try again tomorrow."
    if exc.code == 404:
        return "The leaderboard isn't open yet. Try again later."
    return f"The Shelfrip server said no ({exc.code}{': ' + said if said else ''})."


def _note(entry: dict, reply: dict, sent: dict) -> None:
    """Remember what the server said about the entry."""
    for k in ("rank", "total", "month_rank", "month_total"):
        entry.pop(k, None)
        if isinstance(reply.get(k), int):
            entry[k] = reply[k]
    entry.update(name=str(reply.get("name") or entry.get("name") or ""), status=str(reply.get("status") or "listed"),
                 sent=sent, sent_at=time.time(), tried_at=time.time())


def join(name: str, cfg: dict) -> dict:
    """Join with this nickname, or change the nickname of the entry you have."""
    name = str(name or "").strip()
    if not name:
        raise Problem("Pick a nickname first.")
    with _LOCK:
        state = _state()
        now = totals(cfg)
        if now is None:
            raise Problem("Shelfrip can't read your filed discs: the rip folder isn't there. Check it in Settings.")
        entry = state["entry"] or {"key": secrets.token_hex(16)}
        # Until the server answers, this key may or may not have an entry. Saved first as one to
        # delete, so an answer that never arrives can't leave an entry nobody has the key to.
        fresh = not state["entry"]
        if fresh:
            _save({**state, "leaving": [*state["leaving"], entry["key"]]})
        try:
            reply = _post(cfg, "", {"key": entry["key"], "name": name, **now})
        except urllib.error.HTTPError as exc:
            if fresh and exc.code < 500:  # refused, so nothing was made
                _save(state)
            raise Problem(message(exc))
        except (OSError, ValueError):
            raise Problem(OFFLINE)
        _note(entry, reply, now)
        _save({**state, "entry": entry})
    return view(cfg)


def leave(cfg: dict) -> dict:
    with _LOCK:
        state = _state()
        if state["entry"]:
            state = {"entry": None, "leaving": [*state["leaving"], state["entry"]["key"]]}
            _save(state)  # first: from here on nothing more is sent, whatever happens next
        _finish_leaving(state, cfg)
    return view(cfg)


def _finish_leaving(state: dict, cfg: dict) -> None:
    left = []
    for key in state["leaving"]:
        try:
            _post(cfg, "/remove", {"key": key})
        except (Problem, OSError, ValueError):  # HTTPError is an OSError
            left.append(key)
    if left != state["leaving"]:
        state["leaving"] = left
        _save(state)


def tick(cfg: dict) -> None:
    """Send today's update if there's one to send, and finish leaving if that's still to do."""
    with _LOCK:
        state = _state()
        if state["leaving"]:
            _finish_leaving(state, cfg)
        entry = state["entry"]
        if not entry or entry.get("status") == "gone":
            return
        now = time.time()
        since = now - float(entry.get("sent_at") or 0)
        if 0 <= since < DAY or 0 <= now - float(entry.get("tried_at") or 0) < RETRY:
            return  # (a negative time means the PC's clock was put back: send rather than wait for it)
        what = totals(cfg)
        before = entry.get("sent") or {}
        if what and not what["discs"] and before.get("discs"):
            return  # every record gone at once is a folder that isn't there, not a score of zero
        if what is None or (what == entry.get("sent") and 0 <= since < CHECK_IN):
            return
        entry["tried_at"] = now
        try:
            _note(entry, _post(cfg, "", {"key": entry["key"], **what}), what)
        except urllib.error.HTTPError as exc:
            if exc.code == 410:  # an admin removed it, or it was silent for a year
                entry["status"] = "gone"
                for k in ("rank", "total", "month_rank", "month_total"):
                    entry.pop(k, None)
        except (Problem, OSError, ValueError):
            pass  # next time
        _save(state)


def view(cfg: dict) -> dict:
    """What the page shows. Never the key."""
    try:
        state = _state()
    except Problem as exc:
        return {"available": False, "error": str(exc)}
    entry = state["entry"] or {}
    out = {"available": bool(community.base_url(cfg)), "joined": bool(entry), "leaving": bool(state["leaving"]) and not entry,
           "url": PAGE_URL, "mine": totals(cfg)}
    out.update({k: entry[k] for k in ("name", "status", "rank", "total", "month_rank", "month_total", "sent", "sent_at") if k in entry})
    return out


def start(read_cfg) -> None:
    """Keep the entry up to date while Shelfrip runs."""
    def run():
        time.sleep(60)
        while True:
            try:
                tick(read_cfg())
            except Exception as exc:
                applog.warn("leaderboard", "couldn't update the leaderboard entry", once=True, error=exc)
            time.sleep(TICK)
    threading.Thread(target=run, daemon=True, name="leaderboard").start()
