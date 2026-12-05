"""Drives a stuck-file re-upload against the running daemon (Qt, non-blocking)."""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, QTimer, Signal

from . import repair
from . import status as S

MIN_WAIT = 15          # seconds before an "idle" is trusted after a change
STAGE_TIMEOUT = 15 * 60

STEPS = ["Move the files out", "Let the daemon remove the old copies",
         "Move the files back", "Let the daemon upload them fresh"]


class Repairer(QObject):
    step = Signal(int, str)          # step index (0-3, 4 = done), detail line
    finished = Signal(dict)          # {"fixed": [...], "still": [...], "skipped": [...], "renamed": [...], "warning": str}

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.session: repair.Session | None = None
        self.moved: list[str] = []
        self.skipped: list[str] = []
        self.renamed: list[str] = []
        self.stage = -1
        self.stage_started = 0.0
        self.saw_change = False
        self._poll = QTimer(self)
        self._poll.timeout.connect(lambda: ctx.daemon.refresh())
        ctx.daemon.statusChanged.connect(self._on_status)

    @property
    def running(self) -> bool:
        return 0 <= self.stage < 4

    def start(self, rel_paths: list[str]) -> str:
        if self.running:
            return "A repair is already running."
        if not self.ctx.daemon.status.running:
            return "Start sync first. The daemon has to be running to remove and upload the files."
        self.session = repair.new_session(self.ctx.sync_dir())
        self.moved, self.skipped = repair.park(self.session, rel_paths)
        self.renamed = []
        self.ctx.log("info", f"Re-upload: moved out {len(self.moved)} files to {self.session.root}")
        if not self.moved:
            self.stage = 4
            repair.restore(self.session)
            self.finished.emit({"fixed": [], "still": [], "skipped": self.skipped, "renamed": [],
                                "warning": "None of the selected files exist on this computer."})
            return ""
        self._enter(1, f"{len(self.moved)} files parked in {self.session.root}")
        self.ctx.daemon.sync()
        self._poll.start(3000)
        return ""

    def _enter(self, stage: int, detail: str):
        self.stage = stage
        self.stage_started = time.time()
        self.saw_change = False
        self.step.emit(stage, detail)

    def _ready(self, st: S.DaemonStatus) -> bool:
        if st.state in S.WORKING_STATES:
            self.saw_change = True
            return False
        waited = time.time() - self.stage_started
        if waited < MIN_WAIT and not self.saw_change:
            return False
        if st.state == S.IDLE:
            return True
        if st.state == S.ERROR and st.error_path not in self.moved:
            return True
        return False

    def _on_status(self, st: S.DaemonStatus):
        if self.stage not in (1, 3):
            return
        timed_out = time.time() - self.stage_started > STAGE_TIMEOUT
        if self.stage == 1 and (self._ready(st) or timed_out):
            warn = "The daemon did not finish removing the old copies in time; moving the files back anyway." \
                if timed_out else ""
            self._enter(2, warn or "Putting the files back where they were")
            _, self.renamed = repair.restore(self.session)
            self.ctx.log("info", "Re-upload: files moved back")
            self._enter(3, "Waiting for the upload to finish")
            self.ctx.daemon.sync()
        elif self.stage == 3 and (self._ready(st) or timed_out):
            self._poll.stop()
            still = [p for p in self.moved if p == st.error_path]
            fixed = [p for p in self.moved if p not in still]
            self.stage = 4
            self.step.emit(4, "Done")
            warning = "Timed out while waiting for the upload. Check again in a few minutes." if timed_out else ""
            self.ctx.log("info" if not still else "warn",
                         f"Re-upload finished: {len(fixed)} fixed, {len(still)} still failing")
            self.finished.emit({"fixed": fixed, "still": still, "skipped": self.skipped,
                                "renamed": self.renamed, "warning": warning})
