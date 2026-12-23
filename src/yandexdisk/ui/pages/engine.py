"""Sync engine: Yandex's own daemon, or the app's engine, which is installed separately."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QFileDialog, QFrame, QGridLayout, QHeaderView,
                               QLineEdit, QMessageBox, QProgressBar, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from ... import engine_link, icons
from ...status import format_size
from ..profile import ConnectDialog
from ..widgets import Page, StatusDot, ago, button, label, row

GOOD, BUSY, WARN, BAD, OFF = "#2FB487", "#5B8DFF", "#E0A526", "#EE5A5E", "#8D95A3"
LOOK = {"idle": ("Up to date", GOOD), "checking": ("Checking", BUSY), "syncing": ("Syncing", BUSY),
        "starting": ("Starting", BUSY), "waiting": ("Waiting for things to settle", BUSY),
        "paused": ("Paused", OFF), "stopped": ("Stopped", OFF), "offline": ("No connection", WARN),
        "login": ("Sign-in needed", BAD), "held": ("Waiting for you", WARN), "error": ("Problem", BAD)}
EVENT = {"uploaded": ("upload", GOOD, "Uploaded"), "downloaded": ("check", GOOD, "Downloaded"),
         "moved": ("restart", BUSY, "Moved"), "deleted": ("trash", OFF, "Deleted"),
         "conflict": ("warn", WARN, "Both versions kept"), "failed": ("fail", BAD, "Failed"),
         "trouble": ("warn", WARN, "Trouble"), "started": ("play", OFF, "Started"),
         "stopped": ("stop", OFF, "Stopped")}


class EngineLogin(ConnectDialog):
    TITLE = "Sign the engine in"
    LEAD = ("Open the page, sign in to Yandex if asked, and type this code. It lets the engine read and write "
            "files on your Yandex Disk.")
    DONE = "Engine signed in to Yandex Disk"

    def __init__(self, ctx, client_id: str, secret: str, parent=None):
        self.cid, self.secret = client_id, secret
        super().__init__(ctx, parent)

    def _work(self):
        auth = engine_link.mod("auth")
        try:
            dc = auth.begin(self.cid)
            self.bridge.code.emit(dc)
            end = time.time() + int(dc.get("expires_in", 300))
            while time.time() < end and not self._stop:
                time.sleep(max(3, int(dc.get("interval", 5))))
                if auth.poll(self.cid, self.secret, dc["device_code"]):
                    self.bridge.done.emit(True, "Signed in.")
                    return
            self.bridge.done.emit(False, "The code expired. Close this window and try again.")
        except auth.AuthError as e:
            self.bridge.done.emit(False, str(e))


class _Bridge(QObject):
    setup = Signal(bool, str)


class EnginePage(Page):
    key = "engine"
    title = "Sync engine"
    lead = ("The program that moves the files. Yandex's daemon keeps your Yandex Disk folder in sync. The app's own "
            "engine always sends changed files whole, so the server has no difference to refuse. It is new: try it "
            "on a folder of its own first.")
    icon_name = "sync"

    def build(self):
        ctx = self.ctx
        self._events_at = None
        self.bridge = _Bridge()
        self.bridge.setup.connect(self._setup_done)
        self.installer = engine_link.Installer(self)
        self.installer.line.connect(lambda t: self.own_text.setText(t[:140]))
        self.installer.done.connect(self._installed)

        # ---- the two engines
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        self.ydot, self.y_text = StatusDot(10), label("", "Muted", wrap=True)
        self.odot, self.own_text = StatusDot(10), label("", "Muted", wrap=True)
        self.b_install = button("Install", "upload", "Primary")
        self.b_install.clicked.connect(self._install)
        for i, (dot, name, text, extra) in enumerate([
                (self.ydot, "Yandex's daemon", self.y_text, None),
                (self.odot, "yandexdisk-engine", self.own_text, self.b_install)]):
            f = QFrame()
            f.setObjectName("Banner")
            v = QVBoxLayout(f)
            v.setContentsMargins(16, 12, 16, 12)
            v.addLayout(row(dot, label(name, "StatValue")))
            v.addWidget(text)
            if extra:
                v.addLayout(row(extra))
            v.addStretch(1)
            grid.addWidget(f, 0, i)
            grid.setColumnStretch(i, 1)
        self.body.addLayout(grid)

        # ---- everything below needs the engine
        self.own = QWidget()
        self.body.addWidget(self.own)
        o = QVBoxLayout(self.own)
        o.setContentsMargins(0, 14, 0, 0)
        o.setSpacing(8)

        self.dot, self.state = StatusDot(11), label("", "StatValue")
        self.b_start = button("Start", "play", "Primary")
        self.b_start.clicked.connect(self._start)
        self.b_now = button("Sync now", "sync")
        self.b_now.clicked.connect(lambda: self._send("sync"))
        self.b_pause = button("Pause", "pause")
        self.b_pause.clicked.connect(lambda: self._send("resume" if self._st.get("state") == "paused" else "pause"))
        self.b_stop = button("Stop", "stop")
        self.b_stop.clicked.connect(lambda: self._send("stop"))
        o.addLayout(row(self.dot, self.state, None, self.b_start, self.b_now, self.b_pause, self.b_stop,
                        stretch_last=True))
        self.message = label("", "Muted", wrap=True, select=True)
        o.addWidget(self.message)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        o.addWidget(self.bar)

        self.held = QFrame()
        self.held.setObjectName("Banner")
        hv = QVBoxLayout(self.held)
        self.held_text = label("", wrap=True, select=True)
        hv.addWidget(self.held_text)
        b_yes = button("Delete them", "trash", "Danger", tip="Deleted files go to the trash")
        b_yes.clicked.connect(self._confirm)
        b_no = button("Bring them back", "restart", tip="Copies each file back to the side where it is missing")
        b_no.clicked.connect(self._bring_back)
        hv.addLayout(row(b_yes, b_no))
        o.addWidget(self.held)

        # ---- setting it up
        self.sect(o, "1. Sign in", "The engine uses an app of yours, registered at oauth.yandex.com with the "
                  "permissions cloud_api:disk.info, cloud_api:disk.read and cloud_api:disk.write.")
        self.e_id, self.e_secret = QLineEdit(), QLineEdit()
        self.e_id.setPlaceholderText("Client ID")
        self.e_secret.setPlaceholderText("Client secret")
        self.e_secret.setEchoMode(QLineEdit.Password)
        b_reg = button("Register an app", "external")
        b_reg.clicked.connect(lambda: ctx.open_url("https://oauth.yandex.com/client/new"))
        self.b_login = button("Sign in", "key", "Primary")
        self.b_login.clicked.connect(self._login)
        lay = row(self.e_id, self.e_secret, self.b_login, b_reg, stretch_last=True)
        lay.setStretch(0, 1)
        lay.setStretch(1, 1)
        o.addLayout(lay)
        self.login_text = label("", "Muted", wrap=True)
        o.addWidget(self.login_text)

        self.sect(o, "2. Choose the folders", "Everything in the one is kept in the other. Pick a folder outside "
                  "the one that Yandex's daemon syncs.")
        self.e_local, self.e_remote = QLineEdit(), QLineEdit()
        self.e_local.setPlaceholderText("Folder on this computer")
        self.e_remote.setPlaceholderText("Folder on Yandex Disk")
        b_browse = button("Browse", "folder")
        b_browse.clicked.connect(self._browse)
        self.b_setup = button("Save", "check", "Primary")
        self.b_setup.clicked.connect(self._setup)
        lay = row(self.e_local, b_browse, self.e_remote, self.b_setup, stretch_last=True)
        lay.setStretch(0, 3)
        lay.setStretch(2, 2)
        o.addLayout(lay)
        self.setup_text = label("", "Muted", wrap=True, select=True)
        o.addWidget(self.setup_text)
        self.cb_auto = QCheckBox("Start the engine together with this app")
        self.cb_auto.setChecked(bool(ctx.settings["engine_autostart"]))
        self.cb_auto.toggled.connect(lambda v: ctx.settings.set("engine_autostart", bool(v)))
        o.addWidget(self.cb_auto)

        self.sect(o, "What it did", "")
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["When", "What", "File", ""])
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setMinimumHeight(260)
        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        for i, m in enumerate((QHeaderView.ResizeToContents, QHeaderView.ResizeToContents, QHeaderView.Stretch,
                               QHeaderView.Stretch)):
            hh.setSectionResizeMode(i, m)
        self.table.itemDoubleClicked.connect(self._reveal)
        o.addWidget(self.table)
        o.addWidget(label("Deleted files go to the trash on Yandex Disk, and to .yandexdisk-engine/trash inside "
                          "the folder on this computer, where they stay for 30 days. The engine keeps running "
                          "when you quit this app; Stop ends it.", "Faint", wrap=True))

        self._st: dict = {}
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        ctx.daemon.statusChanged.connect(lambda _s: self._engines())
        self._version = engine_link.version()
        self._fill_forms()
        self.refresh()

    @staticmethod
    def sect(lay, title: str, hint: str):
        lay.addSpacing(16)
        lay.addWidget(label(title, "SectionTitle"))
        if hint:
            lay.addWidget(label(hint, "Muted", wrap=True))

    # ------------------------------------------------------------------ view
    def on_show(self):
        self._version = engine_link.version()
        self._fill_forms()
        self.refresh()
        self._timer.start(1000)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _engines(self):
        st = self.ctx.daemon.status
        if st.state == "missing":
            self.ydot.set_color(OFF)
            self.y_text.setText("Not installed. The app's own engine works without it.")
        else:
            self.ydot.set_color(GOOD if st.running else OFF)
            self.y_text.setText(f"{st.title}. Syncs {self.ctx.sync_dir() or 'your Yandex Disk folder'}.")

    def _fill_forms(self):
        if not self._version:
            return
        store, auth = engine_link.mod("store"), engine_link.mod("auth")
        cid, secret = auth.client()
        if not self.e_id.text():
            self.e_id.setText(cid or self.ctx.settings["oauth_client_id"])
            self.e_secret.setText(secret or self.ctx.settings["oauth_client_secret"])
        cfg = store.Config.load()
        if not self.e_local.text():
            self.e_local.setText(cfg.local or str(Path.home() / "YandexDisk-Engine-Test"))
            self.e_remote.setText(cfg.remote)

    def refresh(self):
        self._engines()
        busy = self.installer.proc is not None
        self.own.setVisible(bool(self._version))
        self.b_install.setVisible(not self._version)
        self.b_install.setEnabled(not busy)
        if not self._version:
            self.odot.set_color(OFF)
            if not busy and not self.own_text.text():
                self.own_text.setText("Not installed. It is a small separate package.")
            return
        store, auth = engine_link.mod("store"), engine_link.mod("auth")
        self._st = st = store.read_status()
        name, color = LOOK.get(st["state"], (st["state"], OFF))
        self.odot.set_color(color)
        self.own_text.setText(f"{name}. Version {self._version}.")
        self.dot.set_color(color)
        self.state.setText(name)
        signed, cfg = auth.signed_in(), store.Config.load()
        ready = signed and bool(cfg.local)
        on = st["state"] != "stopped"
        self.b_start.setVisible(not on)
        self.b_start.setEnabled(ready)
        for b in (self.b_now, self.b_pause, self.b_stop):
            b.setVisible(on)
        self.b_pause.setText("Resume" if st["state"] == "paused" else "Pause")
        self.b_setup.setEnabled(signed and not on)
        self.login_text.setText("Signed in." if signed else "Not signed in yet.")
        text = st.get("message", "")
        if not ready and not on:
            text = "Sign in and choose the folders to start."
        elif st.get("last_sync"):
            text = (f"{text.rstrip('.')}. " if text else "") + (f"{st.get('files', 0):,} files, {format_size(st.get('bytes', 0))}, "
                                                    f"last sync {ago(st['last_sync'])}.")
        active = st.get("active", [])
        if active:
            total = sum(a["size"] for a in active) or 1
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(1000 * sum(a["done"] for a in active) / total))
            text = ", ".join(os.path.basename(a["path"]) for a in active)
        self.bar.setVisible(bool(active))
        problems = st.get("problems", [])
        if problems:
            text += "\nNot synced: " + "; ".join(f"{p['path']} ({p['text']})" for p in problems[:5])
            if len(problems) > 5:
                text += f" and {len(problems) - 5} more"
        self.message.setText(text)
        held = st.get("held", []) if on else []
        self.held.setVisible(bool(held))
        if held:
            here = [h.split(":", 1)[1] for h in held if h.startswith("delete-local")]
            there = [h.split(":", 1)[1] for h in held if h.startswith("delete-remote")]
            parts = []
            if there:
                parts.append(f"{len(there)} files disappeared on this computer and would be deleted on Yandex Disk")
            if here:
                parts.append(f"{len(here)} files disappeared on Yandex Disk and would be deleted here")
            names = ", ".join(os.path.basename(p) for p in (there + here)[:6])
            self.held_text.setText("; ".join(parts) + f": {names}" + (f" and {len(held) - 6} more" if len(held) > 6 else "")
                                   + ". Nothing is deleted until you decide.")
        self._load_events(store)

    def _load_events(self, store):
        p = store.state_dir() / "events.jsonl"
        try:
            stamp = p.stat().st_mtime_ns
        except OSError:
            stamp = 0
        if stamp == self._events_at:
            return
        self._events_at = stamp
        evs = list(reversed(store.read_events(150)))
        self.table.setRowCount(len(evs))
        for r, ev in enumerate(evs):
            ic, color, text = EVENT.get(ev["kind"], ("info", OFF, ev["kind"]))
            when = QTableWidgetItem(time.strftime("%H:%M:%S", time.localtime(ev["t"])))
            when.setToolTip(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ev["t"])))
            self.table.setItem(r, 0, when)
            self.table.setItem(r, 1, QTableWidgetItem(icons.icon(ic, color), text))
            it = QTableWidgetItem(ev["path"])
            it.setToolTip(ev["path"])
            self.table.setItem(r, 2, it)
            note = QTableWidgetItem(ev["note"])
            note.setToolTip(ev["note"])
            self.table.setItem(r, 3, note)

    # --------------------------------------------------------------- actions
    def _reveal(self, item):
        rel = self.table.item(item.row(), 2).text()
        local = engine_link.mod("store").Config.load().local
        if rel and local:
            self.ctx.reveal(os.path.join(local, rel))

    def _install(self):
        self.b_install.setEnabled(False)
        self.own_text.setText("Installing…")
        self.installer.start()

    def _installed(self, ok: bool, msg: str):
        self._version = engine_link.version() if ok else ""
        if ok and not self._version:
            msg = "Installed. Restart this app to use it."
        self.own_text.setText(msg)
        self.ctx.log("info" if ok else "error", f"yandexdisk-engine: {msg or 'installed'}")
        self._fill_forms()
        self.refresh()

    def _login(self):
        cid, secret = self.e_id.text().strip(), self.e_secret.text().strip()
        if not cid or not secret:
            self.login_text.setText("Enter the client ID and the client secret of your app.")
            return
        EngineLogin(self.ctx, cid, secret, self).exec()
        self.refresh()

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Folder on this computer", str(Path.home()))
        if d:
            self.e_local.setText(d)

    def _setup(self):
        local, remote = self.e_local.text().strip(), self.e_remote.text().strip()
        self.b_setup.setEnabled(False)
        self.setup_text.setText("Checking both folders…")

        def work():
            eng, api = engine_link.mod("engine"), engine_link.mod("api")
            try:
                cfg = eng.setup(local, remote, api.Client())
                self.bridge.setup.emit(True, f"{cfg.local} and {cfg.remote} on Yandex Disk belong together now. "
                                             "Press Start.")
            except (eng.Refused, api.ApiError, OSError) as e:
                self.bridge.setup.emit(False, str(e))
        threading.Thread(target=work, daemon=True).start()

    def _setup_done(self, ok: bool, msg: str):
        self.setup_text.setText(msg)
        self.refresh()

    def _start(self):
        err = self.ctx.start_engine()
        if err:
            self.message.setText(err)

    def _send(self, command: str):
        engine_link.mod("store").send(command)

    def _confirm(self):
        n = len(self._st.get("held", []))
        if QMessageBox.question(self, "Delete files", f"Delete {n} files on the other side too? They go to the "
                                "trash.") == QMessageBox.Yes:
            engine_link.mod("engine").confirm_deletes()

    def _bring_back(self):
        engine_link.mod("engine").keep_held()
