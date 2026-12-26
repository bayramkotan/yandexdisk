"""Health checks for the yandex-disk setup. Pure Python, safe to run in a thread."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import ydconfig
from .daemon import find_binary
from .status import format_size, parse_status

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"

INOTIFY_FILE = Path("/proc/sys/fs/inotify/max_user_watches")
INOTIFY_RECOMMENDED = 524288


@dataclass
class Check:
    key: str
    title: str
    level: str
    detail: str
    fix: str = ""        # shell command the user can copy
    action: str = ""     # in-app action key: login, open_folders, start, install


def _distro() -> str:
    try:
        text = Path("/etc/os-release").read_text()
    except OSError:
        return ""
    ids = []
    for line in text.splitlines():
        if line.startswith(("ID=", "ID_LIKE=")):
            ids += line.split("=", 1)[1].strip().strip('"').split()
    return " ".join(ids)


def install_hint() -> str:
    d = _distro()
    if any(x in d for x in ("arch", "cachyos", "manjaro", "endeavouros")):
        return "paru -S yandex-disk"
    if any(x in d for x in ("debian", "ubuntu", "mint", "pop")):
        return ("cd /tmp && wget https://repo.yandex.ru/yandex-disk/yandex-disk_latest_amd64.deb && "
                "sudo apt install ./yandex-disk_latest_amd64.deb")
    if any(x in d for x in ("fedora", "rhel", "centos", "suse")):
        return "sudo dnf install https://repo.yandex.ru/yandex-disk/yandex-disk-latest.x86_64.rpm"
    return "See https://yandex.com/support/disk-desktop-linux/"


def _run(args: list[str], timeout: float = 8) -> tuple[int, str]:
    env = dict(os.environ, LC_ALL="C", LANG="C")
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)


FRONTENDS = ("yandex-disk-indicator", "yd-tools", "yandex-disk-gui")


def scan_processes() -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Real yandex-disk daemons (argv[0] is the program) and other tray front ends."""
    daemons, frontends = [], []
    if not os.path.isdir("/proc/self"):
        return daemons, frontends                 # Yandex's daemon exists on Linux only
    uid = os.getuid()
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            if d.stat().st_uid != uid:
                continue
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        args = [a.decode(errors="replace") for a in argv if a]
        if not args:
            continue
        prog = os.path.basename(args[0])
        if prog == "yandex-disk":
            if len(args) > 1 and args[1] in ("status", "sync", "stop", "start", "publish", "unpublish",
                                              "token", "--version", "-v", "-h", "--help"):
                continue        # a short-lived command, not the daemon
            daemons.append((int(d.name), " ".join(args)))
        else:
            for a in args[:2]:
                base = os.path.basename(a)
                if base in FRONTENDS:
                    frontends.append((int(d.name), base))
                    break
    return daemons, frontends


