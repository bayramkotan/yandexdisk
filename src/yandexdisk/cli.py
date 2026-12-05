"""Command line: `yandexdisk` (or `yd`). With no command it starts the tray app."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from . import __version__

VERSION_FLAGS = {"-v", "-V", "--version", "--Version", "-version", "--VERSION", "version"}

PAGES = ["overview", "activity", "stuck", "published", "general", "service", "daemonlog", "account", "folders", "exclusions", "network",
         "notifications", "appearance", "diagnostics", "console", "about"]


def _settings():
    from .settings import Settings
    return Settings()


def _binary() -> str | None:
    from .daemon import find_binary
    return find_binary(_settings()["binary"])


def _cfg_args() -> list[str]:
    p = Path(os.path.expanduser(_settings()["config_path"]))
    return ["-c", str(p)] if p.is_file() else []


def _daemon(args: list[str], capture: bool = False) -> tuple[int, str]:
    binary = _binary()
    if not binary:
        from .diagnostics import install_hint
        print("yandex-disk is not installed. Install it with:\n  " + install_hint(), file=sys.stderr)
        return 127, ""
    env = dict(os.environ, LC_ALL="C", LANG="C")
    if capture:
        p = subprocess.run([binary, *args], capture_output=True, text=True, env=env)
        return p.returncode, (p.stdout + p.stderr).strip()
    return subprocess.call([binary, *args], env=env), ""


def _send(msg: str) -> bool:
    from PySide6.QtCore import QCoreApplication
    from .app import send_to_running
    _app = QCoreApplication.instance() or QCoreApplication([])
    return send_to_running(msg)


def cmd_status(a) -> int:
    from .status import format_size, parse_status
    code, out = _daemon(["status", *_cfg_args()], capture=True)
    if code == 127:
        return code
    st = parse_status(out, code)
    if a.json:
        print(json.dumps({k: v for k, v in st.__dict__.items() if k != "raw"}, indent=2))
        return 0
    if a.raw:
        print(out)
        return 0
    print(f"State      {st.title}" + (f" ({st.raw_state})" if st.raw_state else ""))
    if st.path:
        print(f"Folder     {st.path}")
    if st.total:
        print(f"Used       {format_size(st.used)} of {format_size(st.total)}, {format_size(st.available)} free")
    if st.trash is not None:
        print(f"Trash      {format_size(st.trash)}")
    if st.progress_total:
        print(f"Progress   {format_size(st.progress_done)} of {format_size(st.progress_total)} "
              f"({st.progress_pct or 0:.0f}%)")
    for e in st.errors:
        print(f"Error      {e}")
    if st.last_items:
        print("Recently synced")
        for kind, path in st.last_items:
            print(f"  {'dir ' if kind == 'dir' else 'file'}  {path}")
    return 0 if st.state != "stopped" else 3


def cmd_simple(name: str):
    def run(a) -> int:
        args = [name] + (_cfg_args() if name == "start" else [])
        code, _ = _daemon(args)
        return code
    return run


def cmd_restart(a) -> int:
    _daemon(["stop"])
    return _daemon(["start", *_cfg_args()])[0]


def cmd_publish(a) -> int:
    code, out = _daemon(["publish", *(["--overwrite"] if a.overwrite else []), a.path], capture=True)
    print(out)
    if code == 0:
        from .daemon import URL_RE
        from .settings import Published
        m = URL_RE.search(out)
        if m:
            Published().add(os.path.abspath(a.path), m.group(0))
    return code


def cmd_unpublish(a) -> int:
    code, out = _daemon(["unpublish", a.path], capture=True)
    print(out)
    if code == 0:
        from .settings import Published
        Published().remove(os.path.abspath(a.path))
    return code


def cmd_login(a) -> int:
    from . import ydconfig
    cfg = ydconfig.load(os.path.expanduser(_settings()["config_path"]))
    if not cfg.exists:
        Path(cfg.dir).expanduser().mkdir(parents=True, exist_ok=True)
        ydconfig.save(cfg)
        print(f"Created {cfg.path}")
    Path(cfg.auth).expanduser().parent.mkdir(parents=True, exist_ok=True)
    return _daemon(["token", str(Path(cfg.auth).expanduser())])[0]


def cmd_doctor(a) -> int:
    from .diagnostics import FAIL, report, run_checks
    checks = run_checks(_settings())
    print(report(checks))
    return 1 if any(c.level == FAIL for c in checks) else 0


def cmd_open(a) -> int:
    from . import ydconfig
    folder = os.path.expanduser(ydconfig.load(os.path.expanduser(_settings()["config_path"])).dir)
    return subprocess.call(["xdg-open", folder])


def cmd_web(a) -> int:
    return subprocess.call(["xdg-open", "https://disk.yandex.com/client/disk"])


def cmd_settings(a) -> int:
    page = a.page or "general"
    if _send(f"show:{page}"):
        return 0
    from .app import run_gui
    return run_gui(page=page)


def cmd_quit(a) -> int:
    if _send("quit:stop" if a.stop else "quit:"):
        return 0
    print("The tray app is not running.")
    return 1


def cmd_autostart(a) -> int:
    from . import autostart
    if a.state == "status":
        print("on" if autostart.is_enabled() else "off")
    else:
        autostart.set_enabled(a.state == "on")
        print(f"Autostart {a.state}: {autostart.AUTOSTART}")
    return 0


def cmd_install_desktop(a) -> int:
    from . import autostart
    print(f"Added {autostart.install_menu_entry()}")
    return 0


def _status_now():
    from .status import parse_status
    code, out = _daemon(["status", *_cfg_args()], capture=True)
    return parse_status(out, code)


def cmd_repair(a) -> int:
    import time
    from . import repair, ydconfig
    if a.restore:
        sessions = repair.load_sessions()
        if not sessions:
            print("No parked files.")
            return 0
        for s in sessions:
            restored, renamed = repair.restore(s)
            print(f"Put back {len(restored)} files from {s.root}" +
                  (f" ({len(renamed)} with a '(restored …)' suffix)" if renamed else ""))
        return 0
    st = _status_now()
    if a.log:
        sync_dir = st.path or os.path.expanduser(ydconfig.load(os.path.expanduser(_settings()["config_path"])).dir)
        evs = repair.file_history(sync_dir, a.log)
        if not evs:
            print(f"The recent daemon log has nothing about {a.log}")
            return 1
        for e in evs:
            t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.when)) if e.when else "?"
            print(f"{t}  {e.kind:7}  {e.text}")
        return 0
    sync_dir = st.path or os.path.expanduser(ydconfig.load(os.path.expanduser(_settings()["config_path"])).dir)
    stuck = repair.find_stuck(sync_dir, st.error_path, st.errors[-1] if st.errors else "")
    if st.state == "idle" and not st.error_path:
        stuck = []
    targets = a.paths or ([sf.path for sf in stuck] if a.all else [])
    if not targets:
        if not stuck:
            print("No stuck files. Sync is " + st.title.lower() + ".")
            return 0
        print(f"{len(stuck)} stuck files:")
        for sf in stuck:
            mark = "*" if sf.current else " "
            print(f" {mark} {sf.path}  [{sf.reason}{', HTTP ' + sf.http if sf.http else ''}]")
        print("\nRe-upload them with:  yandexdisk repair --all")
        return 1
    if not st.running:
        print("Sync is stopped. Start it first: yandexdisk start")
        return 1

    def restart():
        _daemon(["stop"], capture=True)
        time.sleep(2)
        _daemon(["start", *_cfg_args()], capture=True)

    batches = [[t] for t in targets] if a.one_by_one else [targets]
    failed = 0
    for n, batch in enumerate(batches, 1):
        if len(batches) > 1:
            print(f"\n[{n}/{len(batches)}] {batch[0]}")
        eng = repair.RepairEngine(sync_dir, batch, kick=None,
                                  restart=restart, restart_when_stuck=a.restart)
        shown = 0
        try:
            while True:
                for line in eng.events[shown:]:
                    print(line, flush=True)
                shown = len(eng.events)
                if not eng.tick(_status_now()):
                    break
                time.sleep(3)
        except KeyboardInterrupt:
            print("\nInterrupted, putting the files back")
            eng.cancel()
            return 130
        for line in eng.events[shown:]:
            print(line)
        for j in eng.jobs.values():
            print(f"  {'ok  ' if j.step == 'done' else 'FAIL'}  {j.rel}  {j.detail}")
        failed += len(eng.failed)
    return 1 if failed else 0


def cmd_service(a) -> int:
    from . import service
    if not service.available():
        print("systemd user services are not available on this system.")
        return 1
    act = a.action
    if act == "status":
        st = service.state()
        print(f"Unit       {service.UNIT} ({'installed' if st.installed else 'not installed'})")
        print(f"State      {st.active}{' / ' + st.sub if st.sub else ''}")
        print(f"At boot    {'yes' if st.enabled else 'no'}")
        print(f"Linger     {'yes (runs without a login)' if st.linger else 'no'}")
        if st.pid:
            print(f"PID        {st.pid}")
        return 0 if st.running else 3
    if act == "logs":
        print(service.journal(a.lines))
        return 0
    if act in ("install", "enable"):
        binary = _binary()
        if not binary:
            return 127
        code, out = _daemon(["status", *_cfg_args()], capture=True)
        from .status import parse_status
        if parse_status(out, code).running and not service.state().running:
            print("Stopping the daemon that is already running so systemd can take over")
            _daemon(["stop"], capture=True)
        cfg = os.path.expanduser(_settings()["config_path"])
        cfg = cfg if os.path.isfile(cfg) else ""
        print("Testing the service command in the foreground…")
        ok, out = service.preflight(binary, cfg)
        if not ok:
            print(f"The daemon does not start with the service command: {out}\nThe service was not enabled.")
            _daemon(["start", *_cfg_args()], capture=True)
            return 1
        ok, out = service.install(binary, cfg)
        print(("Installed " if ok else "Install failed: ") + out)
        if not ok:
            return 1
        ok, out = service.enable(now=True)
        print("Enabled and started" if ok else f"Enable failed: {out}")
        return 0 if ok else 1
    if act == "disable":
        ok, out = service.disable(now=True)
        print("Disabled and stopped" if ok else out)
        return 0 if ok else 1
    if act == "remove":
        ok, out = service.uninstall()
        print("Removed" if ok else out)
        return 0 if ok else 1
    if act == "linger":
        ok, out = service.set_linger(a.value != "off")
        print(out if ok else f"{out}\nRun: {service.LINGER_FIX}")
        return 0 if ok else 1
    code, out = service.systemctl(act, service.UNIT)
    if out:
        print(out)
    return code


def cmd_shortcuts(a) -> int:
    from . import shortcuts, ydconfig
    kinds = list(shortcuts.KINDS) if not a.kinds else a.kinds
    bad = [k for k in kinds if k not in shortcuts.KINDS]
    if bad:
        print("Unknown shortcut: " + ", ".join(bad) + ". Use folder, app or service.")
        return 2
    sync_dir = os.path.expanduser(ydconfig.load(os.path.expanduser(_settings()["config_path"])).dir)
    for k in kinds:
        if a.action == "create":
            print(f"Created {shortcuts.create(k, sync_dir)}")
        else:
            print(("Removed " if shortcuts.remove(k) else "Not found: ") + str(shortcuts.path_for(k)))
    return 0


def cmd_update(a) -> int:
    base = [sys.executable, "-m", "pip", "install", "--upgrade", "yandexdisk"]
    p = subprocess.run(base, capture_output=True, text=True)
    if p.returncode != 0 and "externally-managed-environment" in (p.stdout + p.stderr):
        p = subprocess.run(base + ["--break-system-packages"], capture_output=True, text=True)
    print((p.stdout + p.stderr).strip())
    return p.returncode


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="yandexdisk",
        description="Tray control center for the Yandex Disk console client. Run with no command to start "
                    "the tray app.")
    ap.add_argument("--hidden", action="store_true", help="start in the tray without opening the window")
    ap.add_argument("--page", choices=PAGES, help="open the control center on this page")
    sub = ap.add_subparsers(dest="command", metavar="command")

    p = sub.add_parser("status", help="show the daemon status")
    p.add_argument("--json", action="store_true", help="print parsed status as JSON")
    p.add_argument("--raw", action="store_true", help="print the daemon output as is")
    p.set_defaults(func=cmd_status)
    for name, text in [("start", "start the sync daemon"), ("stop", "stop the sync daemon"),
                       ("sync", "ask the daemon to sync now")]:
        sub.add_parser(name, help=text).set_defaults(func=cmd_simple(name))
    sub.add_parser("restart", help="stop and start the daemon").set_defaults(func=cmd_restart)
    p = sub.add_parser("publish", help="share a file or folder and print its public link")
    p.add_argument("path")
    p.add_argument("--overwrite", action="store_true", help="replace a file with the same name on Disk")
    p.set_defaults(func=cmd_publish)
    p = sub.add_parser("unpublish", help="remove the public link of a file or folder")
    p.add_argument("path")
    p.set_defaults(func=cmd_unpublish)
    sub.add_parser("login", help="sign in to Yandex in this terminal").set_defaults(func=cmd_login)
    sub.add_parser("doctor", help="run diagnostics and print a report").set_defaults(func=cmd_doctor)
    sub.add_parser("open", help="open the Yandex Disk folder").set_defaults(func=cmd_open)
    sub.add_parser("web", help="open Yandex Disk in the browser").set_defaults(func=cmd_web)
    p = sub.add_parser("settings", help="open the control center on a page")
    p.add_argument("page", nargs="?", choices=PAGES)
    p.set_defaults(func=cmd_settings)
    p = sub.add_parser("quit", help="quit the running tray app")
    p.add_argument("--stop", action="store_true", help="also stop the sync daemon")
    p.set_defaults(func=cmd_quit)
    p = sub.add_parser("autostart", help="open the tray app at login")
    p.add_argument("state", choices=["on", "off", "status"])
    p.set_defaults(func=cmd_autostart)
    sub.add_parser("install-desktop", help="add Yandex Disk to the application menu").set_defaults(
        func=cmd_install_desktop)
    p = sub.add_parser("repair", help="list stuck files, or re-upload them from scratch")
    p.add_argument("paths", nargs="*", help="files to re-upload, relative to the Yandex Disk folder")
    p.add_argument("--all", action="store_true", help="re-upload every stuck file")
    p.add_argument("--restore", action="store_true", help="put back files parked by an unfinished repair")
    p.add_argument("--restart", action="store_true",
                   help="restart the daemon when it sits in its two-minute retry delay (it re-indexes everything)")
    p.add_argument("--one-by-one", action="store_true", help="repair the files one after another")
    p.add_argument("--log", metavar="PATH", help="show what the daemon sent and got back for one file")
    p.set_defaults(func=cmd_repair)
    p = sub.add_parser("service", help="run the daemon as a systemd user service")
    p.add_argument("action", choices=["status", "install", "enable", "disable", "remove", "start", "stop",
                                      "restart", "logs", "linger"])
    p.add_argument("value", nargs="?", choices=["on", "off"], help="for linger: on or off")
    p.add_argument("-n", "--lines", type=int, default=100, help="lines of log to show")
    p.set_defaults(func=cmd_service)
    p = sub.add_parser("shortcuts", help="desktop shortcuts for the folder, the app and the service page")
    p.add_argument("action", choices=["create", "remove"])
    p.add_argument("kinds", nargs="*", metavar="folder|app|service")
    p.set_defaults(func=cmd_shortcuts)
    sub.add_parser("update", help="upgrade yandexdisk from PyPI").set_defaults(func=cmd_update)
    return ap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in VERSION_FLAGS:
        print(f"yandexdisk {__version__}")
        return 0
    a = build_parser().parse_args(argv)
    if getattr(a, "func", None):
        return int(a.func(a) or 0)
    from .app import run_gui
    return run_gui(hidden=a.hidden, page=a.page)


if __name__ == "__main__":
    sys.exit(main())
