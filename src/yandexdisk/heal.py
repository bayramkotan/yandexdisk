"""Gets a file past a server that refuses it.

What goes wrong: when a file that is already on Yandex Disk changes, the daemon does
not send it again. It sends only the difference (a "delta") against the copy on the
server. For some files the server answers that request with HTTP 500, every time, and
the daemon keeps retrying the same delta every two minutes for ever.

What works: make the daemon send the whole file as if it were new. Two ways, tried in
this order:

  same name   move the file out of the Yandex Disk folder, wait until the daemon has
              finished a sync pass without it (the server drops its copy), move it
              back. The daemon uploads it in full under its own name.
  fresh name  rename the file inside the folder to a name the daemon has never seen,
              wait for the upload of that name to be accepted, rename it back.
              Used when the first way ends in a refused delta again.

Evidence, not hope: a file counts as repaired only when core.log shows the server
accepting an upload of it (`PUT "<path>" 2xx`) after the file came back.

Nothing is ever deleted. Every move is written to a journal first, so a crash, a
power cut or a closed lid cannot leave a file outside the folder: `recover()` puts
everything back the next time the app or the command line runs.
"""
from __future__ import annotations

import errno
import fcntl
import filecmp
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import settings as _settings
from . import synclog

PARK_DIR = _settings.STATE_DIR / "parked"
KEPT_DIR = _settings.STATE_DIR / "kept"
LEGACY_DIR = _settings.STATE_DIR / "reupload"
HISTORY = _settings.STATE_DIR / "repairs.json"
MEMORY = _settings.STATE_DIR / "heal-memory.json"

SAME, FRESH = "same", "fresh"

# job states
QUEUED, PARKED, RETURNED, RENAMED, SETTLING, DONE = "queued", "parked", "returned", "renamed", "settling", "done"
# results
FIXED, UNCONFIRMED, REFUSED, STILL, TIMEOUT, SKIPPED, KEPT, CANCELLED = (
    "fixed", "unconfirmed", "refused", "still", "timeout", "skipped", "kept", "cancelled")

STATE_TEXT = {
    QUEUED: "Waiting",
    PARKED: "Moved out; waiting for the server to drop its old copy",
    RETURNED: "Back in place; waiting for the upload",
    RENAMED: "Uploading under a temporary name",
    SETTLING: "Uploaded; getting its own name back",
}
RESULT_TEXT = {
    FIXED: "Uploaded again; the server accepted it",
    UNCONFIRMED: "Back in place; no answer from the server seen yet",
    REFUSED: "The server refuses this file even as a new upload",
    STILL: "Still refused",
    TIMEOUT: "The daemon did not pick it up in time",
    SKIPPED: "Skipped",
    KEPT: "A newer file took its place; the old one was kept aside",
    CANCELLED: "Put back unchanged",
}


class Busy(RuntimeError):
    """Another repair holds the lock (the app, or a command in a terminal)."""


# --------------------------------------------------------------------- helpers
def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)


