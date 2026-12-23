"""One text file with everything needed to understand a sync problem, nothing private in it."""
from __future__ import annotations

import os
import platform
import re
import time
from pathlib import Path

from . import __version__, diagnostics, heal, synclog, ydconfig
from .settings import LOG_FILE

SECRET_KEYS = ("oauth_client_secret", "oauth_client_id")
_PROXY_PW = re.compile(r"^(\s*proxy\s*=\s*\"?)(.*?)(\"?\s*)$", re.I)


def _redact_proxy(value: str) -> str:
    """https,host,port,login,password -> the password is replaced."""
    parts = value.split(",")
    if len(parts) >= 5 and parts[4]:
        parts[4] = "***"
    return ",".join(parts)


def _config_text(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return f"(cannot read {path}: {e.strerror or e})"
    out = []
    for ln in lines:
        m = _PROXY_PW.match(ln)
        out.append(m.group(1) + _redact_proxy(m.group(2)) + m.group(3) if m else ln)
    return "\n".join(out)


def _tail(path: Path, lines: int) -> str:
    got, _ = synclog.read_tail(path, 512 * 1024)
    return "\n".join(got[-lines:]) or "(empty or missing)"


def _os_name() -> str:
    try:
        for ln in Path("/etc/os-release").read_text().splitlines():
            if ln.startswith("PRETTY_NAME="):
                return ln.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system()


def build(settings, checks: list | None = None) -> str:
    cfg = ydconfig.load(os.path.expanduser(settings["config_path"]))
    sync_dir = Path(cfg.dir).expanduser()
    checks = checks if checks is not None else diagnostics.run_checks(settings)
    out: list[str] = []

    def head(title: str):
        out.extend(["", "=" * 8 + " " + title + " " + "=" * 8])

    out.append(f"yandexdisk support report, {time.strftime('%Y-%m-%d %H:%M:%S %z')}")
    out.append(f"yandexdisk {__version__}, Python {platform.python_version()}, {_os_name()}, "
               f"kernel {platform.release()}, desktop {os.environ.get('XDG_CURRENT_DESKTOP', '?')}, "
               f"session {os.environ.get('XDG_SESSION_TYPE', '?')}")
    try:
        import PySide6
        out.append(f"PySide6 {PySide6.__version__}")
    except Exception:
        pass

    head("checks")
    out.append(diagnostics.report(checks))

    head("yandex-disk status")
    binary = diagnostics.find_binary(settings["binary"])
    if binary:
        args = [binary, "status"] + (["-c", str(cfg.path)] if cfg.exists else [])
        out.append(diagnostics._run(args)[1] or "(no output)")
    else:
        out.append("(yandex-disk is not installed)")

    head("stuck files and delta uploads")
    if sync_dir.is_dir():
        log = synclog.SyncLog(str(sync_dir))
        for sf in log.stuck(healed=heal.Memory().healed()):
            out.append(f"{sf.path}  HTTP {sf.http or '?'}  {'delta' if sf.delta else 'full'}  "
                       f"refused {sf.attempts}x, gave up {sf.cycles}x, last {time.strftime('%H:%M:%S', time.localtime(sf.last_seen))}")
        out.append(log.delta_verdict() or "(no uploads in the recent log)")
        out.append(f"delta ok {log.delta_ok}, delta refused {log.delta_fail}, "
                   f"full ok {log.full_ok}, full refused {log.full_fail}")
        st = log.index_stats(1.0)
        out.append(f"last hour: indexed {st['index']} times, daemon started {st['restarts']} times")
    else:
        out.append(f"(sync folder {sync_dir} does not exist)")

    head("repairs")
    left = heal.pending()
    out.append(f"files out of place right now: {sum(len(i) for _, i in left)}")
    mem = heal.Memory()
    out.append(f"what worked so far: {mem.score}; starts with: {mem.prefer} name")
    for h in heal.load_history()[:10]:
        out.append(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(h.get('time', 0)))}  "
                   f"{'auto ' if h.get('auto') else ''}{h.get('seconds', 0)} s  "
                   f"fixed {len(h.get('fixed', []))}, unconfirmed {len(h.get('unconfirmed', []))}, "
                   f"refused {len(h.get('failed', []))}")
        for rel, d in (h.get("details") or {}).items():
            out.append(f"    {d.get('result', '?'):11} {rel}  [{' then '.join(d.get('tried', []))}]")

    head("background service")
    try:
        from . import service
        if service.available():
            s = service.state()
            out.append(f"installed {s.installed}, enabled {s.enabled}, active {s.active}/{s.sub}, linger {s.linger}")
        else:
            out.append("systemd user services are not available")
    except Exception as e:                     # never let the report fail on one section
        out.append(f"(could not query systemd: {e})")

    head("app settings")
    for k in sorted(settings.data):
        v = settings.data[k]
        if k in SECRET_KEYS and v:
            v = "***"
        if k == "window_geometry":
            continue
        out.append(f"{k} = {v}")

    head(f"daemon config {cfg.path}")
    out.append(_config_text(Path(cfg.path)))

    head("cli.log (last 60 lines)")
    out.append(_tail(sync_dir / ".sync" / "cli.log", 60))
    head("core.log (last 150 lines)")
    out.append(_tail(sync_dir / ".sync" / "core.log", 150))
    head("app log (last 80 lines)")
    out.append(_tail(LOG_FILE, 80))
    return "\n".join(out) + "\n"
