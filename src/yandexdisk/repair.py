"""Stuck files: find them in the daemon's own log and re-upload them from scratch.

The yandex-disk daemon uploads a changed file as a *delta* against the copy on the
server. When the server rejects that delta (HTTP 5xx, "server failure") the
daemon retries forever and sync stays in the error state. Moving the file out of
the Yandex Disk folder, letting the daemon sync the removal, and moving it back
makes the daemon upload it as a brand-new file, which clears the error.

Nothing here deletes a local file: files are parked under
~/.local/state/yandexdisk/reupload/<stamp>/ with a manifest, and moved back.
"""
from __future__ import annotations

import filecmp
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .settings import STATE_DIR

REUPLOAD_DIR = STATE_DIR / "reupload"
LOG_TAIL_BYTES = 3 * 1024 * 1024

_TS = r"(?P<ts>\d{5}-\d{6}\.\d{3})"
_RE_CORE_ERROR = re.compile(_TS + r'\s+Core ERROR\s+\("(?P<msg>[^"]*)"\)\s+at\s+"(?P<path>[^"]+)"')
_RE_PUT = re.compile(_TS + r'\s+PUT\s+"(?P<path>[^"]+)"\s+(?P<code>\d{3})\s*$')
_RE_RETRY = re.compile(_TS + r'\s+REDUCE\s+"(?P<path>[^"]+)"\s+retry failed item')


def parse_ts(ts: str) -> float:
    """'61205-104628.451' -> epoch seconds (year digit, month, day - h m s .ms)."""
    try:
        d, t = ts.split("-")
        dt = datetime(2020 + int(d[0]), int(d[1:3]), int(d[3:5]),
                      int(t[0:2]), int(t[2:4]), int(t[4:6]), int(float("0" + t[6:]) * 1e6))
        return dt.timestamp()
    except (ValueError, IndexError):
        return 0.0


@dataclass
class StuckFile:
    path: str                       # relative to the Yandex Disk folder
    reason: str = ""
    http: str = ""
    first_seen: float = 0.0
    last_seen: float = 0.0
    attempts: int = 0
    exists: bool = True
    current: bool = False           # named by `yandex-disk status` right now


@dataclass
class _Track:
    fail_first: float = 0.0
    fail_last: float = 0.0
    ok_last: float = 0.0
    attempts: int = 0
    reason: str = ""
    http: str = ""


def read_log_tail(path: Path, limit: int = LOG_TAIL_BYTES) -> list[str]:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            data = fh.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if size > limit else lines


def find_stuck(sync_dir: str, status_path: str = "", status_error: str = "",
               log_lines: list[str] | None = None, max_age: float = 2 * 86400) -> list[StuckFile]:
    base = Path(sync_dir).expanduser()
    if log_lines is None:
        log_lines = read_log_tail(base / ".sync" / "core.log")
    tracks: dict[str, _Track] = {}
    newest = 0.0
    for line in log_lines:
        m = _RE_CORE_ERROR.search(line)
        if m:
            t = tracks.setdefault(m["path"], _Track())
            ts = parse_ts(m["ts"])
            newest = max(newest, ts)
            t.fail_first = t.fail_first or ts
            t.fail_last = ts
            t.attempts += 1
            t.reason = m["msg"]
            continue
        m = _RE_PUT.search(line)
        if m:
            t = tracks.setdefault(m["path"], _Track())
            ts = parse_ts(m["ts"])
            newest = max(newest, ts)
            if m["code"].startswith("2"):
                t.ok_last = ts
            elif m["code"][0] in "45":
                t.fail_first = t.fail_first or ts
                t.fail_last = ts
                t.http = m["code"]
                t.reason = t.reason or f"Server answered HTTP {m['code']}"
            continue
        m = _RE_RETRY.search(line)
        if m:
            t = tracks.setdefault(m["path"], _Track())
            ts = parse_ts(m["ts"])
            newest = max(newest, ts)
            t.fail_first = t.fail_first or ts
            t.fail_last = max(t.fail_last, ts)
            t.reason = t.reason or "Waiting for a retry after a failed upload"

    out: dict[str, StuckFile] = {}
    for p, t in tracks.items():
        if not t.fail_last or t.ok_last > t.fail_last:
            continue
        if newest and newest - t.fail_last > max_age:
            continue
        out[p] = StuckFile(path=p, reason=t.reason, http=t.http, first_seen=t.fail_first,
                           last_seen=t.fail_last, attempts=t.attempts, exists=(base / p).is_file())
    if status_path:
        sf = out.get(status_path) or StuckFile(path=status_path, exists=(base / status_path).is_file())
        sf.current = True
        sf.reason = status_error.capitalize() if status_error else (sf.reason or "Reported by the daemon")
        sf.last_seen = sf.last_seen or time.time()
        out[status_path] = sf
    return sorted(out.values(), key=lambda s: (not s.current, -s.last_seen, s.path))


