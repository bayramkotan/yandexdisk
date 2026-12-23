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
def daemon_dir() -> Path | None:
    """The folder of Yandex's own daemon, if it is set up on this computer."""
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "yandex-disk" / "config.cfg"
    try:
        for ln in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            key, _, value = ln.partition("=")
            if key.strip() == "dir" and value.strip():
                return Path(value.strip().strip('"')).expanduser().resolve()
    except OSError:
        pass
    return None


def clean_remote(remote: str) -> str:
    remote = remote.strip().removeprefix("disk:")
    parts = [p for p in remote.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise Refused("The folder on Yandex Disk cannot contain . or ..")
    return "/" + "/".join(parts)


def check_pair(local: str, remote: str) -> tuple[Path, str]:
    if not local.strip():
        raise Refused("Choose a folder on this computer.")
    base = Path(local).expanduser().resolve()
    remote = clean_remote(remote)
    if remote == "/":
        raise Refused("This version syncs one folder of Yandex Disk, not the whole disk. Choose a folder.")
    if base == Path(base.anchor) or base == Path.home().resolve() or base in Path.home().resolve().parents:
        raise Refused(f"{base} is too broad. Choose a folder of its own.")
    if base.exists() and not base.is_dir():
        raise Refused(f"{base} is a file.")
    d = daemon_dir()
    if d and (base == d or d in base.parents or base in d.parents):
        raise Refused(f"{base} overlaps with {d}, which Yandex's own daemon syncs. Two engines on the same "
                      "files would work against each other. Choose a folder outside of it.")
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
        cfg.local, cfg.remote = str(base), remote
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
    changed = 0 if sys.platform == "win32" else st.st_ctime_ns
    return f"{st.st_size}:{st.st_mtime_ns}:{changed}:{st.st_ino}"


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


class Engine:
    def __init__(self, cfg: store.Config | None = None, client: api.Client | None = None):
        self.cfg = cfg or store.Config.load()
        self.base, self.remote = check_pair(self.cfg.local, self.cfg.remote)
        self._stop = threading.Event()
        self.client = client or api.Client()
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

    def walk(self):
        """(relative path, stat, is folder) for everything here; errors go to self._unread."""
        self._unread: dict[str, str] = {}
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
                if self.ignored(e.name):
                    continue
                p = f"{rel}/{e.name}" if rel else e.name
                try:
                    p.encode("utf-8")
                except UnicodeEncodeError:
                    p = p.encode("utf-8", "replace").decode()
                    self._unread[p] = "The name is not valid UTF-8"
                    continue
                try:
                    st = e.stat(follow_symlinks=False)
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
        return hash(frozenset((p, "" if d else _sig(st)) for p, st, d in self.walk()))

    def scan_local(self) -> dict[str, Entry]:
        known, seen, out = self.index.hashes(), {}, {}
        for p, st, is_dir in self.walk():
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
                out[p] = Entry("file", md5, st.st_size, sig)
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
        return f"{self.remote}/{rel}"

    def _bad_name(self, name: str) -> str:
        if name in ("", ".", "..") or "/" in name or "\0" in name:
            return "This name cannot exist on this computer"
        if len(name.encode("utf-8")) > 255:
            return "The name is longer than this computer allows"
        if sys.platform == "win32" and (set(name) & WIN_BAD or name[-1] in " ."):
            return "Windows does not allow this name"
        return ""

    def scan_remote(self) -> tuple[dict[str, Entry], dict[str, str]]:
        out: dict[str, Entry] = {}
        bad: dict[str, str] = {}

        def one(rel: str):
            try:
                return rel, self.client.folder(self.full(rel) if rel else self.remote)
            except api.NotFound:
                if not rel:
                    raise Hold(f"The folder {self.remote} is not on Yandex Disk any more. Nothing was changed "
                               "here. To sync it again, set the folders up once more or run "
                               "yandexdisk-engine reset.") from None
                raise api.Unstable("A folder disappeared while Yandex Disk was being listed") from None

        with ThreadPoolExecutor(max_workers=max(1, self.cfg.transfers)) as pool:
            level = [""]
            while level:
                nxt = []
                for rel, items in pool.map(one, level):
                    for it in items:
                        name = it.get("name", "")
                        if self.ignored(name):
                            continue
                        p = f"{rel}/{name}" if rel else name
                        why = self._bad_name(name)
                        if why:
                            bad[p] = why
                        elif it.get("type") == "dir":
                            out[p] = Entry("dir")
                            nxt.append(p)
                        elif it.get("md5"):
                            out[p] = Entry("file", it["md5"], int(it.get("size") or 0))
                        else:
                            bad[p] = "Yandex Disk gives no checksum for this file yet"
                if self._stop.is_set():
                    raise api.Offline("Stopped")
                level = nxt
        return out, bad

    # ------------------------------------------------------------------ pass
    def _check_marker(self) -> None:
        mark = self.index.get("pair")
        try:
            here = (self.private / "id").read_text(encoding="utf-8").strip()
        except OSError:
            here = ""
        if not mark or here != mark:
            raise Hold(f"{self.base} is not the folder that was set up: its marker is missing. If it is on a "
                       "drive that is not mounted, mount it. Otherwise set the folders up again.")

    def sync_pass(self) -> int:
        """One look at both sides and everything that follows from it. Returns the number of
        things done; raises Hold or ApiError when the pass had to be given up."""
        self._deferred = False
        self._wait: dict[str, str] = {}
        self._failed: dict[str, str] = {}
        self._check_marker()
        shutil.rmtree(self.private / "tmp", ignore_errors=True)
        (self.private / "tmp").mkdir(parents=True, exist_ok=True)
        self.report(state="checking", message="Comparing both sides")
        local = self.scan_local()
        unread = dict(self._unread)
        remote, bad = self.scan_remote()
        base = self.index.base()
        folded: dict[str, str] = {}
        if sys.platform in ("win32", "darwin"):   # names that differ only in case share one file there
            for p in sorted(remote):
                k = unicodedata.normalize("NFC", p).casefold()
                if k in folded:
                    bad[p] = f"Differs from {folded[k]} only in upper and lower case"
                folded.setdefault(k, p)
        pl = plan.make(local, remote, base, set(unread) | set(bad) | set(self._wait))
        same = [(p, e) for p, e in pl.same if base.get(p) != Entry(e.kind, e.md5, e.size)]
        if same:
            self.index.set_many(same)
        if pl.forget:
            self.index.drop(*pl.forget)

        acts, held = self._guard(pl, base)
        problems = {**unread, **bad, **{p: "A file on one side and a folder on the other" for p in pl.clashes}}
        self._problems = {p: t for p, t in problems.items() if "special files" not in t}
        files = [e for e in local.values() if e.kind == "file"]
        self.report(files=len(files), bytes=sum(e.size for e in files), held=held)
        done = self._run(acts) if acts else 0
        self._problems.update(self._failed)
        return done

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
            if self.client.folder(self.full(a.path)):
                raise Changed(a.path)
            self.client.delete(self.full(a.path))
        except api.NotFound:
            pass
        self.index.drop(a.path)

    def _rmdir_local(self, a):
        try:
            os.rmdir(self.base / a.path)          # only ever removes an empty folder
        except FileNotFoundError:
            pass
        self.index.drop(a.path)

    # ------------------------------------------------------------------- runs
    def once(self, rounds: int = 6) -> bool:
        """Sync until nothing is left to do. True when both sides are the same."""
        for _ in range(rounds):
            done = self.sync_pass()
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

    def attempt(self) -> tuple[bool, str]:
        """once() with every expected failure turned into a state. Returns (ok, kind of trouble)."""
        try:
            return self.once(), "deferred" if self._deferred else "failed" if self._failed else ""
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
                self.cfg = new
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
            if force or changed or now >= next_remote:
                try:
                    seen = self.fingerprint()
                except (Hold, OSError):
                    seen = 0
                ok, trouble = self.attempt()
                self._clean_trash()
                if trouble in ("", "failed"):
                    try:                          # our own downloads are not news
                        seen = self.fingerprint() if not self._deferred and ok else seen
                    except (Hold, OSError):
                        pass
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
