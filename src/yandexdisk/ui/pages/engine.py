"""Sync engine: Yandex's own daemon, or the app's engine, which is installed separately."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QListWidgetItem, QAbstractItemView, QCheckBox, QDoubleSpinBox, QFileDialog, QFrame, QGridLayout,
                               QHeaderView, QLineEdit, QListWidget, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QSpinBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ... import __version__, diagnostics, engine_link, icons, packages, service
from ...status import format_size
from ...i18n import t
from ...updater import newer
from ..folders import FolderTree, PreviewDialog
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
    preview = Signal(object)


class Job(QObject):
    """One piece of work that may take a while, away from the window."""
    line = Signal(str)
    done = Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = False
        self.done.connect(lambda *_: setattr(self, "running", False))

    def start(self, work) -> bool:
        if self.running:
            return False
        self.running = True

        def go():
            try:
                self.done.emit(True, work(self.line.emit) or "")
            except packages.Failed as e:
                self.done.emit(False, str(e))
            except Exception as e:                # noqa: BLE001 - it must never stay "running"
                self.done.emit(False, f"{type(e).__name__}: {e}")
        threading.Thread(target=go, daemon=True).start()
        return True


class Card(QFrame):
    """An engine with everything one can do to it as a whole."""

    def __init__(self, name: str):
        super().__init__()
        self.setObjectName("Banner")
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(8)
        self.dot, self.text = StatusDot(10), label("", "Muted", wrap=True, select=True)
        v.addLayout(row(self.dot, label(name, "StatValue")))
        v.addWidget(self.text)
        self.start, self.stop = button("Start", "play", "Primary"), button("Stop", "stop")
        self.off, self.on = button("Keep off", "stop"), button("Turn back on", "play", "Primary")
        self.off.setToolTip("Stops it and switches off everything that would start it again")
        v.addLayout(row(self.start, self.stop, self.off, self.on))
        self.login = QCheckBox("Start at login, as a background service")
        self.launch = QCheckBox("Start when this app opens")
        self.keep = QCheckBox("Start again if it stops by itself")
        for w in (self.login, self.launch, self.keep):
            v.addWidget(w)
        v.addStretch(1)
        self.install = button("Install", "upload", "Primary")
        self.update_b = button("Update", "upload", "Primary")
        self.remove = button("Uninstall", "trash", "Danger")
        self.more = button("Service details", "info")
        v.addLayout(row(self.install, self.update_b, self.remove, self.more))
        self.note = label("", "Muted", wrap=True, select=True)
        v.addWidget(self.note)

    def say(self, text: str) -> None:
        self.note.setText(text[:300])
        self.note.setVisible(bool(text))


class EnginePage(Page):
    key = "engine"
    title = "Sync engine"
    lead = ("The program that moves the files. Yandex's daemon keeps your Yandex Disk folder in sync. The app's own "
            "engine always sends changed files whole, so the server has no difference to refuse. It can sync one "
            "folder, or take the place of the daemon.")
    icon_name = "sync"

    def build(self):
        ctx = self.ctx
        self._events_at = None
        self.bridge = _Bridge()
        self.bridge.setup.connect(self._setup_done)
        self.bridge.preview.connect(self._previewed)
        self._ways: dict[str, str] = {}
        self._own_login = False
        self._previewing = False
        self._binary = ""

        # ---- the two engines
        self.yd, self.me = Card("Yandex's daemon"), Card("yandexdisk-engine")
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        for i, card in enumerate((self.yd, self.me)):
            grid.addWidget(card, 0, i)
            grid.setColumnStretch(i, 1)
            card.job = Job(self)
            card.job.line.connect(card.say)
            card.job.done.connect(lambda ok, msg, c=card: self._job_done(c, ok, msg))
            card.say("")
        self.body.addLayout(grid)

        y = self.yd
        y.start.clicked.connect(lambda: ctx.daemon.start())
        y.stop.clicked.connect(lambda: ctx.daemon.stop())
        y.off.clicked.connect(lambda: self._daemon_call(ctx.keep_daemon_off))
        y.on.clicked.connect(lambda: self._daemon_call(ctx.turn_daemon_on))
        y.login.clicked.connect(lambda on: self._daemon_call(lambda: ctx.set_service(on)))
        y.launch.clicked.connect(lambda on: ctx.settings.set("start_daemon_on_launch", bool(on)))
        y.keep.clicked.connect(lambda on: ctx.settings.set("keep_sync_running", bool(on)))
        y.install.clicked.connect(self._daemon_install)
        y.remove.clicked.connect(self._daemon_remove)
        y.more.clicked.connect(lambda: ctx.show_page("service"))
        y.update_b.hide()

        m = self.me
        m.start.clicked.connect(self._start)
        m.stop.clicked.connect(lambda: self._send("stop"))
        m.off.clicked.connect(self._engine_off)
        m.on.clicked.connect(self._engine_on)
        m.login.clicked.connect(self._engine_login)
        m.launch.clicked.connect(lambda on: ctx.settings.set("engine_autostart", bool(on)))
        m.install.clicked.connect(self._engine_install)
        m.update_b.clicked.connect(lambda: self._run_install(next(iter(self._ways), "pip")))
        m.remove.clicked.connect(self._engine_remove)
        m.keep.hide()                             # the service does that
        m.more.hide()
        self.b_start, self.b_stop = m.start, m.stop

        self.cb_linger = QCheckBox("Start the background services at boot, before I log in, and keep them after I "
                                   "log out")
        self.cb_linger.clicked.connect(self._linger)
        self.body.addWidget(self.cb_linger)
        self.linger_note = label("", "Muted", wrap=True, select=True)
        self.linger_note.hide()
        self.body.addWidget(self.linger_note)

        # ---- everything below needs the engine
        self.own = QWidget()
        self.body.addWidget(self.own)
        o = QVBoxLayout(self.own)
        o.setContentsMargins(0, 14, 0, 0)
        o.setSpacing(8)

        self.dot, self.state = StatusDot(11), label("", "StatValue")
        self.b_now = button("Sync now", "sync")
        self.b_now.clicked.connect(lambda: self._send("sync"))
        self.b_pause = button("Pause", "pause")
        self.b_pause.clicked.connect(lambda: self._send("resume" if self._st.get("state") == "paused" else "pause"))
        o.addLayout(row(self.dot, self.state, None, self.b_now, self.b_pause, stretch_last=True))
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
        self.sect(o, "1. Sign in", "")
        self.guide = label(
            "The engine signs in with two codes from an app that you register at Yandex once. They are not your "
            "Yandex name and password; never type those here.\n"
            "1. Register an app at oauth.yandex.com: any name, type “For API access or debugging”. A request to "
            "verify the account with Gosuslugi can be ignored.\n"
            "2. Give it the permissions cloud_api:disk.info, cloud_api:disk.read and cloud_api:disk.write.\n"
            "3. Copy ClientID and Client secret from the page of the app into the fields below.\n"
            "4. Press Sign in and type the short code on the page that opens.", "Muted", wrap=True, select=True)
        o.addWidget(self.guide)
        self.e_id, self.e_secret = QLineEdit(), QLineEdit()
        self.e_id.setPlaceholderText("ClientID, 32 letters and digits")
        self.e_secret.setPlaceholderText("Client secret, 32 letters and digits")
        self.e_secret.setEchoMode(QLineEdit.Password)
        b_reg = self.b_reg = button("Register an app", "external")
        b_reg.clicked.connect(lambda: ctx.open_url("https://oauth.yandex.com/client/new"))
        self.b_login = button("Sign in", "key", "Primary")
        self.b_login.clicked.connect(self._login)
        self.b_logout = button("Sign out")
        self.b_logout.clicked.connect(self._logout)
        lay = row(self.e_id, self.e_secret, stretch_last=True)
        lay.setStretch(0, 1)
        lay.setStretch(1, 1)
        o.addLayout(lay)
        o.addLayout(row(self.b_login, b_reg, self.b_logout))
        self.login_text = label("", "Muted", wrap=True)
        o.addWidget(self.login_text)

        self.sect(o, "2. Choose the folders", "The first is a folder on this computer, the second one on Yandex "
                  "Disk; / is the whole disk. Everything in the one is kept in the other.")
        self.b_whole = button("Everything, in my Yandex Disk folder", "folder",
                              tip="The engine takes the place of Yandex's daemon in the folder you have already. "
                                  "Files that are there are not downloaded again.")
        self.b_whole.clicked.connect(self._pick_whole)
        self.b_test = button("Only a test folder", "folder", tip="A new folder, apart from all your files")
        self.b_test.clicked.connect(self._pick_test)
        o.addLayout(row(self.b_whole, self.b_test))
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
        self.b_preview = button("Show what the next sync does", "search",
                                tip="Compares both sides and lists every file. Changes nothing.")
        self.b_preview.clicked.connect(self._preview)
        o.addLayout(row(self.b_preview))

        self.sect(o, "3. What is left out", "Folders that are not synced, by their place in the synced folder. They "
                  "stay on Yandex Disk and on this computer as they are.")
        self.left = QListWidget()
        self.left.setMaximumHeight(150)
        self.left.setSelectionMode(QAbstractItemView.ExtendedSelection)
        o.addWidget(self.left)
        self.b_tree = button("Choose folders", "folder", "Primary")
        self.b_tree.clicked.connect(self._choose)
        self.b_back = button("Sync the selected again", "restart")
        self.b_back.clicked.connect(self._sync_again)
        self.b_import = button("Take the list of Yandex's daemon", "copy",
                               tip="Adds the folders that are left out in the settings of Yandex's daemon")
        self.b_import.clicked.connect(self._import)
        o.addLayout(row(self.b_tree, self.b_back, self.b_import))
        self.left_text = label("", "Muted", wrap=True)
        o.addWidget(self.left_text)

        self.sect(o, "4. Fine-tune", "Changes apply at once, also to a running engine.")
        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        self.fields = {}
        for n, (key, text, kind, low, high, unit) in enumerate([
                ("remote_seconds", "Look for changes on Yandex Disk every", QDoubleSpinBox, 5, 86400, " s"),
                ("local_seconds", "Look for changes on this computer every", QDoubleSpinBox, 0.5, 3600, " s"),
                ("settle_seconds", "Leave a file alone until it was quiet for", QDoubleSpinBox, 0, 600, " s"),
                ("transfers", "Files moving at the same time", QSpinBox, 1, 16, ""),
                ("max_deletes", "Ask me when more files than this would be deleted", QSpinBox, 0, 100000, ""),
                ("max_delete_share", "and they are more than this share of all files", QDoubleSpinBox, 0, 100, " %"),
                ("full_seconds", "Compare everything afresh at least every", QDoubleSpinBox, 30, 86400, " s"),
                ("trash_days", "Keep replaced and deleted files here for", QSpinBox, 1, 3650, " days")]):
            box = kind()
            box.setRange(low, high)
            if kind is QDoubleSpinBox:
                box.setDecimals(0 if unit == " %" else 1)
            box.setSuffix(unit)
            box.setMinimumWidth(110)
            box.setButtonSymbols(kind.NoButtons)
            box.editingFinished.connect(self._save_fields)
            self.fields[key] = box
            form.addWidget(label(text), n, 0)
            form.addWidget(box, n, 1)
        self.ignore = QPlainTextEdit()
        self.ignore.setObjectName("Mono")
        self.ignore.setMinimumWidth(190)
        self.ignore.setToolTip("One name pattern per line, for example *.tmp")
        form.addWidget(label("Names that are not synced, one per line"), 0, 3)
        form.addWidget(self.ignore, 1, 3, 6, 1)
        form.setColumnMinimumWidth(2, 24)
        form.setColumnStretch(3, 1)
        o.addLayout(form)
        b_save = button("Save the names", "check")
        b_save.clicked.connect(self._save_fields)
        b_trash = button("Open the local trash", "folder")
        b_trash.clicked.connect(self._open_trash)
        self.b_reset = button("Compare afresh", "restart", tip="Forgets what both sides had in common. The next sync "
                              "compares everything again and deletes nothing.")
        self.b_reset.clicked.connect(self._reset)
        o.addLayout(row(b_save, b_trash, self.b_reset))
        self.tune_text = label("", "Muted", wrap=True)
        o.addWidget(self.tune_text)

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
                          "the folder on this computer. The engine keeps running when you quit this app; "
                          "Stop ends it.", "Faint", wrap=True))

        self._st: dict = {}
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        ctx.daemon.statusChanged.connect(lambda _s: self._engines())
        ctx.serviceChanged.connect(lambda _s: self._engines())
        ctx.settingChanged.connect(lambda k, _v: k in ("daemon_off", "engine_off", "start_daemon_on_launch",
                                                       "keep_sync_running", "engine_autostart") and self.refresh())
        self._look()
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
        self._look()
        self._fill_forms()
        self.ctx.refresh_service(wait=True)
        self.refresh()
        self._timer.start(1000)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _look(self):
        """The slower questions: asked when the page opens and after something was changed."""
        self._ways = engine_link.installed()
        self._version = next(iter(self._ways.values()), "")
        self._binary = diagnostics.find_binary(self.ctx.settings["binary"]) or ""
        self._own_login = bool(self._version) and engine_link.mod("service").enabled()

    def _engines(self):
        ctx, c = self.ctx, self.yd
        st, sv, s = ctx.daemon.status, ctx.service_state, ctx.settings
        have, off, busy = bool(self._binary), bool(s["daemon_off"]), c.job.running
        why = "" if have else packages.daemon_possible()
        instead = ctx.daemon.by_engine            # then the state is that of the app's own engine
        runs = st.running and not instead
        c.dot.set_color(GOOD if have and runs else OFF)
        if not have:
            c.text.setText(why or "Not installed. The app's own engine works without it.")
        elif instead:
            c.text.setText("Off. The app's own engine works in its place.")
        elif off and not runs:
            c.text.setText("Off, and nothing starts it again.")
        else:
            c.text.setText(f"{st.title}. Syncs {ctx.sync_dir() or 'your Yandex Disk folder'}.")
        c.start.setVisible(have and not runs and not off and not instead)
        c.stop.setVisible(have and runs)
        c.off.setVisible(have and not off)
        c.on.setVisible(have and off)
        c.login.setChecked(sv.installed and sv.enabled)
        c.launch.setChecked(bool(s["start_daemon_on_launch"]))
        c.keep.setChecked(bool(s["keep_sync_running"]))
        for w in (c.login, c.launch, c.keep):
            w.setVisible(have)
            w.setEnabled(not off and not busy)
        c.login.setEnabled(sv.available and not off and not busy)
        c.install.setVisible(not have and not why)
        c.remove.setVisible(have)
        c.more.setVisible(have)
        for b in (c.start, c.stop, c.off, c.on, c.install, c.remove):
            b.setEnabled(not busy)
        self.cb_linger.setVisible(sv.available)
        self.cb_linger.setChecked(sv.linger)

    def _fill_forms(self):
        if not self._version or not engine_link.ready():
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
        for key, box in self.fields.items():
            box.blockSignals(True)
            box.setValue(getattr(cfg, key) * (100 if key == "max_delete_share" else 1))
            box.blockSignals(False)
        self.ignore.setPlainText("\n".join(cfg.ignore))
        self._show_left(cfg)

    def _show_left(self, cfg=None):
        cfg = cfg or engine_link.mod("store").Config.load()
        self.left.clear()
        for p in cfg.exclude:
            self.left.addItem(QListWidgetItem(icons.icon("exclude", "#8D95A3"), p))
        theirs = [d for d in engine_link.mod("engine").daemon_excludes(cfg.remote) if d not in cfg.exclude]
        self.b_import.setVisible(bool(theirs))
        self.left_text.setText("" if cfg.exclude else "Nothing is left out: every folder is synced.")
        if theirs:
            self.left_text.setText("Yandex's daemon also leaves out: " + ", ".join(theirs))

    def refresh(self):
        self._engines()
        c, busy = self.me, self.me.job.running
        have, off = bool(self._version), bool(self.ctx.settings["engine_off"])
        old = have and not engine_link.ready()
        self.own.setVisible(have and not busy and not old)
        c.install.setVisible(not have)
        c.remove.setVisible(have)
        c.update_b.setVisible(have and newer(__version__, self._version))
        c.off.setVisible(have and not off)
        c.on.setVisible(have and off)
        for w in (c.login, c.launch):
            w.setVisible(have)
            w.setEnabled(not off and not busy)
        for b in (c.install, c.remove, c.update_b, c.off, c.on):
            b.setEnabled(not busy)
        c.launch.setChecked(bool(self.ctx.settings["engine_autostart"]))
        c.login.setChecked(self._own_login)
        if not have or busy:                      # while it is being replaced, leave its files alone
            c.dot.set_color(OFF)
            c.start.hide()
            c.stop.hide()
            c.text.setText("Working on it…" if busy else "Not installed. It is a small separate program.")
            return
        if old:
            c.dot.set_color(WARN)
            c.start.hide()
            c.stop.hide()
            c.text.setText(f"Version {self._version} is installed. This app needs a newer one: press Update. Sign-in and "
                           "folders stay as they are.")
            return
        store, auth = engine_link.mod("store"), engine_link.mod("auth")
        self._st = st = store.read_status()
        name, color = LOOK.get(st["state"], (st["state"], OFF))
        how = {"pip": "installed with pip", "package": "installed as a system package"}
        c.dot.set_color(color)
        c.text.setText(("Off, and nothing starts it again. " if off and st["state"] == "stopped" else f"{name}. ")
                       + f"Version {self._version}, " + " and ".join(how[w] for w in self._ways) + ".")
        self.dot.set_color(color)
        self.state.setText(name)
        signed, cfg = auth.signed_in(), store.Config.load()
        ready = signed and bool(cfg.local)
        on = st["state"] != "stopped"
        self.b_start.setVisible(not on and not off)
        self.b_start.setEnabled(ready)
        c.login.setEnabled(ready and not off and engine_link.mod("service").shutil.which("systemctl") is not None)
        for b in (self.b_now, self.b_pause, self.b_stop):
            b.setVisible(on)
        self.b_logout.setVisible(signed)
        self.b_logout.setEnabled(not on)
        self.b_reset.setEnabled(not on and bool(cfg.local))
        self.b_pause.setText("Resume" if st["state"] == "paused" else "Pause")
        self.b_setup.setEnabled(signed and not on)
        self.guide.setVisible(not signed)
        for b in (self.e_id, self.e_secret, self.b_login):
            b.setVisible(not signed)
        self.b_reg.setVisible(not signed)
        self.b_tree.setEnabled(ready)
        self.b_preview.setEnabled(ready and not self._previewing)
        self.b_whole.setEnabled(signed and not on)
        self.b_test.setEnabled(signed and not on)
        self.login_text.setText("Signed in." if signed else getattr(self, "_login_note", "") or "Not signed in yet.")
        text = st.get("message", "")
        if not ready and not on:
            text = "Sign in and choose the folders to start."
        elif st.get("last_sync"):
            text = (f"{text.rstrip('.')}. " if text else "") + (f"{st.get('files', 0):,} file{'' if st.get('files') == 1 else 's'}, {format_size(st.get('bytes', 0))}, "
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
            self.table.setItem(r, 1, QTableWidgetItem(icons.icon(ic, color), t(text)))
            it = QTableWidgetItem(ev["path"])
            it.setToolTip(ev["path"])
            self.table.setItem(r, 2, it)
            note = QTableWidgetItem(t(ev["note"]))
            note.setToolTip(ev["note"])
            self.table.setItem(r, 3, note)

    # --------------------------------------------------------------- actions
    def _reveal(self, item):
        rel = self.table.item(item.row(), 2).text()
        local = engine_link.mod("store").Config.load().local
        if rel and local:
            self.ctx.reveal(os.path.join(local, rel))

    def _job_done(self, card, ok: bool, msg: str):
        card.say(msg)
        self.ctx.log("info" if ok else "error", msg or "Sync engines changed")
        self._look()
        self._fill_forms()
        self.ctx.refresh_service(wait=True)
        self.ctx.daemon.refresh()
        self.refresh()

    # Yandex's daemon
    def _daemon_call(self, what):
        self.yd.say(what() or "")
        self.ctx.refresh_service(wait=True)
        self.refresh()

    def _daemon_install(self):
        if QMessageBox.question(self, "Install Yandex's daemon", "Install the yandex-disk program from Yandex on this "
                                "computer? The system asks for your password.") == QMessageBox.Yes:
            self.yd.job.start(lambda say: packages.daemon_install(say, gui=True)
                              or "Installed. Sign in on the Account page.")
            self.refresh()

    def _daemon_remove(self):
        other = "" if self._st.get("state") not in (None, "stopped") else \
            " The app's own engine is not running, so nothing keeps that folder in sync afterwards."
        if QMessageBox.question(self, "Uninstall Yandex's daemon",
                                "Remove the yandex-disk program? Your Yandex Disk folder, its files, the sign-in and the "
                                f"settings stay.{other}") != QMessageBox.Yes:
            return
        binary = self._binary
        self.ctx.daemon.stop_asked_at = time.time()

        def work(say):
            packages.daemon_uninstall(binary, say, gui=True)
            return "Removed. Your files are still in their folder."
        self.yd.job.start(work)
        self.refresh()

    def _linger(self, on: bool):
        ok, out = service.set_linger(on)
        self.linger_note.setText("" if ok else f"Your system asks for an administrator. Run once: {service.LINGER_FIX}")
        self.linger_note.setVisible(not ok)
        self.ctx.refresh_service(wait=True)
        self._engines()

    # the app's own engine
    def _engine_install(self):
        ways = packages.engine_ways()
        if len(ways) == 1:
            return self._run_install(ways[0][0])
        m = QMenu(self)
        for way, text in ways:
            m.addAction(icons.icon("upload"), text, lambda w=way: self._run_install(w))
        m.exec(self.me.install.mapToGlobal(self.me.install.rect().bottomLeft()))

    def _run_install(self, way: str):
        def work(say):
            was = engine_link.installed()
            if was and not engine_link.mod("cli").stop():
                raise packages.Failed("The engine did not stop, so it was not updated.")
            packages.engine_install(way, say, gui=True)
            if not engine_link.version():
                return "Installed. Restart this app to use it."
            return f"Version {engine_link.version()} is installed."
        self.me.job.start(work)
        self.refresh()

    def _engine_remove(self):
        if QMessageBox.question(self, "Uninstall yandexdisk-engine", "Remove the engine? The files in both folders, the "
                                "sign-in and the settings stay.") != QMessageBox.Yes:
            return

        def work(say):
            packages.engine_uninstall(say, gui=True)
            return "Removed. Your files are still in their folder."
        self.me.job.start(work)
        self.refresh()

    def _service_job(self, on: bool, after: str, start: bool = False):
        """Turning the service on or off waits for a running transfer, so it happens in a thread."""
        sv, eng = engine_link.mod("service"), engine_link.mod("cli")

        def work(_say):
            if not eng.stop():
                raise packages.Failed("The engine did not stop. Try again in a moment.")
            ok, out = sv.enable() if on else sv.disable()
            if not ok:
                raise packages.Failed(out)
            if start and not on:
                eng.start()
            return after
        self.me.job.start(work)
        self.refresh()

    def _engine_login(self, on: bool):
        running = self._st.get("state") not in (None, "stopped")
        self._service_job(on, "Starts at every login now." if on else "Does not start at login any more.", running)

    def _engine_off(self):
        s = self.ctx.settings
        s.set("engine_off", {"service": self._own_login, "launch": bool(s["engine_autostart"])})
        s.set("engine_autostart", False)
        self._service_job(False, "Off. Nothing starts it until you turn it back on.")

    def _engine_on(self):
        s = self.ctx.settings
        was = s["engine_off"] or {}
        s.set("engine_off", {})
        s.set("engine_autostart", bool(was.get("launch")))
        if was.get("service"):
            self._service_job(True, "On again, as it was.")
        else:
            self.me.say(self.ctx.start_engine())
            self.refresh()

    def _save_fields(self):
        store = engine_link.mod("store")
        cfg = store.Config.load()
        old = (dict(vars(cfg)))
        try:
            for key, box in self.fields.items():
                cfg.put(key, box.value() / (100 if key == "max_delete_share" else 1))
            cfg.put("ignore", self.ignore.toPlainText())
        except ValueError as e:
            self.tune_text.setText(str(e))
            return
        if vars(cfg) != old:
            cfg.save()
            store.send("reload")
            self.tune_text.setText("Saved.")

    def _open_trash(self):
        local = engine_link.mod("store").Config.load().local
        d = Path(local or ".") / ".yandexdisk-engine" / "trash"
        if local and d.is_dir():
            self.ctx.open_item(str(d))
        else:
            self.tune_text.setText("The local trash is empty.")

    def _reset(self):
        engine_link.mod("engine").forget()
        self.tune_text.setText("Done. The next sync compares both sides afresh.")

    def _logout(self):
        engine_link.mod("auth").sign_out()
        self.refresh()

    def _login(self):
        cid, secret = self.e_id.text().strip(), self.e_secret.text().strip()
        wrong = engine_link.mod("auth").look_at(cid, secret)
        if wrong:
            self._login_note = wrong
            self.login_text.setText(wrong)
            return
        self._login_note = ""
        EngineLogin(self.ctx, cid, secret, self).exec()
        self.refresh()

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Folder on this computer", str(Path.home()))
        if d:
            self.e_local.setText(d)

    def _setup(self):
        local, remote = self.e_local.text().strip(), self.e_remote.text().strip()
        eng, api = engine_link.mod("engine"), engine_link.mod("api")
        shared = bool(local) and eng.shared_with_daemon(Path(local).expanduser().resolve())
        if shared and not self.ctx.settings["daemon_off"] and self._binary:
            if QMessageBox.question(
                    self, "Take the place of Yandex's daemon", f"{local} belongs to Yandex's daemon now. The engine can "
                    "take it over: the daemon is stopped and kept off, your files stay where they are, and the folders "
                    "the daemon leaves out stay left out.\n\nFiles that differ on both sides are taken from the side "
                    "that changed them last; the other version goes to the engine's trash in that folder.\n\nYou can "
                    "give the folder back at any time with Turn back on.") != QMessageBox.Yes:
                return
            self.yd.say(self.ctx.keep_daemon_off() or "")
        self.b_setup.setEnabled(False)
        self.setup_text.setText("Checking both folders…")

        def work():
            try:
                end = time.time() + 40
                while shared and eng.daemon_running() and time.time() < end:
                    time.sleep(0.5)               # it finishes what it is doing
                cfg = eng.setup(local, remote, api.Client())
                self.bridge.setup.emit(True, f"{cfg.local} and {cfg.remote} on Yandex Disk belong together now. "
                                             "Press Start.")
            except (eng.Refused, api.ApiError, OSError) as e:
                self.bridge.setup.emit(False, str(e))
        threading.Thread(target=work, daemon=True).start()

    def _setup_done(self, ok: bool, msg: str):
        self.setup_text.setText(msg)
        if ok:
            self.ctx.push_to_engine(self.ctx.load_ydconfig())
            cfg = engine_link.mod("store").Config.load()
            self.ctx.set_engine_excludes(cfg.exclude)
            self._fill_forms()
            self.ctx.daemon.refresh()
        self.refresh()

    def _pick_whole(self):
        d = engine_link.mod("engine").daemon_dir()
        self.e_local.setText(str(d) if d else str(Path.home() / "Yandex.Disk"))
        self.e_remote.setText("/")
        self.setup_text.setText("Press Save to use these folders. Nothing is synced before you press Start.")

    def _pick_test(self):
        store = engine_link.mod("store")
        self.e_local.setText(str(Path.home() / "YandexDisk-Engine-Test"))
        self.e_remote.setText(store.DEFAULT_REMOTE)
        self.setup_text.setText("Press Save to use these folders. Nothing is synced before you press Start.")

    # what is left out
    def _choose(self):
        cfg = engine_link.mod("store").Config.load()
        dlg = FolderTree(self.ctx, cfg.remote, cfg.exclude, self)
        if dlg.exec():
            self.ctx.set_engine_excludes(sorted(dlg.excluded))
            self._show_left()

    def _sync_again(self):
        gone = {i.text() for i in self.left.selectedItems()}
        cfg = engine_link.mod("store").Config.load()
        if gone:
            self.ctx.set_engine_excludes([p for p in cfg.exclude if p not in gone])
            self._show_left()

    def _import(self):
        store, eng = engine_link.mod("store"), engine_link.mod("engine")
        cfg = store.Config.load()
        eng.take_excludes(cfg, cfg.remote)
        cfg.save()
        self.ctx.set_engine_excludes(cfg.exclude)
        self._fill_forms()

    def _preview(self):
        self._previewing = True
        self.b_preview.setEnabled(False)
        self.setup_text.setText("Comparing both sides. This reads every file once and can take a while…")

        def work():
            eng = engine_link.mod("engine")
            try:
                e = eng.Engine()
                e.report = lambda *_, **__: None
                try:
                    res = e.preview()
                finally:
                    e.close()
            except Exception as err:              # noqa: BLE001 - shown to the person
                res = str(err)
            self.bridge.preview.emit(res)
        threading.Thread(target=work, daemon=True).start()

    def _previewed(self, res):
        self._previewing = False
        self.setup_text.setText(res if isinstance(res, str) else "")
        self.refresh()
        if not isinstance(res, str):
            PreviewDialog(res, self).exec()

    def _start(self):
        self.me.say(self.ctx.start_engine())

    def _send(self, command: str):
        engine_link.mod("store").send(command)

    def _confirm(self):
        n = len(self._st.get("held", []))
        if QMessageBox.question(self, "Delete files", f"Delete {n} files on the other side too? They go to the "
                                "trash.") == QMessageBox.Yes:
            engine_link.mod("engine").confirm_deletes()

    def _bring_back(self):
        engine_link.mod("engine").keep_held()
