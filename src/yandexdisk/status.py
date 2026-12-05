"""Parsing of `yandex-disk status` output.

The daemon is always run with LC_ALL=C so its output is in English and
stable enough to parse.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Normalised states used across the app.
MISSING = "missing"      # yandex-disk binary not installed
STOPPED = "stopped"      # daemon not running
STARTING = "starting"    # start command issued, waiting for first status
IDLE = "idle"            # up to date
INDEX = "index"          # indexing local files
BUSY = "busy"            # transferring
PAUSED = "paused"
NO_NET = "no_net"        # no internet access
ERROR = "error"
UNKNOWN = "unknown"

STATE_TITLES = {
    MISSING: "Not installed",
    STOPPED: "Stopped",
    STARTING: "Starting",
    IDLE: "Up to date",
    INDEX: "Indexing",
    BUSY: "Syncing",
    PAUSED: "Paused",
    NO_NET: "No connection",
    ERROR: "Error",
    UNKNOWN: "Unknown",
}

ACTIVE_STATES = {IDLE, INDEX, BUSY, PAUSED, NO_NET, ERROR, UNKNOWN}
WORKING_STATES = {INDEX, BUSY}

_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4, "PB": 1024**5}
_SIZE_RE = re.compile(r"([\d.,]+)\s*([KMGTP]?B)", re.I)
_PROGRESS_RE = re.compile(
    r"Sync progress:\s*([\d.,]+\s*[KMGTP]?B)\s*/\s*([\d.,]+\s*[KMGTP]?B)\s*\(\s*([\d.,]+)\s*%\s*\)", re.I
)
_ITEM_RE = re.compile(r"^\s*(file|directory|dir|folder)\s*:\s*'(.*)'\s*$", re.I)


def parse_size(text: str) -> int | None:
    m = _SIZE_RE.search(text or "")
    if not m:
        return None
    try:
        value = float(m.group(1).replace(",", "."))
    except ValueError:
        return None
    return int(value * _UNITS.get(m.group(2).upper(), 1))


def format_size(n: int | None) -> str:
    if n is None:
        return "—"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}" if size < 100 else f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


def _map_state(raw: str) -> str:
    r = raw.strip().lower()
    if not r:
        return UNKNOWN
    if r.startswith("idle"):
        return IDLE
    if r.startswith("index"):
        return INDEX
    if r.startswith("busy"):
        return BUSY
    if "pause" in r:
        return PAUSED
    if "internet" in r or "no connection" in r:
        return NO_NET
    if "error" in r:
        return ERROR
    return UNKNOWN


@dataclass
class DaemonStatus:
    state: str = UNKNOWN
    raw_state: str = ""
    path: str = ""
    total: int | None = None
    used: int | None = None
    available: int | None = None
    max_file: int | None = None
    trash: int | None = None
    progress_done: int | None = None
    progress_total: int | None = None
    progress_pct: float | None = None
    last_items: list[tuple[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    error_path: str = ""            # file the daemon is stuck on ("Path:" line)
    raw: str = ""

    @property
    def title(self) -> str:
        return STATE_TITLES.get(self.state, self.state.title())

    @property
    def running(self) -> bool:
        return self.state in ACTIVE_STATES

    @property
    def used_fraction(self) -> float | None:
        if self.total and self.used is not None:
            return max(0.0, min(1.0, self.used / self.total))
        return None


def parse_status(text: str, exit_code: int = 0) -> DaemonStatus:
    st = DaemonStatus(raw=text or "")
    lines = (text or "").splitlines()
    low = (text or "").lower()

    if "daemon not started" in low or "not started" in low and "error" in low:
        st.state = STOPPED
        return st

    in_last = False
    for line in lines:
        s = line.strip()
        if not s:
            continue
        key, _, value = s.partition(":")
        k = key.strip().lower()
        v = value.strip()
        if k == "synchronization core status":
            st.raw_state = v
            st.state = _map_state(v)
            in_last = False
        elif k.startswith("path to yandex.disk directory"):
            st.path = v.strip().strip("'\"")
        elif k == "total":
            st.total = parse_size(v)
        elif k == "used":
            st.used = parse_size(v)
        elif k == "available":
            st.available = parse_size(v)
        elif k == "max file size":
            st.max_file = parse_size(v)
        elif k == "trash size":
            st.trash = parse_size(v)
        elif k == "sync progress":
            m = _PROGRESS_RE.search(s)
            if m:
                st.progress_done = parse_size(m.group(1))
                st.progress_total = parse_size(m.group(2))
                try:
                    st.progress_pct = float(m.group(3).replace(",", "."))
                except ValueError:
                    st.progress_pct = None
        elif k.startswith("last synchronized items"):
            in_last = True
        elif k == "error":
            st.errors.append(v)
        elif k == "path" and not in_last:
            st.error_path = v.strip().strip("'\"")
        elif in_last:
            m = _ITEM_RE.match(line)
            if m:
                kind = "dir" if m.group(1).lower() != "file" else "file"
                st.last_items.append((kind, m.group(2)))

    if st.state == UNKNOWN and exit_code != 0 and not st.raw_state:
        st.state = STOPPED if not st.errors else ERROR
    if st.errors and st.state in (IDLE, UNKNOWN):
        st.state = ERROR
    return st
