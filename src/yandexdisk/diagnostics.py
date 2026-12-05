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

    # 5. exclusions point at real folders
    missing = [d for d in cfg.exclude_dirs if not (sync_dir / d).exists()]
    if cfg.exclude_dirs:
        if missing:
            checks.append(Check("exclude", "Some excluded folders do not exist", INFO,
                                "Not found: " + ", ".join(missing), action="open_exclusions"))
        else:
            checks.append(Check("exclude", f"{len(cfg.exclude_dirs)} folders excluded", OK,
                                ", ".join(cfg.exclude_dirs)))

    # 6. daemon state
    if binary:
        args = [binary, "status"] + (["-c", str(cfg.path)] if cfg.exists else [])
        code, out = _run(args)
        st = parse_status(out, code)
        if st.state == "stopped":
            checks.append(Check("daemon", "Sync is stopped", WARN, "The daemon is not running.", action="start"))
        elif st.errors:
            checks.append(Check("daemon", "The daemon reports an error", FAIL, "; ".join(st.errors)))
        else:
            checks.append(Check("daemon", f"Daemon running — {st.title.lower()}", OK, st.raw_state or st.state))

    # 7. duplicate daemons
    code, out = _run(["pgrep", "-c", "-u", str(os.getuid()), "-f", "yandex-disk"])
    try:
        count = int(out.splitlines()[0]) if out else 0
    except ValueError:
        count = 0
    if count > 1:
        checks.append(Check("dupes", f"{count} yandex-disk processes are running", WARN,
                            "Two daemons on one folder fight each other. Stop the extra ones.",
                            fix='pgrep -a -f yandex-disk'))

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
