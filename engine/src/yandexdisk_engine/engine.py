"""Looks at both sides, plans, and carries the plan out with a check before every step."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import platform
import shutil
import stat
import sys
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import api, plan, store
from .store import Entry

PRIVATE = ".yandexdisk-engine"            # inside the synced folder: marker, unfinished downloads, old copies
WIN_BAD = set('<>:"|?*\\')


class Refused(Exception):
    """The engine will not start on these folders."""


class Hold(Exception):
    """Something looks wrong enough to stop before touching anything."""


class Changed(Exception):
    """The file is not what it was when the plan was made. The next pass deals with it."""


# ------------------------------------------------------------------ the folders
def daemon_config() -> dict[str, str]:
    """The settings of Yandex's own daemon. The app says where they are when it is not the usual place."""
    cfg = Path(os.environ.get("YANDEXDISK_DAEMON_CONFIG") or store.Config.load().daemon_config or
               Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "yandex-disk" / "config.cfg")
    return _read_daemon_config(cfg)


def _read_daemon_config(cfg: Path) -> dict[str, str]:
    out = {}
    try:
        for ln in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            key, eq, value = ln.partition("=")
            if eq and not key.strip().startswith("#"):
                out[key.strip()] = value.strip().strip('"')
    except OSError:
        pass
    return out


def daemon_dir() -> Path | None:
    """The folder of Yandex's own daemon, if it is set up on this computer."""
    d = daemon_config().get("dir")
    return Path(d).expanduser().resolve() if d else None


def daemon_excludes(remote: str = "/") -> list[str]:
    """The folders that Yandex's daemon leaves out, as paths inside `remote`."""
    dirs = [store.clean_rel(d) for d in daemon_config().get("exclude-dirs", "").split(",")]
    head = store.clean_rel(remote)
    if head:
        dirs = [d[len(head) + 1:] for d in dirs if d.startswith(head + "/")]
    return sorted({d for d in dirs if d and d != PRIVATE})


