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

PAGES = ["overview", "activity", "stuck", "storage", "published", "general", "engine", "service", "daemonlog", "account", "folders", "exclusions", "network",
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
    from .settings import PROFILE
    if PROFILE and "-c" not in args:
        args = [*args, *_cfg_args()]              # an account of its own has a daemon of its own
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


def _service_runs_daemon() -> bool:
    """True when the systemd user service owns the daemon; start/stop then go through systemd."""
    try:
        from . import service
        if not service.available():
            return False
        st = service.state()
        return bool(st.installed and st.enabled)
    except Exception:
        return False


def cmd_simple(name: str):
    def run(a) -> int:
        if name in ("start", "stop") and _service_runs_daemon():
            from . import service
            code, out = service.systemctl(name, service.UNIT)
            print(out or f"Background service: {name} requested")
            return code
        args = [name] + (_cfg_args() if name == "start" else [])
        code, _ = _daemon(args)
        return code
    return run


def cmd_restart(a) -> int:
    if _service_runs_daemon():
        from . import service
        code, out = service.systemctl("restart", service.UNIT)
        print(out or "Background service restarted")
        return code
    _daemon(["stop"])
    return _daemon(["start", *_cfg_args()])[0]


def cmd_toggle(a) -> int:
    """Start sync when it is stopped, stop it when it runs. Handy for a keyboard shortcut."""
    if _send("toggle:"):
        return 0
    return cmd_simple("stop" if _status_now().running else "start")(a)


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
    if a.report is not None:
        from . import support
        text = support.build(_settings(), checks)
        if a.report in ("", "-"):
            print(text, end="")
        else:
            path = os.path.expanduser(a.report)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            print(f"Support report written to {path}")
        return 0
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


def _sync_dir(st) -> str:
    from . import ydconfig
    return st.path or os.path.expanduser(ydconfig.load(os.path.expanduser(_settings()["config_path"])).dir)


def _say(text: str) -> None:
    """Print without ever failing: `| tee` or `| head` may be gone by the time we speak."""
    try:
        print(text, flush=True)
    except (BrokenPipeError, OSError):
        pass


def cmd_repair(a) -> int:
    import signal
    import time

    def interrupted(*_):
        raise KeyboardInterrupt
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)):     # a closed terminal is an interruption too
        signal.signal(sig, interrupted)
    from . import heal, synclog
    if a.restore:
        res = heal.recover()
        if res["busy"]:
            print("A repair is running right now (in the app or another terminal). Its files are not stranded.")
            return 1
        if not res["restored"] and not res["kept"]:
            print("Nothing is out of place.")
            return 0
        for rel in res["restored"]:
            print(f"  back  {rel}")
        for rel, where in res["kept"]:
            print(f"  kept  {rel}  (a newer file has its name; the older copy is in {where})")
        return 0
    st = _status_now()
    sync_dir = _sync_dir(st)
    if a.log:
        evs = synclog.file_history(sync_dir, a.log)
        if not evs:
            print(f"The recent daemon log has nothing about {a.log}")
            return 1
        for e in evs:
            t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e.when)) if e.when else "?"
            print(f"{t}  {e.kind:7}  {e.text}")
        return 0
    log = synclog.SyncLog(sync_dir)
    stuck = heal.find_stuck(sync_dir, st.error_path if st.state == "error" else "",
                            st.errors[-1] if st.errors else "", log=log)
    if st.state == "idle":
        stuck = []
    targets = a.paths or ([sf.path for sf in stuck if sf.exists] if a.all else [])
    if not targets:
        if not stuck:
            print("No stuck files. Sync is " + st.title.lower() + ".")
            verdict = log.delta_verdict()
            if verdict:
                print(verdict)
            return 0
        print(f"{len(stuck)} stuck file{'s' if len(stuck) != 1 else ''}:")
        for sf in stuck:
            mark = "*" if sf.current else " "
            how = "delta" if sf.delta else "full upload"
            print(f" {mark} {sf.path}  [{sf.reason}{', HTTP ' + sf.http if sf.http else ''}, {how}, "
                  f"refused {sf.attempts} times]")
        print("\nUpload them again with:  yandexdisk repair --all")
        return 1
    if not st.running:
        print("Sync is stopped. Start it first: yandexdisk start")
        return 1

    def restart():
        _daemon(["stop"], capture=True)
        time.sleep(2)
        _daemon(["start", *_cfg_args()], capture=True)

    def nudge():
        _daemon(["sync"], capture=True)

    back = heal.recover()
    if back["busy"]:
        print("Another repair is running (in the app or another terminal). Wait for it to finish.")
        return 1
    batches = [[t] for t in targets] if a.one_by_one else [targets]
    failed = 0
    for n, batch in enumerate(batches, 1):
        if len(batches) > 1:
            print(f"\n[{n}/{len(batches)}] {batch[0]}")
        try:
            eng = heal.HealEngine(sync_dir, batch, log=log, nudge=nudge, restart=restart,
                                  allow_restart=a.restart, strategy=a.strategy or "")
        except heal.Busy as e:
            print(e)
            return 1
        shown, last_status, status, last_word = 0, 0.0, None, time.time()
        try:
            while True:
                for _, line in eng.events[shown:]:
                    _say(line)
                    last_word = time.time()
                shown = len(eng.events)
                if time.time() - last_word > 10:
                    last_word = time.time()
                    _say(f"  {eng.phase} ({int(eng.elapsed)} s)")
                if time.time() - last_status > 3:
                    status, last_status = _status_now(), time.time()
                if not eng.tick(status):
                    break
                time.sleep(0.2)
        except KeyboardInterrupt:
            eng.cancel()                    # first the files, then the words: the output may be gone
            _say("\nInterrupted. Every file is back in its place.")
            return 130
        finally:
            eng.close()                     # whatever went wrong, no file stays out of the folder
        for _, line in eng.events[shown:]:
            print(line)
        for j in eng.jobs:
            ok = j.result in (heal.FIXED, heal.UNCONFIRMED)
            print(f"  {'ok  ' if ok else 'FAIL' if j.result in (heal.REFUSED, heal.STILL, heal.TIMEOUT) else 'skip'}"
                  f"  {j.rel}  {j.text}")
        failed += len(eng.failed)
    return 1 if failed else 0


