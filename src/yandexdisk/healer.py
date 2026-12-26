"""Qt driver for heal.HealEngine: runs it from a timer and reports through signals."""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, QTimer, Signal

from . import heal

TICK_MS = 200


class Healer(QObject):
    changed = Signal()               # progress, per-file state or events changed
    finished = Signal(dict)          # see _result()

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.engine: heal.HealEngine | None = None
        self.auto = False
        self._seen_events = 0
        self._last_refresh = 0.0
        self._last_shape = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    @property
    def running(self) -> bool:
        return self.engine is not None and not self.engine.finished

    def busy_paths(self) -> set[str]:
        if not self.running:
            return set()
        return {j.rel for j in self.engine.jobs} | {j.temp for j in self.engine.jobs if j.temp}

    def start(self, rel_paths: list[str], auto: bool = False, strategy: str = "") -> str:
        """Returns an error text, or '' when the repair started."""
        if self.running:
            return "A repair is already running."
        ctx = self.ctx
        if ctx.daemon.by_engine:
            return "Nothing to repair: the app's own engine always sends files whole."
        if not ctx.daemon.status.running:
            return "Start sync first. The daemon has to be running to upload the files again."
        log = ctx.sync_log()
        if log is None:
            return "The Yandex Disk folder is not known yet. Start sync first."
        back = heal.recover()
        if back["busy"]:
            return "Another repair is running, probably from a terminal. Wait for it to finish."
        if back["restored"]:
            ctx.log("info", f"Put back {len(back['restored'])} files left out by an earlier repair")
        d = ctx.daemon
        try:
            self.engine = heal.HealEngine(
                ctx.sync_dir(), rel_paths, log=log, nudge=lambda: d.sync(), restart=lambda: d.restart(),
                allow_restart=bool(ctx.settings["repair_restart_daemon"]), memory=ctx.heal_memory,
                strategy=strategy, auto=auto)
        except heal.Busy as e:
            return str(e)
        except OSError as e:
            return f"Could not prepare the repair: {e.strerror or e}"
        self.auto = auto
        self._seen_events = 0
        self._last_shape = None
        n = sum(1 for j in self.engine.jobs if not j.done)
        ctx.log("info", f"{'Automatic repair' if auto else 'Repair'} started for {n} file{'s' if n != 1 else ''}")
        if self.engine.finished:
            self._done()
            return ""
        self._timer.start(TICK_MS)
        self.changed.emit()
        return ""

    def cancel(self) -> None:
        if self.running:
            self.engine.cancel()
            self._timer.stop()
            self._flush_events()
            self._done()

    def shutdown(self) -> None:
        """The app is quitting: never leave a file out of place."""
        if self.running:
            self.engine.close()
            self._timer.stop()

    def _flush_events(self) -> None:
        e = self.engine
        for _, text in e.events[self._seen_events:]:
            self.ctx.log("info", "Repair: " + text)
        self._seen_events = len(e.events)

    def _tick(self) -> None:
        e = self.engine
        if e is None:
            return
        now = time.time()
        if now - self._last_refresh > 2.0:
            self._last_refresh = now
            self.ctx.daemon.refresh()
        more = e.tick(self.ctx.daemon.status)
        shape = (len(e.events), tuple(j.state for j in e.jobs), e.log.last_state())
        if shape != self._last_shape:
            self._last_shape = shape
            self._flush_events()
            self.changed.emit()
        if not more:
            self._timer.stop()
            self._flush_events()
            self._done()

    def _done(self) -> None:
        e = self.engine
        res = {"fixed": e.fixed, "unconfirmed": e.unconfirmed, "still": e.failed,
               "kept": e.by_result(heal.KEPT), "skipped": e.by_result(heal.SKIPPED),
               "cancelled": e.cancelled, "warning": e.warning, "seconds": int(e.elapsed),
               "auto": self.auto, "summary": e.summary()}
        self.changed.emit()
        self.finished.emit(res)
