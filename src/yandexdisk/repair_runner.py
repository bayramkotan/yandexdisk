"""Qt driver for repair.RepairEngine: ticks it from a timer and the daemon's status."""
from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal

from . import repair

TICK_MS = 2000


class Repairer(QObject):
    changed = Signal()               # progress, per-file steps or events changed
    finished = Signal(dict)          # {"fixed", "still", "skipped", "renamed", "warning"}

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.engine: repair.RepairEngine | None = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    @property
    def running(self) -> bool:
        return self.engine is not None and not self.engine.finished

    def start(self, rel_paths: list[str]) -> str:
        if self.running:
            return "A repair is already running."
        if not self.ctx.daemon.status.running:
            return "Start sync first. The daemon has to be running to remove and upload the files."
        d = self.ctx.daemon
        self.engine = repair.RepairEngine(
            self.ctx.sync_dir(), rel_paths, kick=lambda: d.sync(), restart=lambda: d.restart(),
            restart_when_stuck=bool(self.ctx.settings["repair_restart_daemon"]))
        self.ctx.log("info", f"Repair started for {len(self.engine.jobs)} files "
                             f"(parked in {self.engine.session.root})")
        if self.engine.finished:
            self._emit_done()
            return ""
        self._timer.start(TICK_MS)
        self.changed.emit()
        return ""

    def cancel(self):
        if self.running:
            self.engine.cancel()
            self._timer.stop()
            self.ctx.log("warn", "Repair cancelled, files put back")
            self._emit_done(warning="Cancelled. Every file is back under its own name.")

    def _tick(self):
        e = self.engine
        if e is None:
            return
        self.ctx.daemon.refresh()
        n = len(e.events)
        more = e.tick(self.ctx.daemon.status)
        for line in e.events[n:]:
            self.ctx.log("info", "Repair: " + line.split("  ", 1)[-1])
        self.changed.emit()
        if not more:
            self._timer.stop()
            self._emit_done()

    def _emit_done(self, warning: str = ""):
        e = self.engine
        self.changed.emit()
        self.finished.emit({"fixed": e.fixed, "still": e.failed, "skipped": e.skipped, "renamed": [],
                            "warning": warning, "seconds": int(e.elapsed)})
