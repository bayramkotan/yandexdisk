"""Run the yandex-disk daemon as a systemd user service, and keep other
Yandex Disk front ends (yandex-disk-indicator & co.) from starting a second one."""
from __future__ import annotations

import getpass
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

UNIT = "yandexdisk-daemon.service"
UNIT_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"
UNIT_FILE = UNIT_DIR / UNIT
AUTOSTART_DIRS = [Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart",
                  Path("/etc/xdg/autostart")]
FRONTEND_PATTERNS = ("yandex-disk-indicator", "yd-tools", "yandex-disk-gui")


def _run(args: list[str], timeout: float = 20) -> tuple[int, str]:
    env = dict(os.environ, LC_ALL="C", LANG="C", SYSTEMD_PAGER="", SYSTEMD_COLORS="0")
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)


def available() -> bool:
    if not shutil.which("systemctl"):
        return False
    code, _ = _run(["systemctl", "--user", "show-environment"], timeout=5)
    return code == 0


def systemctl(*args: str) -> tuple[int, str]:
    return _run(["systemctl", "--user", *args])


def render_unit(binary: str, config: str) -> str:
    cfg = f' --config="{config}"' if config else ""
    return "\n".join([
        "[Unit]",
        "Description=Yandex Disk sync daemon (managed by yandexdisk)",
        "Documentation=https://github.com/bayramkotan/yandexdisk",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        "Environment=LC_ALL=C",
        f"ExecStart={binary} start --no-daemon{cfg}",
        f"ExecStop={binary} stop",
        "Restart=on-failure",
        "RestartSec=30",
        "TimeoutStopSec=30",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])


def install(binary: str, config: str) -> tuple[bool, str]:
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    UNIT_FILE.write_text(render_unit(binary, config), encoding="utf-8")
    code, out = systemctl("daemon-reload")
    if code != 0:
        return False, out
    return True, str(UNIT_FILE)


def uninstall() -> tuple[bool, str]:
    systemctl("disable", "--now", UNIT)
    if UNIT_FILE.exists():
        UNIT_FILE.unlink()
    code, out = systemctl("daemon-reload")
    return code == 0, out


def enable(now: bool = True) -> tuple[bool, str]:
    code, out = systemctl("enable", *(["--now"] if now else []), UNIT)
    return code == 0, out


def disable(now: bool = True) -> tuple[bool, str]:
    code, out = systemctl("disable", *(["--now"] if now else []), UNIT)
    return code == 0, out


@dataclass
class ServiceState:
    available: bool = False
    installed: bool = False
    enabled: bool = False
    active: str = "inactive"       # active | inactive | failed | activating | deactivating
    sub: str = ""
    pid: int = 0
    since: str = ""
    result: str = ""
    linger: bool = False

    @property
    def running(self) -> bool:
        return self.active in ("active", "activating", "reloading")


def state() -> ServiceState:
    s = ServiceState(available=available(), installed=UNIT_FILE.is_file())
    if not s.available:
        return s
    code, out = systemctl("show", UNIT, "--no-pager",
                          "-p", "LoadState,UnitFileState,ActiveState,SubState,MainPID,"
                                "ActiveEnterTimestamp,Result")
    props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    s.installed = s.installed or props.get("LoadState") == "loaded"
    s.enabled = props.get("UnitFileState") in ("enabled", "enabled-runtime", "linked")
    s.active = props.get("ActiveState", "inactive")
    s.sub = props.get("SubState", "")
    s.result = props.get("Result", "")
    s.since = props.get("ActiveEnterTimestamp", "")
    try:
        s.pid = int(props.get("MainPID", "0"))
    except ValueError:
        s.pid = 0
    s.linger = linger_enabled()
    return s


def journal(lines: int = 200) -> str:
    code, out = _run(["journalctl", "--user", "-u", UNIT, "-n", str(lines), "--no-pager", "-o", "short-iso"])
    return out


def linger_enabled() -> bool:
    if not shutil.which("loginctl"):
        return False
    code, out = _run(["loginctl", "show-user", getpass.getuser(), "-p", "Linger"], timeout=5)
    return out.strip().endswith("yes")


def set_linger(on: bool) -> tuple[bool, str]:
    code, out = _run(["loginctl", "enable-linger" if on else "disable-linger", getpass.getuser()])
    return code == 0, out or ("Linger " + ("on" if on else "off"))


LINGER_FIX = f"sudo loginctl enable-linger {getpass.getuser()}"
OVERRIDE_MARK = "# Disabled by yandexdisk: only one app should run the Yandex Disk daemon"


# ---------------------------------------------------------------- front ends
def frontend_autostarts() -> list[tuple[Path, bool]]:
    """Autostart entries of other Yandex Disk front ends: (path, active)."""
    found: dict[str, tuple[Path, bool]] = {}
    for d in AUTOSTART_DIRS:
        if not d.is_dir():
            continue
        for f in d.glob("*.desktop"):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if f.name == "yandexdisk.desktop":
                continue
            if not any(p in text for p in FRONTEND_PATTERNS):
                continue
            if f.name in found:          # user copy already seen and overrides /etc/xdg
                continue
            hidden = re.search(r"^Hidden\s*=\s*true", text, re.M | re.I) is not None
            disabled = re.search(r"^X-GNOME-Autostart-enabled\s*=\s*false", text, re.M | re.I) is not None
            found[f.name] = (f, not (hidden or disabled))
    return list(found.values())


def disable_frontend_autostart(entry: Path) -> Path:
    """Write a user override with Hidden=true (never touches /etc)."""
    user_dir = AUTOSTART_DIRS[0]
    user_dir.mkdir(parents=True, exist_ok=True)
    target = user_dir / entry.name
    text = entry.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"^Hidden\s*=.*\n?", "", text, flags=re.M | re.I)
    text = re.sub(r"^X-GNOME-Autostart-enabled\s*=.*\n?", "", text, flags=re.M | re.I)
    text = text.replace(OVERRIDE_MARK + "\n", "")
    text = OVERRIDE_MARK + "\n" + text.rstrip("\n") + "\nHidden=true\nX-GNOME-Autostart-enabled=false\n"
    target.write_text(text, encoding="utf-8")
    return target


def enable_frontend_autostart(entry: Path) -> None:
    user = AUTOSTART_DIRS[0] / entry.name
    if not user.exists():
        return
    text = user.read_text(encoding="utf-8", errors="replace")
    ours = OVERRIDE_MARK in text
    if ours and (AUTOSTART_DIRS[-1] / entry.name).exists():
        user.unlink()
        return
    text = text.replace(OVERRIDE_MARK + "\n", "")
    text = re.sub(r"^Hidden\s*=.*\n?", "", text, flags=re.M | re.I)
    text = re.sub(r"^X-GNOME-Autostart-enabled\s*=.*\n?", "", text, flags=re.M | re.I)
    user.write_text(text, encoding="utf-8")


def quit_frontends(pids: list[int]) -> list[int]:
    import signal
    done = []
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            done.append(pid)
        except OSError:
            pass
    return done
