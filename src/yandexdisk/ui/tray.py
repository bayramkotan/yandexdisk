"""System tray icon and its menu."""
from __future__ import annotations

import os

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QMenu, QSystemTrayIcon

from .. import icons, profiles
from .. import status as S
from ..status import format_size

SETTINGS_ENTRIES = [
    ("general", "General", "general"),
    ("engine", "Sync engine", "sync"),
    ("service", "Background service", "restart"),
    ("account", "Account", "account"),
    ("folders", "Folders and sync mode", "folder"),
    ("exclusions", "Excluded folders", "exclude"),
    ("network", "Network and proxy", "network"),
    ("notifications", "Notifications", "bell"),
    ("appearance", "Appearance", "appearance"),
]


class Tray(QSystemTrayIcon):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._frame = 0
        self._anim = QTimer(self)
        self._anim.timeout.connect(self._animate)
        self.menu = QMenu()
        self._build()
        self.setContextMenu(self.menu)
        self.activated.connect(self._activated)
        self.messageClicked.connect(lambda: ctx.show_page("about") if ctx.updater.available else ctx.show_page(None))
        self.menu.aboutToShow.connect(self._refresh_dynamic)
        ctx.daemon.statusChanged.connect(self._status)
        ctx.daemon.busyChanged.connect(lambda busy: self.a_toggle.setEnabled(not busy))
        ctx.stuckChanged.connect(lambda _l: self._status(ctx.daemon.status))
        self._status(ctx.daemon.status)

    def _ic(self, name: str):
        return icons.icon(name, self.ctx.colors["muted"], 18)

    def _act(self, menu: QMenu, text: str, icon: str = "", slot=None, enabled=True) -> QAction:
        a = QAction(text, menu)
        if icon:
            a.setIcon(self._ic(icon))
        if slot:
            a.triggered.connect(slot)
        a.setEnabled(enabled)
        menu.addAction(a)
        return a

    def _build(self):
        ctx = self.ctx
        m = self.menu
        m.clear()
        self.h_state = self._act(m, "", enabled=False)
        self.h_usage = self._act(m, "", enabled=False)
        self.h_progress = self._act(m, "", enabled=False)
        self.h_error = self._act(m, "", "warn", lambda: ctx.show_page("diagnostics"))
        self.a_stuck = self._act(m, "", "upload", lambda: ctx.show_page("stuck"))
        m.addSeparator()

        self.a_toggle = self._act(m, "Start sync", "play", ctx.toggle_daemon)
        self.a_sync = self._act(m, "Sync now", "sync", lambda: ctx.daemon.sync())
        self.a_restart = self._act(m, "Restart daemon", "restart", lambda: ctx.daemon.restart())
        m.addSeparator()

        self._act(m, "Open Yandex Disk folder", "folder", ctx.open_sync_folder)
        self._act(m, "Open on the web", "external", lambda: ctx.open_url("https://disk.yandex.com/client/disk"))
        self.recent_menu = m.addMenu(self._ic("activity"), "Recently synced")
        self.links_menu = m.addMenu(self._ic("link"), "Public links")
        m.addSeparator()

        self._act(m, "Check for problems", "diagnostics", lambda: ctx.show_page("diagnostics"))
        self._act(m, "Stuck files", "warn", lambda: ctx.show_page("stuck"))
        self._act(m, "Commands and log", "log", lambda: ctx.show_page("console"))
        sm = m.addMenu(self._ic("general"), "Settings")
        for key, text, ic in SETTINGS_ENTRIES:
            self._act(sm, text, ic, lambda _=False, k=key: ctx.show_page(k))
        self.accounts_menu = m.addMenu(self._ic("account"), "Accounts")
        self._fill_accounts()
        self.a_dnd = QAction("Do not disturb", m)
        self.a_dnd.setCheckable(True)
        self.a_dnd.setChecked(bool(ctx.settings["do_not_disturb"]))
        self.a_dnd.toggled.connect(lambda v: ctx.settings.set("do_not_disturb", bool(v)))
        m.addAction(self.a_dnd)
        m.addSeparator()

        self.a_update = self._act(m, "", "upload", lambda: ctx.show_page("about"))
        self.a_update.setVisible(False)
        self._act(m, "Open control center", "window", lambda: ctx.show_page(None))
        self._act(m, "Search actions and settings…", "search", lambda: ctx.window.open_palette())
        self._act(m, "About", "about", lambda: ctx.show_page("about"))
        qm = m.addMenu(self._ic("quit"), "Quit")
        self._act(qm, "Quit, keep syncing", "", lambda: ctx.quit(stop_daemon=False))
        self._act(qm, "Quit and stop sync", "", lambda: ctx.quit(stop_daemon=True))
        self._fill_recent()
        self._fill_links()

    # ------------------------------------------------------------ dynamic bits
    def _fill_recent(self):
        ctx = self.ctx
        rm = self.recent_menu
        rm.clear()
        n = int(ctx.settings["recent_in_menu"])
        items = ctx.history.items[:n]
        base = ctx.sync_dir()
        for e in items:
            full = os.path.join(base, e["path"])
            name = os.path.basename(e["path"].rstrip("/")) or e["path"]
            sub = rm.addMenu(self._ic("folder" if e["kind"] == "dir" else "file"), name)
            self._act(sub, "Open", "file", lambda _=False, p=full: ctx.open_item(p))
            self._act(sub, "Show in folder", "folder", lambda _=False, p=full: ctx.reveal(p))
            self._act(sub, "Copy public link", "link", lambda _=False, p=full: ctx.publish_path(p))
            self._act(sub, "Copy path", "copy", lambda _=False, p=full: ctx.copy(p, "Path copied"))
        if not items:
            self._act(rm, "Nothing synced yet", enabled=False)
        rm.addSeparator()
        self._act(rm, "Show all activity", "activity", lambda: ctx.show_page("activity"))

    def _fill_links(self):
        ctx = self.ctx
        lm = self.links_menu
        lm.clear()
        self._act(lm, "Share a file", "upload", self._share_file)
        self._act(lm, "Share a folder", "folder", self._share_dir)
        lm.addSeparator()
        for e in ctx.published.items[:8]:
            name = os.path.basename(e["path"].rstrip("/")) or e["path"]
            self._act(lm, f"Copy link: {name}", "copy", lambda _=False, u=e["url"]: ctx.copy(u, "Link copied"))
        lm.addSeparator()
        self._act(lm, "Manage public links", "link", lambda: ctx.show_page("published"))

    def _fill_accounts(self):
        ctx, am = self.ctx, self.accounts_menu
        am.clear()
        for name in profiles.names():
            a = self._act(am, profiles.title(name), "", lambda _=False, n=name: n != ctx.account
                          and ctx.switch_account(n))
            a.setCheckable(True)
            a.setChecked(name == ctx.account)
        am.addSeparator()
        self._act(am, "Add an account…", "plus", lambda: (ctx.show_page("account"), ctx.add_account()))

    def _share_file(self):
        p, _ = QFileDialog.getOpenFileName(None, "Share a file", self.ctx.sync_dir())
        if p:
            self.ctx.publish_path(p)

    def _share_dir(self):
        p = QFileDialog.getExistingDirectory(None, "Share a folder", self.ctx.sync_dir())
        if p:
            self.ctx.publish_path(p)

    def _refresh_dynamic(self):
        self._fill_recent()
        self._fill_links()
        self._fill_accounts()
        self.a_dnd.setChecked(bool(self.ctx.settings["do_not_disturb"]))

    def set_update(self, version: str):
        self.a_update.setText(f"Update to {version}" if version else "")
        self.a_update.setVisible(bool(version))

    def rebuild(self):
        self._build()
        self._status(self.ctx.daemon.status)

    def _status(self, st: S.DaemonStatus):
        running = st.running or st.state == S.STARTING
        self.h_state.setText(f"Yandex Disk: {st.title.lower()}")
        if st.total:
            pct = f" ({st.used_fraction * 100:.0f}%)" if st.used_fraction is not None else ""
            self.h_usage.setText(f"{format_size(st.used)} of {format_size(st.total)} used{pct}")
            self.h_usage.setVisible(True)
        else:
            self.h_usage.setVisible(False)
        if st.state == S.BUSY and st.progress_total:
            self.h_progress.setText(f"Transferring {format_size(st.progress_done)} of "
                                    f"{format_size(st.progress_total)} ({st.progress_pct or 0:.0f}%)")
            self.h_progress.setVisible(True)
        else:
            self.h_progress.setVisible(False)
        err = st.errors[-1] if st.errors else ""
        where = f" at {os.path.basename(st.error_path)}" if st.error_path else ""
        self.h_error.setText(f"Error: {err}{where}" if err else "")
        self.h_error.setVisible(bool(err))
        n = len(self.ctx.stuck)
        self.a_stuck.setText(f"Stuck files ({n})" if n else "")
        self.a_stuck.setVisible(bool(n))

        self.a_toggle.setText("Stop sync" if running else "Start sync")
        self.a_toggle.setIcon(self._ic("stop" if running else "play"))
        self.a_toggle.setEnabled(st.state != S.MISSING)
        self.a_sync.setEnabled(st.running)
        self.a_restart.setEnabled(st.running)

        working = st.state in S.WORKING_STATES or st.state == S.STARTING
        if working and not self._anim.isActive():
            self._anim.start(220)
        elif not working:
            self._anim.stop()
        self._set_icon(st)
        tip = f"Yandex Disk: {st.title}"
        if self.ctx.account:
            tip = f"{self.ctx.account}: {st.title}"
        if self.ctx.settings["show_percent_in_tooltip"] and st.state == S.BUSY and st.progress_pct is not None:
            tip += f" {st.progress_pct:.0f}%"
        if st.total:
            tip += f"\n{format_size(st.used)} of {format_size(st.total)} used"
        if err:
            tip += f"\n{err}" + (f": {st.error_path}" if st.error_path else "")
        self.setToolTip(tip)

    def _set_icon(self, st: S.DaemonStatus):
        self.setIcon(icons.tray_icon(st.state, self.ctx.settings["tray_style"], frame=self._frame))

    def _animate(self):
        self._frame = (self._frame + 1) % 8
        self._set_icon(self.ctx.daemon.status)

    def _activated(self, reason):
        ctx = self.ctx
        if reason == QSystemTrayIcon.Trigger:
            action = ctx.settings["left_click"]
            if action == "menu":
                self.menu.popup(self.geometry().center())
            elif action == "sync":
                ctx.daemon.sync()
            else:
                ctx.toggle_window()
        elif reason == QSystemTrayIcon.MiddleClick:
            action = ctx.settings["middle_click"]
            if action == "sync":
                ctx.daemon.sync()
            elif action == "folder":
                ctx.open_sync_folder()
