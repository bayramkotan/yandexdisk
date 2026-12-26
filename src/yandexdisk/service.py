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

from .settings import PROFILE

UNIT = f"yandexdisk-daemon-{PROFILE}.service" if PROFILE else "yandexdisk-daemon.service"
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


def daemon_args(config_path: str) -> list[str]:
    """Everything the daemon needs on its command line. In --no-daemon mode yandex-disk
    does not take dir/auth from config.cfg ("Error: option 'dir' is missing"), so every
    option is passed explicitly, the way yandex-disk-indicator does it."""
    from . import ydconfig
    cfg = ydconfig.load(config_path) if config_path else ydconfig.YDConfig()
    args = [f"--dir={os.path.expanduser(cfg.dir)}", f"--auth={os.path.expanduser(cfg.auth)}"]
    if config_path and os.path.isfile(config_path):
        args.append(f"--config={config_path}")
    if cfg.exclude_dirs:
        args.append("--exclude-dirs=" + ",".join(cfg.exclude_dirs))
    if cfg.proxy:
        args.append(f"--proxy={cfg.proxy.to_value()}")
    if cfg.read_only:
        args.append("--read-only")
    if cfg.overwrite:
        args.append("--overwrite")
    return args


def _q(arg: str) -> str:
    """Quote one argument for a systemd Exec line."""
    if re.search(r'[\s"\\;$%]', arg):
        return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'
    return arg


def render_unit(binary: str, config: str) -> str:
    cmd = " ".join(_q(a) for a in [binary, "start", "--no-daemon", *daemon_args(config)])
    return "\n".join([
        "[Unit]",
        "Description=Yandex Disk sync daemon (managed by yandexdisk)",
        "Documentation=https://github.com/bayramkotan/yandexdisk",
        "After=network-online.target",
        "Wants=network-online.target",
        "StartLimitIntervalSec=600",
        "StartLimitBurst=5",
        "",
        "[Service]",
        "Type=simple",
        "Environment=LC_ALL=C",
        f"ExecStart={cmd}",
        f"ExecStop={_q(binary)} stop" + (f" {_q('--config=' + config)}" if PROFILE and config else ""),
        "Restart=on-failure",
        "RestartSec=30",
        "TimeoutStopSec=30",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])


def preflight(binary: str, config: str, seconds: float = 8) -> tuple[bool, str]:
    """Run the exact service command in the foreground for a few seconds. If it exits
    early it would fail under systemd too, so the service is not enabled."""
    import signal
    import time
    cmd = [binary, "start", "--no-daemon", *daemon_args(config)]
    env = dict(os.environ, LC_ALL="C", LANG="C")
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    except OSError as e:
        return False, str(e)
    deadline = time.time() + seconds
    while time.time() < deadline:
        if p.poll() is not None:
            out = (p.stdout.read() if p.stdout else "").strip()
            if p.returncode == 0:
                return True, out
            return False, out or f"yandex-disk exited with code {p.returncode}"
        time.sleep(0.25)
    p.send_signal(signal.SIGTERM)
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
    _run([binary, "stop", *([f"--config={config}"] if PROFILE and config else [])], timeout=20)
    return True, "The daemon ran in the foreground without errors."


def last_error() -> str:
    """The last line the daemon printed before failing under systemd."""
    code, out = _run(["journalctl", "--user", "-u", UNIT, "-n", "30", "--no-pager", "-o", "cat"])
    for line in reversed(out.splitlines()):
        if line.lower().startswith("error") or "missing" in line.lower():
            return line.strip()
    return ""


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