def _tell(title: str, text: str) -> None:
    print(text)
    import shutil
    if shutil.which("notify-send") and not sys.stdout.isatty():
        subprocess.run(["notify-send", "-a", "Yandex Disk", "-i", "yandexdisk", title, text], check=False)


def _clip(text: str) -> bool:
    import shutil
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text.encode(), check=True, timeout=5)
                return True
            except (OSError, subprocess.SubprocessError):
                continue
    return False


def cmd_fm(a) -> int:
    """Actions from the file manager's right-click menu."""
    from . import filemanager as fm
    paths = list(a.paths)
    if a.stdin:
        paths += [p for p in sys.stdin.read().split("\n") if p.strip()]
    if not paths:
        print("No file given.")
        return 2
    paths = [os.path.abspath(os.path.expanduser(p)) for p in paths]
    if _send(fm.encode(a.action, paths)):
        return 0
    # the tray app is not running: do it here
    st = _status_now()
    sync_dir = _sync_dir(st)
    inside = [p for p in paths if fm.rel_in(sync_dir, p) is not None]
    if not inside:
        _tell("Yandex Disk", f"Not inside the Yandex Disk folder ({sync_dir}).")
        return 1
    if a.action == "web":
        return subprocess.call(["xdg-open", fm.web_url(sync_dir, inside[0])])
    if a.action in ("link", "unlink"):
        urls = []
        for p in inside:
            code, out = _daemon(["publish" if a.action == "link" else "unpublish", p], capture=True)
            if code != 0:
                _tell("Yandex Disk", (out.splitlines() or ["The daemon refused."])[-1])
                return 1
            if a.action == "link":
                import re
                m = re.search(r"https?://\S+", out)
                if m:
                    urls.append(m.group(0))
        if a.action == "link":
            text = "\n".join(urls)
            copied = _clip(text)
            _tell("Public link" + (" copied" if copied else ""), text)
        else:
            _tell("Yandex Disk", "Public link removed.")
        return 0
    if a.action == "repair":
        rels = [fm.rel_in(sync_dir, p) for p in inside]
        return main(["repair", *[r for r in rels if r]])
    if a.action == "exclude":
        from . import ydconfig
        cfg = ydconfig.load(os.path.expanduser(_settings()["config_path"]))
        added = []
        for p in inside:
            rel = fm.rel_in(sync_dir, p)
            if rel and os.path.isdir(p) and rel not in cfg.exclude_dirs:
                cfg.exclude_dirs.append(rel)
                added.append(rel)
        if not added:
            _tell("Yandex Disk", "Only folders inside the Yandex Disk folder can be excluded.")
            return 1
        ydconfig.save(cfg)
        _tell("Yandex Disk", "No longer synced: " + ", ".join(added) + ". Restart sync to apply: yandexdisk restart")
        return 0
    return 2


def cmd_filemanager(a) -> int:
    from . import filemanager as fm
    targets = [a.manager] if a.manager else (fm.present() if a.action == "add" else list(fm.MANAGERS))
    if a.action == "status":
        for k, (name, _) in fm.MANAGERS.items():
            found = "found" if k in fm.present() else "not installed"
            print(f"{name:18} {found:14} menu {'added' if fm.installed(k) else 'not added'}")
        return 0
    if a.action == "add" and not targets:
        print("No supported file manager found (Dolphin, Files, Nemo, Caja).")
        return 1
    for k in targets:
        for p in (fm.install(k) if a.action == "add" else fm.remove(k)):
            print(f"{'Added' if a.action == 'add' else 'Removed'} {p}")
    return 0


