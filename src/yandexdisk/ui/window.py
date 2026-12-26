"""The control center window: sidebar + stacked pages."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow,
                               QStackedWidget, QVBoxLayout, QWidget)

from .. import icons
from ..i18n import t
from .pages.activity import ActivityPage, PublishedPage
from .pages.overview import OverviewPage
from .pages.stuck import StuckPage
from .pages.engine import EnginePage
from .pages.storage import StoragePage
from .pages.service_page import ServicePage
from .pages.daemonlog import DaemonLogPage
from .pages.settings_pages import (AccountPage, AppearancePage, ExclusionsPage, FoldersPage, GeneralPage,
                                   NetworkPage, NotificationsPage)
from .pages.tools import AboutPage, ConsolePage, DiagnosticsPage
from .actions import ActionHub
from .widgets import StatusDot, button, label

GROUPS = [
    ("", [OverviewPage, ActivityPage, StuckPage, StoragePage, PublishedPage]),
    ("Settings", [GeneralPage, EnginePage, ServicePage, AccountPage, FoldersPage, ExclusionsPage, NetworkPage, NotificationsPage,
                  AppearancePage]),
    ("Help", [DiagnosticsPage, DaemonLogPage, ConsolePage, AboutPage]),
]

PAGE_KEYS = [cls.key for _, classes in GROUPS for cls in classes]


class ControlCenter(QMainWindow):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.setWindowTitle("Yandex Disk")
        self.setWindowIcon(icons.app_icon())
        self.resize(1040, 720)
        self.setMinimumSize(820, 560)

        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.setCentralWidget(root)

        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(232)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 20, 0, 14)
        sv.setSpacing(0)

        brand = QHBoxLayout()
        brand.setContentsMargins(20, 0, 16, 14)
        brand.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(icons.app_icon().pixmap(34, 34))
        brand.addWidget(logo)
        bt = QVBoxLayout()
        bt.setSpacing(0)
        bt.addWidget(label("Yandex Disk", "Brand"))
        st = QHBoxLayout()
        st.setSpacing(6)
        self.dot = StatusDot(9)
        self.state_lbl = label("", "BrandSub")
        st.addWidget(self.dot)
        st.addWidget(self.state_lbl)
        st.addStretch(1)
        bt.addLayout(st)
        brand.addLayout(bt, 1)
        sv.addLayout(brand)
        self.search_btn = button("Search    Ctrl+K", "search", tip="Find any command or setting")
        self.search_btn.setObjectName("SideSearch")
        self.search_btn.clicked.connect(self.open_palette)
        sb = QHBoxLayout()
        sb.setContentsMargins(14, 0, 14, 10)
        sb.addWidget(self.search_btn)
        sv.addLayout(sb)

        self.nav = QListWidget()
        self.nav.setIconSize(QSize(18, 18))
        self.nav.setFocusPolicy(Qt.StrongFocus)
        sv.addWidget(self.nav, 1)
        sv.addWidget(label("Not affiliated with Yandex", "Faint"), 0, Qt.AlignHCenter)

        self.stack = QStackedWidget()
        self.pages = {}
        self._rows = {}
        for group, classes in GROUPS:
            if group:
                head = QListWidgetItem(t(group))
                head.setFlags(Qt.NoItemFlags)
                head.setSizeHint(QSize(200, 34))
                f = head.font()
                f.setPointSizeF(f.pointSizeF() * 0.88)
                head.setFont(f)
                self.nav.addItem(head)
            for cls in classes:
                page = cls(ctx)
                self.pages[cls.key] = page
                self.stack.addWidget(page)
                it = QListWidgetItem(icons.icon(cls.icon_name, "#8D95A3", 18), t(cls.title))
                it.setData(Qt.UserRole, cls.key)
                it.setSizeHint(QSize(200, 34))
                self.nav.addItem(it)
                self._rows[cls.key] = self.nav.count() - 1
        self.nav.currentItemChanged.connect(self._nav_changed)

        h.addWidget(side)
        h.addWidget(self.stack, 1)

        self.hub = ActionHub(ctx, self)
        self.hub.build_menubar(self.menuBar())
        ctx.daemon.stateChanged.connect(lambda *_: self.hub.update_states())
        ctx.serviceChanged.connect(lambda *_: self.hub.update_states())
        ctx.stuckChanged.connect(lambda *_: self.hub.update_states())

        ctx.daemon.statusChanged.connect(self._status)
        ctx.themeChanged.connect(self._recolor)
        self._status(ctx.daemon.status)
        geo = ctx.settings["window_geometry"]
        if geo:
            self.restoreGeometry(QByteArray.fromBase64(geo.encode()))
        self.show_page(ctx.settings["last_page"] if ctx.settings["last_page"] in self.pages else "overview")

    def _recolor(self, c: dict):
        self.search_btn.setIcon(icons.icon("search", c["muted"], 18))
        for key, row in self._rows.items():
            cls_icon = self.pages[key].icon_name
            self.nav.item(row).setIcon(icons.icon(cls_icon, c["muted"], 18))
        self.nav.setStyleSheet(f"QListWidget::item:!selectable {{ color: {c['faint']}; padding-left: 12px; }}")

    def _status(self, st):
        self.dot.set_state(st.state)
        text = st.title
        if st.progress_pct is not None and st.state == "busy":
            text = f"Syncing {st.progress_pct:.0f}%"
        self.state_lbl.setText(text)

    def _nav_changed(self, cur, _prev):
        if cur is None:
            return
        key = cur.data(Qt.UserRole)
        if key and key in self.pages:
            page = self.pages[key]
            self.stack.setCurrentWidget(page)
            page.on_show()
            self.ctx.settings.set("last_page", key)

    def open_palette(self):
        from .palette import Palette
        if not self.isVisible():
            self.ctx.show_page(None)
        Palette(self).exec()

    def _recolor_menu(self):
        self.hub.build_menubar(self.menuBar())

    def show_page(self, key: str):
        if key in self._rows:
            self.nav.setCurrentRow(self._rows[key])
            page = self.pages[key]
            if self.stack.currentWidget() is page:
                page.on_show()

    def closeEvent(self, e):
        self.ctx.settings.set("window_geometry", bytes(self.saveGeometry().toBase64()).decode())
        e.ignore()
        self.hide()
