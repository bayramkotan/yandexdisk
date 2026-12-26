"""The engine as a systemd user service. The Linux packages bring the unit along; for an engine
installed with pip it is written to ~/.config/systemd/user."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .store import profile

UNIT = f"yandexdisk-engine-{profile()}.service" if profile() else "yandexdisk-engine.service"
PACKAGED = Path("/usr/lib/systemd/user") / UNIT
PACKAGE_LIB = Path("/usr/lib/yandexdisk-engine")
NOT_READY, BUSY = 78, 75                       # run's exit codes that starting again will not change


def user_unit() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / UNIT


def lib_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def packaged() -> bool:
    """Does this very copy of the engine come from a .deb, .rpm or Arch package?"""
    return lib_dir() == PACKAGE_LIB and PACKAGED.is_file()


def command() -> list[str]:
    """How to start this engine again. From an AppImage it has to be the file itself: what is inside is
    gone as soon as the program that opened it ends."""
    img, mounted = os.environ.get("APPIMAGE", ""), os.environ.get("APPDIR", "")
    if img and mounted and str(lib_dir()).startswith(str(Path(mounted).resolve())):
        return [img, "engine"]
    return [sys.executable, "-m", "yandexdisk_engine"]


def _quote(arg: str) -> str:
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def render(command: list[str], env: dict | None = None) -> str:
    lines = ["[Unit]", "Description=Yandex Disk sync engine", "StartLimitIntervalSec=300", "StartLimitBurst=10", "",
             "[Service]"]
    lines += [f"Environment={_quote(f'{k}={v}')}" for k, v in (env or {}).items()]
    lines += ["ExecStart=" + " ".join([_quote(command[0]) if " " in command[0] else command[0], *command[1:]]),
              "Restart=on-failure", "RestartSec=15", f"RestartPreventExitStatus={NOT_READY} {BUSY}",
              "TimeoutStopSec=90", "Nice=5", "", "[Install]", "WantedBy=default.target", ""]
    return "\n".join(lines)


def systemctl(*args: str) -> tuple[int, str]:
    try:
        p = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=100,
                           env=dict(os.environ, LC_ALL="C", SYSTEMD_PAGER="", SYSTEMD_COLORS="0"))
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)


def available() -> bool:
    return bool(shutil.which("systemctl")) and systemctl("show-environment")[0] == 0


def enabled() -> bool:
    return available() and systemctl("is-enabled", UNIT)[1].splitlines()[:1] == ["enabled"]


def active() -> bool:
    return available() and systemctl("is-active", UNIT)[1] in ("active", "activating")


def enable(now: bool = True) -> tuple[bool, str]:
    if not available():
        return False, "This system has no systemd user services. Start the engine together with the app instead."
    own = user_unit()
    if packaged() and not profile():
        own.unlink(missing_ok=True)               # one left behind by a pip install would win over it
    else:
        env = {} if len(command()) == 2 or "site-packages" in str(lib_dir()) or "dist-packages" in str(lib_dir()) \
            else {"PYTHONPATH": str(lib_dir())}
        if profile():
            env["YANDEXDISK_PROFILE"] = profile()
        own.parent.mkdir(parents=True, exist_ok=True)
        own.write_text(render([*command(), "run"], env), encoding="utf-8")
    systemctl("daemon-reload")
    systemctl("reset-failed", UNIT)
    code, out = systemctl("enable", *(["--now"] if now else []), UNIT)
    return code == 0, out


def disable(now: bool = True) -> tuple[bool, str]:
    if not available() or not (user_unit().exists() or PACKAGED.exists()):
        return True, ""
    code, out = systemctl("disable", *(["--now"] if now else []), UNIT)
    return code == 0, out


def remove() -> tuple[bool, str]:
    ok, out = disable()
    user_unit().unlink(missing_ok=True)
    if available():
        systemctl("daemon-reload")
    return ok, out
