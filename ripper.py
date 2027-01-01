"""Drive monitoring, rip admission and review coordination."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import threading
import time

import contribute
import health
import identify
import paths
import rip_all
import trouble
from disc_lookup import identify_disc, in_plex_already, label_guess
from settings import JOB_DEFAULTS, read_config, set_drive_hidden
import applog


class Ripper:
    """Watches the drives and runs rips (the same code as rip_all.py --watch)."""

    def __init__(self, *, review, notify: Callable[[str, str], None],
                 weekly_recap: Callable[[], None], setup_check: Callable[[], list[dict]],
                 job_stats: Callable[[int, int], dict],
                 rips_in_progress: Callable[[Path], list[dict]]) -> None:
        self.review = review
        self.notify = notify
        self.weekly_recap = weekly_recap
        self.setup_check = setup_check
        self.job_stats = job_stats
        self.rips_in_progress = rips_in_progress
        self.leftovers = {"t": 0.0, "n": 0, "gui": False}
        self.stopping = threading.Event()
        self.cfg: dict | None = None
        self.error = ""
        self.drives: list[dict] = []
        self.recent_ejects: dict[str, tuple[str, float]] = {}
        self.busy: set[str] = set()
        self.finished: dict[str, str] = {}
        self.wake = threading.Event()
        self.rip_once = False
        self.rip_request: dict = {}
        self.force: set[str] = set()
        self.held: dict[str, str] = {}   # device -> disc (rip_all.disc_key) held back because Plex has it
        self.seen: dict[str, str] = {}   # device -> the disc (rip_all.disc_key) last seen in it
        self.match: dict[str, dict] = {}  # device -> what its disc was recognised as before ripping
        raw = read_config()
        self.auto = bool(raw.get("auto_rip", False))
        self.watch = health.Watchdog(notify=self.notify)
        self._watched = 0.0
        self._upkeep = 0.0
        self._told_folder = ""
        self._locks_checked = False
        self.beat = time.time()
        rip_all.ON_TITLES.append(self.refine_guess)
        rip_all.ON_EJECT.append(self.after_eject)
        rip_all.ON_DONE.append(self.after_rip)
        rip_all.ON_LOW_SPACE.append(lambda why: self.notify("Rip folder is full", why))
        rip_all.ON_CHOOSE.append(lambda dev, label: self.notify(f"{dev}: choose the titles", f"{label} is read. Tick the titles to rip on its drive card, then press Rip."))
        rip_all.ON_ERROR.append(lambda dev, label, err: trouble.record("Rip failed", label, err, f"drive {dev}", with_trace=True))
        threading.Thread(target=self.loop, daemon=True).start()

    def after_eject(self, device: str) -> None:
        """Discard the old media snapshot as soon as eject succeeds, then verify it."""
        drive = next((d for d in self.drives if d["device"] == device), None)
        if drive:
            self.recent_ejects[device] = (drive.get("disc_label", ""), time.monotonic())
        self.drives = self.after_eject_scan(self.drives)
        self.finished.pop(device, None)
        self.held.pop(device, None)
        self.match.pop(device, None)
        rip_all.STATUS.pop(device, None)
        self.wake.set()

    def hide_drive(self, device: str, hidden: bool) -> str:
        """Hide a drive you never rip from, or show it again. Returns why not, or ''."""
        drive = next((d for d in self.drives if d["device"] == device), None)
        if not drive:
            return "That drive isn't connected any more."
        if hidden and device in self.busy:
            return "That drive is ripping. Cancel it first."
        with paths.CONFIG_LOCK:
            saved = set_drive_hidden(device, hidden)
        if self.cfg:
            self.cfg["hidden_drives"] = saved
        drive["hidden"] = hidden  # the page shows it now; the next scan agrees
        self.force.discard(device)
        rip_all.log(f"{device} hidden: Shelfrip won't rip from it" if hidden else f"{device} shown again")
        return ""

    def contribute(self, device: str) -> str:
        """Read a disc for the shared database without ripping it (contribute.py), in the
        background. Returns why it can't, or ''."""
        drive = next((d for d in self.drives if d["device"] == device), None)
        if not drive or not drive.get("loaded"):
            return "There's no disc in that drive."
        if drive.get("audio"):
            return "The shared disc database is for DVDs and Blu-rays, not music CDs."
        if drive.get("access_error"):
            return drive["access_error"]
        if not self.cfg:
            return self.error or "Shelfrip is still starting. Try again in a moment."
        if not self.cfg.get("share_discs", True):
            return "Sharing is off. Turn on “Share what I file” in Settings first."
        cfg = dict(self.cfg)
        with self.review.LOCK:  # the same gate as starting a rip
            if self.review.UPDATING:
                return "Shelfrip is updating. Try again after it restarts."
            if device in self.busy:
                return "That drive is busy."
            lock = rip_all.acquire_lock(cfg, drive)
            if lock is None:
                return "That drive is being used by another Shelfrip window."
            self.busy.add(device)
            self.finished[device] = rip_all.disc_key(drive)  # auto-rip leaves it alone afterwards

        def work():
            stop = threading.Event()
            threading.Thread(target=rip_all.heartbeat, args=(lock, stop), daemon=True).start()
            try:
                if contribute.scan(cfg, drive):
                    self.review.plan_new_folders()
                    self.notify(f"{device}: ready to share", f"{drive['disc_label']} is read. Check its titles on the Review tab, then share it.")
            except Exception as exc:
                rip_all.log(f"{device} couldn't read the disc to share it: {exc}")
                rip_all.STATUS.setdefault(device, {}).update(label=drive["disc_label"], state="error", phase="",
                                                             message=f"Couldn't read the disc: {exc}")
            finally:
                stop.set()
                lock.unlink(missing_ok=True)
                self.busy.discard(device)
                self.wake.set()
        threading.Thread(target=work, daemon=True).start()
        return ""

    def forget_swapped(self, drives: list[dict]) -> None:
        """A drive now holds a different disc than last time, even one with the same label
        (disc 2 of a set after disc 1, swapped between two polls): forget what the drive said
        about the old disc, so the new one isn't shown as done or ripped under its plan."""
        for d in drives:
            dev = d["device"]
            key = rip_all.disc_key(d) if d.get("loaded") else ""
            old = self.seen.get(dev)
            self.seen[dev] = key
            if old is None or not old or not key or rip_all.same_key(old, key) or dev in self.busy:
                continue
            self.finished.pop(dev, None)
            self.held.pop(dev, None)
            self.match.pop(dev, None)
            rip_all.STATUS.pop(dev, None)

    def after_eject_scan(self, drives: list[dict]) -> list[dict]:
        """Ignore a brief stale OS snapshot; a new label or timeout restores discovery."""
        result = []
        present = {d["device"] for d in drives}
        for device in list(self.recent_ejects):
            if device not in present:
                self.recent_ejects.pop(device, None)
        for d in drives:
            recent = self.recent_ejects.get(d["device"])
            if recent:
                label, at = recent
                if time.monotonic() - at < 5 and d.get("disc_label") in (label, ""):
                    d = {**d, "loaded": False, "disc_label": "", "audio": False}
                else:
                    self.recent_ejects.pop(d["device"], None)
            result.append(d)
        return result

    def load(self) -> None:
        """Re-read settings each loop, so changes in Settings apply without a restart. A setup problem
        (no rip folder, no MakeMKV) is kept in self.error for the Home page instead of raising."""
        try:
            self.cfg = rip_all.load_config(exit_on_error=False)
            self.error = ""
            from pathlib import Path
            rip_all.LOG_FILE = Path(self.cfg["output_root"]) / "disc_ripper.log"
        except rip_all.SetupError as exc:
            self.cfg, self.error = None, str(exc)
        except Exception as exc:
            self.cfg, self.error = None, f"Couldn't read the settings: {exc}"

    def loop(self) -> None:
        """The background loop: watch the drives, start a rip for each new disc (when auto-rip is on
        or you clicked Rip), plan finished rips for review, and do the hourly upkeep."""
        while not self.stopping.is_set():
            self.beat = time.time()
            if self.review.UPDATING:
                self.wake.wait(1)
                self.wake.clear()
                continue
            self.load()
            if self.error and self.rip_request.get("state") == "pending":
                self.rip_request = {"state": "failed", "message": self.error}
                self.rip_once = False
            if self.cfg:
                try:
                    paths.make_folder(self.cfg["output_root"], "the rip folder")
                except OSError as exc:
                    self.error = str(exc)
                    if self.rip_request.get("state") == "pending":
                        self.rip_request = {"state": "failed", "message": self.error}
                        self.rip_once = False
                    if self._told_folder != self.error:  # once per problem, not every few seconds
                        self._told_folder = self.error
                        rip_all.log(self.error)
                        trouble.record("Couldn't create the rip folder", "", self.error)
                    self.wake.wait(max(15, int(self.cfg.get("watch_poll_seconds") or 15)))
                    self.wake.clear()
                    continue
                self._told_folder = ""
                if not self._locks_checked:  # left by a Shelfrip that was closed mid-rip
                    self._locks_checked = True
                    try:
                        if rip_all.clear_stale_locks(self.cfg):
                            rip_all.log("Removed drive lock files left by a rip that didn't finish")
                    except Exception as exc:
                        applog.warn("ripper.Ripper.loop", "could not remove drive lock files left by an unfinished rip",
                                    error=exc)
                try:
                    drives = rip_all.scan_drives(self.cfg)
                    if self.stopping.is_set():
                        break
                    for d in drives:
                        d["locked_elsewhere"] = (d["device"] not in self.busy and d["loaded"]
                                                 and rip_all.drive_locked(self.cfg, d["device"]))
                    self.drives = self.after_eject_scan(drives)
                    self.forget_swapped(self.drives)
                    try:
                        for t in self.review.auto_file_tick(log=rip_all.log):
                            self.notify("Filed automatically", f"{t} matched with confidence and is being filed into your library.")
                    except Exception as exc:
                        rip_all.log(f"auto-file check failed: {exc}")
                    if time.time() - self._watched > 60:  # stuck rips
                        self._watched = time.time()
                        try:
                            from pathlib import Path as _P
                            self.watch.check(self.busy, rip_all.STATUS, _P(self.cfg["output_root"]))
                        except Exception as exc:
                            rip_all.log(f"stuck-rip check failed: {exc}")
                    try:
                        for t in self.review.resume_tick(log=rip_all.log):
                            self.notify("Finishing a filing", f"{t}: picking up the filing that was interrupted.")
                    except Exception as exc:
                        rip_all.log(f"resume check failed: {exc}")
                    if time.time() - self._upkeep > 600:  # every 10 minutes
                        self._upkeep = time.time()
                        try:  # discs that couldn't be named (say TMDB was unreachable): try again
                            if self.review.unnamed_folders():
                                n = self.review.plan_new_folders()
                                if n:
                                    rip_all.log(f"Named {n} disc(s) that couldn't be named before")
                        except Exception as exc:
                            rip_all.log(f"naming retry failed: {exc}")
                        try:
                            made = health.backup(paths.DATA_DIR, Path(self.cfg["output_root"]))
                            if made:
                                rip_all.log(f"Backed up your Shelfrip data: {made.name}")
                        except Exception as exc:
                            rip_all.log(f"backup failed: {exc}")
                    try:
                        self.weekly_recap()
                    except Exception as exc:
                        rip_all.log(f"weekly recap failed: {exc}")
                    with self.review.LOCK:  # update admission and new rip workers share one gate
                        if not self.review.UPDATING and (self.auto or self.rip_once):
                            requested = self.rip_once
                            self.rip_once = False
                            outcomes = [] if requested else None
                            force, self.force = self.force, set()
                            rip_all.rip_loaded(self.cfg, self.busy, self.finished, notify_locked=False,
                                               force=force, skip=self.check_first, outcomes=outcomes)
                            if requested:
                                self.rip_request = {"state": "done", "outcomes": outcomes}
                except Exception as exc:
                    if self.rip_request.get("state") == "pending":
                        self.rip_request = {"state": "failed", "message": str(exc)}
                    self.error = f"Couldn't check the drives: {exc}"
                    trouble.record("Couldn't check the drives", "", str(exc), with_trace=True)
            poll = int((self.cfg or {}).get("watch_poll_seconds") or 15)
            self.wake.wait(1 if self.recent_ejects else max(5, poll))
            self.wake.clear()

    def check_first(self, d: dict) -> bool:
        """Before ripping: hold the disc back if Plex already has it (same or better quality)."""
        ident = None if d.get("audio") else self.recognise(d)
        if not self.cfg.get("check_plex_before_rip", True):
            return False
        if d.get("audio"):  # music CD: filed before (by its disc id)?
            import music
            try:
                why = music.in_library(d, {**identify.DEFAULTS, **self.cfg})
            except Exception as exc:
                rip_all.log(f"{d['device']} [{d['disc_label']}] couldn't check the music library first ({exc})")
                why = ""
            if why:
                self.finished[d["device"]] = rip_all.disc_key(d)
                self.held[d["device"]] = rip_all.disc_key(d)
                rip_all.STATUS[d["device"]] = {"label": d["disc_label"], "state": "in_plex", "message": why}
                rip_all.log(f"{d['device']} [{d['disc_label']}] {why}")
                self.notify("Already in Plex", f"{why} Swap the disc, or click Rip anyway.")
            return bool(why)
        try:
            why = in_plex_already(d["device"], d["disc_label"], self.cfg, ident=ident, library=self.review.library)
        except Exception as exc:
            rip_all.log(f"{d['device']} [{d['disc_label']}] couldn't check Plex first ({exc})")
            return False
        if why:
            self.finished[d["device"]] = rip_all.disc_key(d)
            self.held[d["device"]] = rip_all.disc_key(d)
            rip_all.STATUS[d["device"]] = {"label": d["disc_label"], "state": "in_plex", "message": why}
            rip_all.log(f"{d['device']} [{d['disc_label']}] {why}")
            self.notify("Already in Plex", f"{d['disc_label']}: {why} Swap the disc, or click Rip anyway.")
            return True
        return False

    def recognise(self, d: dict) -> dict | None:
        """What the disc in this drive is (before ripping), remembered so the page can show its box art."""
        try:
            ident = identify_disc(d["device"], d["disc_label"], self.cfg)
        except Exception:
            ident = None
        if ident:
            eps = ident.get("episodes") or []
            self.match[d["device"]] = {"label": d["disc_label"], "kind": ident["kind"], "title": ident.get("title") or "",
                                       "year": ident.get("year") or "", "tmdb_id": ident.get("tmdb_id") or "",
                                       "season": eps[0][0] if eps else None, "how": ident.get("how") or "",
                                       **identify.disc_number_info(ident, d["disc_label"])}
        else:  # box art only: a TMDB guess from the label, so the card isn't a blank circle while it rips
            try:
                guess = label_guess(d["disc_label"], self.review.TMDB)
            except Exception:
                guess = None
            if guess:
                self.match[d["device"]] = {"label": d["disc_label"], **guess}
        return ident or {}  # {} = looked, not recognised (in_plex_already won't look again)

    def refine_guess(self, device: str, label: str, titles: list[dict]) -> None:
        """Reconsider label-only box art when the scan supplies episode evidence."""
        old = self.match.get(device)
        if old and old.get("label") == label and not old.get("provisional"):
            return  # an identified disc takes precedence over a runtime guess
        if not identify.episode_evidence(titles):
            return
        try:
            guess = label_guess(label, self.review.TMDB, titles)
            if guess:
                self.match[device] = {"label": label, **guess}
        except Exception as exc:
            rip_all.log(f"{device}: couldn't refine the disc-label guess ({exc})")

    def after_rip(self, disc: dict, out_dir) -> None:
        """Name the new rip straight away so it's waiting on the Review tab."""
        if not disc:
            return
        label, dev = disc.get("disc_label"), disc.get("drive")
        try:
            n = self.review.plan_new_folders()
            saved = disc.get("titles_saved", 0) if disc.get("status") != "ok" else None
            rip_all.log(f"{label}: named, ready to review" if n else
                        f"{label}: nothing was saved" if saved == 0 else f"{label}: ripped")
        except Exception as exc:
            rip_all.log(f"{label}: couldn't name it ({exc})")
        ok = disc.get("status") == "ok"
        if not ok and disc.get("status") != "cancelled":
            trouble.record("Rip didn't finish", label or "",
                           f"{disc.get('titles_saved', 0)} titles saved, {disc.get('titles_failed', 0)} failed"
                           + (f". MakeMKV said: {disc['makemkv_error']}" if disc.get("makemkv_error") else ""),
                           f"drive {dev}; read errors: {disc.get('read_errors', 0)}; "
                           f"damaged files: {', '.join(disc.get('damaged_files') or []) or 'none'}")
        self.notify(f"{dev} finished" if ok else f"{dev} needs a look",
               f"{label} is ripped and waiting in Review. Check the names, then file it to eject the disc."
               if ok else f"{label}: {disc['makemkv_error']}" if disc.get("drive_lost")
               else f"{label} finished with problems ({disc.get('titles_failed', 0)} titles failed).")

    def state(self) -> dict:
        """Everything the Home page polls for: each drive with its rip progress and filing status,
        setup problems, queue stats, errors to offer reporting, and the latest log lines."""
        drives, hidden = [], []
        for d in self.drives:
            if d.get("hidden") and d["device"] not in self.busy:  # a rip already going stays in view
                hidden.append({"device": d["device"], "loaded": d["loaded"], "label": d["disc_label"]})
                continue
            st = dict(rip_all.STATUS.get(d["device"], {}))
            st.pop("cancel", None)
            ripping = d["device"] in self.busy
            if not ripping and st.get("state") in ("scanning", "reading", "choosing", "ripping"):
                st["state"] = "idle"
            if d.get("access_error") and not ripping:
                st.update(state="error", message=d["access_error"], label=d["disc_label"])
            drives.append({"device": d["device"], "loaded": d["loaded"], "label": d["disc_label"],
                           "ripping": ripping, "elsewhere": d.get("locked_elsewhere", False),
                           "already": rip_all.same_key(self.finished.get(d["device"]), rip_all.disc_key(d)) and not ripping,
                           "disc_id": d.get("disc_id") or "", "audio": bool(d.get("audio")),
                           **{k: v for k, v in st.items() if k != "label"},
                           "rip_label": st.get("label", "")})
        try:
            plans = self.review.list_plans()
        except Exception:
            plans = []
        waiting = len(plans)
        by_disc: dict[str, list[dict]] = {}
        for p in plans:
            by_disc.setdefault(p.get("disc_label"), []).append(p)
        for d in drives:  # what's in each drive, for its box art
            # a plan of another disc with the same label (disc 1 while disc 2 is in) doesn't count
            p = next((p for p in reversed(by_disc.get(d["label"], [])) if not p.get("disc_id")
                      or rip_all.same_id(p["disc_id"], d["disc_id"])), None) if d["label"] else None
            m = self.match.get(d["device"])
            if p and p.get("kind") in ("movie", "tv", "music"):
                d["match"] = {"kind": p["kind"], "title": p.get("album") if p["kind"] == "music" else p.get("title"),
                              "year": p.get("year") or "", "tmdb_id": str(p.get("tmdb_id") or ""),
                              "season": p.get("season"), "folder": p["folder"], "how": "named for review"}
            elif m and m.get("label") == d["label"]:
                d["match"] = m
            if d["loaded"]:
                d.update(identify.disc_number_info(p or d.get("match") or {}, d["label"]))
                if p and d.get("match"):
                    self.match[d["device"]] = {**d["match"], "label": d["label"],
                                               **identify.disc_number_info(p)}
            fs = self.review.filing_status(p) if p else None
            if fs:
                d["filing"] = fs
            elif d["label"] and not p and d["already"] and self.review.filed_label(d["label"]):
                d["filed"] = True  # filed, and the disc is still in the drive (eject after filing is off)
        try:
            setup = self.setup_check()
        except Exception:
            setup = []
        active = self.rips_in_progress(self.review.RIP_ROOT)
        by_label = {a["label"]: a for a in active}
        for d in drives:  # attach folder-based progress (and speed / time left) to each drive
            a = by_label.get(rip_all.safe_folder_name(d["label"] or ""))
            if a and (d["ripping"] or d["elsewhere"]):
                want = d.get("bytes_total") or 0
                if want and d["ripping"]:  # only what this rip saves (not titles left out, or already done)
                    got = max(0, a["done"] - (d.get("bytes_base") or 0))  # files finished before a resume/retry don't count
                    a = {**a, "total": want, "pct": min(99, int(100 * got / want)),
                         "eta_s": int((want - got) / (a["mb_s"] * 1e6)) if a["mb_s"] and want > got else None}
                d["progress"] = a
        try:
            stats = self.job_stats(waiting, len(self.busy))
        except Exception as exc:
            stats = {"error": str(exc)}
        filing = sum(1 for jb in self.review.JOBS.values() if jb.get("state") == "running")
        if time.time() - self.leftovers["t"] > 20:
            self.leftovers.update(t=time.time(), n=len(health.leftovers()), gui=health.makemkv_window_open())
        offer = {**JOB_DEFAULTS, **read_config()}.get("offer_error_reports", True)
        return {"rip_request": self.rip_request, "failures": trouble.pending() if offer else [], "leftover_makemkv": self.leftovers["n"], "makemkv_open": self.leftovers["gui"], "auto": self.auto, "error": self.error, "drives": drives, "hidden_drives": hidden, "stats": stats, "filing": filing, "waiting": waiting, "setup": setup, "active": active,
                "log": list(rip_all.LOG_LINES)[-40:]}
