"""Diagnostics, command console / log, about."""
from __future__ import annotations

import json
import shlex
import threading
import time
import urllib.request

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QVBoxLayout, QWidget)

from ... import __version__, diagnostics, icons
from ...settings import LOG_FILE
from ..widgets import Page, button, label, row

LEVEL_ICON = {diagnostics.OK: "check", diagnostics.WARN: "warn", diagnostics.FAIL: "fail", diagnostics.INFO: "info"}


class _Bridge(QObject):
    done = Signal(object)


class DiagnosticsPage(Page):
    key = "diagnostics"
    title = "Diagnostics"
    lead = "Checks the daemon, sign-in, folders, network and system limits, and tells you how to fix what fails."
    icon_name = "diagnostics"

    def build(self):
        self.b_run = button("Run checks", "diagnostics", "Primary")
        self.b_run.clicked.connect(self.run)
        b_copy = button("Copy report", "copy")
        b_copy.clicked.connect(lambda: self.ctx.copy(diagnostics.report(self.checks), "Report copied"))
        b_save = button("Save support report…", "file",
                        tip="Checks, daemon status, recent logs and settings in one text file. "
                            "Passwords and keys are left out.")
        b_save.clicked.connect(self._save_report)
        self.summary = label("", "Muted")
        self.body.addLayout(row(self.b_run, b_copy, b_save, 12, self.summary))
        self.list_box = QVBoxLayout()
        self.list_box.setSpacing(0)
        self.body.addSpacing(8)
        self.body.addLayout(self.list_box)
        self.checks: list = []
        self._bridge = _Bridge()
        self._bridge.done.connect(self._show)
        self._ran = False

    def on_show(self):
        if not self._ran:
            self.run()

    def run(self):
        self._ran = True
        self.b_run.setEnabled(False)
        self.summary.setText("Checking…")
        threading.Thread(target=lambda: self._bridge.done.emit(diagnostics.run_checks(self.ctx.settings)),
                         daemon=True).start()

    def _show(self, checks):
        self.checks = checks
        self.b_run.setEnabled(True)
        while self.list_box.count():
            it = self.list_box.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        c = self.ctx.colors
        color = {diagnostics.OK: c["ok"], diagnostics.WARN: c["warn"], diagnostics.FAIL: c["err"],
                 diagnostics.INFO: c["muted"]}
        for chk in checks:
            w = QWidget()
            g = QGridLayout(w)
            g.setContentsMargins(0, 12, 0, 12)
            g.setHorizontalSpacing(12)
            ic = QLabel()
            ic.setPixmap(icons.icon(LEVEL_ICON[chk.level], color[chk.level], 20).pixmap(20, 20))
            g.addWidget(ic, 0, 0, Qt.AlignTop)
            g.addWidget(label(chk.title, "StatValue"), 0, 1)
            g.addWidget(label(chk.detail, "Muted", wrap=True, select=True), 1, 1)
            if chk.fix:
                fix = QLineEdit(chk.fix)
                fix.setReadOnly(True)
                fix.setCursorPosition(0)
                fix.setObjectName("Mono")
                cp = button("Copy", "copy")
                cp.clicked.connect(lambda _=False, t=chk.fix: self.ctx.copy(t, "Command copied"))
                g.addLayout(row(fix, cp, stretch_last=True), 2, 1)
            if chk.action:
                text = {"login": "Sign in", "open_folders": "Open folder settings", "start": "Start sync",
                        "open_network": "Open network settings", "open_exclusions": "Open exclusions",
                        "open_stuck": "Show stuck files", "open_service": "Open background service",
                        "normalize_excludes": "Fix the list",
                        "install": "How to install"}.get(chk.action, "Fix")
                b = button(text)
                b.clicked.connect(lambda _=False, a=chk.action: self._action(a))
                g.addWidget(b, 0, 2, 2, 1, Qt.AlignTop)
            g.setColumnStretch(1, 1)
            self.list_box.addWidget(w)
            line = QFrame()
            line.setObjectName("Rule")
            self.list_box.addWidget(line)
        fails = sum(1 for c_ in checks if c_.level == diagnostics.FAIL)
        warns = sum(1 for c_ in checks if c_.level == diagnostics.WARN)
        when = time.strftime("%H:%M:%S")
        if fails or warns:
            self.summary.setText(f"{fails} problems, {warns} warnings, checked at {when}")
        else:
            self.summary.setText(f"No problems found, checked at {when}")
        self.ctx.diagnosticsDone.emit(fails, warns)

    def _save_report(self):
        import os
        from ... import support
        name = os.path.join(os.path.expanduser("~"), f"yandexdisk-report-{time.strftime('%Y%m%d-%H%M')}.txt")
        path, _ = QFileDialog.getSaveFileName(self, "Save support report", name, "Text files (*.txt)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(support.build(self.ctx.settings, self.checks or None))
        except OSError as e:
            self.summary.setText(f"Could not write {path}: {e.strerror or e}")
            return
        self.ctx.log("info", f"Support report written to {path}")
        self.summary.setText(f"Report saved to {path}")

    def _action(self, a: str):
        ctx = self.ctx
        if a == "login":
            ctx.login()
        elif a == "start":
            ctx.daemon.start()
        elif a == "open_folders":
            ctx.show_page("folders")
        elif a == "open_network":
            ctx.show_page("network")
        elif a == "open_exclusions":
            ctx.show_page("exclusions")
        elif a == "open_stuck":
            ctx.show_page("stuck")
        elif a == "open_service":
            ctx.show_page("service")
        elif a == "normalize_excludes":
            cfg = ctx.load_ydconfig()
            ctx.save_ydconfig(cfg)
            self.run()
        elif a == "install":
            ctx.open_url("https://yandex.com/support/disk-desktop-linux/")


class ConsolePage(Page):
    key = "console"
    title = "Commands and log"
    lead = "Run any yandex-disk command and read everything the app and the daemon have reported."
    icon_name = "log"

    def build(self):
        ctx = self.ctx
        s = self.section("Daemon commands")
        quick = [("start", "Start", "play"), ("stop", "Stop", "stop"), ("status", "Status", "info"),
                 ("sync", "Sync", "sync"), ("--version", "Version", "about"), ("--help", "Help", "log")]
        btns = []
        for args, text, ic in quick:
            b = button(text, ic)
            b.clicked.connect(lambda _=False, a=args: self.run(a))
            btns.append(b)
        b_pub = button("Publish…", "link")
        b_pub.clicked.connect(self._publish)
        b_unpub = button("Unpublish…", "minus")
        b_unpub.clicked.connect(self._unpublish)
        s.addLayout(row(*btns, b_pub, b_unpub))
        self.cmd = QLineEdit()
        self.cmd.setObjectName("Mono")
        self.cmd.setPlaceholderText("Arguments for yandex-disk, for example: status")
        self.cmd.returnPressed.connect(lambda: self.run(self.cmd.text()))
        b_run = button("Run", "play", "Primary")
        b_run.clicked.connect(lambda: self.run(self.cmd.text()))
        s.addLayout(row(QLabel("yandex-disk"), self.cmd, b_run, stretch_last=True))

        s = self.section("Log")
        self.level = QComboBox()
        self.level.addItems(["Everything", "Errors and warnings", "Errors only"])
        self.level.currentIndexChanged.connect(self.reload)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self.reload)
        b_clear = button("Clear", "trash")
        b_clear.clicked.connect(self._clear)
        b_save = button("Save as", "file")
        b_save.clicked.connect(self._save)
        b_file = button("Open log file", "external")
        b_file.clicked.connect(lambda: ctx.open_item(str(LOG_FILE)))
        s.addLayout(row(self.level, self.filter, b_clear, b_save, b_file, stretch_last=True))
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setObjectName("Mono")
        f = QFont("monospace")
        f.setStyleHint(QFont.Monospace)
        f.setPointSizeF(9.5)
        self.view.setFont(f)
        self.view.setMinimumHeight(380)
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        s.addWidget(self.view)
        ctx.logAdded.connect(self._append)
        ctx.logCleared.connect(self.reload)
        self.reload()

    def run(self, text: str):
        try:
            args = shlex.split(text.strip())
        except ValueError as e:
            self.ctx.log("error", f"Cannot parse arguments: {e}")
            return
        if not args:
            return
        if args[0] in ("setup", "token"):
            self.ctx.log("warn", f"'{args[0]}' is interactive. Use Account → Sign in or the settings pages instead.")
            if args[0] == "token":
                self.ctx.login()
            return
        self.ctx.daemon.run_raw(args)

    def _publish(self):
        p, _ = QFileDialog.getOpenFileName(self, "Publish", self.ctx.sync_dir())
        if p:
            self.ctx.publish_path(p)

    def _unpublish(self):
        p, _ = QFileDialog.getOpenFileName(self, "Unpublish", self.ctx.sync_dir())
        if p:
            self.ctx.unpublish_path(p)

    def _ok(self, entry) -> bool:
        lvl = self.level.currentIndex()
        if lvl == 1 and entry[1] not in ("warn", "error"):
            return False
        if lvl == 2 and entry[1] != "error":
            return False
        q = self.filter.text().strip().lower()
        return not q or q in entry[2].lower()

    def _fmt(self, entry) -> str:
        t, lvl, msg = entry
        return f"{time.strftime('%H:%M:%S', time.localtime(t))}  {lvl.upper():5}  {msg}"

    def reload(self):
        self.view.setPlainText("\n".join(self._fmt(e) for e in self.ctx.logs if self._ok(e)))
        self.view.moveCursor(QTextCursor.End)

    def _append(self, entry):
        if self._ok(entry):
            self.view.appendPlainText(self._fmt(entry))

    def _clear(self):
        self.ctx.clear_log()

    def _save(self):
        p, _ = QFileDialog.getSaveFileName(self, "Save log", "yandexdisk-log.txt")
        if p:
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(self.view.toPlainText())