def _move(src: Path, dst: Path) -> None:
    """Move without ever having less than one complete copy on disk."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    size = src.stat().st_size
    shutil.copy2(src, dst)
    with open(dst, "rb") as fh:
        os.fsync(fh.fileno())
    if dst.stat().st_size != size:
        raise OSError(errno.EIO, f"copy of {src.name} came out a different size; the original was left alone")
    os.unlink(src)


def _inside(base: Path, rel: str) -> bool:
    if not rel or os.path.isabs(rel):
        return False
    parts = Path(rel).parts
    return ".." not in parts and parts[0] != ".sync"


def signature(sync_dir: str, rel: str) -> str:
    try:
        st = (Path(sync_dir).expanduser() / rel).stat()
        return f"{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        return ""


def temp_name(base: Path, rel: str) -> str:
    """A name the daemon has never seen, next to the original: a.md -> a.reupload-1a2b.md"""
    p = Path(rel)
    while True:
        cand = p.with_name(f"{p.stem}.reupload-{os.urandom(2).hex()}{p.suffix}")
        if not (base / cand).exists():
            return str(cand)


def explain(http: str, delta: bool, reason: str = "") -> str:
    """Why an upload was refused, in plain words."""
    if http == "507":
        return "Yandex Disk is full. Free up space or empty the trash on the web."
    if http == "413":
        return "The file is larger than your plan allows."
    if http in ("401", "403"):
        return "The server did not accept this computer's login. Connect the account again."
    if http == "423":
        return "The file is locked on the server."
    if http == "409":
        return "The folder it belongs to is missing on the server."
    if http == "429":
        return "The server asked the daemon to slow down."
    if http.startswith("5") and delta:
        return ("The daemon sends only the changes against the copy on the server, and the server fails on "
                "that copy. Uploading the whole file again gets past it.")
    if http.startswith("5"):
        return "The server failed while taking the whole file. That is on Yandex's side; it may pass later."
    if http.startswith("4"):
        return f"The server rejected the request (HTTP {http})."
    return reason or "The daemon reported a failure for this file."


# --------------------------------------------------------------------- journal
class Session:
    """One repair's journal: which files are out of place right now, and where."""

    def __init__(self, root: Path, sync_dir: str, files_root: Path | None = None, legacy: bool = False):
        self.root = root
        self.sync_dir = str(Path(sync_dir).expanduser())
        self.files_root = files_root or root / "files"
        self.items: dict[str, dict] = {}
        self.created = time.time()
        self.legacy = legacy

    @property
    def journal(self) -> Path:
        return self.root / ("manifest.json" if self.legacy else "journal.json")

    def save(self) -> None:
        if self.legacy:
            return
        _write_json(self.journal, {"sync_dir": self.sync_dir, "files_root": str(self.files_root),
                                   "created": self.created, "items": self.items})

    def mark(self, rel: str, state: str, temp: str = "") -> None:
        self.items[rel] = {"state": state, "temp": temp}
        self.save()

    def open_items(self) -> list[str]:
        base = Path(self.sync_dir)
        out = []
        for rel, it in self.items.items():
            if (self.files_root / rel).exists():
                out.append(rel)
            elif it.get("temp") and (base / it["temp"]).exists():
                out.append(rel)
        return out

    def close(self) -> None:
        """Remove the journal once nothing is out of place."""
        if self.open_items():
            self.save()
            return
        if self.files_root != self.root / "files":
            shutil.rmtree(self.files_root, ignore_errors=True)
            try:
                self.files_root.parent.rmdir()
            except OSError:
                pass
        shutil.rmtree(self.root, ignore_errors=True)


def _store_for(sync_dir: Path, stamp: str) -> tuple[Path, Path]:
    """(journal folder, folder for the files). The files go on the same filesystem as
    the Yandex Disk folder whenever possible, so a move is one atomic rename."""
    root = PARK_DIR / stamp
    root.mkdir(parents=True, exist_ok=True)
    try:
        if os.stat(root).st_dev == os.stat(sync_dir).st_dev:
            return root, root / "files"
        side = sync_dir.parent / ".yandexdisk-parked" / stamp
        side.mkdir(parents=True, exist_ok=True)
        if os.stat(side).st_dev == os.stat(sync_dir).st_dev:
            return root, side
        shutil.rmtree(side, ignore_errors=True)
    except OSError:
        pass
    return root, root / "files"


def new_session(sync_dir: str) -> Session:
    base = Path(sync_dir).expanduser()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    n = 1
    while (PARK_DIR / stamp).exists():
        n += 1
        stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{n}"
    root, files_root = _store_for(base, stamp)
    s = Session(root, str(base), files_root)
    s.save()
    return s


def load_sessions() -> list[Session]:
    out = []
    if PARK_DIR.is_dir():
        for d in sorted(PARK_DIR.iterdir()):
            data = _read_json(d / "journal.json", None)
            if not isinstance(data, dict):
                continue
            s = Session(d, data.get("sync_dir", ""), Path(data.get("files_root") or d / "files"))
            s.items = data.get("items", {})
            s.created = data.get("created", 0.0)
            out.append(s)
    if LEGACY_DIR.is_dir():                       # sessions written by versions before 0.1.2
        for d in sorted(LEGACY_DIR.iterdir()):
            data = _read_json(d / "manifest.json", None)
            if not isinstance(data, dict):
                continue
            s = Session(d, data.get("sync_dir", ""), d / "files", legacy=True)
            temps = data.get("temp", {}) or {}
            s.items = {rel: {"state": "parked", "temp": temps.get(rel, "")} for rel in data.get("files", [])}
            s.created = data.get("created", 0.0)
            out.append(s)
    return out


def _same_fs(a: Path, b: Path) -> bool:
    def dev(p: Path):
        while not p.exists() and p != p.parent:
            p = p.parent
        return os.stat(p).st_dev
    try:
        return dev(a) == dev(b)
    except OSError:
        return False