def cmd_engine(a) -> int:
    from . import engine_link
    if a.args[:1] in (["install"], ["uninstall"]):
        from . import packages
        try:
            if a.args[0] == "uninstall":
                packages.engine_uninstall()
                print("Removed. Your files, the sign-in and the settings are still there.")
                return 0
            ways = [w for w, _ in packages.engine_ways()]
            way = a.args[1] if len(a.args) > 1 else ways[0]
            if way not in ways:
                print(f"Choose one of: {', '.join(ways)}")
                return 2
            packages.engine_install(way)
            print(f"yandexdisk-engine {engine_link.version()} is installed.")
            return 0
        except packages.Failed as e:
            print(e)
            return 1
    if not engine_link.version():
        print("yandexdisk-engine is not installed. Install it with: yandexdisk engine install")
        return 1
    return engine_link.mod("cli").main(a.args or ["status"])


def cmd_daemon(a) -> int:
    """Yandex's own daemon as a whole: keep it off, turn it on, install it, remove it."""
    from . import packages, service
    from .diagnostics import find_binary
    s = _settings()
    try:
        if a.action == "install":
            packages.daemon_install()
            print("Installed. Sign in with: yandexdisk login")
            return 0
        if a.action == "uninstall":
            binary = find_binary(s["binary"])
            if not binary:
                print("yandex-disk is not installed.")
                return 1
            packages.daemon_uninstall(binary)
            print("Removed. Your Yandex Disk folder and its files are still there.")
            return 0
    except packages.Failed as e:
        print(e)
        return 1
    if a.action == "status":
        off = "kept off" if s["daemon_off"] else "not kept off"
        print(f"Program  {find_binary(s['binary']) or 'not installed'}\nState    {_status_now().title}, {off}")
        return 0
    if _send("daemon-" + a.action):               # the running app does it and knows about it
        print("Asked the running app.")
        return 0
    if a.action == "off":
        st = service.state()
        on = bool(st.installed and st.enabled)
        fronts = [p for p, active in service.frontend_autostarts() if active]
        if not s["daemon_off"]:
            s.set("daemon_off", {"service": on, "frontends": [str(p) for p in fronts],
                                 "launch": bool(s["start_daemon_on_launch"])})
        s.set("start_daemon_on_launch", False)
        for p in fronts:
            service.disable_frontend_autostart(p)
        if on:
            service.disable(now=True)
        _daemon(["stop"], capture=True)
        print("Yandex's daemon is off and stays off. Turn it on with: yandexdisk daemon on")
        return 0
    was = s["daemon_off"] or {}
    s.set("daemon_off", {})
    s.set("start_daemon_on_launch", bool(was.get("launch", True)))
    from pathlib import Path
    for p in was.get("frontends", []):
        service.enable_frontend_autostart(Path(p))
    if was.get("service"):
        return main(["service", "enable"])
    return _daemon(["start", *_cfg_args()])[0]


def cmd_background(a) -> int:
    """Start what this account wants to have running, without a window. The tray app calls this for the
    accounts that it does not show."""
    from . import engine_link, service
    s = _settings()
    if s["start_daemon_on_launch"] and not s["daemon_off"] and _binary() and not (
            service.state().enabled if service.available() else False) and _status_now().state == "stopped":
        from . import ydconfig
        auth = Path(ydconfig.load(os.path.expanduser(s["config_path"])).auth).expanduser()
        if auth.is_file():
            _daemon(["start", *_cfg_args()], capture=True)
    if s["engine_autostart"] and not s["engine_off"] and engine_link.version():
        return engine_link.mod("cli").main(["start"])
    return 0


