from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout,
                               QWidget)

from ... import diagnostics, icons
from ... import status as S
from ...status import format_size
from ...i18n import t
from ..widgets import Page, StateRing, ago, button, label, row

DESCRIPTIONS = {
    S.IDLE: "Everything is synced. Changes on this computer and on the web are picked up automatically.",
    S.BUSY: "Files are being uploaded or downloaded.",
    S.INDEX: "Local files are being scanned for changes.",
    S.STARTING: "The sync daemon is starting.",
    S.PAUSED: "Sync is paused.",
    S.NO_NET: "No connection to Yandex. Sync resumes on its own when the network is back.",
    S.ERROR: "The daemon reported an error. Open Diagnostics to find the cause.",
    S.STOPPED: "Sync is stopped. Nothing is uploaded or downloaded until you start it.",
    S.MISSING: "The Yandex Disk console client is not installed on this computer.",
    S.UNKNOWN: "Waiting for the first status report.",
}


class OverviewPage(Page):
    key = "overview"
    title = "Overview"
    lead = ""
    icon_name = "overview"

    def build(self):
        ctx = self.ctx
        # banner for problems
        self.banner = QFrame()
        self.banner.setObjectName("BannerErr")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(14, 10, 14, 10)
        self.banner_text = label("", wrap=True, select=True)
        self.banner_btn = button("Fix this")
        self.banner_btn.clicked.connect(self._banner_action)
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(self.banner_btn)
        self.banner.hide()
        self.body.addWidget(self.banner)

        top = QHBoxLayout()
        top.setSpacing(32)
        self.ring = StateRing()
        top.addWidget(self.ring, 0, Qt.AlignTop)

        right = QVBoxLayout()
        right.setSpacing(6)
        self.state_title = label("", "Big")
        self.state_desc = label("", "Muted", wrap=True)
        right.addWidget(self.state_title)
        right.addWidget(self.state_desc)
        right.addSpacing(10)

        grid = QGridLayout()
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(10)
        self.stats = {}
        for i, (key, text) in enumerate([("used", "Used"), ("available", "Free"), ("total", "Total"),
                                         ("trash", "In trash"), ("max_file", "Largest file allowed"),
                                         ("checked", "Last checked")]):
            box = QVBoxLayout()
            box.setSpacing(0)
            v = label("—", "StatValue")
            box.addWidget(v)
            box.addWidget(label(text, "StatLabel"))
            self.stats[key] = v
            grid.addLayout(box, i // 3, i % 3)
        right.addLayout(grid)
        right.addSpacing(12)

        self.folder_lbl = label("", "Muted", select=True)
        right.addWidget(self.folder_lbl)
        right.addSpacing(8)

        self.btn_toggle = button("Start sync", "play", "Primary")
        self.btn_toggle.clicked.connect(ctx.toggle_daemon)
        self.btn_sync = button("Sync now", "sync")
        self.btn_sync.clicked.connect(lambda: ctx.daemon.sync())
        self.btn_folder = button("Open folder", "folder")
        self.btn_folder.clicked.connect(ctx.open_sync_folder)
        self.btn_web = button("Open on the web", "external")
        self.btn_web.clicked.connect(lambda: ctx.open_url("https://disk.yandex.com/client/disk"))
        right.addLayout(row(self.btn_toggle, self.btn_sync, self.btn_folder, self.btn_web))
        right.addStretch(1)
        top.addLayout(right, 1)
        self.body.addLayout(top)

        box = self.section("Recently synced", "Double-click an item to open it.")
        self.recent = QListWidget()
        self.recent.setMinimumHeight(220)
        self.recent.itemDoubleClicked.connect(lambda it: ctx.open_item(it.data(Qt.UserRole)))
        box.addWidget(self.recent)
        more = button("Show all activity", kind="Flat")
        more.clicked.connect(lambda: ctx.show_page("activity"))
        box.addLayout(row(more))

        ctx.daemon.statusChanged.connect(self.update_status)
        ctx.historyChanged.connect(self.update_recent)
        ctx.themeChanged.connect(self.ring.set_colors)
        ctx.stuckChanged.connect(lambda _l: self.update_status(ctx.daemon.status))
        ctx.healer.finished.connect(lambda _r: self.update_status(ctx.daemon.status))
        self.ring.set_colors(ctx.colors)
        self.update_status(ctx.daemon.status)
        self.update_recent()

    def _banner_action(self):
        act = self.banner_btn.property("action")
        if act == "engine":
            self.ctx.show_page("engine")
        elif act == "login":
            self.ctx.login()
        elif act == "stuck":
            self.ctx.show_page("stuck")
        else:
            self.ctx.show_page("diagnostics")

    def update_status(self, st: S.DaemonStatus):
        self.ring.set_status(st)
        self.state_title.setText(st.title)
        desc = DESCRIPTIONS.get(st.state, "")
        if st.state == S.BUSY and st.progress_total:
            desc = (f"Transferring {format_size(st.progress_done)} of {format_size(st.progress_total)}"
                    f" ({st.progress_pct or 0:.0f}%).")
        if self.ctx.healer.running:
            desc = "Uploading refused files again. The rest of the folder keeps syncing."
        elif st.state == S.ERROR and self.ctx.stuck:
            desc = ("The server refuses some files. " + ("They are uploaded again automatically."
                    if self.ctx.settings["auto_repair"] else "Repair them on the Stuck files page."))
        self.state_desc.setText(desc)
        for key in ("used", "available", "total", "trash", "max_file"):
            self.stats[key].setText(format_size(getattr(st, key)))
        self.stats["checked"].setText(time.strftime("%H:%M:%S", time.localtime(self.ctx.daemon.last_check))
                                      if self.ctx.daemon.last_check else "—")
        folder = st.path or self.ctx.sync_dir()
        self.folder_lbl.setText(f"Folder  {folder}")

        running = st.running or st.state == S.STARTING
        self.btn_toggle.setText("Stop sync" if running else "Start sync")
        self.btn_toggle.setIcon(icons.icon("stop" if running else "play", "#FFFFFF", 18))
        self.btn_toggle.setEnabled(st.state != S.MISSING)
        self.btn_sync.setEnabled(st.running)

        problem = None
        if st.state == S.MISSING:
            problem = ("Yandex's daemon is not installed on this computer. Use the app's own engine instead, or install "
                       "the daemon there.", "Choose the sync engine", "engine")
        elif self.ctx.daemon.by_engine:
            if st.errors:
                problem = ("The engine reports: " + "; ".join(st.errors), "Open Sync engine", "engine")
        elif not self.ctx.signed_in():
            problem = ("You are not signed in to Yandex. Sign in so the daemon can sync your files.",
                       "Sign in", "login")
        elif self.ctx.stuck and not self.ctx.healer.running:
            n = len(self.ctx.stuck)
            first = self.ctx.stuck[0].path
            waiting = any(self.ctx.auto_state(f)[0] for f in self.ctx.stuck) and self.ctx.settings["auto_repair"]
            problem = (f"{n} file{'s are' if n > 1 else ' is'} refused by the server: {first}"
                       + (f" and {n - 1} more" if n > 1 else "") + ". "
                       + ("The automatic repair uploads them again in a moment." if waiting
                          else "A repair uploads them again in full."), "Show stuck files", "stuck")
        elif st.errors:
            problem = ("The daemon reports: " + "; ".join(st.errors)
                       + (f" at {st.error_path}" if st.error_path else ""), "Open diagnostics", "diag")
        if problem:
            self.banner_text.setText(problem[0])
            self.banner_btn.setText(problem[1])
            self.banner_btn.setProperty("action", problem[2])
            self.banner.show()
        else:
            self.banner.hide()

    def update_recent(self):
        self.recent.clear()
        base = self.ctx.sync_dir()
        for entry in self.ctx.history.items[:12]:
            path = entry["path"]
            name = os.path.basename(path.rstrip("/")) or path
            parent = os.path.dirname(path)
            it = QListWidgetItem(icons.icon("folder" if entry["kind"] == "dir" else "file", "#8D95A3"),
                                 t(f"{name}      in {parent or 'the root folder'}, {ago(entry['time'])}"))
            it.setData(Qt.UserRole, os.path.join(base, path))
            it.setToolTip(os.path.join(base, path))
            self.recent.addItem(it)
        if not self.ctx.history.items:
            it = QListWidgetItem(t("Nothing synced yet. Items appear here as the daemon reports them."))
            it.setFlags(Qt.NoItemFlags)
            self.recent.addItem(it)

    def on_show(self):
        self.update_recent()
