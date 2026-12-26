"""Where the engine keeps its things: configuration, token, index, status and commands."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path


def profile() -> str:
    """The account in use: "" is the first one. Every other account has its own folders, token and index."""
    name = os.environ.get("YANDEXDISK_PROFILE", "")
    if name and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", name):
        raise ValueError("An account name has up to 32 of a-z, 0-9, - and _")
    return name


def _dir(env: str, fallback: str, win: str) -> Path:
    root = os.environ.get(win) if sys.platform == "win32" else os.environ.get(env)
    base = Path(root or (Path.home() if sys.platform == "win32" else Path.home() / fallback)) / "yandexdisk-engine"
    return base / "profiles" / profile() if profile() else base


def config_dir() -> Path:
    return _dir("XDG_CONFIG_HOME", ".config", "APPDATA")


def state_dir() -> Path:
    return _dir("XDG_STATE_HOME", ".local/state", "LOCALAPPDATA")


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


# --------------------------------------------------------------- configuration
DEFAULT_REMOTE = "/yandexdisk-engine-test"


LIMITS = {"local_seconds": (0.2, 3600, float), "remote_seconds": (1, 86400, float), "transfers": (1, 16, int),
          "settle_seconds": (0, 600, float), "max_deletes": (0, 100000, int), "max_delete_share": (0, 1, float),
          "trash_days": (1, 3650, int), "full_seconds": (30, 86400, float)}


def clean_rel(path: str) -> str:
    """A path inside the synced folder, without anything around it."""
    return "/".join(p for p in str(path).strip().replace("\\", "/").split("/") if p and p != ".")


@dataclass
class Config:
    local: str = ""
    remote: str = DEFAULT_REMOTE
    local_seconds: float = 3.0        # how often the local folder is looked at
    remote_seconds: float = 30.0      # how often the folder on Yandex Disk is looked at
    transfers: int = 4                # files moving at the same time
    settle_seconds: float = 2.0       # leave a file alone until it was quiet this long
    max_deletes: int = 10             # more deletions than this AND max_delete_share need a yes
    max_delete_share: float = 0.25
    trash_days: int = 30              # how long replaced local copies are kept
    full_seconds: float = 600.0       # list all of Yandex Disk at least this often, even when it reports no change
    proxy: str = "auto"               # auto (system settings), no, or http://user:password@host:port
    daemon_config: str = ""           # where the settings of Yandex's daemon are, when not in the usual place
    exclude: list = field(default_factory=list)       # folders and files left alone, by path in the synced folder
    ignore: list = field(default_factory=lambda: ["*.part", "*.crdownload", "~$*", ".~lock.*", "*.swp",
                                                  ".Trash-*", ".directory", "Thumbs.db", "desktop.ini",
                                                  ".DS_Store"])

    @classmethod
    def load(cls) -> "Config":
        data = read_json(config_dir() / "config.json", {})
        cfg = cls()
        for k, v in data.items() if isinstance(data, dict) else ():
            if k in cls.__dataclass_fields__:
                try:
                    cfg.put(k, v)
                except ValueError:
                    pass                          # a bad value in the file: keep the default
        return cfg

    def put(self, key: str, value) -> None:
        """Set one value, checked. Raises ValueError with a plain explanation."""
        if key == "ignore":
            value = value.replace(",", "\n").split("\n") if isinstance(value, str) else value
            if not isinstance(value, list):
                raise ValueError("ignore is a list of name patterns")
            self.ignore = [str(v).strip() for v in value if str(v).strip()]
        elif key == "exclude":
            value = value.split("\n") if isinstance(value, str) else value
            if not isinstance(value, list):
                raise ValueError("exclude is a list of paths")
            self.exclude = sorted({c for v in value if (c := clean_rel(v))})
        elif key == "proxy":
            value = str(value).strip() or "auto"
            if value not in ("auto", "no") and not re.match(r"https?://[^/\s]+$", value):
                raise ValueError("proxy is auto, no or an address like http://host:port")
            self.proxy = value
        elif key in LIMITS:
            low, high, kind = LIMITS[key]
            try:
                value = kind(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} has to be a number") from None
            if not low <= value <= high:
                raise ValueError(f"{key} has to be between {low} and {high}")
            setattr(self, key, value)
        elif key in ("local", "remote", "daemon_config"):
            setattr(self, key, str(value))
        else:
            raise ValueError(f"There is no setting called {key}")

    def save(self) -> None:
        write_json(config_dir() / "config.json", asdict(self), private=True)


# ----------------------------------------------------------------------- index
@dataclass
class Entry:
    kind: str                         # "file" or "dir"
    md5: str = ""
    size: int = 0
    sig: str = ""                     # local only: size, times, inode of the file when it was hashed
    mtime: float = field(default=0.0, compare=False)      # when its content was last changed, if known


class Index:
    """What both sides looked like when they were last the same. This is what tells
    "deleted here" from "new there"."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS base(path TEXT PRIMARY KEY, kind TEXT, md5 TEXT, size INTEGER);
            CREATE TABLE IF NOT EXISTS hash(path TEXT PRIMARY KEY, sig TEXT, md5 TEXT);
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);""")
        self.db.commit()

    def base(self) -> dict[str, Entry]:
        with self._lock:
            return {p: Entry(k, m, s) for p, k, m, s in self.db.execute("SELECT path,kind,md5,size FROM base")}

    def set(self, path: str, e: Entry) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO base VALUES(?,?,?,?)", (path, e.kind, e.md5, e.size))
            self.db.commit()

    def set_many(self, items: list[tuple[str, Entry]]) -> None:
        with self._lock:
            self.db.executemany("INSERT OR REPLACE INTO base VALUES(?,?,?,?)",
                                [(p, e.kind, e.md5, e.size) for p, e in items])
            self.db.commit()

    def drop(self, *paths: str) -> None:
        with self._lock:
            self.db.executemany("DELETE FROM base WHERE path=?", [(p,) for p in paths])
            self.db.commit()

    def hashes(self) -> dict[str, tuple[str, str]]:
        with self._lock:
            return {p: (s, m) for p, s, m in self.db.execute("SELECT path,sig,md5 FROM hash")}

    def replace_hashes(self, items: dict[str, tuple[str, str]]) -> None:
        with self._lock:
            self.db.execute("DELETE FROM hash")
            self.db.executemany("INSERT INTO hash VALUES(?,?,?)", [(p, s, m) for p, (s, m) in items.items()])
            self.db.commit()

    def put_hash(self, path: str, sig: str, md5: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO hash VALUES(?,?,?)", (path, sig, md5))
            self.db.commit()

    def get(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def put(self, key: str, value: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, value))
            self.db.commit()

    def reset(self) -> None:
        with self._lock:
            self.db.executescript("DELETE FROM base; DELETE FROM hash; DELETE FROM meta;")
            self.db.commit()

    def close(self) -> None:
        self.db.close()


# ---------------------------------------------------------------------- status
class Lock:
    """One engine at a time."""

    def __init__(self):
        self.path = state_dir() / "engine.lock"
        self.fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+")
        try:
            if sys.platform == "win32":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self.fh = fh
        return True

    def release(self) -> None:
        if self.fh:
            self.fh.close()
            self.fh = None


def running() -> bool:
    lock = Lock()
    if lock.acquire():
        lock.release()
        return False
    return True


def read_status() -> dict:
    st = read_json(state_dir() / "status.json", {})
    if not running() and st.get("state") not in (None, "stopped"):
        st["last_state"], st["state"] = st.get("state"), "stopped"
        st["active"] = []
    return st or {"state": "stopped"}


def write_status(data: dict) -> None:
    write_json(state_dir() / "status.json", data)


def add_event(kind: str, path: str = "", note: str = "") -> None:
    p = state_dir() / "events.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        if p.exists() and p.stat().st_size > 2_000_000:
            os.replace(p, p.with_suffix(".old"))
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": time.time(), "kind": kind, "path": path, "note": note},
                                ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_events(limit: int = 200) -> list[dict]:
    p = state_dir() / "events.jsonl"
    try:
        with open(p, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 200_000))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines[-limit:]:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


# -------------------------------------------------------------------- commands
COMMANDS = ("sync", "stop", "pause", "resume", "keep", "reload")


def send(command: str) -> None:
    d = state_dir() / "commands"
    d.mkdir(parents=True, exist_ok=True)
    (d / command).write_text("")


def take() -> list[str]:
    out = []
    for c in COMMANDS:
        try:
            (state_dir() / "commands" / c).unlink()
            out.append(c)
        except OSError:
            pass
    return out


def confirm_file() -> Path:
    return state_dir() / "confirmed-deletes.json"
