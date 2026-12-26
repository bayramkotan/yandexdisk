"""Asynchronous wrapper around the official `yandex-disk` console daemon."""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from . import status as S
from .status import DaemonStatus, parse_status

URL_RE = re.compile(r"https?://\S+")
from .service import UNIT as SERVICE_UNIT  # noqa: E402
from .settings import PROFILE  # noqa: E402

Callback = Callable[[int, str], None]


def find_binary(override: str = "") -> str | None:
    if override:
        p = Path(override).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    env = os.environ.get("YANDEXDISK_BINARY")
    if env:
        return env
    return shutil.which("yandex-disk")


class Daemon(QObject):
    statusChanged = Signal(object)          # DaemonStatus
    stateChanged = Signal(str, str)         # old, new
    commandFinished = Signal(str, int, str)  # name, exit code, output
    busyChanged = Signal(bool)              # a user command is running
    logged = Signal(str, str)               # level, message

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.status = DaemonStatus(state=S.UNKNOWN)
        self.version: str = ""
        self.last_error: str = ""
        self.last_check: float = 0.0
        self._status_proc: QProcess | None = None
        self._running_cmds: set[QProcess] = set()
        self._pending_state: str | None = None
        self._pending_since = 0.0
        self.use_service = lambda: False      # set by the app: True when systemd runs the daemon
        self.engine = None                    # set by the app: EngineDriver, asked when the daemon is out of use
        self.stop_asked_at = 0.0              # when this app last asked the daemon to stop
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)

    # ---------------------------------------------------------------- helpers
    @property
    def binary(self) -> str | None:
        return find_binary(self.settings["binary"])

    def _config_args(self) -> list[str]:
        cfg = self.settings["config_path"]
        if cfg and Path(cfg).expanduser().is_file():
            return ["-c", str(Path(cfg).expanduser())]
        return []

    @property
    def by_engine(self) -> bool:
        """The app's own engine does the work of the daemon."""
        return self.engine is not None and self.engine.active()

    def _told(self, name: str, cb):
        """Report an engine command the way a daemon command is reported."""
        def done(code, out, *more):
            self.logged.emit("info" if code == 0 else "error", f"yandexdisk-engine: {name}: {out}")
            self.commandFinished.emit(name, code, out)
            if cb:
                cb(code, out, *more)
            QTimer.singleShot(500, self.refresh)
        return done

    def _env(self) -> QProcessEnvironment:
        env = QProcessEnvironment.systemEnvironment()
        env.insert("LC_ALL", "C")
        env.insert("LANG", "C")
        env.insert("LANGUAGE", "C")
        return env

    def _spawn(self, args: list[str], cb: Callback | None, name: str, user: bool = True,
               program: str | None = None) -> QProcess | None:
        binary = program or self.binary
        if not binary:
            self._set_status(DaemonStatus(state=S.MISSING))
            if cb:
                cb(127, "yandex-disk is not installed or not on PATH.")
            self.commandFinished.emit(name, 127, "yandex-disk is not installed or not on PATH.")
            return None
        if PROFILE and program is None and "-c" not in args and args[:1] != ["--version"]:
            args = [*args, *self._config_args()]      # an account of its own has a daemon of its own
        proc = QProcess(self)
        proc.setProcessEnvironment(self._env())
        proc.setProcessChannelMode(QProcess.MergedChannels)

        def done(code: int, _status=None, proc=proc):
            try:
                out = bytes(proc.readAll()).decode("utf-8", errors="replace").strip()
            except RuntimeError:          # the app is quitting and Qt already deleted the process
                return
            self._running_cmds.discard(proc)
            if user:
                shown = "yandex-disk" if program is None else os.path.basename(program)
                self.logged.emit("info" if code == 0 else "error",
                                 f"$ {shown} {' '.join(args)}  → exit {code}" + (f"\n{out}" if out else ""))
                self.busyChanged.emit(bool(self._running_cmds))
                self.commandFinished.emit(name, code, out)
            if cb:
                cb(code, out)
            proc.deleteLater()

        def failed(err, proc=proc):
            if err == QProcess.FailedToStart:
                self._running_cmds.discard(proc)
                msg = f"Could not run {binary}: {proc.errorString()}"
                self.logged.emit("error", msg)
                if user:
                    self.busyChanged.emit(bool(self._running_cmds))
                    self.commandFinished.emit(name, -1, msg)
                if cb:
                    cb(-1, msg)

        proc.finished.connect(done)
        proc.errorOccurred.connect(failed)
        if user:
            self._running_cmds.add(proc)
            self.busyChanged.emit(True)
        proc.start(binary, args)
        return proc

    # ---------------------------------------------------------------- polling
    def start_polling(self) -> None:
        self.refresh()
        self._reschedule()

    def stop_polling(self) -> None:
        self._timer.stop()

    def _reschedule(self) -> None:
        busy = self.status.state in S.WORKING_STATES or self.status.state == S.STARTING
        secs = self.settings["poll_interval_busy"] if busy else self.settings["poll_interval"]
        self._timer.start(int(max(0.5, float(secs)) * 1000))

    def refresh(self) -> None:
        if self._status_proc is not None:
            return
        if self.by_engine:
            self._pending_state = None
            self._set_status(self.engine.status())
            return
        binary = self.binary
        if not binary:
            self._set_status(DaemonStatus(state=S.MISSING))
            return

        def cb(code: int, out: str):
            self._status_proc = None
            st = parse_status(out, code)
            if (self._pending_state == S.STARTING and st.state == S.STOPPED
                    and time.time() - self._pending_since < 45):
                st.state = S.STARTING
            else:
                self._pending_state = None
            self._set_status(st)

        self._status_proc = self._spawn(["status", *self._config_args()], cb, "status", user=False)
        if self._status_proc is None:
            return
        if not self.version:
            self.fetch_version()

    def _set_status(self, st: DaemonStatus) -> None:
        old = self.status.state
        self.status = st
        self.last_check = time.time()
        if st.errors:
            self.last_error = st.errors[-1]
        self.statusChanged.emit(st)
        if old != st.state:
            self.stateChanged.emit(old, st.state)
            self._reschedule()

    def fetch_version(self) -> None:
        def cb(code, out):
            m = re.search(r"(\d+(?:\.\d+)+)", out or "")
            self.version = m.group(1) if m else (out.splitlines()[0] if out else "")
        self._spawn(["--version"], cb, "version", user=False)

    # --------------------------------------------------------------- commands
    def start(self, cb: Callback | None = None) -> None:
        if self.by_engine:
            self.engine.start(self._told("start", cb))
            return
        self._pending_state = S.STARTING
        self._pending_since = time.time()
        self._set_status(DaemonStatus(state=S.STARTING, path=self.status.path,
                                      total=self.status.total, used=self.status.used,
                                      available=self.status.available))

        def done(code, out):
            if code != 0:
                self._pending_state = None
                self.last_error = out.splitlines()[-1] if out else "Start failed"
            QTimer.singleShot(600, self.refresh)
            if cb:
                cb(code, out)
        if self.use_service():
            self._spawn(["--user", "start", SERVICE_UNIT], done, "start", program=shutil.which("systemctl"))
        else:
            self._spawn(["start", *self._config_args()], done, "start")

    def stop(self, cb: Callback | None = None) -> None:
        self.stop_asked_at = time.time()
        if self.by_engine:
            self.engine.stop(self._told("stop", cb))
            return

        def done(code, out):
            QTimer.singleShot(300, self.refresh)
            if cb:
                cb(code, out)
        if self.use_service():
            self._spawn(["--user", "stop", SERVICE_UNIT], done, "stop", program=shutil.which("systemctl"))
        else:
            self._spawn(["stop"], done, "stop")

    def restart(self, cb: Callback | None = None) -> None:
        if self.use_service() and not self.by_engine:
            self._pending_state = S.STARTING
            self._pending_since = time.time()

            def done(code, out):
                QTimer.singleShot(1500, self.refresh)
                if cb:
                    cb(code, out)
            self._spawn(["--user", "restart", SERVICE_UNIT], done, "restart", program=shutil.which("systemctl"))
            return
        def after_stop(code, out):
            QTimer.singleShot(800, lambda: self.start(cb))
        self.stop(after_stop)

    def sync(self, cb: Callback | None = None) -> None:
        if self.by_engine:
            self.engine.sync(self._told("sync", cb))
            return
        def done(code, out):
            QTimer.singleShot(300, self.refresh)
            if cb:
                cb(code, out)
        self._spawn(["sync"], done, "sync")

    def publish(self, path: str, cb: Callable[[int, str, str], None] | None = None,
                overwrite: bool = False) -> None:
        if self.by_engine:
            self.engine.publish(path, self._told("publish", cb))
            return
        args = ["publish"] + (["--overwrite"] if overwrite else []) + [path]

        def done(code, out):
            m = URL_RE.search(out or "")
            url = m.group(0) if m else ""
            if cb:
                cb(code, out, url)
        self._spawn(args, done, "publish")

    def unpublish(self, path: str, cb: Callback | None = None) -> None:
        if self.by_engine:
            self.engine.unpublish(path, self._told("unpublish", cb))
            return
        self._spawn(["unpublish", path], cb, "unpublish")

    def run_raw(self, args: list[str], cb: Callback | None = None) -> None:
        self._spawn(args, cb, args[0] if args else "raw")
