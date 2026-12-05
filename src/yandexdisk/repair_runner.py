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
        self.queue: list[str] = []
        self.total = 0
        self._agg = {"fixed": [], "still": [], "skipped": []}
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    @property
    def running(self) -> bool:
        return (self.engine is not None and not self.engine.finished) or bool(self.queue)

    @property
    def position(self) -> tuple[int, int]:
        """(file number being repaired, total) in one-by-one mode."""
        return self.total - len(self.queue), self.total

    def start(self, rel_paths: list[str], one_by_one: bool = False) -> str:
        if self.running:
            return "A repair is already running."
        if not self.ctx.daemon.status.running:
            return "Start sync first. The daemon has to be running to remove and upload the files."
        self._agg = {"fixed": [], "still": [], "skipped": []}
        if one_by_one and len(rel_paths) > 1:
            self.queue = list(rel_paths[1:])
            self.total = len(rel_paths)
            rel_paths = rel_paths[:1]
        else:
            self.queue, self.total = [], len(rel_paths)
        return self._run(rel_paths)

    def _run(self, rel_paths: list[str]) -> str:
        d = self.ctx.daemon
        self.engine = repair.RepairEngine(
            # no kick: the daemon sees the moves through inotify; "yandex-disk sync" would make it
            # walk (index) the whole folder again
            self.ctx.sync_dir(), rel_paths, kick=None, restart=lambda: d.restart(),
            restart_when_stuck=bool(self.ctx.settings["repair_restart_daemon"]))
        self.ctx.log("info", f"Repair started for {len(self.engine.jobs)} files "
                             f"(parked in {self.engine.session.root})")
        if self.engine.finished:
            if self.queue:
                self._collect()
                return self._run([self.queue.pop(0)])
            self._emit_done()
            return ""
        self._timer.start(TICK_MS)
        self.changed.emit()
        return ""

    def cancel(self):
        if self.running:
            self.queue = []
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
            if self.queue:
                self._collect()
                nxt = self.queue.pop(0)
                self.ctx.log("info", f"Repair: next file {nxt}")
                self._run([nxt])
                return
            self._emit_done()

    def _collect(self):
        e = self.engine
        self._agg["fixed"] += e.fixed
        self._agg["still"] += e.failed
        self._agg["skipped"] += e.skipped

    def _emit_done(self, warning: str = ""):
        e = self.engine
        self._collect()
        self.changed.emit()
        self.finished.emit({"fixed": self._agg["fixed"], "still": self._agg["still"],
                            "skipped": self._agg["skipped"], "renamed": [],
                            "warning": warning, "seconds": int(e.elapsed)})
