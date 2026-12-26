"""Shared widgets: page scaffold, sections, the storage/state ring."""
from __future__ import annotations

import math

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from .. import icons
from .. import status as S
from ..status import format_size
from ..i18n import t


def label(text: str = "", obj: str = "", wrap: bool = False, select: bool = False) -> QLabel:
    lb = QLabel(text)
    if obj:
        lb.setObjectName(obj)
    lb.setWordWrap(wrap)
    if select:
        lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lb


def rule() -> QFrame:
    f = QFrame()
    f.setObjectName("Rule")
    return f


def button(text: str, icon_name: str = "", kind: str = "", color: str = "", tip: str = "") -> QPushButton:
    b = QPushButton(text)
    if kind:
        b.setObjectName(kind)
    if icon_name:
        b.setIcon(icons.icon(icon_name, color or ("#FFFFFF" if kind == "Primary" else "#8D95A3"), 18))
        b.setIconSize(QSize(16, 16))
    if tip:
        b.setToolTip(tip)
    b.setCursor(Qt.PointingHandCursor)
    return b


class Page(QWidget):
    """Scrollable page with a title, a lead line and stacked sections."""
    key = ""
    title = ""
    lead = ""
    icon_name = "info"

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        body.setObjectName("Content")
        scroll.setWidget(body)
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(36, 28, 36, 28)
        self.body.setSpacing(10)
        head = QVBoxLayout()
        head.setSpacing(4)
        head.addWidget(label(self.title, "PageTitle"))
        if self.lead:
            head.addWidget(label(self.lead, "PageLead", wrap=True))
        self.body.addLayout(head)
        self.body.addSpacing(10)
        self.build()
        self.body.addStretch(1)

    def build(self) -> None:  # override
        pass

    def section(self, title: str, hint: str = "") -> QVBoxLayout:
        self.body.addSpacing(14)
        self.body.addWidget(label(title, "SectionTitle"))
        if hint:
            self.body.addWidget(label(hint, "SectionHint", wrap=True))
        box = QVBoxLayout()
        box.setSpacing(8)
        box.setContentsMargins(0, 6, 0, 0)
        self.body.addLayout(box)
        return box

    def on_show(self) -> None:  # override: refresh when page opens
        pass


def row(*widgets, stretch_last: bool = False, spacing: int = 8) -> QHBoxLayout:
    h = QHBoxLayout()
    h.setSpacing(spacing)
    for w in widgets:
        if w is None:
            h.addStretch(1)
        elif isinstance(w, int):
            h.addSpacing(w)
        elif hasattr(w, "addWidget") and not isinstance(w, QWidget):
            h.addLayout(w)
        else:
            h.addWidget(w)
    if not stretch_last and widgets and widgets[-1] is not None:
        h.addStretch(1)
    return h


class StateRing(QWidget):
    """Outer ring: storage used. Inner arc: sync progress. Centre: state."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 220)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.st = S.DaemonStatus()
        self.colors = {"line": "#323947", "text": "#E4E7EC", "muted": "#8D95A3"}
        self._spin = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def sizeHint(self) -> QSize:
        return QSize(240, 240)

    def set_colors(self, c: dict) -> None:
        self.colors = c
        self.update()

    def set_status(self, st: S.DaemonStatus) -> None:
        self.st = st
        working = st.state in S.WORKING_STATES or st.state == S.STARTING
        if working and not self._timer.isActive():
            self._timer.start(40)
        elif not working:
            self._timer.stop()
        self.update()

    def _tick(self):
        self._spin = (self._spin + 4) % 360
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = min(self.width(), self.height()) - 16
        r = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        state_color = QColor(icons.STATE_COLORS.get(self.st.state, "#8D95A3"))

        track = QPen(QColor(self.colors["line"]), 12, Qt.SolidLine, Qt.FlatCap)
        p.setPen(track)
        p.drawArc(r, 0, 360 * 16)
        frac = self.st.used_fraction
        if frac is not None:
            pen = QPen(state_color, 12, Qt.SolidLine, Qt.FlatCap)
            p.setPen(pen)
            p.drawArc(r, 90 * 16, -int(360 * 16 * max(frac, 0.004)))

        inner = r.adjusted(20, 20, -20, -20)
        working = self.st.state in S.WORKING_STATES or self.st.state == S.STARTING
        if working:
            pen = QPen(state_color, 3, Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            if self.st.progress_pct is not None:
                p.drawArc(inner, 90 * 16, -int(360 * 16 * self.st.progress_pct / 100))
            else:
                p.drawArc(inner, -self._spin * 16, 70 * 16)

        p.setPen(QColor(self.colors["text"]))
        f = QFont(self.font())
        f.setPointSizeF(16)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        title = self.st.title
        if self.st.state == S.BUSY and self.st.progress_pct is not None:
            title = f"{self.st.progress_pct:.0f}%"
        p.drawText(QRectF(r.x(), r.center().y() - 30, r.width(), 30), Qt.AlignHCenter | Qt.AlignBottom, t(title))
        f.setPointSizeF(9.5)
        f.setWeight(QFont.Normal)
        p.setFont(f)
        p.setPen(QColor(self.colors["muted"]))
        if self.st.state == S.BUSY and self.st.progress_pct is not None:
            sub = f"{format_size(self.st.progress_done)} of {format_size(self.st.progress_total)}"
        elif self.st.total:
            sub = f"{format_size(self.st.used)} of {format_size(self.st.total)}"
        else:
            sub = "Storage unknown"
        p.drawText(QRectF(r.x(), r.center().y() + 4, r.width(), 22), Qt.AlignHCenter | Qt.AlignTop, t(sub))
        p.end()


class StatusDot(QWidget):
    def __init__(self, size: int = 10, parent=None):
        super().__init__(parent)
        self._c = QColor("#8D95A3")
        self.setFixedSize(size, size)

    def set_state(self, state: str):
        self.set_color(icons.STATE_COLORS.get(state, "#8D95A3"))

    def set_color(self, color: str):
        self._c = QColor(color)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(self._c)
        p.drawEllipse(self.rect().adjusted(1, 1, -1, -1))
        p.end()


def ago(ts: float, now: float | None = None) -> str:
    import time
    now = now or time.time()
    d = max(0, now - ts)
    if d < 45:
        return "just now"
    if d < 3600:
        return f"{math.floor(d / 60) or 1} min ago"
    if d < 86400:
        return f"{math.floor(d / 3600)} h ago"
    if d < 86400 * 7:
        return f"{math.floor(d / 86400)} d ago"
    return time.strftime("%Y-%m-%d", time.localtime(ts))
