"""Profile connection (OAuth device code) and the profile card on the Account page."""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import yandex_api
from ..status import format_size
from .widgets import button, label, row


class _Bridge(QObject):
    code = Signal(dict)
    done = Signal(bool, str)
    profile = Signal(dict)


def round_avatar(path: str, size: int = 72, initials: str = "", colors: dict | None = None) -> QPixmap:
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    clip = QPainterPath()
    clip.addEllipse(QRectF(0, 0, size, size))
    p.setClipPath(clip)
    src = QPixmap(path) if path else QPixmap()
    if not src.isNull():
        p.drawPixmap(0, 0, size, size, src.scaled(size * 2, size * 2, Qt.KeepAspectRatioByExpanding,
                                                   Qt.SmoothTransformation))
    else:
        c = colors or {}
        p.fillRect(0, 0, size, size, QColor(c.get("sel", "#2C3A5C")))
        p.setPen(QColor(c.get("text", "#E4E7EC")))
        f = QFont()
        f.setPointSizeF(size / 3.2)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.drawText(QRectF(0, 0, size, size), Qt.AlignCenter, (initials or "?")[:2].upper())
    p.end()
    return pm


class ConnectDialog(QDialog):
    """Shows the code to type at oauth.yandex.com/device and waits for the token."""
    TITLE = "Connect your Yandex profile"
    LEAD = ("Open the page, sign in to Yandex if asked, and type this code. The app only reads "
            "your name, photo, e-mail and Disk numbers.")
    DONE = "Yandex profile connected"

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle(self.TITLE)
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(10)
        lay.addWidget(label(self.TITLE, "PageTitle"))
        lay.addWidget(label(self.LEAD, "PageLead", wrap=True))
        self.code = label("…", "Big", select=True)
        lay.addWidget(self.code)
        self.url = ""
        self.b_open = button("Open the page", "external", "Primary")
        self.b_open.setEnabled(False)
        self.b_open.clicked.connect(lambda: self.url and ctx.open_url(self.url))
        self.b_copy = button("Copy code", "copy")
        self.b_copy.setEnabled(False)
        self.b_copy.clicked.connect(lambda: ctx.copy(self.code.text(), "Code copied"))
        lay.addLayout(row(self.b_open, self.b_copy))
        self.status = label("Asking Yandex for a code…", "Muted", wrap=True)
        lay.addWidget(self.status)
        b_close = button("Close")
        b_close.clicked.connect(self.reject)
        lay.addLayout(row(None, b_close, stretch_last=True))
        self.bridge = _Bridge()
        self.bridge.code.connect(self._got_code)
        self.bridge.done.connect(self._done)
        self._stop = False
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        s = self.ctx.settings
        cid, secret = s["oauth_client_id"].strip(), s["oauth_client_secret"].strip()
        try:
            dc = yandex_api.request_device_code(cid)
            self.bridge.code.emit(dc)
            deadline = time.time() + int(dc.get("expires_in", 300))
            interval = max(3, int(dc.get("interval", 5)))
            while time.time() < deadline and not self._stop:
                time.sleep(interval)
                tok = yandex_api.poll_token(cid, secret, dc["device_code"])
                if "access_token" in tok:
                    yandex_api.save_token(tok)
                    self.bridge.done.emit(True, "Connected.")
                    return
            self.bridge.done.emit(False, "The code expired. Close this window and try again.")
        except yandex_api.ApiError as e:
            self.bridge.done.emit(False, str(e))

    def _got_code(self, dc: dict):
        self.code.setText(dc.get("user_code", ""))
        self.url = dc.get("verification_url", "https://oauth.yandex.com/device")
        self.b_open.setEnabled(True)
        self.b_copy.setEnabled(True)
        self.status.setText(f"Waiting for you to enter the code at {self.url} …")
        self.ctx.open_url(self.url)

    def _done(self, ok: bool, msg: str):
        self.status.setText(msg)
        if ok:
            self.ctx.log("info", self.DONE)
            QTimer.singleShot(600, self.accept)

    def reject(self):
        self._stop = True
        super().reject()


class ProfileCard(QWidget):
    """Avatar, name, login, e-mail and the account's Disk numbers."""

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        self.pic = QLabel()
        self.pic.setFixedSize(QSize(72, 72))
        lay.addWidget(self.pic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.name = label("", "Big")
        self.sub = label("", "Muted", select=True)
        self.disk = label("", "Muted", wrap=True)
        col.addWidget(self.name)
        col.addWidget(self.sub)
        col.addSpacing(4)
        col.addWidget(self.disk)
        lay.addLayout(col, 1)
        self.bridge = _Bridge()
        self.bridge.profile.connect(self._show)
        self.data: dict = {}

    def load(self):
        token = yandex_api.load_token()
        if not token:
            self._show({})
            return
        self.sub.setText("Loading your profile…")

        def work():
            try:
                self.bridge.profile.emit(yandex_api.profile(token))
            except yandex_api.ApiError as e:
                self.bridge.profile.emit({"error": str(e)})
        threading.Thread(target=work, daemon=True).start()

    def _show(self, d: dict):
        self.data = d
        c = self.ctx.colors
        if not d:
            self.pic.setPixmap(round_avatar("", 72, "?", c))
            self.name.setText("Profile not connected")
            self.sub.setText("Connect it to see your photo, name, e-mail and plan here.")
            self.disk.setText("")
            return
        if "error" in d:
            self.pic.setPixmap(round_avatar("", 72, "!", c))
            self.name.setText("Could not load the profile")
            self.sub.setText(d["error"])
            self.disk.setText("")
            return
        initials = "".join(w[0] for w in d.get("name", "").split()[:2]) or d.get("login", "?")[:1]
        self.pic.setPixmap(round_avatar(d.get("avatar_file", ""), 72, initials, c))
        self.name.setText(d.get("name") or d.get("login", ""))
        self.sub.setText(", ".join(x for x in (d.get("login", ""), d.get("email", "")) if x))
        if d.get("total"):
            plan = "Yandex 360 paid plan" if d.get("paid") else "Free plan"
            self.disk.setText(f"{plan}. {format_size(d.get('used'))} of {format_size(d.get('total'))} used, "
                              f"{format_size(d.get('trash'))} in the trash, files up to "
                              f"{format_size(d.get('max_file'))}.")
        elif d.get("disk_error"):
            self.disk.setText("Disk numbers unavailable: " + d["disk_error"] +
                              " (give the app the cloud_api:disk.info permission).")
