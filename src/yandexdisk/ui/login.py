"""Sign-in dialog: drives `yandex-disk token` interactively."""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QPlainTextEdit, QVBoxLayout

from ..daemon import URL_RE
from .widgets import button, label, row

CODE_RE = re.compile(r"(?:code|код)[^A-Za-z0-9]*([A-Za-z0-9]{4,}(?:-[A-Za-z0-9]+)*)", re.I)


class LoginDialog(QDialog):
    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("Sign in to Yandex")
        self.setMinimumSize(560, 460)
        self.url = ""
        self.code = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(10)
        lay.addWidget(label("Sign in to Yandex", "PageTitle"))
        lay.addWidget(label("The daemon gives you a link and a code. Open the link, enter the code and allow "
                            "access. This window closes on its own when the token is saved.", "PageLead", wrap=True))
        lay.addSpacing(8)
        self.code_lbl = label("Waiting for the daemon…", "Big", select=True)
        lay.addWidget(self.code_lbl)
        self.b_open = button("Open sign-in page", "external", "Primary")
        self.b_open.clicked.connect(lambda: self.url and ctx.open_url(self.url))
        self.b_copy = button("Copy code", "copy")
        self.b_copy.clicked.connect(lambda: self.code and ctx.copy(self.code, "Code copied"))
        self.b_open.setEnabled(False)
        self.b_copy.setEnabled(False)
        lay.addLayout(row(self.b_open, self.b_copy))

        lay.addSpacing(6)
        lay.addWidget(label("Daemon output", "SectionTitle"))
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setObjectName("Mono")
        lay.addWidget(self.out, 1)
        self.input = QLineEdit()
        self.input.setPlaceholderText("Answer the daemon here if it asks a question, then press Enter")
        self.input.returnPressed.connect(self._send)
        self.secret = button("Hide input")
        self.secret.setCheckable(True)
        self.secret.toggled.connect(lambda on: self.input.setEchoMode(QLineEdit.Password if on else QLineEdit.Normal))
        lay.addLayout(row(self.input, self.secret, stretch_last=True))
        self.status = label("", "Muted", wrap=True)
        b_close = button("Close")
        b_close.clicked.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addWidget(b_close)
        lay.addLayout(bottom)

        self.proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("LC_ALL", "C")
        env.insert("LANG", "C")
        self.proc.setProcessEnvironment(env)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyRead.connect(self._read)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(lambda _e: self.status.setText(self.proc.errorString()))
        self._start()

    def _start(self):
        binary = self.ctx.daemon.binary
        if not binary:
            self.code_lbl.setText("yandex-disk is not installed")
            self.status.setText("Install it first. Diagnostics shows the command for your system.")
            return
        cfg = self.ctx.load_ydconfig()
        auth = Path(cfg.auth).expanduser()
        auth.parent.mkdir(parents=True, exist_ok=True)
        self.auth = auth
        self.proc.start(binary, ["token", str(auth)])

    def _read(self):
        text = bytes(self.proc.readAll()).decode("utf-8", errors="replace")
        self.out.moveCursor(QTextCursor.End)
        self.out.insertPlainText(text)
        full = self.out.toPlainText()
        m = URL_RE.search(full)
        if m and not self.url:
            self.url = m.group(0).rstrip(".,)")
            self.b_open.setEnabled(True)
        m = CODE_RE.search(full)
        if m and not self.code:
            self.code = m.group(1)
            self.code_lbl.setText(self.code)
            self.b_copy.setEnabled(True)
        elif self.url and not self.code:
            self.code_lbl.setText("Open the sign-in page")

    def _send(self):
        self.proc.write((self.input.text() + "\n").encode())
        self.input.clear()

    def _finished(self, code, _status=None):
        if code == 0 and self.auth.is_file():
            self.ctx.log("info", f"Signed in, token saved to {self.auth}")
            self.ctx.after_login()
            self.accept()
        else:
            self.status.setText(f"The daemon stopped with exit code {code}. Read its output above, "
                                "then close this window and try again.")

    def reject(self):
        if self.proc.state() != QProcess.NotRunning:
            self.proc.kill()
            self.proc.waitForFinished(1000)
        super().reject()
