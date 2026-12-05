"""Live view of the daemon's own log (<Yandex Disk folder>/.sync/core.log)."""
from __future__ import annotations

import html
import re
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QCheckBox, QLineEdit, QPlainTextEdit

from ... import repair
from ..widgets import Page, button, label, row

_PROBLEM = re.compile(r'(Core ERROR|retry failed item|"\s+[45]\d\d\s*$|error|fail)', re.I)
_OK = re.compile(r'"\s+2\d\d\s*$')


class DaemonLogPage(Page):
    key = "daemonlog"
    title = "Daemon log"
    lead = ("What the yandex-disk daemon itself writes while it works: every request to the server and the "
            "answer it got. Lines in red are refusals and errors, green ones went through.")
    icon_name = "log"

    def build(self):
        ctx = self.ctx
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Show only lines containing… (for example a file name)")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._rerender)
        self.problems = QCheckBox("Only problems")
        self.problems.toggled.connect(self._rerender)
        self.follow = QCheckBox("Follow")
        self.follow.setChecked(True)
        self.pause = QCheckBox("Pause")
        self.body.addLayout(row(self.filter, self.problems, self.follow, self.pause, stretch_last=True))
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setObjectName("Mono")
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.view.setMaximumBlockCount(5000)
        f = QFont("monospace")
        f.setStyleHint(QFont.Monospace)
        f.setPointSizeF(9)
        self.view.setFont(f)
        self.view.setMinimumHeight(520)
        self.body.addWidget(self.view, 1)
        self.where = label("", "Faint", select=True)
        b_open = button("Open the log file", "external")
        b_open.clicked.connect(lambda: ctx.open_item(str(self._path())))
        b_copy = button("Copy what is shown", "copy")
        b_copy.clicked.connect(lambda: ctx.copy(self.view.toPlainText(), "Log copied"))
        self.body.addLayout(row(b_open, b_copy, 12, self.where))
        self.lines: list[str] = []
        self.follower: repair.LogFollower | None = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)

    def _path(self) -> Path:
        return Path(self.ctx.sync_dir()).expanduser() / ".sync" / "core.log"

    def on_show(self):
        p = self._path()
        self.where.setText(str(p))
        if self.follower is None or self.follower.path != p:
            self.lines = repair.read_log_tail(p, 400 * 1024)[-3000:]
            self.follower = repair.LogFollower(p)
            self._rerender()
        self.timer.start(2000)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    def _poll(self):
        if self.pause.isChecked() or self.follower is None:
            return
        new = [ln for ln in self.follower.read() if ln.strip()]
        if not new:
            return
        self.lines += new
        del self.lines[:-5000]
        for ln in new:
            if self._wanted(ln):
                self.view.appendHtml(self._fmt(ln))
        if self.follow.isChecked():
            self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum())

    def _wanted(self, ln: str) -> bool:
        q = self.filter.text().strip().lower()
        if q and q not in ln.lower():
            return False
        if self.problems.isChecked() and not _PROBLEM.search(ln):
            return False
        return True

    def _fmt(self, ln: str) -> str:
        c = self.ctx.colors
        color = c["err"] if _PROBLEM.search(ln) else (c["ok"] if _OK.search(ln) else c["text"])
        return f'<span style="color:{color}; white-space:pre">{html.escape(ln)}</span>'

    def _rerender(self):
        self.view.clear()
        shown = [ln for ln in self.lines if self._wanted(ln)][-2000:]
        self.view.appendHtml("<br>".join(self._fmt(ln) for ln in shown) or
                             f'<span style="color:{self.ctx.colors["muted"]}">Nothing to show yet.</span>')
        self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum())
