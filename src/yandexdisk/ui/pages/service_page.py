"""Background service (systemd user unit), linger, and other Yandex Disk front ends."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QGridLayout, QLineEdit, QMessageBox, QPlainTextEdit, QWidget)

from ... import diagnostics, service
from ..widgets import Page, StatusDot, button, label, row


class ServicePage(Page):
    key = "service"
    title = "Background service"
    lead = ("Run the Yandex Disk daemon as a systemd user service. It starts with the system, restarts itself "
            "if it crashes, and keeps syncing whether or not this window or the tray icon is open.")
    icon_name = "restart"

    def build(self):
        ctx = self.ctx
        s = self.section("Service")
        self.dot = StatusDot(11)
        self.state_lbl = label("", "StatValue")
        head = row(self.dot, self.state_lbl)
        s.addLayout(head)
        self.detail = label("", "Muted", wrap=True, select=True)
        s.addWidget(self.detail)

        self.cb_service = QCheckBox("Run Yandex Disk as a service when the system starts")
        self.cb_service.clicked.connect(self._toggle_service)
        s.addWidget(self.cb_service)
        self.cb_linger = QCheckBox("Start it at boot, even before I log in, and keep it running after I log out")
        self.cb_linger.clicked.connect(self._toggle_linger)
        s.addWidget(self.cb_linger)
        self.linger_fix = QWidget()
        lf = row()
        self.linger_cmd = QLineEdit(service.LINGER_FIX)
        self.linger_cmd.setReadOnly(True)
        self.linger_cmd.setObjectName("Mono")
        cp = button("Copy", "copy")
        cp.clicked.connect(lambda: ctx.copy(service.LINGER_FIX, "Command copied"))
        lf.addWidget(label("Your system asked for an administrator. Run this once:", "Muted"))
        lf.addWidget(self.linger_cmd, 1)
        lf.addWidget(cp)
        self.linger_fix.setLayout(lf)
        self.linger_fix.hide()
        s.addWidget(self.linger_fix)

        self.b_start = button("Start", "play")
        self.b_start.clicked.connect(lambda: self._ctl("start"))
        self.b_stop = button("Stop", "stop")
        self.b_stop.clicked.connect(lambda: self._ctl("stop"))
        self.b_restart = button("Restart", "restart")
        self.b_restart.clicked.connect(lambda: self._ctl("restart"))
        self.b_unit = button("Open unit file", "file")
        self.b_unit.clicked.connect(lambda: ctx.open_item(str(service.UNIT_FILE)))
        s.addLayout(row(self.b_start, self.b_stop, self.b_restart, self.b_unit))

        s = self.section("One Yandex Disk at a time",
                         "Two daemons on the same folder overwrite each other's work, and other tray apps such "
                         "as yandex-disk-indicator start their own daemon. Keep just one in charge.")
        self.proc_box = QGridLayout()
        self.proc_box.setHorizontalSpacing(14)
        self.proc_box.setVerticalSpacing(8)
        s.addLayout(self.proc_box)
        self.b_takeover = button("Let the service handle everything", "check", "Primary")
        self.b_takeover.setToolTip("Quit other Yandex Disk apps, stop their autostart, stop any other daemon "
                                   "and run the service instead")
        self.b_takeover.clicked.connect(self._take_over)
        s.addLayout(row(self.b_takeover))

        s = self.section("Service log", "The last messages from systemd and the daemon (journalctl).")
        self.journal = QPlainTextEdit()
        self.journal.setReadOnly(True)
        self.journal.setObjectName("Mono")
        f = QFont("monospace")
        f.setStyleHint(QFont.Monospace)
        f.setPointSizeF(9)
        self.journal.setFont(f)
        self.journal.setMinimumHeight(220)
        self.journal.setLineWrapMode(QPlainTextEdit.NoWrap)
        s.addWidget(self.journal)
        b_j = button("Refresh log", "sync")
        b_j.clicked.connect(self._load_journal)
        s.addLayout(row(b_j))

        ctx.serviceChanged.connect(lambda _s: self.on_show())
        self.on_show()

    # ---------------------------------------------------------------- state
    def on_show(self):
        ctx = self.ctx
        ctx.refresh_service() if self.isVisible() else None
        st = ctx.service_state
        if not st.available:
            self.dot.set_state("stopped")
            self.state_lbl.setText("systemd user services are not available")
            self.detail.setText("This system does not run a systemd user manager. Use General → "
                                "Start sync when the app opens instead.")
            for w in (self.cb_service, self.cb_linger, self.b_start, self.b_stop, self.b_restart, self.b_unit,
                      self.b_takeover):
                w.setEnabled(False)
            return
        self.dot.set_state({"active": "idle", "activating": "busy", "deactivating": "busy",
                            "failed": "error"}.get(st.active, "stopped"))
        if not st.installed:
            self.state_lbl.setText("Not installed")
            self.detail.setText("The daemon is started by this app or by another Yandex Disk app.")
        else:
            words = {"active": "Running", "inactive": "Stopped", "failed": "Failed",
                     "activating": "Starting", "deactivating": "Stopping"}
            self.state_lbl.setText(f"{words.get(st.active, st.active.title())}"
                                   f"{', starts with the system' if st.enabled else ', not started at boot'}")
            bits = [f"Unit {service.UNIT}"]
            if st.pid:
                bits.append(f"PID {st.pid}")
            if st.since and st.active == "active":
                bits.append(f"since {st.since}")
            if st.active == "failed" and st.result:
                bits.append(f"last result: {st.result}")
            self.detail.setText(", ".join(bits))
        self.cb_service.setChecked(st.installed and st.enabled)
        self.cb_linger.setChecked(st.linger)
        self.cb_linger.setEnabled(st.installed and st.enabled)
        for b in (self.b_start, self.b_stop, self.b_restart, self.b_unit):
            b.setEnabled(st.installed)
        self.b_start.setEnabled(st.installed and not st.running)
        self.b_stop.setEnabled(st.installed and st.running)
        self._load_processes()
        if self.isVisible():
            self._load_journal()

    def _load_processes(self):
        while self.proc_box.count():
            it = self.proc_box.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        daemons, frontends = diagnostics.scan_processes()
        st = self.ctx.service_state
        r = 0
        for pid, cmd in daemons:
            owner = "the service" if pid == st.pid else "another app"
            self.proc_box.addWidget(label(f"yandex-disk daemon, PID {pid}"), r, 0)
            self.proc_box.addWidget(label(f"run by {owner}", "Muted"), r, 1)
            r += 1
        for pid, name in frontends:
            self.proc_box.addWidget(label(f"{name}, PID {pid}"), r, 0)
            self.proc_box.addWidget(label("another Yandex Disk tray app", "Muted"), r, 1)
            b = button("Quit it", "quit")
            b.clicked.connect(lambda _=False, p=pid: (service.quit_frontends([p]), self._load_processes()))
            self.proc_box.addWidget(b, r, 2)
            r += 1
        for path, active in service.frontend_autostarts():
            self.proc_box.addWidget(label(f"{path.name}"), r, 0)
            self.proc_box.addWidget(label("starts at login" if active else "does not start at login", "Muted"), r, 1)
            b = button("Don't start at login" if active else "Start at login")
            b.clicked.connect(lambda _=False, p=path, a=active: self._autostart_frontend(p, a))
            self.proc_box.addWidget(b, r, 2)
            r += 1
        if r == 0:
            self.proc_box.addWidget(label("No other Yandex Disk apps or daemons are running.", "Muted"), 0, 0)
        self.proc_box.setColumnStretch(1, 1)
        others = len(frontends) + sum(1 for pid, _ in daemons if pid != st.pid)
        self.b_takeover.setEnabled(st.available and (others > 0 or not (st.installed and st.enabled)))

    def _load_journal(self):
        text = service.journal(200) if self.ctx.service_state.installed else "The service is not installed."
        self.journal.setPlainText(text or "No messages yet.")
        self.journal.moveCursor(self.journal.textCursor().MoveOperation.End)

    # -------------------------------------------------------------- actions
    def _toggle_service(self, on: bool):
        err = self.ctx.set_service(on)
        if err:
            QMessageBox.warning(self, "Background service", err)
        self.on_show()

    def _toggle_linger(self, on: bool):
        ok, out = service.set_linger(on)
        self.linger_fix.setVisible(not ok and on)
        if not ok and not on:
            QMessageBox.warning(self, "Background service", out)
        self.ctx.refresh_service()
        self.on_show()

    def _ctl(self, verb: str):
        code, out = service.systemctl(verb, service.UNIT)
        self.ctx.log("info" if code == 0 else "error", f"systemctl --user {verb} {service.UNIT}: {out or 'ok'}")
        self.ctx.refresh_service()
        self.ctx.daemon.refresh()
        self.on_show()

    def _autostart_frontend(self, path, active: bool):
        if active:
            target = service.disable_frontend_autostart(path)
            self.ctx.log("info", f"Disabled autostart of {path.name} ({target})")
        else:
            service.enable_frontend_autostart(path)
            self.ctx.log("info", f"Re-enabled autostart of {path.name}")
        self._load_processes()

    def _take_over(self):
        if QMessageBox.question(self, "Let the service handle everything",
                                "This quits other Yandex Disk tray apps, stops them from starting at login, "
                                "stops any other daemon and runs the Yandex Disk service instead. Continue?") \
                != QMessageBox.Yes:
            return
        daemons, frontends = diagnostics.scan_processes()
        service.quit_frontends([p for p, _ in frontends])
        for path, active in service.frontend_autostarts():
            if active:
                service.disable_frontend_autostart(path)
        err = self.ctx.set_service(True)
        if err:
            QMessageBox.warning(self, "Background service", err)
        self.ctx.log("info", "The service now runs the Yandex Disk daemon")
        self.on_show()
