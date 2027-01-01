"""Local HTTP routes, server lifecycle and port selection."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import json
import os
import socket
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from socketserver import TCPServer

import desktop
from desktop_lifecycle import Lifecycle
import health
import identify
import leaderboard
import library_browser
import paths
import progress
import review
import rip_all
import supporting
import tidy
import trouble
from settings import JOB_DEFAULTS


@dataclass(frozen=True)
class WebServices:
    library: library_browser.Inventory
    lifecycle: Lifecycle
    report: dict
    update: dict
    boot: str
    read_config: Callable[[], dict]
    settings_view: Callable[[], dict]
    save_settings: Callable[[dict], None]
    build_report: Callable[[], None]
    setup_check: Callable[[], list[dict]]
    make_problem_report: Callable[[], Path]
    install_update: Callable[[], None]
    dismiss_damaged: Callable[[str], None]


def make_handler(services: WebServices):
    class Handler(review.Handler):
        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            try:
                if u.path == "/api/drives":
                    return self.send(200, {**services.lifecycle.ripper.state(), "boot": services.boot})
                if u.path == "/api/settings":
                    return self.send(200, services.settings_view())
                if u.path == "/api/report":
                    return self.send(200, services.report)
                if u.path == "/api/library":
                    query = urllib.parse.parse_qs(u.query)
                    value = lambda key, default="": query.get(key, [default])[0]
                    try:
                        return self.send(200, services.library.view(query=value("q"), kind=value("kind"),
                            offset=int(value("offset", "0")), item_id=value("id"),
                            file_offset=int(value("file_offset", "0"))))
                    except ValueError as exc:
                        return self.send(400, {"error": str(exc)})
                if u.path == "/api/supporting":
                    return self.send(200, supporting.snapshot())
                if u.path == "/api/version":
                    import platform
                    return self.send(200, {**services.update, "os": platform.platform(terse=True), "donate": paths.DONATE_URL, "discord": paths.DISCORD_URL})
                if u.path == "/api/inbox":  # feedback and wrong-answer reports, on the copy that deployed the database
                    import community
                    if not community.admin_token():
                        return self.send(200, {"admin": False})
                    cfg = {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}
                    try:
                        fb = community.admin("feedback" + ("?all=1" if "all=1" in (u.query or "") else ""), cfg)
                        rp = community.admin("reports", cfg)
                    except Exception as exc:
                        return self.send(200, {"admin": True, "error": f"Couldn't reach the disc database: {exc}"})
                    try:
                        board = community.admin("leaderboard", cfg).get("entries", [])
                    except Exception:
                        board = []  # a server from before the leaderboard: the rest of the inbox still works
                    return self.send(200, {"admin": True, "feedback": fb.get("feedback", []), "reports": rp.get("reports", []),
                                           "leaderboard": board})
                if u.path == "/api/leaderboard":
                    return self.send(200, leaderboard.view({**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}))
                if u.path == "/api/tidy":
                    return self.send(200, tidy.scan(review.RIP_ROOT, services.lifecycle.busy_labels()))
                if u.path == "/api/seasons":
                    return self.send(200, progress.seasons(review.TMDB, review.RIP_ROOT, review.LIB_ROOT))
                if u.path == "/api/progress":
                    cfg = {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}
                    if not cfg.get("output_root"):
                        return self.send(200, {"none": True})
                    return self.send(200, {**progress.compute(Path(cfg["output_root"]), int(cfg.get("job_total_discs") or 0)),
                                           "sharing": bool(cfg.get("share_discs", True))})
            except Exception as exc:
                return self.send(500, {"error": str(exc)})
            return super().do_GET()

        def do_POST(self):
            if not review.allowed_origin(self.headers.get("Origin")):
                return self.send(403, {"error": "forbidden"})
            u = urllib.parse.urlparse(self.path)
            if review.UPDATING and u.path not in ("/api/open", "/api/quit"):
                return self.send(409, {"error": "An update is being installed. Try again after Shelfrip restarts."})
            if u.path == "/api/supporting":
                try:
                    body = self.body()
                    if body.get("cancel") is True:
                        return self.send(200, supporting.cancel_refresh())
                    replace = body.get("replace", False)
                    if not isinstance(replace, bool):
                        raise ValueError("Choose whether to replace existing supporting files.")
                    cfg = dict(review.CFG)
                    return self.send(200, supporting.start_refresh(cfg, identify.tmdb_for(cfg), replace))
                except ValueError as exc:
                    return self.send(400, {"error": str(exc)})
            if u.path == "/api/open":
                body = self.body()
                fragment = body.get("fragment", "")
                if fragment not in ("", "#review", "#settings"):
                    return self.send(400, {"error": "Unknown page."})
                token = str(body.get("startup_id") or "")[:4096]
                threading.Thread(target=desktop.open_window,
                    args=(f"http://127.0.0.1:{review.PORT}/{fragment}", services.read_config().get("app_window", True), token), daemon=True).start()
                return self.send(200, {"ok": True})
            if u.path == "/api/linux/login" and sys.platform.startswith("linux"):
                try:
                    import linux_install
                    enabled = self.body().get("enabled")
                    if not isinstance(enabled, bool):
                        raise ValueError("Choose whether to start at login.")
                    linux_install.set_login(enabled)
                    return self.send(200, services.settings_view())
                except (OSError, ValueError) as exc:
                    return self.send(400, {"error": str(exc)})
            if u.path == "/api/library":
                services.library.start({**identify.DEFAULTS, **services.read_config()})
                return self.send(200, services.library.view())
            if u.path == "/api/report":
                services.library.start({**identify.DEFAULTS, **services.read_config()})
                if services.report.get("state") != "running":
                    threading.Thread(target=services.build_report, daemon=True).start()
                    services.report.update(state="running", step="Starting")
                return self.send(200, services.report)
            if u.path == "/api/pick":  # the Browse buttons on the Settings page
                b = self.body()
                got, err = desktop.pick("file" if b.get("kind") == "file" else "folder", str(b.get("start") or ""),
                                        str(b.get("title") or ""))
                if err:
                    rip_all.log(f"Browse: {err}")
                return self.send(200, {"path": got, "available": got is not None, "error": err})
            if u.path == "/api/import":  # a folder of videos ripped before, to be named like a fresh rip
                import importer
                b = self.body()
                if b.get("status"):
                    return self.send(200, {"jobs": importer.JOBS})
                src = Path(str(b.get("path") or "").strip().strip('"'))
                libs = [identify.lib_path(review.LIB_ROOT, v) for v in identify.library_dirs(review.CFG, review.LIB_ROOT).values()]
                for x in identify.extra_libraries(review.CFG):  # the other libraries, for "Use multiple libraries"
                    libs += [identify.lib_path(Path(x["path"]), v) for v in identify.library_dirs(identify.library_cfg(review.CFG, x["path"]), Path(x["path"])).values()]
                why = importer.problem(src, review.RIP_ROOT, libs)
                if why:
                    return self.send(200, {"error": why})
                if not b.get("go"):  # first ask: what's there, for the confirmation
                    vids = importer.videos(src)
                    return self.send(200, {"path": str(src), "count": len(vids), "gb": round(sum(v.stat().st_size for v in vids) / 1e9, 1),
                                           "move": importer.same_drive(src, review.RIP_ROOT)})
                with review.LOCK:
                    if review.UPDATING:
                        return self.send(409, {"error": "Shelfrip is updating. Import after it restarts."})
                    job = importer.start(src, review.RIP_ROOT, review.CFG, log=rip_all.log,
                                         on_done=lambda _d: review.plan_new_folders())
                return self.send(200, {"ok": True, "job": job})
            if u.path == "/api/tidy":
                res = tidy.clean(review.RIP_ROOT, [str(x) for x in (self.body().get("ids") or [])], services.lifecycle.busy_labels())
                if res["done"]:
                    rip_all.log(f"Tidied the rip folder: {len(res['done'])} item(s), {res['freed'] / 1e9:.1f} GB freed")
                return self.send(200, res)
            if u.path == "/api/trouble":  # an error report offered after a failure: send it, or not
                b = self.body()
                key = str(b.get("id") or "")
                if b.get("action") == "send":
                    cfg = {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}
                    return self.send(200, trouble.send(key, str(b.get("note") or "")[:1000], str(b.get("contact") or ""), cfg))
                trouble.dismiss(key)
                return self.send(200, {"ok": True})
            if u.path == "/api/feedback":
                import community
                cfg = {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}
                fb = self.body()
                if fb.get("logs"):
                    try:
                        fb["setup"] = services.setup_check()
                    except Exception:
                        pass
                return self.send(200, community.send_feedback(fb, cfg))
            if u.path == "/api/feedbacklogs":  # "See what's sent": the logs a report would carry
                # (trouble is imported at the top: importing it here too would make it a local name for
                # all of do_POST and break /api/trouble with UnboundLocalError)
                cfg = {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}
                try:
                    setup = services.setup_check()
                except Exception:
                    setup = []
                text = trouble.logs_text(cfg, str(self.body().get("label") or ""), setup)
                return self.send(200, {"text": text or "(nothing to send yet)", "size": len(text)})
            if u.path == "/api/inbox":  # mark feedback done
                import community
                cfg = {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}
                b = self.body()
                try:
                    return self.send(200, community.admin("feedback", cfg, {"id": int(b.get("id") or 0), "done": bool(b.get("done", True))}))
                except Exception as exc:
                    return self.send(200, {"error": str(exc)})
            if u.path == "/api/leaderboard":  # join (or change your nickname), or leave
                cfg = {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}
                b = self.body()
                try:
                    if b.get("action") == "join":
                        return self.send(200, leaderboard.join(b.get("name"), cfg))
                    if b.get("action") == "leave":
                        return self.send(200, leaderboard.leave(cfg))
                    return self.send(400, {"error": "Unknown action."})
                except leaderboard.Problem as exc:
                    return self.send(200, {"error": str(exc)})
            if u.path == "/api/inboxboard":  # a held or reported leaderboard entry: accept, dismiss, hide, rename or delete
                import community
                cfg = {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}
                b = self.body()
                try:
                    return self.send(200, community.admin("leaderboard", cfg, {"id": int(b.get("id") or 0),
                        "action": str(b.get("action") or ""), **({"name": str(b["name"])} if b.get("name") else {})}))
                except urllib.error.HTTPError as exc:
                    return self.send(200, {"error": leaderboard.message(exc)})
                except Exception as exc:
                    return self.send(200, {"error": str(exc)})
            if u.path == "/api/inboxlogs":  # download the logs a problem report carried, and open them
                import community
                cfg = {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **services.read_config()}
                r = community.save_feedback_logs(int(self.body().get("id") or 0), cfg)
                if r.get("path"):
                    try:
                        desktop.open_file(Path(r["path"]))
                    except OSError:
                        pass
                return self.send(200, r)
            if u.path == "/api/problem":
                try:
                    dst = services.make_problem_report()
                except Exception as exc:
                    return self.send(200, {"error": f"Couldn't make the report: {exc}"})
                if os.name == "nt":
                    import subprocess
                    subprocess.Popen(["explorer", "/select,", str(dst)])
                elif sys.platform.startswith("linux") or sys.platform == "darwin":
                    try:
                        desktop.open_file(dst.parent)
                    except OSError:
                        pass  # the response still contains the report's path
                return self.send(200, {"path": str(dst), "issues": paths.APP_URL + "/issues/new"})
            if u.path == "/api/update":
                if not (services.update.get("installer") and services.update.get("can_install")):
                    return self.send(200, {"error": "There's no update to install."})
                running = services.lifecycle.active_jobs()
                if running:
                    return self.send(200, {"error": f"Still working on {', '.join(running)}. Update once that's done."})
                if services.update.get("step") not in ("downloading", "installing"):
                    services.update["step"] = "downloading"
                    threading.Thread(target=services.install_update, daemon=True).start()
                return self.send(200, services.update)
            if u.path not in ("/api/rip", "/api/settings", "/api/quit", "/api/restart"):
                return super().do_POST()
            try:
                b = self.body()
                if u.path == "/api/rip" and b.get("action") == "dismiss_damaged":
                    services.dismiss_damaged(str(b.get("label") or ""))
                    return self.send(200, {"ok": True})
                if u.path == "/api/rip":
                    act = b.get("action")
                    if act == "stop_leftovers":
                        n = health.stop_leftovers()
                        services.lifecycle.ripper.leftovers.update(t=0.0)
                        rip_all.log(f"Stopped {n} MakeMKV process(es) left over from before")
                    elif act in ("auto_on", "auto_off"):
                        services.lifecycle.ripper.auto = act == "auto_on"
                        rip_all.log("Auto-rip on: insert discs any time" if services.lifecycle.ripper.auto else "Auto-rip off")
                    elif act == "rip_now":
                        if services.lifecycle.ripper.error:
                            return self.send(200, {**services.lifecycle.ripper.state(), "error": services.lifecycle.ripper.error})
                        services.lifecycle.ripper.rip_request = {"state": "pending"}
                        services.lifecycle.ripper.rip_once = True
                    elif act == "cancel":
                        if not rip_all.cancel(str(b.get("device") or "")):
                            return self.send(200, {"error": "That drive isn't ripping."})
                    elif act == "track_preview":
                        if not rip_all.update_track_options(str(b.get("device") or ""), b.get("track_options")):
                            return self.send(200, {"error": "That drive isn't waiting for a selection any more."})
                    elif act == "choose":  # the titles you ticked on a drive waiting for them
                        ids = b.get("ids")
                        if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
                            return self.send(200, {"error": "Tick the titles to rip first."})
                        if not ids:
                            return self.send(200, {"error": "Tick at least one title, or cancel the rip."})
                        if not rip_all.choose(str(b.get("device") or ""), ids, b.get("track_options")):
                            return self.send(200, {"error": "That drive isn't waiting for titles any more."})
                    elif act == "eject":
                        dev = str(b.get("device") or "")
                        if dev in services.lifecycle.ripper.busy:
                            return self.send(200, {"error": "That drive is ripping. Cancel it first."})
                        rip_all.eject(dev)
                    elif act in ("hide_drive", "show_drive"):
                        why = services.lifecycle.ripper.hide_drive(str(b.get("device") or ""), act == "hide_drive")
                        if why:
                            return self.send(200, {**services.lifecycle.ripper.state(), "error": why})
                    elif act == "contribute":  # read the disc for the shared database, without ripping it
                        why = services.lifecycle.ripper.contribute(str(b.get("device") or ""))
                        if why:
                            return self.send(200, {**services.lifecycle.ripper.state(), "error": why})
                    elif act == "rip_again":  # rip anyway (already ripped, or already in Plex)
                        dev = str(b.get("device") or "")
                        if any(d["device"] == dev and d.get("filing") for d in services.lifecycle.ripper.state()["drives"]):
                            return self.send(200, {**services.lifecycle.ripper.state(), "error": "That disc is being filed. Wait until it's done."})
                        services.lifecycle.ripper.finished.pop(dev, None)
                        services.lifecycle.ripper.held.pop(dev, None)
                        services.lifecycle.ripper.force.add(dev)
                        services.lifecycle.ripper.rip_once = True
                    services.lifecycle.ripper.wake.set()
                    return self.send(200, {"ok": True, **services.lifecycle.ripper.state()})
                if u.path == "/api/settings":
                    services.save_settings(b.get("values") or {})
                    return self.send(200, {"ok": True, **services.settings_view()})
                if u.path in ("/api/quit", "/api/restart"):
                    running = services.lifecycle.active_jobs()
                    if running and not b.get("force"):
                        return self.send(200, {"busy": running})
                    self.send(200, {"ok": True})
                    action = services.lifecycle.restart_app if u.path == "/api/restart" else services.lifecycle.quit_app
                    threading.Timer(0.5, lambda: action(ask=False)).start()
                    return
            except Exception as exc:
                return self.send(500, {"error": str(exc)})

    return Handler


class Server(ThreadingHTTPServer):
    # Python lets a server share a port that's already in use (SO_REUSEADDR). On Windows that means
    # Shelfrip could start on a port another program is using, and the browser would get that
    # program's answer instead (an "Unsupported method ('GET')" page). Take the port for ourselves.
    allow_reuse_address = os.name != "nt"

    def __init__(self, address, handler, lifecycle):
        self.lifecycle = lifecycle
        super().__init__(address, handler)

    def service_actions(self):
        if self.lifecycle.stop_requested:
            self.lifecycle.quit_app(ask=False)

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # Avoid HTTPServer's hostname lookup: this server only binds to loopback.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def _is_shelfrip(port: int) -> bool:
    """Is Shelfrip itself already answering on this port?"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=2) as r:
            info = json.loads(r.read().decode("utf-8"))
        return info.get("app") == paths.APP_NAME or ("current" in info and "app" not in info)
    except Exception:
        return False


def _port_taken(port: int) -> bool:
    """Is anything listening on this port, on 127.0.0.1 or ::1 ("localhost" can mean either)?"""
    for fam, host in ((socket.AF_INET, "127.0.0.1"), (getattr(socket, "AF_INET6", None), "::1")):
        if fam is None:
            continue
        try:
            with socket.socket(fam, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                if s.connect_ex((host, port)) == 0:
                    return True
        except OSError:
            pass
    return False


def open_server(start_port: int, handler, lifecycle) -> tuple[Server | None, int]:
    """Start the web server on 8765, or the next free port if another program has it.
    Returns (None, port) when Shelfrip is already running on that port."""
    for port in range(start_port, start_port + 20):
        if _is_shelfrip(port):
            return None, port
        if _port_taken(port):
            print(f"Port {port} is used by another program; trying {port + 1}.")
            continue
        try:
            return Server(("127.0.0.1", port), handler, lifecycle), port
        except OSError:
            continue
    raise SystemExit(f"Couldn't find a free port between {start_port} and {start_port + 19}.")
