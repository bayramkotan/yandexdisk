"""Every command of the app in one place: the window menu bar, keyboard shortcuts
and the search palette (Ctrl+K) are all built from this list."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable

from PySide6.QtCore import QObject
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QFileDialog, QMenu, QMenuBar, QMessageBox

from .. import autostart, diagnostics, icons, repair, service, shortcuts
from .. import status as S


@dataclass
class Cmd:
    key: str
    text: str
    menu: str
    run: Callable[[], None]
    icon: str = ""
    shortcut: str = ""
    keywords: str = ""
    checkable: bool = False
    checked: Callable[[], bool] | None = None
    enabled: Callable[[], bool] | None = None
    submenu: str = ""
    action: QAction | None = field(default=None, repr=False)


MENUS = ["File", "Sync", "Service", "Tools", "Settings", "Help"]


class ActionHub(QObject):
    def __init__(self, ctx, window):
        super().__init__(window)
        self.ctx = ctx
        self.win = window
        self.cmds: list[Cmd] = []
        self._define()
        self._make_actions()

    # ------------------------------------------------------------ commands
    def _define(self):
        c, ctx = self._add, self.ctx
        svc = lambda: ctx.service_state  # noqa: E731

        # File
        c("open_folder", "Open Yandex Disk folder", "File", ctx.open_sync_folder, "folder", "Ctrl+O", "local files")
        c("open_web", "Open Yandex Disk on the web", "File",
          lambda: ctx.open_url("https://disk.yandex.com/client/disk"), "external", "Ctrl+Shift+O", "browser")
        c("share_file", "Share a file…", "File", self._share_file, "upload", "Ctrl+Shift+U", "public link publish")
        c("share_folder", "Share a folder…", "File", self._share_folder, "folder", "", "public link publish")
        c("links", "Manage public links", "File", lambda: ctx.show_page("published"), "link", "", "unpublish")
        c("-", "", "File", None)
        c("close", "Close window", "File", self.win.close, "window", "Ctrl+W", "hide tray")
        c("quit", "Quit, keep syncing", "File", lambda: ctx.quit(stop_daemon=False), "quit", "Ctrl+Q", "exit")
        c("quit_stop", "Quit and stop sync", "File", lambda: ctx.quit(stop_daemon=True), "quit", "Ctrl+Shift+Q", "exit")

        # Sync
        c("toggle", "Start sync", "Sync", ctx.toggle_daemon, "play", "Ctrl+Shift+P", "stop pause resume daemon",
          enabled=lambda: ctx.daemon.status.state != S.MISSING)
        c("sync_now", "Sync now", "Sync", lambda: ctx.daemon.sync(), "sync", "F5", "refresh force",
          enabled=lambda: ctx.daemon.status.running)
        c("restart", "Restart the daemon", "Sync", lambda: ctx.daemon.restart(), "restart", "Ctrl+Shift+R", "reload",
          enabled=lambda: ctx.daemon.status.running)
        c("-", "", "Sync", None)
        c("fix_one", "Fix stuck files one by one", "Sync", lambda: self._fix_now(one_by_one=True), "upload", "",
          "repair sequential each", enabled=lambda: bool(ctx.stuck) and not ctx.repairer.running)
        c("fix", "Fix stuck files", "Sync", self._fix_now, "upload", "Ctrl+R", "repair re-upload server failure error",
          enabled=lambda: bool(ctx.stuck) and not ctx.repairer.running)
        c("stuck_page", "Show stuck files", "Sync", lambda: ctx.show_page("stuck"), "warn", "", "repair")
        c("auto_repair", "Fix stuck files automatically", "Sync", lambda: self._flip("auto_repair"), "",
          "", "repair automatic", checkable=True, checked=lambda: bool(ctx.settings["auto_repair"]))
        c("restore_parked", "Put back parked files", "Sync", self._restore_parked, "restart", "", "repair restore",
          enabled=lambda: bool(repair.load_sessions()) and not ctx.repairer.running)
        c("-", "", "Sync", None)
        c("activity", "Show activity", "Sync", lambda: ctx.show_page("activity"), "activity", "Ctrl+H", "history recent")
        c("exclusions", "Exclude folders…", "Sync", lambda: ctx.show_page("exclusions"), "exclude", "", "ignore skip")

        # Service
        c("svc_toggle", "Run as a service at system start", "Service", self._svc_toggle, "", "", "systemd boot autostart",
          checkable=True, checked=lambda: svc().installed and svc().enabled, enabled=lambda: svc().available)
        c("svc_linger", "Start at boot, before login", "Service", self._svc_linger, "", "", "linger loginctl",
          checkable=True, checked=lambda: svc().linger,
          enabled=lambda: svc().available and svc().installed and svc().enabled)
        c("-", "", "Service", None)
        c("svc_start", "Start the service", "Service", lambda: self._svc_ctl("start"), "play", "", "systemctl",
          enabled=lambda: svc().installed and not svc().running)
        c("svc_stop", "Stop the service", "Service", lambda: self._svc_ctl("stop"), "stop", "", "systemctl",
          enabled=lambda: svc().installed and svc().running)
        c("svc_restart", "Restart the service", "Service", lambda: self._svc_ctl("restart"), "restart", "", "systemctl",
          enabled=lambda: svc().installed)
        c("svc_log", "Show the service log", "Service", lambda: ctx.show_page("service"), "log", "", "journalctl")
        c("-", "", "Service", None)
        c("take_over", "Let the service handle everything", "Service", self._take_over, "check", "",
          "indicator yandex-disk-indicator single one instance", enabled=lambda: svc().available)
        c("quit_others", "Quit other Yandex Disk apps", "Service", self._quit_others, "quit", "",
          "indicator yandex-disk-indicator", enabled=lambda: bool(diagnostics.scan_processes()[1]))
        c("svc_page", "Service settings", "Service", lambda: ctx.show_page("service"), "restart", "", "systemd")

        # Tools
        for kind, text in [("folder", "Yandex Disk folder"), ("app", "Control center"), ("service", "Service page")]:
            c(f"sc_{kind}", text, "Tools", lambda k=kind: self._shortcut(k), "", "", "desktop shortcut icon",
              checkable=True, checked=lambda k=kind: shortcuts.exists(k), submenu="Desktop shortcuts")
        c("sc_all", "Create all shortcuts", "Tools", lambda: self._shortcuts_all(True), "plus", "",
          "desktop shortcut icon", submenu="Desktop shortcuts")
        c("sc_none", "Remove all shortcuts", "Tools", lambda: self._shortcuts_all(False), "minus", "",
          "desktop shortcut icon", submenu="Desktop shortcuts")
        c("menu_entry", "Add to the application menu", "Tools", self._menu_entry, "window", "", "launcher desktop file")
        c("login_start", "Open this app when I log in", "Tools", self._login_start, "", "", "autostart tray",
          checkable=True, checked=autostart.is_enabled)
        c("-", "", "Tools", None)
        c("diag", "Check for problems", "Tools", lambda: ctx.show_page("diagnostics"), "diagnostics", "Ctrl+D",
          "diagnostics doctor health")
        c("copy_report", "Copy the diagnostics report", "Tools", self._copy_report, "copy", "", "doctor")
        c("-", "", "Tools", None)
        c("daemon_log", "Daemon log (live)", "Tools", lambda: ctx.show_page("daemonlog"), "log", "Ctrl+Shift+L",
          "core.log server requests answers http")
        c("console", "Commands and log", "Tools", lambda: ctx.show_page("console"), "log", "Ctrl+L", "terminal")
        c("run_cmd", "Run a daemon command…", "Tools", self._run_cmd, "play", "Ctrl+E", "console terminal cli")
        c("clear_log", "Clear the log", "Tools", self._clear_log, "trash", "Ctrl+Shift+Del", "delete erase")
        c("open_log", "Open the log file", "Tools", self._open_log, "file", "", "")

        # Settings: one entry per page
        for i, (key, title, ic) in enumerate([
                ("general", "General", "general"), ("service", "Background service", "restart"),
                ("account", "Account", "account"), ("folders", "Folders and sync mode", "folder"),
                ("exclusions", "Excluded folders", "exclude"), ("network", "Network and proxy", "network"),
                ("notifications", "Notifications", "bell"), ("appearance", "Appearance", "appearance")]):
            c(f"page_{key}", title, "Settings", lambda k=key: ctx.show_page(k), ic, f"Ctrl+{i + 1}", "settings")
        c("-", "", "Settings", None)
        c("dnd", "Do not disturb", "Settings", lambda: self._flip("do_not_disturb"), "", "", "notifications quiet",
          checkable=True, checked=lambda: bool(ctx.settings["do_not_disturb"]))

        # Help
        c("search", "Search actions and settings…", "Help", self.win.open_palette, "search", "Ctrl+K", "find command")
        c("keys", "Keyboard shortcuts", "Help", self._show_keys, "general", "Ctrl+/", "hotkeys")
        c("-", "", "Help", None)
        c("help_web", "Yandex Disk for Linux help", "Help",
          lambda: ctx.open_url("https://yandex.com/support/disk-desktop-linux/"), "external", "", "docs manual")
        c("report", "Report a problem", "Help",
          lambda: ctx.open_url("https://github.com/bayramkotan/yandexdisk/issues/new"), "external", "", "bug issue")
        c("updates", "Check for updates", "Help", lambda: ctx.show_page("about"), "sync", "", "version pypi")
        c("about", "About", "Help", lambda: ctx.show_page("about"), "about", "F1", "version")

    def _add(self, key, text, menu, run, icon="", shortcut="", keywords="", **kw):
        self.cmds.append(Cmd(key, text, menu, run, icon, shortcut, keywords, **kw))

    def _make_actions(self):
        for cmd in self.cmds:
            if cmd.key == "-":
                continue
            a = QAction(cmd.text, self.win)
            if cmd.icon:
                a.setIcon(icons.icon(cmd.icon, self.ctx.colors["muted"], 18))
            if cmd.shortcut:
                a.setShortcut(QKeySequence(cmd.shortcut))
                a.setShortcutVisibleInContextMenu(True)
            a.setCheckable(cmd.checkable)
            a.triggered.connect(lambda _=False, c=cmd: c.run())
            self.win.addAction(a)          # shortcuts work even when the menu bar is hidden
            cmd.action = a

    def build_menubar(self, bar: QMenuBar):
        bar.clear()
        menus: dict[str, QMenu] = {}
        subs: dict[tuple[str, str], QMenu] = {}
        for name in MENUS:
            m = bar.addMenu(name)
            m.aboutToShow.connect(self.update_states)
            menus[name] = m
        for cmd in self.cmds:
            m = menus[cmd.menu]
            if cmd.key == "-":
                m.addSeparator()
                continue
            if cmd.submenu:
                sm = subs.get((cmd.menu, cmd.submenu))
                if sm is None:
                    sm = m.addMenu(icons.icon("window", self.ctx.colors["muted"], 18), cmd.submenu)
                    sm.aboutToShow.connect(self.update_states)
                    subs[(cmd.menu, cmd.submenu)] = sm
                sm.addAction(cmd.action)
            else:
                m.addAction(cmd.action)
        self.update_states()

    def update_states(self):
        ctx = self.ctx
        for cmd in self.cmds:
            a = cmd.action
            if a is None:
                continue
            if cmd.checked is not None:
                a.blockSignals(True)
                a.setChecked(bool(cmd.checked()))
                a.blockSignals(False)
            if cmd.enabled is not None:
                try:
                    a.setEnabled(bool(cmd.enabled()))
                except Exception:  # noqa: BLE001
                    a.setEnabled(True)
        st = ctx.daemon.status
        running = st.running or st.state == S.STARTING
        t = self.get("toggle")
        t.setText("Stop sync" if running else "Start sync")
        t.setIcon(icons.icon("stop" if running else "play", ctx.colors["muted"], 18))
        n = len(ctx.stuck)
        self.get("fix").setText(f"Fix stuck files ({n})" if n else "Fix stuck files")

    def get(self, key: str) -> QAction:
        for cmd in self.cmds:
            if cmd.key == key:
                return cmd.action
        raise KeyError(key)

    def entries(self) -> list[Cmd]:
        self.update_states()
        return [c for c in self.cmds if c.key != "-"]

    # ------------------------------------------------------------ handlers
    def _flip(self, key: str):
        self.ctx.settings.set(key, not bool(self.ctx.settings[key]))
        self.update_states()

    def _share_file(self):
        p, _ = QFileDialog.getOpenFileName(self.win, "Share a file", self.ctx.sync_dir())
        if p:
            self.ctx.publish_path(p)

    def _share_folder(self):
        p = QFileDialog.getExistingDirectory(self.win, "Share a folder", self.ctx.sync_dir())
        if p:
            self.ctx.publish_path(p)

    def _fix_now(self, one_by_one: bool = False):
        ctx = self.ctx
        ctx.refresh_stuck(force=True)
        paths = [s.path for s in ctx.stuck if s.exists]
        ctx.show_page("stuck")
        if not paths:
            QMessageBox.information(self.win, "Fix stuck files", "No stuck files on this computer right now.")
            return
        err = ctx.repairer.start(paths, one_by_one=one_by_one)
        if err:
            QMessageBox.warning(self.win, "Fix stuck files", err)

    def _restore_parked(self):
        n = 0
        for s in repair.load_sessions():
            restored, _ = repair.restore(s)
            n += len(restored)
        self.ctx.log("info", f"Put back {n} parked files")
        self.ctx.stuckChanged.emit(self.ctx.stuck)
        QMessageBox.information(self.win, "Parked files", f"Put back {n} files.")

    def _svc_toggle(self):
        on = not (self.ctx.service_state.installed and self.ctx.service_state.enabled)
        err = self.ctx.set_service(on)
        if err:
            QMessageBox.warning(self.win, "Background service", err)
        self.update_states()

    def _svc_linger(self):
        ok, out = service.set_linger(not self.ctx.service_state.linger)
        if not ok:
            QMessageBox.warning(self.win, "Start at boot",
                                f"{out}\n\nRun this once in a terminal:\n{service.LINGER_FIX}")
        self.ctx.refresh_service()
        self.update_states()

    def _svc_ctl(self, verb: str):
        code, out = service.systemctl(verb, service.UNIT)
        self.ctx.log("info" if code == 0 else "error", f"systemctl --user {verb} {service.UNIT}: {out or 'ok'}")
        self.ctx.refresh_service()
        self.ctx.daemon.refresh()

    def _take_over(self):
        if QMessageBox.question(self.win, "Let the service handle everything",
                                "Quit other Yandex Disk tray apps, stop them starting at login, stop any other "
                                "daemon and run the Yandex Disk service instead?") != QMessageBox.Yes:
            return
        err = self.ctx.take_over()
        if err:
            QMessageBox.warning(self.win, "Background service", err)
        self.update_states()

    def _quit_others(self):
        _d, frontends = diagnostics.scan_processes()
        done = service.quit_frontends([p for p, _ in frontends])
        self.ctx.log("info", f"Quit {len(done)} other Yandex Disk apps")

    def _shortcut(self, kind: str):
        try:
            if shortcuts.exists(kind):
                shortcuts.remove(kind)
                self.ctx.log("info", f"Desktop shortcut removed: {kind}")
            else:
                p = shortcuts.create(kind, self.ctx.sync_dir())
                self.ctx.log("info", f"Desktop shortcut created: {p}")
        except OSError as e:
            QMessageBox.warning(self.win, "Desktop shortcuts", str(e))
        self.ctx.settingChanged.emit("shortcuts", None)
        self.update_states()

    def _shortcuts_all(self, on: bool):
        for kind in shortcuts.KINDS:
            try:
                if on and not shortcuts.exists(kind):
                    shortcuts.create(kind, self.ctx.sync_dir())
                elif not on:
                    shortcuts.remove(kind)
            except OSError as e:
                self.ctx.log("warn", f"Shortcut {kind}: {e}")
        self.ctx.log("info", "Desktop shortcuts " + ("created" if on else "removed") + f" in {shortcuts.desktop_dir()}")
        self.ctx.settingChanged.emit("shortcuts", None)
        self.update_states()

    def _menu_entry(self):
        p = autostart.install_menu_entry()
        self.ctx.log("info", f"Added to the application menu: {p}")
        QMessageBox.information(self.win, "Application menu", f"Added {p}")

    def _login_start(self):
        on = not autostart.is_enabled()
        autostart.set_enabled(on)
        self.ctx.settings.set("autostart", on)
        self.update_states()

    def _copy_report(self):
        page = self.win.pages["diagnostics"]
        self.ctx.show_page("diagnostics")
        if page.checks:
            self.ctx.copy(diagnostics.report(page.checks), "Report copied")
        else:
            def once(*_):
                self.ctx.diagnosticsDone.disconnect(once)
                self.ctx.copy(diagnostics.report(page.checks), "Report copied")
            self.ctx.diagnosticsDone.connect(once)

    def _run_cmd(self):
        self.ctx.show_page("console")
        page = self.win.pages["console"]
        page.cmd.setFocus()
        page.cmd.selectAll()

    def _clear_log(self):
        if QMessageBox.question(self.win, "Clear the log",
                                "Remove every line from the log, on screen and in the log file?") == QMessageBox.Yes:
            self.ctx.clear_log()

    def _open_log(self):
        from ..settings import LOG_FILE
        self.ctx.open_item(str(LOG_FILE))

    def _show_keys(self):
        rows = [f"{c.shortcut:<18} {c.text}" for c in self.cmds if c.shortcut and c.key != "-"]
        box = QMessageBox(self.win)
        box.setWindowTitle("Keyboard shortcuts")
        box.setText("<pre>" + "\n".join(r.replace("&", "&amp;").replace("<", "&lt;") for r in rows) + "</pre>")
        box.exec()