def cmd_accounts(a) -> int:
    from . import profiles
    from .settings import PROFILE
    try:
        if a.action == "add":
            cfg = profiles.add(a.name or "", a.folder or "")
            print(f"Account {a.name} is ready. Its daemon settings are in {cfg}.\nSign in with: "
                  f"yandexdisk --account {a.name} login")
        elif a.action == "remove":
            if not a.name or a.name == PROFILE:
                print("Switch to another account first: yandexdisk accounts use default" if a.name else "Which one?")
                return 1
            subprocess.run(profiles.command("--account", a.name, "stop"), capture_output=True)
            subprocess.run(profiles.command("--account", a.name, "engine", "stop"), capture_output=True)
            print(f"Removed. Its settings were moved to {profiles.remove(a.name)}; its files stay where they are.")
        elif a.action == "use":
            name = "" if a.name in (None, "", "default") else a.name
            if name not in profiles.names():
                print(f"There is no account called {name}.")
                return 1
            if not _send(f"account:{name}"):
                profiles.use(name)
            print(f"{profiles.title(name)} is in use.")
        else:
            for name in profiles.names():
                print(f"{'*' if name == PROFILE else ' '} {name or 'default':16} {profiles.daemon_config(name)}")
    except ValueError as e:
        print(e)
        return 1
    return 0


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
    from . import engine_link, profiles
    if profiles.appimage():
        print("Download the new AppImage: https://github.com/bayramkotan/yandexdisk/releases/latest")
        return 0
    base = [sys.executable, "-m", "pip", "install", "--upgrade", "yandexdisk"]
    if engine_link.version():
        base.append(engine_link.PACKAGE)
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
    ap.add_argument("--account", metavar="NAME", help="use this account (see: yandexdisk accounts)")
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
    sub.add_parser("toggle", help="start sync when it is stopped, stop it when it runs").set_defaults(func=cmd_toggle)
    p = sub.add_parser("publish", help="share a file or folder and print its public link")
    p.add_argument("path")
    p.add_argument("--overwrite", action="store_true", help="replace a file with the same name on Disk")
    p.set_defaults(func=cmd_publish)
    p = sub.add_parser("unpublish", help="remove the public link of a file or folder")
    p.add_argument("path")
    p.set_defaults(func=cmd_unpublish)
    sub.add_parser("login", help="sign in to Yandex in this terminal").set_defaults(func=cmd_login)
    p = sub.add_parser("doctor", help="run diagnostics and print a report")
    p.add_argument("--report", nargs="?", const="", metavar="FILE",
                   help="write a full support report (checks, status, logs, settings; no passwords) "
                        "to FILE, or print it")
    p.set_defaults(func=cmd_doctor)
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
    p = sub.add_parser("fm", help="action from the file manager's right-click menu")
    p.add_argument("action", choices=["link", "unlink", "web", "repair", "exclude"])
    p.add_argument("paths", nargs="*")
    p.add_argument("--stdin", action="store_true", help="read more paths from standard input, one per line")
    p.set_defaults(func=cmd_fm)

    p = sub.add_parser("filemanager", help="add or remove the right-click menu in the file manager")
    p.add_argument("action", choices=["status", "add", "remove"], nargs="?", default="status")
    p.add_argument("manager", nargs="?", choices=["dolphin", "nautilus", "nemo", "caja", "thunar"])
    p.set_defaults(func=cmd_filemanager)

    p = sub.add_parser("repair", help="list stuck files, or re-upload them from scratch")
    p.add_argument("paths", nargs="*", help="files to re-upload, relative to the Yandex Disk folder")
    p.add_argument("--all", action="store_true", help="re-upload every stuck file")
    p.add_argument("--restore", action="store_true", help="put back files parked by an unfinished repair")
    p.add_argument("--restart", action="store_true",
                   help="restart the daemon when it sits in its two-minute retry delay (it re-indexes everything)")
    p.add_argument("--one-by-one", action="store_true", help="repair the files one after another")
    p.add_argument("--strategy", choices=["same", "fresh"],
                   help="same: move out and back under the same name; fresh: upload under a temporary "
                        "name, then rename back. Default: what worked before")
    p.add_argument("--log", metavar="PATH", help="show what the daemon sent and got back for one file")
    p.set_defaults(func=cmd_repair)
    p = sub.add_parser("daemon", help="Yandex's own daemon: keep it off, turn it on, install or remove it")
    p.add_argument("action", choices=["status", "off", "on", "install", "uninstall"], nargs="?", default="status")
    p.set_defaults(func=cmd_daemon)
    p = sub.add_parser("engine", help="the app's own sync engine: install, or any yandexdisk-engine command")
    p.add_argument("args", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_engine)
    p = sub.add_parser("accounts", help="more than one Yandex account: list, add, use, remove")
    p.add_argument("action", choices=["list", "add", "use", "remove"], nargs="?", default="list")
    p.add_argument("name", nargs="?")
    p.add_argument("--folder", help="for add: where its files go (default ~/Yandex.Disk-NAME)")
    p.set_defaults(func=cmd_accounts)
    sub.add_parser("background", help="start this account's sync without a window").set_defaults(func=cmd_background)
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
    raw = sys.argv[1:] if argv is None else list(argv)
    if raw[:1] == ["--account"] and len(raw) > 1:     # before anything reads the settings
        from . import profiles
        name = "" if raw[1] == "default" else raw[1]
        if name not in profiles.names():
            print(f"There is no account called {name}. Add it with: yandexdisk accounts add {name}", file=sys.stderr)
            return 2
        profiles.activate(name)
        raw = raw[2:]
    if raw[:1] == ["engine"]:               # everything after it belongs to the engine, options too
        return cmd_engine(argparse.Namespace(args=raw[1:]))
    argv = raw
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
