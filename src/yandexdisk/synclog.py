"""Reads what the yandex-disk daemon writes about itself.

Two files in `<Yandex Disk folder>/.sync/` tell the whole story:

  core.log   every request the daemon sends and the answer it gets
               61205-104616.563 PUT "Docs/a.md" delta
               61205-104616.930 PUT "Docs/a.md" 500
               61205-104628.451 Core ERROR  ("Server failure") at "Docs/a.md"
               61205-104615.559 REDUCE "Docs/a.md" retry failed item
               61205-175920.480 DIGEST "Books/x.pdf" read error  ("3, Element not found")
  cli.log    every change of the daemon's state
               [2532] 2026-Dec-05 10:44:15 - Core set status: error

`SyncLog` keeps a running picture built from both: which files are stuck, how often
each was refused, whether delta uploads work at all, and when the daemon last went
through a sync pass. It reads only the bytes appended since the last poll.

All timestamps are parsed by hand: the app runs under the user's locale (Qt switches
it on), and `strptime("%b")` would then expect "Ara" where the daemon wrote "Dec".
"""
from __future__ import annotations

import os
import re
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

CORE_TAIL = 3 * 1024 * 1024
CLI_TAIL = 256 * 1024
STUCK_MAX_AGE = 20 * 60          # the daemon retries every two minutes; older failures are history
MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}

_RE_CORE = re.compile(r"^(\d)(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)\.(\d{3})\s+(.*)$")
_RE_CLI = re.compile(r"^\[(\d+)\]\s+(\d{4})-(\w{3})-(\d\d)\s+(\d\d):(\d\d):(\d\d)\s+-\s+(.*)$")
_RE_PUT_CODE = re.compile(r'^PUT\s+"(.+)"\s+(\d{3})$')
_RE_PUT_DELTA = re.compile(r'^PUT\s+"(.+)"\s+(?:delta|looking for a delta\b.*)$')
_RE_CORE_ERROR = re.compile(r'^Core ERROR\s+\("([^"]*)"\)\s+at\s+"(.+)"$')
_RE_RETRY = re.compile(r'^REDUCE\s+"(.+)"\s+retry failed item$')
_RE_DIGEST = re.compile(r'^DIGEST\s+"(.+)"\s+read error\s+\("([^"]*)"\)$')
_RE_OTHER_OK = re.compile(r'^(?!PUT\b)\S+\s+.*"([^"]+)"\s+2\d\d$')
_RE_STATE = re.compile(r"^Core set status:\s*(\S.*)$")


def core_ts(m: re.Match, now: float | None = None) -> float:
    """Timestamp of a core.log line. The year is written as one digit."""
    this_year = time.localtime(now or time.time()).tm_year
    year = this_year - this_year % 10 + int(m.group(1))
    if year > this_year:
        year -= 10
    try:
        return time.mktime((year, int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)),
                            int(m.group(6)), 0, 0, -1)) + int(m.group(7)) / 1000
    except (ValueError, OverflowError):
        return 0.0


def cli_ts(m: re.Match) -> float:
    mon = MONTHS.get(m.group(3)[:3].title())
    if not mon:
        return 0.0
    try:
        return time.mktime((int(m.group(2)), mon, int(m.group(4)), int(m.group(5)), int(m.group(6)),
                            int(m.group(7)), 0, 0, -1))
    except (ValueError, OverflowError):
        return 0.0