# ------------------------------------------------------------------ parking
@dataclass
class Session:
    root: Path
    sync_dir: str
    files: list[str] = field(default_factory=list)
    created: float = 0.0
    phase: str = "out"              # out | back | done

    @property
    def manifest(self) -> Path:
        return self.root / "manifest.json"

    def save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.manifest.with_suffix(".tmp")
        tmp.write_text(json.dumps({"sync_dir": self.sync_dir, "files": self.files,
                                   "created": self.created, "phase": self.phase}, indent=2), encoding="utf-8")
        tmp.replace(self.manifest)

    def parked(self) -> list[str]:
        return [f for f in self.files if (self.root / "files" / f).exists()]


def new_session(sync_dir: str) -> Session:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    s = Session(root=REUPLOAD_DIR / stamp, sync_dir=str(Path(sync_dir).expanduser()), created=time.time())
    s.save()
    return s


def load_sessions() -> list[Session]:
    out = []
    if not REUPLOAD_DIR.is_dir():
        return out
    for d in sorted(REUPLOAD_DIR.iterdir()):
        m = d / "manifest.json"
        try:
            data = json.loads(m.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        s = Session(root=d, sync_dir=data.get("sync_dir", ""), files=data.get("files", []),
                    created=data.get("created", 0.0), phase=data.get("phase", "out"))
        if s.parked():
            out.append(s)
        else:
            shutil.rmtree(d, ignore_errors=True)
    return out


def park(session: Session, rel_paths: list[str]) -> tuple[list[str], list[str]]:
    """Move files out of the Yandex Disk folder. Returns (moved, skipped)."""
    base = Path(session.sync_dir)
    moved, skipped = [], []
    for rel in rel_paths:
        src = base / rel
        if not src.is_file():
            skipped.append(rel)
            continue
        dst = session.root / "files" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        moved.append(rel)
        session.files.append(rel)
        session.save()
    return moved, skipped


def restore(session: Session) -> tuple[list[str], list[str]]:
    """Move parked files back. Never overwrites: if something new sits at the
    original place, the parked copy comes back next to it with a suffix.
    Returns (restored, renamed)."""
    base = Path(session.sync_dir)
    restored, renamed = [], []
    session.phase = "back"
    session.save()
    for rel in list(session.files):
        src = session.root / "files" / rel
        if not src.exists():
            continue
        dst = base / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            if dst.is_file() and filecmp.cmp(src, dst, shallow=False):
                src.unlink()
                restored.append(rel)
                continue
            stem, ext = os.path.splitext(dst.name)
            dst = dst.with_name(f"{stem} (restored {time.strftime('%Y%m%d-%H%M%S')}){ext}")
            renamed.append(rel)
        shutil.move(str(src), str(dst))
        restored.append(rel)
    if not session.parked():
        session.phase = "done"
        shutil.rmtree(session.root, ignore_errors=True)
    else:
        session.save()
    return restored, renamed
