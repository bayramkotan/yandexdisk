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
_RE_ANY_OK = re.compile(_TS + r'\s+\S+\s+.*"(?P<path>[^"]+)"\s+(?P<code>2\d\d)\s*$')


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


def _repaired_at() -> dict[str, float]:
    """When each file was last fixed by a repair (end time)."""
    out: dict[str, float] = {}
    for h in load_history():
        end = h.get("time", 0) + h.get("seconds", 0)
        for p in h.get("fixed", []):
            out[p] = max(out.get(p, 0.0), end)
    return out


def find_stuck(sync_dir: str, status_path: str = "", status_error: str = "",
               log_lines: list[str] | None = None, max_age: float = 20 * 60,
               now: float | None = None) -> list[StuckFile]:
    """Files whose latest log entry is a failure. Failures older than max_age seconds
    are ignored (the daemon retries every two minutes, so an old failure with nothing
    after it is history, not a stuck file), and so are failures from before a repair
    that fixed the file."""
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
                t.attempts += 1
                t.http = m["code"]
                t.reason = t.reason or f"Server answered HTTP {m['code']}"
            continue
        m = _RE_ANY_OK.search(line)
        if m:
            t = tracks.setdefault(m["path"], _Track())
            t.ok_last = max(t.ok_last, parse_ts(m["ts"]))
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
    now = now or time.time()
    repaired = _repaired_at()
    for p, t in tracks.items():
        if not t.fail_last or t.ok_last > t.fail_last:
            continue
        if now - t.fail_last > max_age:
            continue
        if repaired.get(p, 0) > t.fail_last:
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
    temp: dict = field(default_factory=dict)      # rel -> temporary name inside the folder

    @property
    def manifest(self) -> Path:
        return self.root / "manifest.json"

    def save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.manifest.with_suffix(".tmp")
        tmp.write_text(json.dumps({"sync_dir": self.sync_dir, "files": self.files, "temp": self.temp,
                                   "created": self.created, "phase": self.phase}, indent=2), encoding="utf-8")
        tmp.replace(self.manifest)

    def parked(self) -> list[str]:
        """Files not yet back under their own name: parked here, or waiting under a temporary name."""
        base = Path(self.sync_dir)
        out = []
        for f in self.files:
            if (self.root / "files" / f).exists():
                out.append(f)
            elif f in self.temp and (base / self.temp[f]).exists():
                out.append(f)
        return out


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
                    created=data.get("created", 0.0), phase=data.get("phase", "out"),
                    temp=data.get("temp", {}))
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
        if not src.exists() and rel in session.temp and (base / session.temp[rel]).exists():
            src = base / session.temp[rel]          # waiting under its temporary name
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


# ------------------------------------------------------------------ engine
def temp_name(rel: str) -> str:
    """A name the daemon has never seen, next to the original: a.md -> a.reupload-1a2b.md"""
    p = Path(rel)
    tag = f"{int(time.time()) & 0xffff:04x}"
    return str(p.with_name(f"{p.stem}.reupload-{tag}{p.suffix}"))