def read_tail(path: Path, limit: int) -> tuple[list[str], int]:
    """Last `limit` bytes as lines, and the file size they were read at."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            data = fh.read()
    except OSError:
        return [], 0
    lines = data.decode("utf-8", errors="replace").split("\n")
    if size > limit:
        lines = lines[1:]
    if lines and lines[-1] == "":
        lines.pop()
    return lines, size


class Follower:
    """Lines appended to a file since the last read. Survives rotation and truncation."""

    def __init__(self, path: Path, start: int | None = None):
        self.path = path
        if start is None:
            try:
                start = path.stat().st_size
            except OSError:
                start = 0
        self.pos = start
        self.partial = b""

    def read(self) -> list[str]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.pos:
            self.pos, self.partial = 0, b""
        if size == self.pos:
            return []
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.pos)
                data = fh.read(8 * 1024 * 1024)
                self.pos = fh.tell()
        except OSError:
            return []
        chunks = (self.partial + data).split(b"\n")
        self.partial = chunks.pop()
        return [c.decode("utf-8", errors="replace") for c in chunks]


@dataclass
class Track:
    """What the log says about one file."""
    path: str
    fail_first: float = 0.0
    fail_last: float = 0.0
    fails: int = 0                 # refused requests since the last accepted one
    cycles: int = 0                # times the daemon gave up on it since the last accepted one
    ok_last: float = 0.0           # last accepted upload (PUT 2xx)
    other_ok_last: float = 0.0     # last accepted request of another kind (move, delete…)
    retry_last: float = 0.0
    giveup_last: float = 0.0       # last "Core ERROR ... at" for this file
    http: str = ""
    reason: str = ""
    delta_pending: bool = False
    last_fail_delta: bool = False

    @property
    def cleared_at(self) -> float:
        return max(self.ok_last, self.other_ok_last)

    @property
    def failed_at(self) -> float:
        return max(self.fail_last, self.retry_last)

    @property
    def failing(self) -> bool:
        return self.failed_at > self.cleared_at


@dataclass
class StuckFile:
    path: str
    reason: str = ""
    http: str = ""
    first_seen: float = 0.0
    last_seen: float = 0.0
    attempts: int = 0              # refused requests
    cycles: int = 0
    delta: bool = False            # the refused upload was a delta
    exists: bool = True
    current: bool = False          # named by `yandex-disk status` right now
    size: int = 0


@dataclass
class Unreadable:
    path: str
    message: str
    count: int = 0
    last_seen: float = 0.0
    local: str = ""


class SyncLog:
    def __init__(self, sync_dir: str, read_history: bool = True):
        self.base = Path(sync_dir).expanduser()
        self.core_path = self.base / ".sync" / "core.log"
        self.cli_path = self.base / ".sync" / "cli.log"
        self.tracks: dict[str, Track] = {}
        self.unreadable: dict[str, Unreadable] = {}
        self.transitions: deque[tuple[float, str]] = deque(maxlen=400)
        self.starts: deque[float] = deque(maxlen=100)      # daemon starts seen in cli.log
        self.stops: deque[tuple[float, str]] = deque(maxlen=100)   # (time, "client" | "end")
        self.watched: dict[str, float] = {}                 # path -> last time the log mentioned it
        self.delta_ok = 0
        self.delta_fail = 0
        self.full_ok = 0
        self.full_fail = 0
        self.last_line_at = 0.0
        core_start = cli_start = None
        if read_history:
            lines, core_start = read_tail(self.core_path, CORE_TAIL)
            for ln in lines:
                self._core_line(ln)
            lines, cli_start = read_tail(self.cli_path, CLI_TAIL)
            for ln in lines:
                self._cli_line(ln)
        self._core = Follower(self.core_path, core_start)
        self._cli = Follower(self.cli_path, cli_start)

    # --------------------------------------------------------------- parsing
    def _track(self, path: str) -> Track:
        t = self.tracks.get(path)
        if t is None:
            t = self.tracks[path] = Track(path)
        return t

    def _core_line(self, line: str) -> bool:
        """Returns True when the line changed what we know about a file."""
        m = _RE_CORE.match(line)
        if not m:
            return False
        ts, rest = core_ts(m), m.group(8).rstrip()
        self.last_line_at = max(self.last_line_at, ts)
        for p in self.watched:
            if f'"{p}"' in rest:
                self.watched[p] = ts
        if not rest.endswith(('"', ")")) and not rest[-3:].isdigit() and "delta" not in rest \
                and "retry failed item" not in rest:
            return False
        mm = _RE_PUT_CODE.match(rest)
        if mm:
            t = self._track(mm.group(1))
            code = mm.group(2)
            was_delta, t.delta_pending = t.delta_pending, False
            if code[0] == "2":
                t.ok_last = ts
                t.fails = t.cycles = 0
                t.fail_first = 0.0
                if was_delta:
                    self.delta_ok += 1
                else:
                    self.full_ok += 1
            elif code[0] in "45":
                t.fail_first = t.fail_first or ts
                t.fail_last = ts
                t.fails += 1
                t.http = code
                t.last_fail_delta = was_delta
                t.reason = t.reason or f"The server answered HTTP {code}"
                if was_delta:
                    self.delta_fail += 1
                else:
                    self.full_fail += 1
            return True
        mm = _RE_PUT_DELTA.match(rest)
        if mm:
            self._track(mm.group(1)).delta_pending = True
            return False
        mm = _RE_CORE_ERROR.match(rest)
        if mm:
            t = self._track(mm.group(2))
            t.fail_first = t.fail_first or ts
            t.fail_last = t.giveup_last = ts
            t.cycles += 1
            t.reason = mm.group(1)
            return True
        mm = _RE_RETRY.match(rest)
        if mm:
            t = self._track(mm.group(1))
            t.retry_last = ts
            return True
        mm = _RE_DIGEST.match(rest)
        if mm:
            u = self.unreadable.setdefault(mm.group(1), Unreadable(mm.group(1), mm.group(2)))
            u.count += 1
            u.last_seen = ts
            u.message = mm.group(2)
            return True
        mm = _RE_OTHER_OK.match(rest)
        if mm:
            # some other request about this path was accepted (a move onto it, for instance)
            for p in re.findall(r'"([^"]+)"', rest):
                t = self.tracks.get(p)
                if t is not None:
                    t.other_ok_last = ts
            return True
        return False

    def _cli_line(self, line: str) -> bool:
        m = _RE_CLI.match(line)
        if not m:
            return False
        ts, rest = cli_ts(m), m.group(8).strip()
        ms = _RE_STATE.match(rest)
        if ms:
            self.transitions.append((ts, ms.group(1).strip().lower()))
            return True
        if rest == "Start log":
            self.starts.append(ts)
            return True
        if rest == "Daemon stop by client":
            self.stops.append((ts, "client"))
            return True
        if rest == "Stop log":
            self.stops.append((ts, "end"))
            return True
        return False

    def poll(self) -> bool:
        """Read what was appended. Returns True when something relevant changed."""
        changed = False
        for ln in self._core.read():
            changed |= self._core_line(ln)
        for ln in self._cli.read():
            changed |= self._cli_line(ln)
        return changed

    # --------------------------------------------------------------- queries
    def cycled_since(self, t: float) -> bool:
        """Did the daemon change state after `t`? cli.log has one-second stamps, so only
        a line from a later second counts."""
        limit = int(t) + 1
        return any(ts >= limit for ts, _ in reversed(self.transitions))

    def pass_since(self, t: float) -> bool:
        """Did the daemon start a sync pass at or after second `t` and finish it?
        A pass is a change to index/busy followed by a change to idle/error."""
        started = False
        for ts, state in self.transitions:
            if ts < int(t):
                continue
            if state.startswith(("index", "busy")):
                started = True
            elif started and state.startswith(("idle", "error")):
                return True
        return False

    def working(self) -> bool:
        return self.last_state()[1].startswith(("index", "busy"))

    def watch(self, paths) -> None:
        for p in paths:
            self.watched.setdefault(p, 0.0)

    def unwatch(self, paths) -> None:
        for p in paths:
            self.watched.pop(p, None)

    def mentioned_since(self, path: str, t: float) -> bool:
        return self.watched.get(path, 0.0) >= t

    def stopped_by_client(self) -> bool:
        """True when the last thing in cli.log is an ordinary stop asked for by a client
        (the app, the terminal, another front end), as opposed to the daemon dying."""
        if not self.stops:
            return False
        last_stop = self.stops[-1][0]
        last_start = self.starts[-1] if self.starts else 0.0
        asked = any(kind == "client" and ts >= last_stop - 30 for ts, kind in self.stops)
        return last_stop >= last_start and asked

    def last_state(self) -> tuple[float, str]:
        return self.transitions[-1] if self.transitions else (0.0, "")

    def track(self, path: str) -> Track:
        return self.tracks.get(path) or Track(path)

    def stuck(self, status_path: str = "", status_error: str = "", healed: dict[str, float] | None = None,
              now: float | None = None, max_age: float = STUCK_MAX_AGE) -> list[StuckFile]:
        now = now or time.time()
        healed = healed or {}
        out: dict[str, StuckFile] = {}
        for p, t in self.tracks.items():
            if not t.failing:
                continue
            last = t.failed_at
            if now - last > max_age:
                continue
            if healed.get(p, 0) >= last:
                continue
            out[p] = StuckFile(path=p, reason=t.reason or "Waiting for another try after a refused upload",
                               http=t.http, first_seen=t.fail_first or last, last_seen=last,
                               attempts=t.fails, cycles=t.cycles, delta=t.last_fail_delta)
        if status_path:
            sf = out.get(status_path) or StuckFile(path=status_path, last_seen=now)
            sf.current = True
            if status_error:
                sf.reason = status_error[:1].upper() + status_error[1:]
            out[status_path] = sf
        for sf in out.values():
            try:
                st = (self.base / sf.path).stat()
                sf.exists, sf.size = True, st.st_size
            except OSError:
                sf.exists = False
        return sorted(out.values(), key=lambda s: (not s.current, -s.last_seen, s.path))

    def find_unreadable(self, check: bool = True, max_age: float = 7 * 86400) -> list[Unreadable]:
        now = time.time()
        out = sorted((u for u in self.unreadable.values() if now - u.last_seen < max_age),
                     key=lambda u: -u.last_seen)
        if check:
            for u in out:
                u.local = check_readable(self.base / u.path)
        return out

    def index_stats(self, hours: float = 1.0) -> dict:
        cutoff = time.time() - hours * 3600
        return {"index": sum(1 for ts, s in self.transitions if ts >= cutoff and s.startswith("index")),
                "restarts": sum(1 for ts in self.starts if ts >= cutoff), "hours": hours}

    def delta_verdict(self) -> str:
        """Plain words about whether delta uploads work, from the part of the log we read."""
        if self.delta_fail and not self.delta_ok:
            return (f"Every delta upload in the recent log was refused ({self.delta_fail} of {self.delta_fail}), "
                    f"while {self.full_ok} full uploads went through.")
        if self.delta_fail:
            return (f"{self.delta_fail} delta uploads were refused and {self.delta_ok} accepted in the recent log; "
                    "the refused ones point at damaged copies of those files on the server.")
        if self.delta_ok or self.full_ok:
            return f"No refused uploads in the recent log ({self.delta_ok} delta, {self.full_ok} full accepted)."
        return ""


# ------------------------------------------------------------- one file's story
@dataclass
class LogEvent:
    when: float
    kind: str        # request | result | error | retry | info
    text: str
    code: str = ""
    raw: str = ""


def file_history(sync_dir: str, rel: str, lines: list[str] | None = None, limit: int = 400) -> list[LogEvent]:
    """Everything the daemon logged about one file: what it sent and what came back."""
    if lines is None:
        lines, _ = read_tail(Path(sync_dir).expanduser() / ".sync" / "core.log", CORE_TAIL)
    needle = f'"{rel}"'
    out: list[LogEvent] = []
    for line in lines:
        if needle not in line:
            continue
        m = _RE_CORE.match(line)
        when = core_ts(m) if m else 0.0
        rest = m.group(8).rstrip() if m else line
        code = ""
        mc = re.search(r'"\s+(\d{3})$', rest)
        if mc:
            code = mc.group(1)
        if rest.startswith("Core ERROR"):
            why = re.search(r'\("([^"]*)"\)', rest)
            kind, text = "error", "The daemon gave up: " + (why.group(1) if why else "error")
        elif "retry failed item" in rest:
            kind, text = "retry", "Queued for another try"
        elif code:
            verb = rest.split(" ", 1)[0]
            meaning = {"2": "accepted", "4": "rejected", "5": "server failure"}.get(code[0], "")
            kind, text = "result", f"{verb} answered HTTP {code}" + (f" ({meaning})" if meaning else "")
        elif "looking for a delta" in rest:
            kind, text = "request", "Comparing with the copy on the server to send only the changes"
        elif rest.endswith(" delta"):
            kind, text = "request", "Sending only the changes (delta upload)"
        elif rest.startswith("DIGEST") and "read error" in rest:
            why = re.search(r'\("([^"]*)"\)', rest)
            kind, text = "error", "Could not read the file: " + (why.group(1) if why else "read error")
        else:
            kind, text = "info", rest.replace(needle, "…").strip()
        out.append(LogEvent(when, kind, text, code, rest))
    return out[-limit:]


# ----------------------------------------------------------------- read test
def check_readable(full: Path) -> str:
    """Try to read the file the way the daemon would. Returns a plain-language verdict."""
    import stat as _s
    try:
        st = full.lstat()
    except FileNotFoundError:
        return "Not on this computer any more"
    except OSError as e:
        return f"Cannot look at it: {e.strerror or e}"
    if _s.S_ISLNK(st.st_mode):
        return "A link; the daemon may not follow it" if full.exists() else "A link that points nowhere"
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
    try:
        if len(full.name.encode("utf-8")) > 255:
            return "The name is longer than 255 bytes"
    except UnicodeEncodeError:
        return "The name is not valid UTF-8"
    return "Reads fine here"


def touch(full: Path) -> None:
    """Give the file a new modification time so the daemon reads it again from scratch."""
    os.utime(full, None)
