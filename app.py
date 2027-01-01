"""Assemble and start Shelfrip’s desktop application and local HTTP server."""
from __future__ import annotations

import json
from pathlib import Path
import os
import signal
import sys
import threading
import time
import urllib.parse
import urllib.request

import desktop
import health
import identify
import leaderboard
import paths
import review
import rip_all

import notifications
import rip_progress
import library_browser
import library_reports
import settings
import setup_checks
import diagnostics
import updates
from updates import installed_copy
import web
from desktop_lifecycle import Lifecycle
from ripper import Ripper
from settings import JOB_DEFAULTS


RUNTIME = Lifecycle(review, Path(__file__).resolve())


def notify(title: str, text: str) -> None:
    notifications.notify(title, text, _read_config(), tray=lambda: RUNTIME.tray)


def weekly_recap() -> None:
    notifications.weekly_recap({**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **_read_config()}, notify)


PROGRESS = rip_progress.ProgressService()


def job_stats(waiting: int, ripping: int) -> dict:
    cfg = {**rip_all.DEFAULT_CONFIG, **identify.DEFAULTS, **JOB_DEFAULTS, **_read_config()}
    return PROGRESS.job_stats(cfg, waiting, ripping)


def dismiss_damaged(label: str) -> None:
    rip_progress.dismiss_damaged(label, {**rip_all.DEFAULT_CONFIG, **_read_config()})


def rips_in_progress(root) -> list[dict]:
    return PROGRESS.rips_in_progress(root)


def setup_check() -> list[dict]:
    return setup_checks.setup_check({**rip_all.DEFAULT_CONFIG, **identify.DEFAULTS, **_read_config()})


LIBRARY_REPORT = library_reports.LibraryReport()
REPORT = LIBRARY_REPORT.state
LIBRARY = library_browser.Inventory()


def build_report() -> None:
    LIBRARY_REPORT.build(library=review.library, cfg=review.CFG, tmdb=review.TMDB)


UPDATE: dict = {"app": paths.APP_NAME, "current": paths.APP_VERSION}
BOOT = f"{os.getpid()}-{time.time_ns()}"  # exec restarts retain the PID; every boot still needs a new ID


def install_update() -> None:
    updates.install_update(UPDATE, review=review, lifecycle=RUNTIME)


def make_problem_report() -> Path:
    return diagnostics.make_problem_report(_read_config(), review.RIP_ROOT, installed=installed_copy(),
                                           setup_check=setup_check, drive_state=lambda: RUNTIME.ripper.state())


def check_update() -> None:
    updates.check_update(_read_config(), UPDATE)


def _full_config() -> dict:
    return {**rip_all.DEFAULT_CONFIG, **JOB_DEFAULTS, **_read_config()}


def _read_config(strict: bool = False) -> dict:
    return settings.read_config(strict)


def settings_view() -> dict:
    return settings.settings_view(_read_config(), setup_check=setup_check, update=UPDATE,
                                  tray=RUNTIME.tray, desktop_status=linux_desktop_status())


def linux_desktop_status() -> dict:
    if not sys.platform.startswith("linux"):
        return {}
    import linux_install
    return {"installed": installed_copy(), "start_at_login": linux_install.login_enabled()}


def save_settings(values: dict) -> None:
    """Merge the values from the Settings page or setup wizard into config.json.

    Only known keys are kept, each checked against its kind (number, yes/no, one of the listed
    choices, folder). An empty secret keeps the saved key. Raises ValueError with a message
    for the user when a value can't be used or the file can't be read.
    """
    with paths.CONFIG_LOCK:  # the wizard autosaves while you type: one read-modify-write at a time
        settings.save_values(values)
    review.reload_config()
    if RUNTIME.ripper:
        RUNTIME.ripper.wake.set()


Handler = web.make_handler(web.WebServices(
    library=LIBRARY, lifecycle=RUNTIME, report=REPORT, update=UPDATE, boot=BOOT,
    read_config=lambda: _read_config(), settings_view=lambda: settings_view(),
    save_settings=lambda values: save_settings(values), build_report=lambda: build_report(),
    setup_check=lambda: setup_check(), make_problem_report=lambda: make_problem_report(),
    install_update=lambda: install_update(), dismiss_damaged=lambda label: dismiss_damaged(label)))