class LogFollower:
    """Reads lines appended to core.log since it was created (survives rotation)."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.pos = path.stat().st_size
        except OSError:
            self.pos = 0
        self.partial = ""

    def read(self) -> list[str]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.pos:              # rotated
            self.pos = 0
        if size == self.pos:
            return []
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.pos)
                data = fh.read(4 * 1024 * 1024)
                self.pos = fh.tell()
        except OSError:
            return []
        text = self.partial + data.decode("utf-8", errors="replace")
        lines = text.split("\n")
        self.partial = lines.pop()
        return lines


# per-file steps
PARKED, REMOVED, UPLOADING, UPLOADED, RENAMED, DONE, FAILED = (
    "parked", "removed", "uploading", "uploaded", "renamed", "done", "failed")
STEP_TEXT = {
    PARKED: "Moved out, waiting for the old copy to leave the server",
    REMOVED: "Old copy removed from the server",
    UPLOADING: "Uploading fresh under a temporary name",
    UPLOADED: "Uploaded fresh",
    RENAMED: "Back under its own name, waiting for the server to rename it",
    DONE: "Fixed",
    FAILED: "Still refused by the server",
}
PHASES = ["Move the files out", "Wait for the server to drop the old copies",
          "Upload them fresh under temporary names", "Give them their names back", "Done"]

_RE_OK = re.compile(r'"(?P<path>[^"]+)"\s+(?P<code>2\d\d)\s*$')
_RE_BAD = re.compile(r'"(?P<path>[^"]+)"\s+(?P<code>5\d\d)\s*$')
_RE_GONE = re.compile(r'\b(DELETE|REMOVE|TRASH|unlink|deleted|removed)\b', re.I)


@dataclass
class FileJob:
    rel: str
    temp: str = ""
    step: str = PARKED
    detail: str = ""
    seen: list = field(default_factory=list)     # last log lines about this file
    attempts: int = 0


class RepairEngine:
    """Pure state machine. Drive it with tick(status) every couple of seconds.

    Why temporary names: after the old copy leaves the server, the daemon's own
    database still remembers the file's old version under its old name, so the
    same name can be uploaded as a delta again and be refused again. Uploading
    under a name the daemon has never seen forces a full upload; renaming it back
    afterwards is a server-side move, not another upload."""

    REMOVE_TIMEOUT = 4 * 60
    UPLOAD_TIMEOUT = 10 * 60
    RENAME_TIMEOUT = 3 * 60
    SETTLE = 12          # seconds before a quiet daemon is trusted
    IDLE_GRACE = 30      # idle without a busy phase counts as done after this
    ERROR_GRACE = 45     # error on another file counts as done after this

    def __init__(self, sync_dir: str, rel_paths: list[str], kick=None, restart=None, now=None,
                 restart_when_stuck: bool = True):
        self.sync_dir = str(Path(sync_dir).expanduser())
        self.base = Path(self.sync_dir)
        self.kick = kick or (lambda: None)
        self.restart = restart or (lambda: None)
        self.restart_when_stuck = restart_when_stuck
        self.log = LogFollower(self.base / ".sync" / "core.log")
        self.session = new_session(self.sync_dir)
        self.jobs: dict[str, FileJob] = {}
        self.skipped: list[str] = []
        self.phase = 0
        self.started = now or time.time()
        self.phase_started = self.started
        self.saw_busy = False
        self.events: list[str] = []
        self.finished = False
        self.cancelled = False
        self._kicked_restart = False
        moved, self.skipped = park(self.session, rel_paths)
        for rel in moved:
            self.jobs[rel] = FileJob(rel=rel, detail=STEP_TEXT[PARKED])
        self._event(f"Moved {len(moved)} files out" + (f", skipped {len(self.skipped)} not on this computer"
                                                         if self.skipped else ""))
        if not moved:
            self.finished = True
            restore(self.session)
            return
        self._enter(1)

    # ------------------------------------------------------------ helpers
    def _event(self, text: str):
        self.events.append(f"{time.strftime('%H:%M:%S')}  {text}")
        del self.events[:-300]

    def _enter(self, phase: int):
        self.phase = phase
        self.phase_started = time.time()
        self.saw_busy = False
        self._kicked_restart = False
        self._event(PHASES[phase] if phase < len(PHASES) else "Done")
        self.kick()

    def _jobs(self, *steps) -> list[FileJob]:
        return [j for j in self.jobs.values() if j.step in steps]

    def _match(self, line: str):
        for j in self.jobs.values():
            for name in (j.rel, j.temp):
                if name and f'"{name}"' in line:
                    yield j, name

    def _scan(self, lines: list[str]):
        for line in lines:
            for j, name in self._match(line):
                j.seen.append(line.strip()[-240:])
                del j.seen[:-60]
                ok = _RE_OK.search(line)
                bad = _RE_BAD.search(line) or ("Core ERROR" in line and f'"{name}"' in line)
                if name == j.rel and j.step == PARKED and (_RE_GONE.search(line) or (ok and "PUT" not in line)):
                    j.step = REMOVED
                    j.detail = STEP_TEXT[REMOVED]
                    self._event(f"{j.rel}: old copy left the server")
                elif name == j.temp and j.step == UPLOADING:
                    if ok and ok.group("path") == name and "PUT" in line:
                        j.step = UPLOADED
                        j.detail = STEP_TEXT[UPLOADED]
                        self._event(f"{j.rel}: uploaded fresh")
                    elif bad:
                        j.attempts += 1
                        j.detail = "The server refused the fresh upload too" + (
                            f" (HTTP {bad.group('code')})" if hasattr(bad, "group") else "")
                elif name == j.rel and j.step == RENAMED:
                    if ok:
                        j.step = DONE
                        j.detail = STEP_TEXT[DONE]
                        self._event(f"{j.rel}: fixed")
                    elif bad:
                        j.detail = "The server refused the rename; it keeps trying"

    def _settled(self, status) -> bool:
        """The daemon went through a busy phase (or enough time passed) and is quiet now."""
        from .status import IDLE, ERROR, WORKING_STATES
        if status is None:
            return False
        if status.state in WORKING_STATES:
            self.saw_busy = True
            return False
        waited = time.time() - self.phase_started
        if waited < self.SETTLE:
            return False
        if status.state == IDLE and (self.saw_busy or waited > self.IDLE_GRACE):
            return True
        if status.state == ERROR and status.error_path and status.error_path not in self._names():
            return self.saw_busy or waited > self.ERROR_GRACE
        return False

    def _names(self) -> set[str]:
        return {n for j in self.jobs.values() for n in (j.rel, j.temp) if n}

    def _maybe_restart(self, status):
        """A daemon in error retries only every two minutes; a restart makes it look now."""
        from .status import ERROR
        if (self.restart_when_stuck and not self._kicked_restart and status is not None
                and status.state == ERROR and time.time() - self.phase_started > 20):
            self._kicked_restart = True
            self._event("The daemon is waiting out its retry delay, restarting it to go on now")
            self.restart()

    # ------------------------------------------------------------- driving
    def tick(self, status=None) -> bool:
        """Advance. Returns True while work remains."""
        if self.finished:
            return False
        self._scan(self.log.read())
        waited = time.time() - self.phase_started

        if self.phase == 1:                                   # wait for server removal
            self._maybe_restart(status)
            pending = self._jobs(PARKED)
            if not pending or self._settled(status) or waited > self.REMOVE_TIMEOUT:
                if pending and waited > self.REMOVE_TIMEOUT:
                    self._event("No sign of the removal after 4 minutes, going on with fresh names")
                for j in pending:
                    j.step = REMOVED
                    j.detail = STEP_TEXT[REMOVED]
                # put files back under temporary names
                for j in self.jobs.values():
                    j.temp = temp_name(j.rel)
                    self.session.temp[j.rel] = j.temp
                    src = self.session.root / "files" / j.rel
                    dst = self.base / j.temp
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dst))
                    j.step = UPLOADING
                    j.detail = STEP_TEXT[UPLOADING]
                self.session.phase = "temp"
                self.session.save()
                self._enter(2)
            return True

        if self.phase == 2:                                   # wait for fresh uploads
            self._maybe_restart(status)
            pending = self._jobs(UPLOADING)
            settled = self._settled(status)
            if settled:
                for j in pending:
                    if j.attempts == 0:
                        j.step = UPLOADED
                        j.detail = STEP_TEXT[UPLOADED] + " (the daemon went quiet without an error)"
            if not self._jobs(UPLOADING) or waited > self.UPLOAD_TIMEOUT or (settled and pending):
                for j in self._jobs(UPLOADING):
                    j.step = FAILED
                    j.detail = j.detail or "No upload seen within 10 minutes"
                # give every file its own name back (failed ones too: never leave temp names behind)
                for j in self.jobs.values():
                    src, dst = self.base / j.temp, self.base / j.rel
                    if src.exists() and not dst.exists():
                        src.rename(dst)
                        if j.step != FAILED:
                            j.step = RENAMED
                            j.detail = STEP_TEXT[RENAMED]
                    elif src.exists() and dst.exists():
                        j.detail += f" — kept as {Path(j.temp).name} because {Path(j.rel).name} exists again"
                self.session.phase = "back"
                self.session.save()
                self._enter(3)
            return True

        if self.phase == 3:                                   # wait for the rename to settle
            pending = self._jobs(RENAMED)
            if not pending or self._settled(status) or waited > self.RENAME_TIMEOUT:
                for j in pending:
                    j.step = DONE
                    j.detail = STEP_TEXT[DONE]
                self._finish()
            return not self.finished
        return False

    def _finish(self):
        self.phase = 4
        self.finished = True
        if not self.session.parked():
            shutil.rmtree(self.session.root, ignore_errors=True)
        else:
            self.session.save()
        self._event(f"Finished: {len(self.fixed)} fixed, {len(self.failed)} still failing")
        _save_history(self)

    def cancel(self):
        """Stop and put every file back under its own name."""
        if self.finished:
            return
        self.cancelled = True
        restored, renamed = restore(self.session)
        for j in self.jobs.values():
            if j.step not in (DONE, FAILED):
                j.step = FAILED
                j.detail = "Cancelled, file put back"
        self._event(f"Cancelled, put back {len(restored)} files")
        self.phase = 4
        self.finished = True
        _save_history(self)

    @property
    def fixed(self) -> list[str]:
        return [j.rel for j in self.jobs.values() if j.step == DONE]

    @property
    def failed(self) -> list[str]:
        return [j.rel for j in self.jobs.values() if j.step == FAILED]

    @property
    def elapsed(self) -> float:
        return time.time() - self.started


HISTORY = REUPLOAD_DIR.parent / "repairs.json"


def _save_history(engine: "RepairEngine"):
    try:
        data = json.loads(HISTORY.read_text(encoding="utf-8")) if HISTORY.exists() else []
    except (OSError, ValueError):
        data = []
    data.insert(0, {"time": engine.started, "seconds": int(engine.elapsed), "fixed": engine.fixed,
                    "failed": engine.failed, "skipped": engine.skipped, "cancelled": engine.cancelled})
    del data[100:]
    try:
        HISTORY.parent.mkdir(parents=True, exist_ok=True)
        HISTORY.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


def load_history() -> list[dict]:
    try:
        return json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


# ------------------------------------------------------------ file history
_RE_LINE = re.compile(r"^(?P<ts>\d{5}-\d{6}\.\d{3})\s+(?P<rest>.*)$")


@dataclass
class LogEvent:
    when: float
    kind: str        # request | result | error | retry | info
    text: str
    code: str = ""
    raw: str = ""


def file_history(sync_dir: str, rel: str, lines: list[str] | None = None, limit: int = 400) -> list[LogEvent]:
    """Everything the daemon logged about one file: what it sent and what came back."""
    base = Path(sync_dir).expanduser()
    if lines is None:
        lines = read_log_tail(base / ".sync" / "core.log")
    needle = f'"{rel}"'
    out: list[LogEvent] = []
    for line in lines:
        if needle not in line:
            continue
        m = _RE_LINE.match(line)
        when = parse_ts(m["ts"]) if m else 0.0
        rest = m["rest"] if m else line
        code = ""
        mc = re.search(r'"\s+(\d{3})\s*$', rest)
        if mc:
            code = mc.group(1)
        if "Core ERROR" in rest:
            kind, text = "error", "The daemon gave up: " + (re.search(r'\("([^"]*)"\)', rest) or [None, "error"])[1]
        elif "retry failed item" in rest:
            kind, text = "retry", "Queued for another try"
        elif code:
            verb = rest.split(" ", 1)[0]
            kind = "result"
            meaning = {"2": "accepted", "4": "rejected (client side)", "5": "server failure"}.get(code[0], "")
            text = f"{verb} answered HTTP {code}" + (f" ({meaning})" if meaning else "")
        elif "delta" in rest:
            kind, text = "request", "Sending only the changes (delta upload)"
        elif rest.startswith(("PUT", "GET", "DELETE", "MOVE", "MKCOL", "PROP")):
            kind, text = "request", rest.replace(needle, "").strip()
        else:
            kind, text = "info", rest.replace(needle, "…").strip()
        out.append(LogEvent(when, kind, text, code, rest))
    return out[-limit:]


# ---------------------------------------------------------- unreadable files
_RE_DIGEST = re.compile(_TS + r'\s+DIGEST\s+"(?P<path>[^"]+)"\s+read error\s+\("(?P<msg>[^"]*)"\)')


@dataclass
class Unreadable:
    path: str
    message: str
    count: int = 0
    last_seen: float = 0.0
    local: str = ""           # what we found when we tried to read it ourselves


def check_readable(full: Path) -> str:
    """Try to read the file the way the daemon would. Returns a plain-language verdict."""
    try:
        st = full.lstat()
    except FileNotFoundError:
        return "Not on this computer any more"
    except OSError as e:
        return f"Cannot look at it: {e.strerror or e}"
    import stat as _s
    if _s.S_ISLNK(st.st_mode):
        if not full.exists():
            return "A link that points nowhere"
        return "A link; the daemon may not follow it"
    if not os.access(full, os.R_OK):
        return "You do not have permission to read it"
    try:
        with open(full, "rb") as fh:
            fh.read(1024 * 1024)
            if st.st_size > 2 * 1024 * 1024:
                fh.seek(-1024 * 1024, os.SEEK_END)
                fh.read()
    except OSError as e:
        return f"Reading fails here too: {e.strerror or e}"
    if len(full.name.encode("utf-8", "surrogateescape")) > 255:
        return "The name is longer than 255 bytes"
    try:
        full.name.encode("utf-8")
    except UnicodeEncodeError:
        return "The name is not valid UTF-8"
    return "Reads fine here"


def find_unreadable(sync_dir: str, log_lines: list[str] | None = None, check: bool = True) -> list[Unreadable]:
    base = Path(sync_dir).expanduser()
    if log_lines is None:
        log_lines = read_log_tail(base / ".sync" / "core.log")
    found: dict[str, Unreadable] = {}
    for line in log_lines:
        m = _RE_DIGEST.search(line)
        if not m:
            continue
        u = found.setdefault(m["path"], Unreadable(m["path"], m["msg"]))
        u.count += 1
        u.last_seen = parse_ts(m["ts"])
        u.message = m["msg"]
    out = sorted(found.values(), key=lambda u: -u.last_seen)
    if check:
        for u in out:
            u.local = check_readable(base / u.path)
    return out


def touch(full: Path) -> None:
    """Give the file a new modification time so the daemon reads it again from scratch."""
    os.utime(full, None)


def index_stats(sync_dir: str, hours: float = 1.0) -> dict:
    """How often the daemon indexed and restarted recently, from cli.log."""
    lines = read_log_tail(Path(sync_dir).expanduser() / ".sync" / "cli.log", 512 * 1024)
    cutoff = time.time() - hours * 3600
    rx = re.compile(r"(\d{4}-\w{3}-\d{2} \d{2}:\d{2}:\d{2})")
    idx = restarts = 0
    for ln in lines:
        m = rx.search(ln)
        if not m:
            continue
        try:
            t = datetime.strptime(m.group(1), "%Y-%b-%d %H:%M:%S").timestamp()
        except ValueError:
            continue
        if t < cutoff:
            continue
        if "Core set status: index" in ln:
            idx += 1
        if "Start log" in ln or "Daemon stop by client" in ln:
            restarts += 1
    return {"index": idx, "restarts": restarts, "hours": hours}