def kept_dir(sync_dir: str | Path | None = None) -> Path:
    """Where copies that lost their place are kept. Next to the Yandex Disk folder when that
    is on another disk than the home folder, so that keeping a file is a rename, not a copy."""
    if sync_dir:
        base = Path(sync_dir).expanduser()
        if base.is_dir() and not _same_fs(KEPT_DIR, base):
            side = base.parent / ".yandexdisk-kept"
            if os.access(base.parent, os.W_OK):
                return side
    return KEPT_DIR


def _keep_aside(src: Path, rel: str, sync_dir: str | Path | None = None) -> Path:
    root = kept_dir(sync_dir)
    dst = root / time.strftime("%Y%m%d-%H%M%S") / rel
    n = 1
    while dst.exists():
        n += 1
        dst = root / f"{time.strftime('%Y%m%d-%H%M%S')}-{n}" / rel
    _move(src, dst)
    return dst


def put_back(session: Session, rel: str) -> tuple[str, str]:
    """Bring one file back to its own name. Returns (outcome, detail):
       back   it is where it was
       same   an identical file was already there; the spare copy was dropped
       kept   a different file was already there; ours went to the kept folder (detail = where)
       gone   there was nothing to bring back"""
    base = Path(session.sync_dir)
    it = session.items.get(rel, {})
    src = session.files_root / rel
    if not src.exists() and it.get("temp") and (base / it["temp"]).exists():
        src = base / it["temp"]
    if not src.exists():
        session.mark(rel, "back")
        return "gone", ""
    dst = base / rel
    if dst.exists() or dst.is_symlink():
        if dst.is_file() and filecmp.cmp(src, dst, shallow=False):
            src.unlink()
            session.mark(rel, "back")
            return "same", ""
        kept = _keep_aside(src, rel, session.sync_dir)
        session.mark(rel, "back")
        return "kept", str(kept)
    _move(src, dst)
    session.mark(rel, "back")
    return "back", ""