def open_server():
    return web.open_server(review.PORT, Handler, RUNTIME)


def main() -> None:
    if "--detach" in sys.argv or "--desktop-launch" in sys.argv:
        if not (sys.platform.startswith("linux") or sys.platform == "darwin"):
            raise SystemExit("--detach is supported on Linux and macOS.")
        import background
        args = [a for a in sys.argv[1:] if a not in ("--detach", "--background", "--desktop-launch")]
        if "--desktop-launch" in sys.argv and "--background" not in sys.argv:
            args.append("--open-window")
        result = background.launch([sys.executable, str(Path(__file__).resolve()), *args], desktop.LOG_PATH)
        print(f"Shelfrip {'is already running' if result['existing'] else 'started in the background'}: "
              f"http://127.0.0.1:{result['port']}/ (log: {desktop.LOG_PATH})")
        return
    for arg in sys.argv[1:]:
        if arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])
            if not 1 <= port <= 65515:
                raise SystemExit("Port must be between 1 and 65515.")
            review.PORT = port
    if sys.platform.startswith("linux") or sys.platform == "darwin":
        # The server loop performs cleanup outside the signal handler. Even
        # starting a thread here could acquire a lock held by interrupted code.
        def stop_signal(*_):
            RUNTIME.stop_requested = True
        signal.signal(signal.SIGTERM, stop_signal)
        signal.signal(signal.SIGHUP, stop_signal)
    if desktop.use_log_file():
        print(f"\n=== Shelfrip {paths.APP_VERSION} started {time.strftime('%Y-%m-%d %H:%M:%S')}")
    srv, port = open_server()
    review.PORT = port
    url = f"http://127.0.0.1:{port}/"
    cfg = _read_config()
    use_window = cfg.get("app_window", True)
    if srv is None:
        print("Shelfrip is already running. Opening it.")
        if "--background" not in sys.argv or "--open-window" in sys.argv:
            if sys.platform.startswith("linux") or sys.platform == "darwin":
                data = json.dumps({"startup_id": os.environ.get("XDG_ACTIVATION_TOKEN") or os.environ.get("DESKTOP_STARTUP_ID", "")}).encode()
                with urllib.request.urlopen(urllib.request.Request(url + "api/open", data=data,
                    headers={"Content-Type": "application/json"}), timeout=5) as response:
                    response.read()
            else:
                desktop.open_window(url, use_window)
        if sys.platform.startswith("linux") or sys.platform == "darwin":
            import background
            background.ready(port, existing=True)
        return
    if paths.MIGRATION_NOTE:
        print(paths.MIGRATION_NOTE)
    if sys.platform.startswith("linux") and installed_copy():
        import linux_install
        linux_install.hold_running_lock()
    try:
        if health.find_leftovers():
            print(f"{len(health.LEFTOVER)} MakeMKV process(es) are still running from before.")
    except Exception:
        pass
    RUNTIME.ripper = Ripper(review=review, notify=notify, weekly_recap=weekly_recap,
                    setup_check=setup_check, job_stats=job_stats, rips_in_progress=rips_in_progress)
    threading.Thread(target=check_update, daemon=True).start()
    leaderboard.start(_full_config)
    try:
        if review.RIP_ROOT.exists():
            print("Naming new rips...")
            print(f"  {review.plan_new_folders()} new disc(s) named.")
    except Exception as exc:
        print(f"  couldn't name new rips: {exc}")
    print(f"Shelfrip: {url}  (quit from the tray icon by the clock, or the Quit button on the page)")
    if cfg.get("tray_icon", True) or (os.name == "nt" and (sys.stdout is None or not desktop.owns_console())):
        RUNTIME.start_tray(url, use_window)  # with no console window, the tray icon is the way to quit
    if "--background" not in sys.argv or "--open-window" in sys.argv:
        threading.Timer(0.8, lambda: desktop.open_window(url, use_window)).start()
    if sys.platform.startswith("linux") or sys.platform == "darwin":
        import background
        background.ready(port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        RUNTIME.stop_work()
        if RUNTIME.tray:
            RUNTIME.tray.remove()
        if sys.platform.startswith("linux"):
            import linux_window
            linux_window.close()
        srv.server_close()


if __name__ == "__main__":
    main()