def daemon_running(d: Path | None = None) -> bool:
    """Is Yandex's daemon at work on its folder? Asks the system, not the daemon, so it costs nothing."""
    d = d or daemon_dir()
    if not d or not sys.platform.startswith("linux"):
        return False
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            if p.stat().st_uid != os.getuid():
                continue
            args = (p / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if not any(os.path.basename(a) == b"yandex-disk" for a in args[:2]):
            continue
        given = [a[6:] for a in args if a.startswith(b"--dir=")]
        given += [args[i + 1] for i, a in enumerate(args[:-1]) if a == b"-d" or a == b"--dir"]
        if any(a in (b"status", b"sync", b"stop", b"token", b"setup", b"publish", b"unpublish") for a in args[1:]):
            continue                              # a short command, not the daemon
        if not given:                             # an account of its own has a settings file of its own
            conf = [a.split(b"=", 1)[1] for a in args if a.startswith(b"--config=")]
            conf += [args[i + 1] for i, a in enumerate(args[:-1]) if a in (b"-c", b"--config")]
            theirs = _read_daemon_config(Path(os.fsdecode(conf[0])).expanduser()).get("dir") if conf else ""
            given = [os.fsencode(theirs)] if theirs else []
        if not given or Path(os.fsdecode(given[0])).expanduser().resolve() == d:
            return True
    return False


def shared_with_daemon(base: Path) -> bool:
    d = daemon_dir()
    return bool(d) and (base == d or d in base.parents)


def clean_remote(remote: str) -> str:
    remote = remote.strip().removeprefix("disk:")
    parts = [p for p in remote.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise Refused("The folder on Yandex Disk cannot contain . or ..")
    return "/" + "/".join(parts)


def check_pair(local: str, remote: str) -> tuple[Path, str]:
    if not local.strip():
        raise Refused("Choose a folder on this computer.")
    if not remote.strip():
        raise Refused("Choose a folder on Yandex Disk, or / for the whole disk.")
    base = Path(local).expanduser().resolve()
    remote = clean_remote(remote)
    if base == Path(base.anchor) or base == Path.home().resolve() or base in Path.home().resolve().parents:
        raise Refused(f"{base} is too broad. Choose a folder of its own.")
    if base.exists() and not base.is_dir():
        raise Refused(f"{base} is a file.")
    d = daemon_dir()
    if d and base in d.parents:
        raise Refused(f"{d}, the folder of Yandex's own daemon, is inside {base}. Choose another folder.")
    if d and shared_with_daemon(base):
        there = "/" + store.clean_rel(base.relative_to(d).as_posix())
        if remote != there:
            raise Refused(f"{base} is the copy of {there} on Yandex Disk that Yandex's own daemon made. It can only "
                          f"go together with {there}.")
        if daemon_running(d):
            raise Refused(f"Yandex's own daemon is running and syncs {d}. Two engines on the same files would work "
                          "against each other. Turn the daemon off first (Keep off), then take its folder over.")
    for own in (store.config_dir().resolve(), store.state_dir().resolve()):
        if base == own or base in own.parents or own in base.parents:
            raise Refused(f"{base} overlaps with the engine's own files.")
    return base, remote


def setup(local: str, remote: str, client: api.Client) -> store.Config:
    base, remote = check_pair(local, remote)
    cfg = store.Config.load()
    lock = store.Lock()
    if not lock.acquire():
        raise Refused("The engine is running. Stop it before changing its folders.")
    try:
        client.mkdirs(remote)
        base.mkdir(parents=True, exist_ok=True)
        if (cfg.local, cfg.remote) != (str(base), remote):
            forget()
            take_excludes(cfg, remote)
        cfg.local, cfg.remote = str(base), remote
        cfg.daemon_config = os.environ.get("YANDEXDISK_DAEMON_CONFIG") or cfg.daemon_config
        cfg.save()
        ix = store.Index(store.state_dir() / "index.db")
        mark = ix.get("pair") or uuid.uuid4().hex
        ix.put("pair", mark)
        ix.close()
        (base / PRIVATE).mkdir(exist_ok=True)
        (base / PRIVATE / "id").write_text(mark, encoding="utf-8")
    finally:
        lock.release()
    return cfg


def take_excludes(cfg: store.Config, remote: str) -> list[str]:
    """Add the folders that Yandex's daemon leaves out. Returns the new ones."""
    theirs = daemon_excludes(remote)
    new = [d for d in theirs if d not in cfg.exclude]
    cfg.put("exclude", cfg.exclude + new)
    cfg.ignore = [n for n in cfg.ignore if n not in theirs]      # typed there because paths were not possible
    return new


def forget() -> None:
    """Start over: the next sync compares both sides afresh and deletes nothing."""
    ix = store.Index(store.state_dir() / "index.db")
    mark = ix.get("pair")
    ix.reset()
    if mark:
        ix.put("pair", mark)
    ix.close()
    store.confirm_file().unlink(missing_ok=True)


def _sig(st: os.stat_result) -> str:
    if sys.platform == "win32":                   # change time is creation time there, and the file number
        return f"{st.st_size}:{st.st_mtime_ns}"   # depends on how one asks
    return f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_ino}"


class _Reader:
    """A file on its way out: reports progress, gives up when the engine stops, and keeps the md5
    of the bytes that really went out, in case somebody edits the file during the upload."""

    def __init__(self, fh, size, on_bytes, stop):
        self.fh, self.size, self.on_bytes, self.stop = fh, size, on_bytes, stop
        self.seek(0)

    def seek(self, pos):
        self.fh.seek(0)
        self.left, self.hash = self.size, hashlib.md5(usedforsecurity=False)

    def sent(self) -> int:
        return self.size - self.left

    def md5(self) -> str:
        return self.hash.hexdigest()

    def read(self, n=-1):
        if self.stop():
            raise api.Offline("Stopped")
        if not self.left:
            return b""
        data = self.fh.read(min(self.left, 256 * 1024))
        if not data:
            raise Changed("The file got shorter during the upload")
        self.left -= len(data)
        self.hash.update(data)
        self.on_bytes(len(data))
        return data


@dataclass
class _Look:
    """The last listing of Yandex Disk."""
    rev: str                          # the disk's revision when the listing began; "" when it tells none
    at: float
    due: float                        # after changes of our own: list again at this time
    tree: dict
    bad: dict
    hidden: set
    own: bool = False                 # we changed something since; the revision cannot tell who did what


class Engine:
    def __init__(self, cfg: store.Config | None = None, client: api.Client | None = None):
        self.cfg = cfg or store.Config.load()
        self.base, self.remote = check_pair(self.cfg.local, self.cfg.remote)
        self._stop = threading.Event()
        self.client = client or api.Client(proxy=self.cfg.proxy)
        self.newest = shared_with_daemon(self.base)
        self._seen_remote: _Look | None = None
        self.client.stop = self._stop.is_set
        self.index = store.Index(store.state_dir() / "index.db")
        self.private = self.base / PRIVATE
        self._lock = threading.Lock()
        self.status = {"state": "starting", "message": "", "pid": os.getpid(), "local": str(self.base),
                       "remote": self.remote, "active": [], "problems": [], "held": [], "files": 0,
                       "bytes": 0, "last_sync": 0, "started": time.time()}
        self._written = 0.0
        self._active: dict[str, dict] = {}
        self._problems: dict[str, str] = {}
        self._deferred = False
        self._scanned = 0                         # fingerprint of what the last pass compared

    # -------------------------------------------------------------- reporting
    def report(self, force: bool = True, **kw) -> None:
        with self._lock:
            self.status.update(kw)
            now = time.time()
            if not force and now - self._written < 0.5:
                return
            self._written = now
            self.status["updated"] = now
            self.status["active"] = [dict(a) for a in self._active.values()]
            self.status["problems"] = [{"path": p, "text": t} for p, t in sorted(self._problems.items())][:500]
            try:
                store.write_status(self.status)
            except OSError:
                pass

    def stop(self) -> None:
        self._stop.set()

    # ----------------------------------------------------------------- local
    def ignored(self, name: str) -> bool:
        return name == PRIVATE or name == ".sync" or any(fnmatch.fnmatchcase(name, p) for p in self.cfg.ignore)

    def left_out(self, rel: str) -> bool:
        return rel in self._excluded

    @property
    def _excluded(self) -> frozenset:
        if getattr(self, "_ex_from", None) is not self.cfg.exclude:
            self._ex_from, self._ex_set = self.cfg.exclude, frozenset(self.cfg.exclude)
        return self._ex_set

    def walk(self):
        """(relative path, stat, is folder) for everything here; errors go to self._unread."""
        self._unread: dict[str, str] = {}
        self._hidden: set[str] = set()
        stack = [""]
        while stack:
            rel = stack.pop()
            try:
                with os.scandir(self.base / rel) as it:
                    entries = list(it)
            except OSError as e:
                if not rel:
                    raise Hold(f"{self.base} cannot be read: {e.strerror or e}") from e
                self._unread[rel] = f"Cannot open the folder: {e.strerror or e}"
                continue
            for e in entries:
                p = f"{rel}/{e.name}" if rel else e.name
                if self.ignored(e.name) or self.left_out(p):
                    if self.left_out(p) or (e.name != PRIVATE and e.is_dir(follow_symlinks=False)):
                        self._hidden.add(p.encode("utf-8", "replace").decode())
                    continue
                try:
                    p.encode("utf-8")
                except UnicodeEncodeError:
                    p = p.encode("utf-8", "replace").decode()
                    self._unread[p] = "The name is not valid UTF-8"
                    continue
                try:
                    # Windows answers a listing from the folder, where size and time can lag behind the file
                    st = os.stat(e.path, follow_symlinks=False) if sys.platform == "win32" \
                        else e.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError as err:
                    self._unread[p] = f"Cannot look at it: {err.strerror or err}"
                    continue
                if stat.S_ISDIR(st.st_mode):
                    yield p, st, True
                    stack.append(p)
                elif stat.S_ISREG(st.st_mode):
                    yield p, st, False
                else:
                    self._unread[p] = "Links and special files are not synced"

    def fingerprint(self) -> int:
        """Changes whenever anything in the folder does. Reads no file contents."""
        return self._print(self.walk())

    @staticmethod
    def _print(items) -> int:
        return hash(frozenset((p, "" if d else _sig(st)) for p, st, d in items))

    def scan_local(self) -> dict[str, Entry]:
        known, seen, out = self.index.hashes(), {}, {}
        items = list(self.walk())
        self._scanned = self._print(items)
        for p, st, is_dir in items:
            if is_dir:
                out[p] = Entry("dir")
                continue
            sig = _sig(st)
            fresh = p in known and known[p][0] == sig
            if not fresh and 0 <= time.time() - st.st_mtime < self.cfg.settle_seconds:
                self._deferred = True             # still being written: look again shortly
                self._wait[p] = "Still being written"
                continue
            md5 = known[p][1] if fresh else self._hash(p, sig)
            if md5:
                seen[p] = (sig, md5)
                out[p] = Entry("file", md5, st.st_size, sig, st.st_mtime)
            if self._stop.is_set():
                raise api.Offline("Stopped")
        self.index.replace_hashes(seen)
        return out

    def _hash(self, rel: str, sig: str) -> str:
        h = hashlib.md5(usedforsecurity=False)
        try:
            with open(self.base / rel, "rb") as fh:
                while block := fh.read(1024 * 1024):
                    if self._stop.is_set():
                        raise api.Offline("Stopped")
                    h.update(block)
                after = _sig(os.fstat(fh.fileno()))
        except OSError as e:
            self._unread[rel] = f"Cannot read it: {e.strerror or e}"
            return ""
        if after != sig:
            self._wait[rel] = "Changed while it was being read"
            self._deferred = True
            return ""
        return h.hexdigest()

    # ---------------------------------------------------------------- remote
    def full(self, rel: str) -> str:
        return f"{self.remote.rstrip('/')}/{rel}"

    def _bad_name(self, name: str) -> str:
        if name in ("", ".", "..") or "/" in name or "\0" in name:
            return "This name cannot exist on this computer"
        if len(name.encode("utf-8")) > 255:
            return "The name is longer than this computer allows"
        if sys.platform == "win32" and (set(name) & WIN_BAD or name[-1] in " ."):
            return "Windows does not allow this name"
        return ""

    def look_remote(self, full: bool = False) -> tuple[dict[str, Entry], dict[str, str], set[str]]:
        """What is on Yandex Disk. The disk has a number that grows with every change: while it stays the
        same, the last look still holds and the listing, one request per folder, is not repeated. After
        changes of our own the number says nothing about others, so the disk is listed again a little later."""
        if not full and self._holds():
            seen = self._seen_remote
            return dict(seen.tree), dict(seen.bad), set(seen.hidden)
        self._seen_remote = None
        t0 = time.time()
        rev = self._revision(facts=True)
        out, bad, hidden = self.scan_remote()
        now = time.time()
        if all("checksum" not in t for t in bad.values()):
            due = now + max(self.cfg.remote_seconds, 10 * (now - t0))     # a big disk is listed less often
            self._seen_remote = _Look(rev, now, due, dict(out), dict(bad), set(hidden))
        return out, bad, hidden

    def _revision(self, facts: bool = False) -> str:
        try:
            if facts:
                d = self.client.disk()
                self.report(force=False, disk={k: d.get(k) for k in ("total_space", "used_space", "trash_size",
                                                                     "max_file_size")})
                return str(d.get("revision") or "")
            return self.client.revision()
        except (api.LoginNeeded, api.Offline):
            raise
        except api.ApiError:
            return ""

    def _holds(self) -> bool:
        """Is the last look still good? Every step checks its own file again before it changes anything."""
        seen, now = self._seen_remote, time.time()
        if not seen or not seen.rev or now - seen.at >= self.cfg.full_seconds:
            return False
        if seen.own:
            return now < seen.due
        return self._revision() == seen.rev

    def quiet(self) -> bool:
        """Nothing new on Yandex Disk since the last look. One small request."""
        try:
            return self._holds()
        except api.ApiError:
            return False

    def _note_done(self, a) -> None:
        """Carry our own change over into the last look, so that it is not listed again because of it."""
        seen = self._seen_remote
        if not seen:
            return
        tree = seen.tree
        with self._lock:
            seen.own = seen.own or a.do in (plan.MKDIR_REMOTE, plan.UPLOAD, plan.REPLACE, plan.MOVE_REMOTE,
                                            plan.DELETE_REMOTE, plan.RMDIR_REMOTE)
            if a.do == plan.MKDIR_REMOTE:
                tree[a.path] = Entry("dir")
            elif a.do in (plan.UPLOAD, plan.REPLACE):
                tree[a.path] = Entry("file", self._sent.pop(a.path), a.local.size)
            elif a.do == plan.MOVE_REMOTE:
                tree.pop(a.src, None)
                tree[a.path] = Entry("file", a.local.md5, a.local.size)
            elif a.do in (plan.DELETE_REMOTE, plan.RMDIR_REMOTE):
                tree.pop(a.path, None)

    def scan_remote(self) -> tuple[dict[str, Entry], dict[str, str], set[str]]:
        out: dict[str, Entry] = {}
        bad: dict[str, str] = {}
        hidden: set[str] = set()

        def one(rel: str):
            try:
                return rel, self.client.folder(self.full(rel) if rel else self.remote)
            except api.NotFound:
                if not rel:
                    raise Hold(f"The folder {self.remote} is not on Yandex Disk any more. Nothing was changed "
                               "here. To sync it again, set the folders up once more or run "
                               "yandexdisk-engine reset.") from None
                raise api.Unstable("A folder disappeared while Yandex Disk was being listed") from None

        with ThreadPoolExecutor(max_workers=max(8, self.cfg.transfers)) as pool:
            level, folders = [""], 0
            while level:
                nxt = []
                folders += len(level)
                self.report(force=False, message=f"Looking at Yandex Disk, {folders} folders")
                for rel, items in pool.map(one, level):
                    for it in items:
                        name = it.get("name", "")
                        p = f"{rel}/{name}" if rel else name
                        if self.ignored(name) or self.left_out(p):
                            if self.left_out(p) or it.get("type") == "dir" and name != PRIVATE:
                                hidden.add(p)
                            continue
                        why = self._bad_name(name)
                        if why:
                            bad[p] = why
                        elif it.get("type") == "dir":
                            out[p] = Entry("dir")
                            nxt.append(p)
                        elif it.get("md5"):
                            out[p] = Entry("file", it["md5"], int(it.get("size") or 0),
                                           mtime=api.when(it.get("modified", "")))
                        else:
                            bad[p] = "Yandex Disk gives no checksum for this file yet"
                if self._stop.is_set():
                    raise api.Offline("Stopped")
                level = nxt
        return out, bad, hidden

    # ------------------------------------------------------------------ pass
    def _check_daemon(self) -> None:
        if shared_with_daemon(self.base) and daemon_running():
            raise Hold("Yandex's own daemon was started and works on the same folder. Nothing is synced here until "
                       "it is stopped: turn it off, or give this engine another folder.")

    def _check_room(self, acts: list) -> None:
        need = sum(a.remote.size for a in acts if a.do in (plan.DOWNLOAD, plan.CONFLICT, plan.REPLACE))
        free = shutil.disk_usage(self.base).free
        if need and need + 500_000_000 > free:
            raise Hold(f"{need / 1e9:.1f} GB have to be downloaded, but only {free / 1e9:.1f} GB are free on this "
                       "drive. Nothing was downloaded. Leave some folders out or make room.")

    def _check_marker(self) -> None:
        mark = self.index.get("pair")
        try:
            here = (self.private / "id").read_text(encoding="utf-8").strip()
        except OSError:
            here = ""
        if not mark or here != mark:
            raise Hold(f"{self.base} is not the folder that was set up: its marker is missing. If it is on a "
                       "drive that is not mounted, mount it. Otherwise set the folders up again.")

    def preview(self) -> dict:
        """What the next sync would do. Changes nothing on either side."""
        self._check_marker()
        self._deferred, self._wait = False, {}
        pl, _, _ = self._compare(True)
        out: dict = {"same": sum(1 for _, e in pl.same if e.kind == "file"), "actions": []}
        for a in pl.actions:
            e = a.local if a.do in (plan.UPLOAD, plan.REPLACE) else a.remote
            out["actions"].append({"do": a.do, "path": a.path, "size": e.size if e else 0, "from": a.src})
        out["problems"] = dict(sorted(self._problems.items()))
        return out

    def sync_pass(self, full: bool = False) -> int:
        """One look at both sides and everything that follows from it. Returns the number of
        things done; raises Hold or ApiError when the pass had to be given up."""
        self._deferred = False
        self._wait: dict[str, str] = {}
        self._failed: dict[str, str] = {}
        self._sent: dict[str, str] = {}
        self._check_marker()
        self._check_daemon()
        shutil.rmtree(self.private / "tmp", ignore_errors=True)
        (self.private / "tmp").mkdir(parents=True, exist_ok=True)
        self.report(state="checking", message="Comparing both sides")
        pl, base, local = self._compare(full)
        same = [(p, e) for p, e in pl.same if base.get(p) != Entry(e.kind, e.md5, e.size)]
        if same:
            self.index.set_many(same)
        if pl.forget:
            self.index.drop(*pl.forget)

        acts, held = self._guard(pl, base)
        files = [e for e in local.values() if e.kind == "file"]
        self.report(files=len(files), bytes=sum(e.size for e in files), held=held)
        self._check_room(acts)
        done = self._run(acts) if acts else 0
        self._problems.update(self._failed)
        if acts and (self._failed or self._deferred or self._stop.is_set()):
            self._seen_remote = None
        return done

    def _compare(self, full: bool) -> tuple[plan.Plan, dict, dict]:
        local = self.scan_local()
        unread, hidden = dict(self._unread), set(self._hidden)
        remote, bad, hidden_there = self.look_remote(full)
        base = self.index.base()
        folded: dict[str, str] = {}
        if sys.platform in ("win32", "darwin"):   # names that differ only in case share one file there
            for p in sorted(remote):
                k = unicodedata.normalize("NFC", p).casefold()
                if k in folded:
                    bad[p] = f"Differs from {folded[k]} only in upper and lower case"
                folded.setdefault(k, p)
        pl = plan.make(local, remote, base, set(unread) | set(bad) | set(self._wait), hidden | hidden_there,
                       self.newest)
        problems = {**unread, **bad, **{p: "A file on one side and a folder on the other" for p in pl.clashes}}
        self._problems = {p: t for p, t in problems.items() if "special files" not in t}
        return pl, base, local

    def _guard(self, pl: plan.Plan, base: dict) -> tuple[list, list]:
        """Many deletions at once are more often an accident than a wish: ask first."""
        dels = pl.deletes()
        known = sum(1 for e in base.values() if e.kind == "file")
        if len(dels) <= max(self.cfg.max_deletes, self.cfg.max_delete_share * known):
            store.confirm_file().unlink(missing_ok=True)
            return pl.actions, []
        want = {f"{a.do}:{a.path}" for a in dels}
        ok = set(store.read_json(store.confirm_file(), []))
        if want <= ok:
            store.confirm_file().unlink(missing_ok=True)
            return pl.actions, []
        off = (plan.DELETE_REMOTE, plan.DELETE_LOCAL, plan.RMDIR_REMOTE, plan.RMDIR_LOCAL)
        return [a for a in pl.actions if a.do not in off], sorted(want)

    def _run(self, acts: list) -> int:
        done = 0
        self.report(state="syncing", message=f"{len(acts)} change{'s' if len(acts) != 1 else ''} to make")
        parallel = {plan.UPLOAD, plan.DOWNLOAD}
        fatal: list[Exception] = []

        def one(a) -> int:
            if self._stop.is_set() or fatal:
                return 0
            try:
                getattr(self, "_" + a.do.replace("-", "_"))(a)
                self._note_done(a)
                return 1
            except Changed:
                self._deferred = True
            except (api.LoginNeeded, api.Offline, api.NoSpace) as e:
                fatal.append(e)
            except api.ApiError as e:
                self._failed[a.path] = str(e)
                store.add_event("failed", a.path, str(e))
            except OSError as e:
                self._failed[a.path] = f"{e.strerror or e}"
                store.add_event("failed", a.path, f"{e.strerror or e}")
            finally:
                with self._lock:
                    self._active.pop(a.path, None)
                self.report(force=False)
            return 0

        i = 0
        with ThreadPoolExecutor(max_workers=max(1, self.cfg.transfers)) as pool:
            while i < len(acts):
                j = i
                while j < len(acts) and acts[j].do in parallel:
                    j += 1
                if j > i:
                    done += sum(pool.map(one, acts[i:j]))
                    i = j
                else:
                    done += one(acts[i])
                    i += 1
        if fatal:
            raise fatal[0]
        return done

    # --------------------------------------------------------- checks and tools
    def _expect_local(self, rel: str, want: Entry | None) -> Path:
        p = self.base / rel
        try:
            sig = _sig(os.stat(p, follow_symlinks=False))
        except FileNotFoundError:
            sig = None
        if sig != (want.sig if want else None):
            raise Changed(rel)
        return p

    def _expect_remote(self, rel: str, want: Entry | None) -> None:
        m = self.client.meta(self.full(rel))
        if (m is None) != (want is None) or (m and (m.get("type") != "file" or m.get("md5") != want.md5)):
            raise Changed(rel)

    def _progress(self, a, size: int):
        item = {"path": a.path, "do": a.do, "size": size, "done": 0}
        with self._lock:
            self._active[a.path] = item

        def on_bytes(n: int):
            item["done"] = min(item["done"] + n, size)
            self.report(force=False)
        return on_bytes

    def _aside(self, rel: str) -> None:
        """Move a local file into the engine's own trash inside the folder (one rename, no copy)."""
        day = self.private / "trash" / time.strftime("%Y-%m-%d")
        dst = day / rel
        n = 1
        while dst.exists():
            n += 1
            dst = day / f"{rel}.{n}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.rename(self.base / rel, dst)

    def _clean_trash(self) -> None:
        limit = time.strftime("%Y-%m-%d", time.localtime(time.time() - self.cfg.trash_days * 86400))
        try:
            for d in (self.private / "trash").iterdir():
                if len(d.name) == 10 and d.name < limit:
                    shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass

    # ---------------------------------------------------------------- actions
    def _mkdir_remote(self, a):
        self.client.mkdir(self.full(a.path))
        self.index.set(a.path, Entry("dir"))

    def _mkdir_local(self, a):
        (self.base / a.path).mkdir(parents=True, exist_ok=True)
        self.index.set(a.path, Entry("dir"))

    def _upload(self, a):
        p = self._expect_local(a.path, a.local)
        self._expect_remote(a.path, a.remote)
        with open(p, "rb") as fh:
            if _sig(os.fstat(fh.fileno())) != a.local.sig:
                raise Changed(a.path)
            reader = _Reader(fh, a.local.size, self._progress(a, a.local.size), self._stop.is_set)
            sent = self.client.upload(reader, a.local.size, self.full(a.path), a.remote is not None)
        self._sent[a.path] = sent
        # what is up there now is what both sides had in common, even if the file moved on meanwhile
        self.index.set(a.path, Entry("file", sent, a.local.size))
        store.add_event("uploaded", a.path)

    def _download(self, a):
        self._expect_local(a.path, a.local)
        tmp = self.private / "tmp" / uuid.uuid4().hex
        on_bytes = self._progress(a, a.remote.size)
        try:
            with open(tmp, "w+b") as fh:
                self.client.download(self.full(a.path), fh, on_bytes)
                fh.flush()
                os.fsync(fh.fileno())
                fh.seek(0)
                h = hashlib.md5(usedforsecurity=False)
                while block := fh.read(1024 * 1024):
                    h.update(block)
            if h.hexdigest() != a.remote.md5:
                raise Changed(a.path)             # replaced on Yandex Disk meanwhile, or cut short
            dst = self._expect_local(a.path, a.local)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if a.local is not None:
                shutil.copymode(dst, tmp)
                self._aside(a.path)
            os.replace(tmp, dst)
            self.index.put_hash(a.path, _sig(os.stat(dst)), a.remote.md5)
        finally:
            tmp.unlink(missing_ok=True)
        self.index.set(a.path, a.remote)
        store.add_event("downloaded", a.path)

    def _replace(self, a):
        """First sync of a folder that was a copy of Yandex Disk already, and the file here is the newer
        one: it is uploaded, after the version from Yandex Disk went into the trash here."""
        day = self.private / "trash" / time.strftime("%Y-%m-%d")
        old = day / f"{a.path}.from-yandex-disk"
        old.parent.mkdir(parents=True, exist_ok=True)
        with open(old, "w+b") as fh:
            self.client.download(self.full(a.path), fh)
            fh.seek(0)
            h = hashlib.md5(usedforsecurity=False)
            while block := fh.read(1024 * 1024):
                h.update(block)
        if h.hexdigest() != a.remote.md5:
            old.unlink(missing_ok=True)
            raise Changed(a.path)
        self._upload(a)

    def _conflict(self, a):
        """Both sides changed: the version from Yandex Disk keeps the name, the one from this
        computer stays next to it under a new name and is uploaded by the next pass."""
        p = self._expect_local(a.path, a.local)
        stem, ext = os.path.splitext(p.name)
        tag = f"conflict {platform.node() or 'here'} {time.strftime('%Y-%m-%d %H%M%S')}"
        copy, n = p.with_name(f"{stem} ({tag}){ext}"), 1
        while copy.exists():
            n += 1
            copy = p.with_name(f"{stem} ({tag} {n}){ext}")
        os.rename(p, copy)
        store.add_event("conflict", a.path, copy.name)
        self._deferred = True
        self._download(plan.Action(plan.DOWNLOAD, a.path, None, a.remote))

    def _move_remote(self, a):
        self._expect_local(a.path, a.local)
        self._expect_remote(a.src, a.remote)
        self._expect_remote(a.path, None)
        self.client.move(self.full(a.src), self.full(a.path))
        self.index.drop(a.src)
        self.index.set(a.path, a.local)
        store.add_event("moved", a.path, f"on Yandex Disk, from {a.src}")

    def _move_local(self, a):
        src = self._expect_local(a.src, a.local)
        dst = self._expect_local(a.path, None)
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)
        self.index.drop(a.src)
        self.index.set(a.path, a.remote)
        store.add_event("moved", a.path, f"here, from {a.src}")

    def _delete_remote(self, a):
        self._expect_local(a.path, None)
        self._expect_remote(a.path, a.remote)
        self.client.delete(self.full(a.path))
        self.index.drop(a.path)
        store.add_event("deleted", a.path, "moved to the trash on Yandex Disk")

    def _delete_local(self, a):
        self._expect_local(a.path, a.local)
        self._expect_remote(a.path, None)
        self._aside(a.path)
        self.index.drop(a.path)
        store.add_event("deleted", a.path, f"moved to {PRIVATE}/trash in the folder")

    def _rmdir_remote(self, a):
        if (self.base / a.path).exists():
            raise Changed(a.path)
        try:
            if any(it.get("type") == "dir" or not self.ignored(it.get("name", ""))
                   for it in self.client.folder(self.full(a.path))):
                raise Changed(a.path)             # only leftovers such as Thumbs.db go along with their folder
            self.client.delete(self.full(a.path))
        except api.NotFound:
            pass
        self.index.drop(a.path)

    def _rmdir_local(self, a):
        try:
            with os.scandir(self.base / a.path) as it:
                rest = [e.name for e in it]
            for name in rest:
                if self.ignored(name) and not (self.base / a.path / name).is_dir():
                    self._aside(f"{a.path}/{name}")
            os.rmdir(self.base / a.path)          # only ever removes an empty folder
        except FileNotFoundError:
            pass
        self.index.drop(a.path)

    # ------------------------------------------------------------------- runs
    def once(self, rounds: int = 6, full: bool = False) -> bool:
        """Sync until nothing is left to do. True when both sides are the same."""
        for n in range(rounds):
            done = self.sync_pass(full and not n)
            if self._stop.is_set():
                break
            if not done and not self._deferred:
                break
            if self._deferred:
                self._stop.wait(self.cfg.settle_seconds + 0.2)
        held = bool(self.status["held"])
        ok = not self._deferred and not self._failed and not held
        if held:
            n = len(self.status["held"])
            self.report(state="held", message=f"{n} files would be deleted. Confirm it first.")
        elif self._problems:
            self.report(state="idle", message=f"{len(self._problems)} items are not synced",
                        last_sync=time.time())
        else:
            self.report(state="idle", message="Both sides are the same" if ok else "Changes are still coming in",
                        last_sync=time.time())
        return ok

    def attempt(self, full: bool = False) -> tuple[bool, str]:
        """once() with every expected failure turned into a state. Returns (ok, kind of trouble)."""
        try:
            return self.once(full=full), "deferred" if self._deferred else "failed" if self._failed else ""
        except Hold as e:
            self.report(state="held", message=str(e), held=[])
            return False, "hold"
        except api.LoginNeeded as e:
            self.report(state="login", message=f"Sign in again: {e}")
            return False, "login"
        except api.Offline as e:
            self.report(state="offline", message=str(e))
            return False, "offline"
        except api.NoSpace as e:
            self.report(state="error", message=f"Yandex Disk is full: {e}")
            return False, "space"
        except api.Unstable as e:
            self.report(state="waiting", message=str(e))
            return False, "deferred"
        except (api.ApiError, OSError) as e:
            self.report(state="error", message=str(e))
            return False, "error"

    def run(self) -> None:
        """Keep both sides the same until told to stop."""
        paused = self.index.get("paused") == "1"
        seen, next_remote, next_local, wait, last_note = None, 0.0, 0.0, 0.0, ""
        store.take()
        store.add_event("started", "", f"{self.base} and {self.remote}")
        while not self._stop.is_set():
            cmds = store.take()
            force = "sync" in cmds
            if "stop" in cmds:
                break
            if "reload" in cmds:                  # new settings; the folders stay what they are
                new = store.Config.load()
                new.local, new.remote = self.cfg.local, self.cfg.remote
                if new.proxy != self.cfg.proxy:
                    self.client = api.Client(self.client.tokens, self._stop.is_set, self.client.pause, new.proxy)
                self.cfg = new
                self._seen_remote = None          # other names may be left out now
                next_remote = 0.0
            if "keep" in cmds:
                self.index.drop(*[h.split(":", 1)[1] for h in self.status["held"]])
                force = True
            if "pause" in cmds or "resume" in cmds:
                paused = "pause" in cmds and "resume" not in cmds
                self.index.put("paused", "1" if paused else "0")
                force = force or not paused
            if paused and not force:
                if self.status["state"] != "paused":
                    self.report(state="paused", message="Paused")
                self._stop.wait(0.5)
                continue
            now = time.time()
            changed = False
            if now >= next_local and seen is not None and not wait:
                try:
                    changed = self.fingerprint() != seen
                except (Hold, OSError):
                    changed = True
                next_local = now + max(self.cfg.local_seconds, 0.2)
            if not (force or changed) and now >= next_remote and not wait and seen is not None \
                    and self.status["state"] == "idle" and not self._deferred and not self._failed and self.quiet():
                next_remote = time.time() + self.cfg.remote_seconds
                self.report(last_sync=time.time())
            if force or changed or now >= next_remote:
                try:
                    seen = self.fingerprint()
                except (Hold, OSError):
                    seen = 0
                ok, trouble = self.attempt(force)
                self._clean_trash()
                if ok:                            # the last pass saw our own downloads, so they are not news;
                    seen = self._scanned          # what was saved since that look is, and must not be taken for seen
                wait = 0.0 if trouble in ("", "deferred") else min(max(wait * 2, 10.0), 300.0)
                note = f"{self.status['state']}: {self.status['message']}"
                if trouble and trouble != "deferred" and note != last_note:
                    store.add_event("trouble", "", self.status["message"])
                last_note = note if trouble else ""
                pause = 2.0 if trouble == "deferred" else wait or self.cfg.remote_seconds
                next_remote = time.time() + pause
            self._stop.wait(0.25)
        self.report(state="stopped", message="")
        store.add_event("stopped")

    def close(self) -> None:
        self.index.close()


def keep_held() -> None:
    """The answer "no" to waiting deletions: the running engine forgets what it knew about those
    files, so the side that still has them counts as new and is copied back."""
    store.send("keep")


def confirm_deletes() -> int:
    held = store.read_json(store.state_dir() / "status.json", {}).get("held", [])
    if held:
        store.confirm_file().write_text(json.dumps(held), encoding="utf-8")
        store.send("sync")
    return len(held)
