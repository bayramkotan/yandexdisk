"""The app's own engine in the place of Yandex's daemon: when the daemon is off or not installed, the
tray, the overview and every command show and steer yandexdisk-engine instead."""
from __future__ import annotations

import os
import threading
import time
import urllib.parse

from PySide6.QtCore import QObject, Signal

from . import engine_link, ydconfig
from . import status as S

STATES = {"stopped": S.STOPPED, "starting": S.STARTING, "idle": S.IDLE, "syncing": S.BUSY, "waiting": S.BUSY,
          "paused": S.PAUSED, "offline": S.NO_NET, "login": S.ERROR, "held": S.ERROR, "error": S.ERROR}


def proxy_url(p: ydconfig.Proxy) -> str:
    """The daemon's proxy setting in the engine's words. SOCKS cannot be expressed: then "auto"."""
    if p.mode in ("auto", "no"):
        return p.mode
    if p.protocol not in ("http", "https") or not p.host:
        return "auto"
    who = f"{urllib.parse.quote(p.login, safe='')}:{urllib.parse.quote(p.password, safe='')}@" if p.login else ""
    return f"http://{who}{p.host}" + (f":{p.port}" if p.port else "")


def as_status(st: dict, events: list[dict], local: str) -> S.DaemonStatus:
    state = st.get("state") or "stopped"
    if state == "checking":                       # a routine look is not news once everything was in sync
        kind = S.IDLE if st.get("last_sync") else S.INDEX
    else:
        kind = STATES.get(state, S.UNKNOWN)
    out = S.DaemonStatus(state=kind, raw_state=state, path=local)
    disk = st.get("disk") or {}
    out.total, out.used, out.trash = disk.get("total_space"), disk.get("used_space"), disk.get("trash_size")
    out.max_file = disk.get("max_file_size")
    if out.total and out.used is not None:
        out.available = max(out.total - out.used, 0)
    active = st.get("active") or []
    if active:
        out.progress_done, out.progress_total = sum(a["done"] for a in active), sum(a["size"] for a in active)
        out.progress_pct = 100 * out.progress_done / out.progress_total if out.progress_total else None
    if kind == S.ERROR:
        out.errors = [st.get("message") or "The engine reports a problem"]
    out.last_items = [("file", e["path"]) for e in reversed(events)
                      if e.get("kind") in ("uploaded", "downloaded") and e.get("path")][:10]
    return out


class EngineDriver(QObject):
    """What Daemon asks when the engine has taken over. Slow things happen in a thread."""
    _back = Signal(object, tuple)

    def __init__(self, ctx):
        super().__init__(ctx)
        self.ctx = ctx
        self._have, self._asked = False, 0.0
        self._back.connect(lambda cb, args: cb and cb(*args))

    def installed(self) -> bool:
        if time.time() - self._asked > 10:
            self._have, self._asked = engine_link.ready(), time.time()
        return self._have

    def config(self):
        return engine_link.mod("store").Config.load() if self.installed() else None

    def active(self) -> bool:
        s = self.ctx.settings
        if not (s["daemon_off"] or not self.ctx.daemon.binary) or not self.installed():
            return False
        cfg = self.config()
        return bool(cfg and cfg.local)

    def status(self) -> S.DaemonStatus:
        store = engine_link.mod("store")
        return as_status(store.read_status(), store.read_events(60), self.config().local)

    def _later(self, work, cb):
        def go():
            try:
                res = work()
            except Exception as e:                # noqa: BLE001 - every failure becomes the command's answer
                res = (1, str(e), "") if cb and cb.__name__ == "with_url" else (1, str(e))
            self._back.emit(cb, res)
        threading.Thread(target=go, daemon=True).start()

    def start(self, cb):
        err = self.ctx.start_engine()
        cb(1 if err else 0, err or "Started")

    def stop(self, cb):
        cli = engine_link.mod("cli")
        self._later(lambda: (0, "Stopped") if cli.stop() else (1, "The engine is still finishing a request"), cb)

    def sync(self, cb):
        engine_link.mod("store").send("sync")
        cb(0, "Asked the engine to look at both sides now")

    def _remote(self, path: str) -> str:
        cfg = self.config()
        rel = os.path.relpath(os.path.abspath(path), cfg.local)
        if rel.startswith(".."):
            raise ValueError(f"{path} is not inside {cfg.local}")
        return cfg.remote.rstrip("/") + "/" + rel.replace(os.sep, "/")

    def publish(self, path: str, cb):
        def with_url(*a):
            cb(*a)

        def work():
            url = engine_link.mod("api").Client().publish(self._remote(path))
            return (0, url, url) if url else (1, "Yandex Disk gave no link", "")
        self._later(work, with_url)

    def unpublish(self, path: str, cb):
        def work():
            engine_link.mod("api").Client().unpublish(self._remote(path))
            return 0, "The link is gone"
        self._later(work, cb)