class AboutPage(Page):
    key = "about"
    title = "About"
    lead = "A tray control center for the official Yandex Disk console client on Linux."
    icon_name = "about"

    def build(self):
        ctx = self.ctx
        up = ctx.updater
        s = self.section("Versions")
        self.versions = label("", wrap=True, select=True)
        s.addWidget(self.versions)

        s = self.section("Updates", "Updates come from PyPI and install with pip in the background. "
                                    "Nothing to type.")
        self.update_lbl = label("", "StatValue", wrap=True)
        s.addWidget(self.update_lbl)
        self.b_check = button("Check for updates", "sync")
        self.b_check.clicked.connect(self._check)
        self.b_install = button("Update now", "upload", "Primary")
        self.b_install.clicked.connect(self._install)
        self.b_restart = button("Restart now", "restart", "Primary")
        self.b_restart.clicked.connect(up.restart_app)
        self.b_install.hide()
        self.b_restart.hide()
        s.addLayout(row(self.b_check, self.b_install, self.b_restart))
        from PySide6.QtWidgets import QCheckBox
        cb = QCheckBox("Check for updates once a day and tell me")
        cb.setChecked(bool(ctx.settings["check_updates"]))
        cb.toggled.connect(lambda v: ctx.settings.set("check_updates", bool(v)))
        s.addWidget(cb)
        self.pip_out = QPlainTextEdit()
        self.pip_out.setReadOnly(True)
        self.pip_out.setObjectName("Mono")
        self.pip_out.setMaximumHeight(170)
        self.pip_out.hide()
        s.addWidget(self.pip_out)

        s = self.section("Links")
        for text, url in [("Source code on GitHub", "https://github.com/bayramkotan/yandexdisk"),
                          ("Package on PyPI", "https://pypi.org/project/yandexdisk/"),
                          ("Yandex Disk for Linux help", "https://yandex.com/support/disk-desktop-linux/")]:
            b = button(text, kind="Flat")
            b.clicked.connect(lambda _=False, u=url: ctx.open_url(u))
            s.addLayout(row(b))
        s.addWidget(label("This app is not made by Yandex. It runs the official yandex-disk program "
                          "and shows what it reports. Released under the MIT license.", "Faint", wrap=True))
        up.checked.connect(self._checked)
        up.output.connect(self._pip_line)
        up.installed.connect(self._installed)

    def on_show(self):
        import platform
        from PySide6 import __version__ as pyside
        self.versions.setText(f"yandexdisk {__version__}\n"
                              f"yandex-disk daemon {self.ctx.daemon.version or 'not found'}\n"
                              f"Python {platform.python_version()}, PySide6 {pyside}")
        up = self.ctx.updater
        if up.available:
            self._checked(up.latest, f"Version {up.latest} is available. You have {__version__}.")
        elif not self.update_lbl.text():
            self._check()

    def _check(self):
        self.update_lbl.setText("Checking PyPI…")
        self.b_check.setEnabled(False)
        self.ctx.updater.check()

    def _checked(self, latest: str, msg: str):
        self.b_check.setEnabled(True)
        self.update_lbl.setText(msg)
        self.b_install.setVisible(self.ctx.updater.available)
        if self.ctx.updater.available:
            self.b_install.setText(f"Update to {latest}")

    def _install(self):
        self.b_install.setEnabled(False)
        self.b_check.setEnabled(False)
        self.pip_out.clear()
        self.pip_out.show()
        self.update_lbl.setText(f"Installing {self.ctx.updater.latest}…")
        self.ctx.updater.install()

    def _pip_line(self, line: str):
        self.pip_out.appendPlainText(line)

    def _installed(self, ok: bool, msg: str):
        self.update_lbl.setText(msg)
        self.b_check.setEnabled(True)
        self.b_install.setEnabled(True)
        self.b_install.setVisible(not ok and self.ctx.updater.available)
        self.b_restart.setVisible(ok)