def run_checks(settings) -> list[Check]:
    checks: list[Check] = []
    binary = find_binary(settings["binary"])
    cfg = ydconfig.load(settings["config_path"])

    # 1. binary
    if binary:
        code, out = _run([binary, "--version"])
        ver = out.splitlines()[0] if out else "unknown version"
        checks.append(Check("binary", "yandex-disk is installed", OK, f"{binary} — {ver}"))
    else:
        checks.append(Check("binary", "yandex-disk is not installed", FAIL,
                            "The tray app controls the official Yandex Disk console client. Install it first.",
                            fix=install_hint(), action="install"))

    # 2. config file
    if cfg.exists:
        checks.append(Check("config", "Config file found", OK, str(cfg.path)))
    else:
        checks.append(Check("config", "No config file", FAIL,
                            f"{cfg.path} does not exist. Choose a sync folder and sign in to create it.",
                            action="open_folders"))

    # 3. token
    auth = Path(cfg.auth).expanduser()
    if auth.is_file() and auth.stat().st_size > 0:
        checks.append(Check("token", "Signed in", OK, f"Token file {auth}"))
    else:
        checks.append(Check("token", "Not signed in", FAIL,
                            f"Token file {auth} is missing. Sign in to Yandex to create it.",
                            action="login"))

    # 4. sync folder
    sync_dir = Path(cfg.dir).expanduser()
    if sync_dir.is_dir():
        if os.access(sync_dir, os.W_OK):
            checks.append(Check("dir", "Sync folder is ready", OK, str(sync_dir)))
        else:
            checks.append(Check("dir", "Sync folder is read-only for you", FAIL, str(sync_dir),
                                fix=f'sudo chown -R "$USER": "{sync_dir}"'))
    else:
        checks.append(Check("dir", "Sync folder does not exist", WARN,
                            f"{sync_dir} will be created, or pick another folder.",
                            fix=f'mkdir -p "{sync_dir}"', action="open_folders"))

    # 5. exclusions
    if cfg.exclude_dirs:
        raw = ""
        for line in getattr(cfg, "_lines", []):
            if line.strip().startswith("exclude-dirs"):
                raw = line.partition("=")[2].strip().strip('"')
        spaced = [d for d in raw.split(",") if d and d != d.strip()]
        if spaced:
            checks.append(Check("exclude", "Excluded folders are written with spaces after the commas", WARN,
                                f"exclude-dirs=\"{raw}\". The daemon may read \" Tools\" with its leading space "
                                "and keep syncing the folder. Saving the list writes it without spaces.",
                                action="normalize_excludes"))
        else:
            checks.append(Check("exclude", f"{len(cfg.exclude_dirs)} folders excluded", OK,
                                ", ".join(cfg.exclude_dirs) + " (not kept on this computer)"))

    # 6. daemon state
    st = parse_status("", 0)
    if binary:
        args = [binary, "status"] + (["-c", str(cfg.path)] if cfg.exists else [])
        code, out = _run(args)
        st = parse_status(out, code)
        if st.state == "stopped":
            checks.append(Check("daemon", "Sync is stopped", WARN, "The daemon is not running.", action="start"))
        elif st.errors:
            where = f" at {st.error_path}" if st.error_path else ""
            checks.append(Check("daemon", "The daemon reports an error", FAIL, "; ".join(st.errors) + where,
                                action="open_stuck" if st.error_path else ""))
        else:
            checks.append(Check("daemon", f"Daemon running — {st.title.lower()}", OK, st.raw_state or st.state))

    # 7. duplicate daemons, other front ends, stuck files
    daemons, frontends = scan_processes()
    if len(daemons) > 1:
        checks.append(Check("dupes", f"{len(daemons)} yandex-disk daemons are running", WARN,
                            "Two daemons on one folder fight each other. Stop the extra ones. PIDs: "
                            + ", ".join(str(p) for p, _ in daemons),
                            fix="pgrep -a -x yandex-disk"))
    for pid, name in frontends:
        checks.append(Check("frontend", f"{name} is also running", INFO,
                            f"Another Yandex Disk tray app (PID {pid}) controls the same daemon. Both work, "
                            "but you will get two icons and two sets of notifications.",
                            fix=f"pkill -f {name}"))
    log = None
    if sync_dir.is_dir():
        from . import heal, synclog
        log = synclog.SyncLog(str(sync_dir))
    if daemons and log is not None:
        st_path = st.error_path if binary and st.state == "error" else ""
        stuck = heal.find_stuck(str(sync_dir), st_path, st.errors[-1] if binary and st.errors else "", log=log)
        if stuck and st.state != "idle":
            checks.append(Check("stuck", f"{len(stuck)} file{'' if len(stuck) == 1 else 's'} can't upload", FAIL,
                                "The server rejects their update: " + ", ".join(s.path for s in stuck[:4])
                                + (f" and {len(stuck) - 4} more" if len(stuck) > 4 else ""),
                                action="open_stuck"))

    # 7b. indexing and unreadable files
    if log is not None:
        left = heal.pending()
        if left:
            n = sum(len(items) for _, items in left)
            checks.append(Check("parked", f"{n} file{'' if n == 1 else 's'} left out of place by an "
                                          "interrupted repair", WARN,
                                "They are safe and go back on their own when the app starts.",
                                fix="yandexdisk repair --restore"))
        verdict = log.delta_verdict()
        if log.delta_fail:
            checks.append(Check("delta", "The server refuses delta uploads", WARN if log.delta_ok else FAIL,
                                verdict + " Automatic repair uploads such files again in full.",
                                action="open_stuck"))
        stats = log.index_stats(1.0)
        if stats["index"] > 6:
            why = []
            if stats["restarts"]:
                why.append(f"the daemon was restarted {stats['restarts']} times")
            unread = log.find_unreadable(check=False)
            if unread:
                why.append(f"{len(unread)} files can't be read")
            checks.append(Check("index", f"The daemon indexed {stats['index']} times in the last hour", WARN,
                                "Indexing walks the whole folder. " + ("Likely because " + " and ".join(why) + "."
                                                                       if why else "Something keeps changing files."),
                                action="open_stuck"))
        unread = log.find_unreadable(check=False)
        if unread:
            checks.append(Check("unread", f"The daemon can't read {len(unread)} files", WARN,
                                "; ".join(f"{u.path} ({u.message})" for u in unread[:3])
                                + (f" and {len(unread) - 3} more" if len(unread) > 3 else ""),
                                action="open_stuck"))

    # 7c. will sync come back after a reboot?
    try:
        from . import autostart, service
        svc = service.state() if service.available() else None
        by_service = bool(svc and svc.installed and svc.enabled)
        by_app = autostart.is_enabled() and bool(settings["start_daemon_on_launch"])
        by_other = any(active for _, active in service.frontend_autostarts())
        if settings["daemon_off"]:
            checks.append(Check("boot", "Yandex's daemon is kept off", OK, "You turned it off on the Sync engine page."))
        elif by_service:
            how = "The background service starts it" + (", even before you log in." if svc.linger else " at login.")
            checks.append(Check("boot", "Sync starts on its own after a reboot", OK, how))
        elif by_app:
            checks.append(Check("boot", "Sync starts on its own after a reboot", OK,
                                "This app opens at login and starts the daemon."))
        elif by_other:
            checks.append(Check("boot", "Sync starts on its own after a reboot", OK,
                                "Another Yandex Disk tray app opens at login."))
        else:
            checks.append(Check("boot", "Nothing starts sync after a reboot", WARN,
                                "Neither the background service nor this app is set to start at login, so "
                                "sync stays off until you open the app.", action="open_service"))
    except Exception:
        pass

    # 8. network
    try:
        with socket.create_connection(("cloud-api.yandex.net", 443), timeout=4):
            pass
        checks.append(Check("net", "Yandex servers are reachable", OK, "cloud-api.yandex.net:443"))
    except OSError as e:
        hint = "" if cfg.proxy.mode == "auto" else f" Proxy is set to {cfg.proxy.to_value()}."
        checks.append(Check("net", "Cannot reach Yandex servers", FAIL, f"{e}.{hint}", action="open_network"))

    # 9. inotify watches
    try:
        watches = int(INOTIFY_FILE.read_text().strip())
        if watches < INOTIFY_RECOMMENDED:
            checks.append(Check("inotify", "File watch limit is low", WARN,
                                f"max_user_watches is {watches}. Large folders may stop syncing changes.",
                                fix=(f"echo fs.inotify.max_user_watches={INOTIFY_RECOMMENDED} | "
                                     "sudo tee /etc/sysctl.d/90-yandexdisk.conf && sudo sysctl --system")))
        else:
            checks.append(Check("inotify", "File watch limit is fine", OK, f"max_user_watches = {watches}"))
    except (OSError, ValueError):
        pass

    # 10. local free space
    try:
        target = sync_dir if sync_dir.exists() else Path.home()
        free = shutil.disk_usage(target).free
        level = OK if free > 2 * 1024**3 else WARN
        checks.append(Check("space", "Local free space", level, f"{format_size(free)} free on {target}"))
    except OSError:
        pass

    return checks


def report(checks: list[Check]) -> str:
    marks = {OK: "[ok]  ", WARN: "[warn]", FAIL: "[FAIL]", INFO: "[info]"}
    lines = []
    for c in checks:
        lines.append(f"{marks.get(c.level, '[?]')} {c.title}: {c.detail}")
        if c.fix:
            lines.append(f"        fix: {c.fix}")
    return "\n".join(lines)