class _Lock:
    """One repair at a time on this computer, across the app and the terminal."""

    def __init__(self):
        self.fh = None

    def acquire(self) -> bool:
        PARK_DIR.mkdir(parents=True, exist_ok=True)
        fh = open(PARK_DIR / "lock", "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self.fh = fh
        return True

    def release(self) -> None:
        if self.fh:
            try:
                fcntl.flock(self.fh, fcntl.LOCK_UN)
            finally:
                self.fh.close()
                self.fh = None


def pending() -> list[tuple[Session, list[str]]]:
    """Journals with files still out of place."""
    out = []
    for s in load_sessions():
        items = s.open_items()
        if items:
            out.append((s, items))
    return out


def recover() -> dict:
    """Put back every file an interrupted repair left out of place.
    Returns {"restored": [...], "kept": [(rel, where)], "busy": bool}."""
    res = {"restored": [], "kept": [], "busy": False}
    lock = _Lock()
    if not lock.acquire():
        res["busy"] = True
        return res
    try:
        for s in load_sessions():
            for rel in s.open_items():
                try:
                    outcome, detail = put_back(s, rel)
                except OSError:
                    continue
                if outcome == "kept":
                    res["kept"].append((rel, detail))
                elif outcome in ("back", "same"):
                    res["restored"].append(rel)
            if not s.open_items():
                if s.legacy:
                    shutil.rmtree(s.root, ignore_errors=True)
                else:
                    s.close()
        for d in (PARK_DIR, LEGACY_DIR):
            if d.is_dir():
                for sub in d.iterdir():
                    if sub.is_dir():
                        try:
                            sub.rmdir()               # only empty leftovers go
                        except OSError:
                            pass
    finally:
        lock.release()
    return res


# ---------------------------------------------------------------------- memory
class Memory:
    """What was tried on which file, so the automatic repair neither loops nor gives up early."""
    DELAYS = [0, 300, 1800, 10800]        # wait before try 1, 2, 3, 4 on an unchanged file

    def __init__(self, path: Path | None = None):
        self.path = path or MEMORY
        data = _read_json(self.path, {})
        self.files: dict[str, dict] = data.get("files", {}) if isinstance(data, dict) else {}
        self.score: dict[str, int] = {"same_ok": 0, "same_fail": 0, "fresh_ok": 0, "fresh_fail": 0}
        if isinstance(data, dict):
            self.score.update({k: int(v) for k, v in data.get("score", {}).items() if k in self.score})

    def save(self) -> None:
        if len(self.files) > 2000:
            for rel in sorted(self.files, key=lambda r: self.files[r].get("last", 0))[:500]:
                del self.files[rel]
        try:
            _write_json(self.path, {"files": self.files, "score": self.score})
        except OSError:
            pass

    @property
    def prefer(self) -> str:
        s = self.score
        if s["same_fail"] >= 2 and s["same_fail"] > 2 * s["same_ok"] and s["fresh_ok"] >= 1:
            return FRESH
        return SAME

    def strategy_for(self, rel: str, sig: str = "") -> str:
        e = self.files.get(rel)
        if e and e.get("next") == FRESH and (not sig or e.get("sig") == sig):
            return FRESH
        return self.prefer

    def healed(self) -> dict[str, float]:
        return {rel: e["healed_at"] for rel, e in self.files.items() if e.get("healed_at")}

    def due(self, rel: str, sig: str, now: float | None = None) -> tuple[bool, float, str]:
        """(try now?, seconds to wait, why not)"""
        now = now or time.time()
        e = self.files.get(rel)
        if not e or e.get("sig") != sig:
            return True, 0.0, ""
        tries = int(e.get("tries", 0))
        if tries >= len(self.DELAYS):
            return False, -1.0, "Tried four times without success; waiting until the file changes"
        wait = self.DELAYS[tries] - (now - e.get("last", 0))
        if wait > 0:
            return False, wait, f"Next automatic try in {int(wait // 60) + 1} min"
        return True, 0.0, ""

    def record(self, rel: str, sig: str, result: str, tried: list[str], now: float | None = None) -> None:
        now = now or time.time()
        e = self.files.get(rel)
        if not e or e.get("sig") != sig:
            e = {"sig": sig, "tries": 0}
        e["tries"] = int(e.get("tries", 0)) + 1
        e["last"] = now
        e["result"] = result
        e["next"] = SAME if result == FIXED else FRESH
        if result in (FIXED, UNCONFIRMED):
            e["healed_at"] = now
        else:
            e.pop("healed_at", None)
        self.files[rel] = e
        if SAME in tried:
            if result == FIXED and tried[-1] == SAME:
                self.score["same_ok"] += 1
            elif FRESH in tried or result == STILL:      # refused as a delta again
                self.score["same_fail"] += 1
        if FRESH in tried and result in (FIXED, STILL, REFUSED):
            self.score["fresh_ok" if result == FIXED else "fresh_fail"] += 1

    def forget(self, rel: str | None = None) -> None:
        if rel is None:
            self.files.clear()
        else:
            self.files.pop(rel, None)
        self.save()


# --------------------------------------------------------------------- history
def save_history(entry: dict) -> None:
    data = _read_json(HISTORY, [])
    if not isinstance(data, list):
        data = []
    data.insert(0, entry)
    del data[100:]
    try:
        _write_json(HISTORY, data)
    except OSError:
        pass


def load_history() -> list[dict]:
    data = _read_json(HISTORY, [])
    return data if isinstance(data, list) else []


def find_stuck(sync_dir: str, status_path: str = "", status_error: str = "",
               log: synclog.SyncLog | None = None) -> list[synclog.StuckFile]:
    """Stuck files right now, for callers that keep no watcher of their own."""
    log = log or synclog.SyncLog(sync_dir)
    return log.stuck(status_path, status_error, healed=Memory().healed())


# ---------------------------------------------------------------------- engine
@dataclass
class Job:
    rel: str
    strategy: str = SAME
    state: str = QUEUED
    since: float = 0.0
    temp: str = ""
    result: str = ""
    note: str = ""
    size: int = 0
    sig: str = ""
    tried: list[str] = field(default_factory=list)
    nudged: bool = False
    quiet_since: float = 0.0
    mark: float = 0.0            # cli.log lines from this second on are about the current state
    fail_seen: float = 0.0       # when a refusal was first seen in the current state
    ok_seen: float = 0.0         # when the accepted upload was first seen in the current state

    @property
    def done(self) -> bool:
        return self.state == DONE

    @property
    def text(self) -> str:
        if self.done:
            return self.note or RESULT_TEXT.get(self.result, self.result)
        return STATE_TEXT.get(self.state, self.state)


class HealEngine:
    """Drives one repair. Call tick() a few times a second until it returns False."""
    ALIGN = 0.25           # park only in the first quarter of a second (cli.log has 1 s stamps)
    SETTLE = 1.0           # pause after the daemon's pass before moving files back
    NUDGE_AFTER = 40.0     # ask the daemon to look only when it showed no reaction for this long
    RESTART_AFTER = 120.0  # restart it (only when allowed) after this long
    DROP_CAP = 240.0       # move the files back anyway after this long without a sign of life
    PARK_MAX = 900.0       # never keep files out of the folder longer than this, whatever the daemon does
    INFER_AFTER = 20.0     # a finished pass without any answer about the file: stop waiting
    UPLOAD_CAP = 300.0     # the daemon is not working and nothing was said about the file
    SETTLE_CAP = 15.0      # wait for the rename back to go through
    FAIL_GRACE = 15.0      # the daemon tries three times; wait for it to give up before judging
    RENAME_WAIT = 20.0     # after an accepted upload, wait this long at most for the daemon to go quiet

    def __init__(self, sync_dir: str, rel_paths: list[str], log: synclog.SyncLog | None = None,
                 nudge=None, restart=None, allow_restart: bool = False, memory: Memory | None = None,
                 strategy: str = "", auto: bool = False, clock=time.time):
        self.base = Path(sync_dir).expanduser()
        self.log = log or synclog.SyncLog(str(self.base))
        self.nudge, self.restart = nudge, restart
        self.allow_restart = allow_restart and restart is not None
        self.memory = memory or Memory()
        self.auto = auto
        self.clock = clock
        self.started = clock()
        self.ended = 0.0
        self.finished = False
        self.cancelled = False
        self.warning = ""
        self.events: list[tuple[float, str]] = []
        self.jobs: list[Job] = []
        self._lock = _Lock()
        if not self._lock.acquire():
            raise Busy("Another repair is already running.")
        seen = set()
        for rel in rel_paths:
            if rel in seen:
                continue
            seen.add(rel)
            job = Job(rel)
            job.sig = signature(str(self.base), rel)
            job.strategy = strategy or self.memory.strategy_for(rel, job.sig)
            full = self.base / rel
            if not _inside(self.base, rel):
                self._end(job, SKIPPED, "Not a file inside the Yandex Disk folder")
            elif full.is_symlink():
                self._end(job, SKIPPED, "A link; links are left alone")
            elif full.is_dir():
                self._end(job, SKIPPED, "A folder; only files can be repaired")
            elif not full.exists():
                self._end(job, SKIPPED, "Not on this computer any more")
            elif not os.access(full, os.R_OK) or not os.access(full.parent, os.W_OK):
                self._end(job, SKIPPED, "No permission to move this file")
            else:
                job.size = full.stat().st_size
            self.jobs.append(job)
        try:
            self.session = new_session(str(self.base))
        except OSError:
            self._lock.release()
            raise
        if not _same_fs(self.session.files_root, self.base):
            # moving out would mean copying to another disk; renaming inside the folder never does
            for j in self.jobs:
                j.strategy = FRESH
        self.log.watch([j.rel for j in self.jobs])
        self._moved_out = False
        self.t_mark = 0.0
        self.t_park = 0.0
        self._drop_ready = 0.0
        self._drop_quiet_since = 0.0
        self._drop_nudged = False
        self._restarted_at = 0.0
        if all(j.done for j in self.jobs):
            self._finish()

    # ------------------------------------------------------------- reporting
    def _event(self, text: str) -> None:
        self.events.append((self.clock(), text))

    def _end(self, job: Job, result: str, note: str = "") -> None:
        job.state, job.result, job.note, job.since = DONE, result, note, self.clock()

    def _set(self, job: Job, state: str) -> None:
        now = self.clock()
        job.state, job.since, job.nudged, job.quiet_since = state, now, False, 0.0
        job.fail_seen = job.ok_seen = 0.0
        # cli.log stamps whole seconds. A move made right at the start of a second can use
        # that second as its mark; any other has to wait for the next one.
        job.mark = float(int(now)) if (now % 1.0) <= self.ALIGN + 0.05 else float(int(now) + 1)

    def _aligned(self, now: float) -> bool:
        return (now % 1.0) <= self.ALIGN

    @property
    def phase(self) -> str:
        states = {j.state for j in self.jobs}
        if self.finished:
            return "Finished"
        if QUEUED in states:
            return "Moving the files out"
        if PARKED in states:
            return "Waiting for the server to drop the old copies"
        if RENAMED in states or SETTLING in states:
            return "Uploading under temporary names"
        return "Waiting for the uploads to be accepted"

    def by_result(self, *results) -> list[str]:
        return [j.rel for j in self.jobs if j.done and j.result in results]

    @property
    def fixed(self) -> list[str]:
        return self.by_result(FIXED)

    @property
    def unconfirmed(self) -> list[str]:
        return self.by_result(UNCONFIRMED)

    @property
    def failed(self) -> list[str]:
        return self.by_result(REFUSED, STILL, TIMEOUT)

    @property
    def skipped(self) -> list[str]:
        return self.by_result(SKIPPED, KEPT, CANCELLED)

    @property
    def elapsed(self) -> float:
        return (self.ended or self.clock()) - self.started

    @property
    def progress(self) -> tuple[int, int]:
        return sum(1 for j in self.jobs if j.done), len(self.jobs)

    def summary(self) -> str:
        parts = []
        if self.fixed:
            parts.append(f"{len(self.fixed)} uploaded again")
        if self.unconfirmed:
            parts.append(f"{len(self.unconfirmed)} back in place, not confirmed yet")
        if self.failed:
            parts.append(f"{len(self.failed)} still refused")
        kept = self.by_result(KEPT)
        if kept:
            parts.append(f"{len(kept)} replaced by a newer file")
        skipped = self.by_result(SKIPPED)
        if skipped:
            parts.append(f"{len(skipped)} skipped")
        if self.cancelled:
            parts.append("cancelled, everything put back")
        return ", ".join(parts) or "Nothing to do"

    # ------------------------------------------------------------ file moves
    def _move_out(self) -> None:
        now = self.clock()
        self.t_park, self.t_mark = now, float(int(now))
        for job in self.jobs:
            if job.done:
                continue
            job.tried.append(job.strategy)
            try:
                if job.strategy == FRESH:
                    self._rename_fresh(job)
                else:
                    self.session.mark(job.rel, "parking")
                    _move(self.base / job.rel, self.session.files_root / job.rel)
                    self.session.mark(job.rel, "parked")
                    self._set(job, PARKED)
            except OSError as e:
                self.session.mark(job.rel, "back")
                self._end(job, SKIPPED, f"Could not move it: {e.strerror or e}")
        n_out = sum(1 for j in self.jobs if j.state == PARKED)
        n_tmp = sum(1 for j in self.jobs if j.state == RENAMED)
        if n_out:
            self._event(f"Moved {n_out} file{'s' if n_out != 1 else ''} out of the folder")
        if n_tmp:
            self._event(f"Gave {n_tmp} file{'s' if n_tmp != 1 else ''} a temporary name")
        self._moved_out = True

    def _rename_fresh(self, job: Job) -> None:
        job.temp = temp_name(self.base, job.rel)
        self.session.mark(job.rel, "fresh", job.temp)
        os.rename(self.base / job.rel, self.base / job.temp)
        self.log.watch([job.temp])
        self._set(job, RENAMED)

    def _back(self, job: Job) -> str:
        """Bring the job's file back under its own name; returns put_back's outcome."""
        try:
            outcome, detail = put_back(self.session, job.rel)
        except OSError as e:
            self._event(f"Could not move {job.rel} back: {e.strerror or e}. It stays safe in {self.session.root}")
            return "error"
        if outcome == "kept":
            self._event(f"A newer {Path(job.rel).name} appeared meanwhile; the older copy is kept in {detail}")
            self._end(job, KEPT, f"A newer file took its place; the older copy is in {detail}")
        return outcome

    # ------------------------------------------------------------------ tick
    def tick(self, status=None) -> bool:
        if self.finished:
            return False
        now = self.clock()
        self.log.poll()
        state = getattr(status, "state", "") if status is not None else ""
        if state in ("stopped", "missing") and now - self._restarted_at > 60 and now - self.started > 3:
            self._rollback("Sync stopped during the repair. Every file is back in its place.")
            return False

        if not self._moved_out:
            if not self._aligned(now):
                return True                      # wait for the start of a second
            self._move_out()
            now = self.clock()

        parked = [j for j in self.jobs if j.state == PARKED]
        if parked:
            self._tick_drop(parked, now)
        for job in self.jobs:
            if job.state == RETURNED:
                self._tick_returned(job, now)
            elif job.state == RENAMED:
                self._tick_renamed(job, now)
            elif job.state == SETTLING:
                self._tick_settling(job, now)
        if all(j.done for j in self.jobs):
            self._finish()
            return False
        return True

    def _tick_drop(self, parked: list[Job], now: float) -> None:
        total = now - self.t_park
        working = self.log.working()
        if working:                                   # a long upload of something else is not silence
            self._drop_quiet_since = 0.0
        elif not self._drop_quiet_since:
            self._drop_quiet_since = now
        waited = now - self._drop_quiet_since if self._drop_quiet_since else 0.0
        ready = not working and (self.log.pass_since(self.t_mark)
                                 or all(self.log.mentioned_since(j.rel, self.t_park) for j in parked))
        if ready and not self._drop_ready:
            self._drop_ready = now
        if not ready:
            self._drop_ready = 0.0
        if ((self._drop_ready and now - self._drop_ready >= self.SETTLE) or waited >= self.DROP_CAP
                or total >= self.PARK_MAX):
            if not self._aligned(now):
                return
            if not self._drop_ready:
                self._event("The daemon showed no finished sync pass; moving the files back anyway")
            else:
                self._event(f"The daemon finished a pass without the files ({int(total)} s)")
            for job in parked:
                outcome = self._back(job)
                if outcome in ("back", "same"):
                    self._set(job, RETURNED)
                elif outcome == "gone":
                    self._end(job, SKIPPED, "The parked copy disappeared")
                elif outcome == "error":
                    self._end(job, TIMEOUT, f"Could not move it back; it is safe in {self.session.root}")
            n = sum(1 for j in parked if j.state == RETURNED)
            if n:
                self._event(f"Moved {n} file{'s' if n != 1 else ''} back; waiting for the uploads")
            return
        if not working and not self._drop_ready:
            if waited >= self.NUDGE_AFTER and not self._drop_nudged and self.nudge:
                self._drop_nudged = True
                self._event("No reaction from the daemon; asking it to look at the folder")
                self.nudge()
            elif waited >= self.RESTART_AFTER and self.allow_restart and not self._restarted_at:
                self._restarted_at = now
                self._event("Still no reaction; restarting the daemon")
                self.restart()

    def _quiet(self, job: Job, now: float) -> float:
        """Seconds the daemon has been neither working nor saying anything about this job."""
        if self.log.working():
            job.quiet_since = 0.0
            return 0.0
        if not job.quiet_since:
            job.quiet_since = now
        return now - job.quiet_since

    def _refused(self, job: Job, t, now: float) -> bool:
        """Has the daemon given up on this upload? One refused request is not enough: it tries
        three times, and a hiccup on the server may pass on the second."""
        edge = job.since - 0.2
        if t.giveup_last >= edge:
            return True
        if t.fail_last >= edge:
            if not job.fail_seen:
                job.fail_seen = now
            return now - job.fail_seen >= self.FAIL_GRACE
        return False

    def _maybe_nudge(self, job: Job, now: float) -> None:
        if (not job.nudged and self.nudge and now - job.since >= self.NUDGE_AFTER
                and not self.log.working() and not self.log.pass_since(job.mark)):
            job.nudged = True
            self._event(f"No reaction for {Path(job.rel).name}; asking the daemon to look at the folder")
            self.nudge()

    def _tick_returned(self, job: Job, now: float) -> None:
        t = self.log.track(job.rel)
        edge = job.since - 0.2
        if t.ok_last >= edge:
            self._event(f"{job.rel}: the server accepted the upload")
            self._end(job, FIXED)
            return
        if self._refused(job, t, now):
            if FRESH not in job.tried and (t.last_fail_delta or not t.http):
                self._event(f"{job.rel}: refused again as a delta; trying a fresh name")
                job.tried.append(FRESH)
                try:
                    self._rename_fresh(job)
                except OSError as e:
                    self.session.mark(job.rel, "back")
                    self._end(job, STILL, f"Refused again, and renaming failed: {e.strerror or e}")
                return
            if t.last_fail_delta:
                self._end(job, STILL, "Refused again as a delta")
            else:
                self._event(f"{job.rel}: refused as a full upload (HTTP {t.http or '?'})")
                self._end(job, REFUSED, explain(t.http, False))
            return
        if t.fail_last >= edge:
            return                                    # the daemon is still retrying; wait for its verdict
        quiet = self._quiet(job, now)
        if self.log.pass_since(job.mark) and quiet >= self.INFER_AFTER:
            self._event(f"{job.rel}: back in place; the daemon finished a pass and reported nothing about it")
            self._end(job, UNCONFIRMED)
            return
        self._maybe_nudge(job, now)
        if quiet >= self.UPLOAD_CAP:
            self._end(job, TIMEOUT, "Back in place, but the daemon did not pick it up in time")

    def _tick_renamed(self, job: Job, now: float) -> None:
        t = self.log.track(job.temp)
        edge = job.since - 0.2
        ok = t.ok_last >= edge
        bad = not ok and self._refused(job, t, now)
        retrying = not ok and not bad and t.fail_last >= edge
        quiet = self._quiet(job, now)
        inferred = (not ok and not bad and not retrying and self.log.pass_since(job.mark)
                    and quiet >= self.INFER_AFTER)
        timed_out = not ok and not bad and not retrying and not inferred and quiet >= self.UPLOAD_CAP
        if not (ok or bad or inferred or timed_out):
            if not retrying:
                self._maybe_nudge(job, now)
            return
        if ok:
            job.ok_seen = job.ok_seen or now
            if (quiet < self.SETTLE or not self._aligned(now)) and now - job.ok_seen < self.RENAME_WAIT:
                return                                # rename back once the daemon's pass is over
        outcome = self._back(job)
        self.log.unwatch([job.temp])
        if job.done:                                  # a newer file took its place
            return
        if outcome == "error":
            self._end(job, TIMEOUT, f"Uploaded as {Path(job.temp).name}, but it could not be renamed back")
            return
        if ok:
            self._event(f"{job.rel}: accepted under the temporary name; renamed back")
            self._set(job, SETTLING)
        elif bad:
            self._event(f"{job.rel}: refused even under a new name (HTTP {t.http or '?'})")
            self._end(job, REFUSED, explain(t.http, t.last_fail_delta))
        elif inferred:
            self._end(job, UNCONFIRMED)
        else:
            self._end(job, TIMEOUT, "The daemon did not pick up the renamed file in time")

    def _tick_settling(self, job: Job, now: float) -> None:
        t = self.log.track(job.rel)
        edge = job.since - 0.2
        if self._refused(job, t, now):
            self._end(job, STILL, "Uploaded under a new name, but refused again after the rename back")
            return
        if t.fail_last >= edge:
            return
        if (t.ok_last >= edge or t.other_ok_last >= edge
                or (self.log.pass_since(job.mark) and not self.log.working())
                or now - job.since >= self.SETTLE_CAP):
            self._end(job, FIXED)

    # ---------------------------------------------------------------- ending
    def _rollback(self, warning: str) -> None:
        for job in self.jobs:
            if job.state in (PARKED, RENAMED):
                outcome = self._back(job)
                if not job.done:
                    self._end(job, CANCELLED if outcome != "error" else TIMEOUT)
            elif not job.done:
                self._end(job, CANCELLED)
        self.warning = warning
        self._event(warning)
        self._finish()

    def cancel(self) -> None:
        if not self.finished:
            self.cancelled = True
            self._rollback("Cancelled. Every file is back under its own name.")

    def _finish(self) -> None:
        if self.finished:
            return
        self.finished = True
        self.ended = self.clock()
        self.log.unwatch([j.rel for j in self.jobs] + [j.temp for j in self.jobs if j.temp])
        self.session.close()
        now = time.time()
        for job in self.jobs:
            if job.result in (FIXED, UNCONFIRMED, REFUSED, STILL, TIMEOUT):
                self.memory.record(job.rel, job.sig, job.result, job.tried, now)
        self.memory.save()
        if any(j.result != SKIPPED for j in self.jobs) or not self.jobs:
            save_history({"time": time.time(), "seconds": int(self.elapsed), "auto": self.auto,
                          "fixed": self.fixed, "unconfirmed": self.unconfirmed, "failed": self.failed,
                          "skipped": self.skipped, "cancelled": self.cancelled,
                          "details": {j.rel: {"result": j.result, "note": j.text, "tried": j.tried}
                                      for j in self.jobs}})
        self._lock.release()
        self._event(f"Finished in {int(self.elapsed)} s: {self.summary()}")

    def close(self) -> None:
        """For callers that drop the engine early (tests, a quitting app)."""
        if not self.finished:
            self._rollback("Interrupted. Every file is back under its own name.")
