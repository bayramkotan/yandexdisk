"""Pages that change app settings or the daemon's config.cfg."""
from __future__ import annotations

import os
import time
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (QVBoxLayout, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QRadioButton,
                               QSpinBox, QWidget)

from ... import autostart, i18n, icons, profiles, service, shortcuts, yandex_api, ydconfig
from ...daemon import find_binary
from ...status import format_size
from ...i18n import t
from ..widgets import Page, button, label, row


def _check(ctx, key: str, text: str, hint: str = "") -> QCheckBox:
    cb = QCheckBox(text)
    cb.setChecked(bool(ctx.settings[key]))
    cb.toggled.connect(lambda v: ctx.settings.set(key, bool(v)))

    def follow(k, v, cb=cb):
        if k == key and cb.isChecked() != bool(v):
            cb.blockSignals(True)
            cb.setChecked(bool(v))
            cb.blockSignals(False)
    ctx.settingChanged.connect(follow)
    if hint:
        cb.setToolTip(hint)
    return cb


def _form() -> QFormLayout:
    f = QFormLayout()
    f.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    f.setHorizontalSpacing(18)
    f.setVerticalSpacing(10)
    f.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
    return f


class ConfigPage(Page):
    """A page that edits config.cfg and offers Apply / Revert."""

    def apply_bar(self):
        self.applied = label("", "Muted")
        b_revert = button("Revert")
        b_revert.clicked.connect(self.load)
        b_apply = button("Apply", "check", "Primary")
        b_apply.clicked.connect(self._apply)
        self.body.addSpacing(16)
        self.body.addLayout(row(b_apply, b_revert, 12, self.applied))

    def _apply(self):
        cfg = self.ctx.load_ydconfig()
        was = list(cfg.exclude_dirs)
        self.store(cfg)
        self.ctx.save_ydconfig(cfg)
        self.ctx.push_to_engine(cfg, was)
        self.applied.setText(f"Saved to {cfg.path} at {time.strftime('%H:%M')}")

    def load(self):  # override
        pass

    def store(self, cfg):  # override
        pass

    def on_show(self):
        self.load()


# ------------------------------------------------------------------- General
class GeneralPage(Page):
    key = "general"
    title = "General"
    lead = "How the app starts, how the tray icon behaves and how often it checks the daemon."
    icon_name = "general"

    def build(self):
        ctx = self.ctx
        s = self.section("Startup")
        self.cb_autostart = QCheckBox("Open Yandex Disk when I log in")
        self.cb_autostart.setChecked(autostart.is_enabled())
        self.cb_autostart.toggled.connect(self._autostart)
        s.addWidget(self.cb_autostart)
        self.cb_service = QCheckBox("Run Yandex Disk as a service when the system starts (systemd)")
        self.cb_service.setToolTip("The daemon starts with the system and keeps syncing without the tray app. "
                                   "Details on the Background service page.")
        self.cb_service.clicked.connect(self._service)
        b_svc = button("Service details", kind="Flat")
        b_svc.clicked.connect(lambda: ctx.show_page("service"))
        s.addLayout(row(self.cb_service, b_svc))
        self.cb_daemon = _check(ctx, "start_daemon_on_launch", "Start sync when the app opens")
        s.addWidget(self.cb_daemon)
        s.addWidget(_check(ctx, "stop_daemon_on_quit", "Stop sync when I quit the app"))
        s.addWidget(_check(ctx, "confirm_quit", "Ask before quitting"))
        self.menu_entry = label("", "Muted")
        b_menu = button("Add to application menu", "window")
        b_menu.clicked.connect(self._menu_entry)
        s.addLayout(row(b_menu, 10, self.menu_entry))

        s = self.section("Desktop shortcuts", f"Shortcuts are placed in {shortcuts.desktop_dir()}.")
        self.sc = {}
        for kind, text in [("folder", "Yandex Disk folder"), ("app", "Yandex Disk control center"),
                           ("service", "Background service page")]:
            cb = QCheckBox(text)
            cb.setChecked(shortcuts.exists(kind))
            cb.clicked.connect(lambda on, k=kind: self._shortcut(k, on))
            self.sc[kind] = cb
            s.addWidget(cb)

        from ... import filemanager
        s = self.section("File manager menu",
                         "Adds a Yandex Disk entry to the right-click menu: copy a public link, open the folder "
                         "on the web, upload a file again, stop syncing a folder.")
        found = filemanager.present()
        self.fm = {}
        for key, (name, _bins) in filemanager.MANAGERS.items():
            if key not in found and not filemanager.installed(key):
                continue
            cb = QCheckBox(name)
            cb.setChecked(filemanager.installed(key))
            cb.clicked.connect(lambda on, k=key: self._file_manager(k, on))
            self.fm[key] = cb
            s.addWidget(cb)
        if not self.fm:
            s.addWidget(label("No supported file manager found (Dolphin, Files, Nemo, Caja, Thunar).", "Muted"))

        s = self.section("Keyboard shortcuts",
                         "Inside this window every command has a shortcut; see the menus. Shortcuts that work "
                         "everywhere are set up with your desktop: it asks which keys to use.")
        self.cb_keys = _check(ctx, "global_shortcuts", "Use keyboard shortcuts in every program")
        s.addWidget(self.cb_keys)
        self.keys_text = label("", "Muted", wrap=True, select=True)
        s.addWidget(self.keys_text)
        ctx.shortcuts.state.connect(lambda _ok, text: self.keys_text.setText(text))
        ctx.settingChanged.connect(lambda k, v: k == "global_shortcuts" and not v and self.keys_text.setText(""))
        s.addWidget(label("If your desktop does not offer this, bind one of these commands in its keyboard "
                          "settings:", "Muted", wrap=True))
        for cmd, what in [("yandexdisk sync", "Sync now"), ("yandexdisk toggle", "Start or stop sync"),
                          ("yandexdisk open", "Open the Yandex Disk folder"),
                          ("yandexdisk settings stuck", "Show stuck files")]:
            b = button("Copy", "copy")
            b.clicked.connect(lambda _=False, c=cmd: ctx.copy(c, "Command copied"))
            s.addLayout(row(label(cmd, "Mono", select=True), 6, label(what, "Muted"), None, b, stretch_last=True))

        s = self.section("Keeping sync alive",
                         "When a file on Yandex Disk changes, the daemon sends only the difference. For some "
                         "files the server answers that with an error, every time, and sync stays stuck on "
                         "them. The repair makes the daemon upload the whole file again, which the server "
                         "accepts.")
        s.addWidget(_check(ctx, "auto_repair", "Repair refused files automatically"))
        s.addWidget(_check(ctx, "auto_repair_notify", "Tell me when a file was uploaded again"))
        s.addWidget(_check(ctx, "repair_restart_daemon",
                           "Allow a repair to restart the daemon when it does not react for two minutes"))
        s.addWidget(_check(ctx, "keep_sync_running",
                           "Start sync again when the daemon stops without being asked to"))

        s = self.section("Tray icon")
        f = _form()
        self.left = QComboBox()
        self.left.addItem("Open the control center", "window")
        self.left.addItem("Show the menu", "menu")
        self.left.addItem("Sync now", "sync")
        self.left.setCurrentIndex(max(0, self.left.findData(ctx.settings["left_click"])))
        self.left.currentIndexChanged.connect(lambda: ctx.settings.set("left_click", self.left.currentData()))
        self.middle = QComboBox()
        self.middle.addItem("Sync now", "sync")
        self.middle.addItem("Open the Yandex Disk folder", "folder")
        self.middle.addItem("Do nothing", "none")
        self.middle.setCurrentIndex(max(0, self.middle.findData(ctx.settings["middle_click"])))
        self.middle.currentIndexChanged.connect(lambda: ctx.settings.set("middle_click", self.middle.currentData()))
        self.recent = QSpinBox()
        self.recent.setRange(0, 30)
        self.recent.setValue(int(ctx.settings["recent_in_menu"]))
        self.recent.valueChanged.connect(lambda v: ctx.settings.set("recent_in_menu", int(v)))
        f.addRow("Left click", self.left)
        f.addRow("Middle click", self.middle)
        f.addRow("Recent items in menu", self.recent)
        s.addLayout(f)
        s.addWidget(label("Some desktops (KDE Plasma, GNOME with AppIndicator) always show the menu on "
                          "right click and may ignore middle click.", "Faint", wrap=True))

        s = self.section("Status checks")
        f = _form()
        self.poll = QDoubleSpinBox()
        self.poll.setRange(1, 300)
        self.poll.setSuffix(" s")
        self.poll.setValue(float(ctx.settings["poll_interval"]))
        self.poll.valueChanged.connect(lambda v: ctx.settings.set("poll_interval", float(v)))
        self.poll_busy = QDoubleSpinBox()
        self.poll_busy.setRange(0.5, 60)
        self.poll_busy.setSingleStep(0.5)
        self.poll_busy.setSuffix(" s")
        self.poll_busy.setValue(float(ctx.settings["poll_interval_busy"]))
        self.poll_busy.valueChanged.connect(lambda v: ctx.settings.set("poll_interval_busy", float(v)))
        self.hist = QSpinBox()
        self.hist.setRange(50, 10000)
        self.hist.setSingleStep(50)
        self.hist.setValue(int(ctx.settings["history_limit"]))
        self.hist.valueChanged.connect(self._hist_limit)
        f.addRow("Check every", self.poll)
        f.addRow("While syncing, check every", self.poll_busy)
        f.addRow("Keep activity entries", self.hist)
        s.addLayout(f)

        ctx.serviceChanged.connect(lambda _s: self.on_show())
        ctx.settingChanged.connect(lambda k, _v: k in ("shortcuts", "autostart") and self.on_show())
        s = self.section("Daemon program", "Leave empty to use yandex-disk from your PATH.")
        self.binary = QLineEdit(ctx.settings["binary"])
        self.binary.setPlaceholderText(find_binary("") or "yandex-disk not found on PATH")
        self.binary.editingFinished.connect(lambda: ctx.settings.set("binary", self.binary.text().strip()))
        b = button("Browse")
        b.clicked.connect(self._browse_binary)
        s.addLayout(row(self.binary, b, stretch_last=True))

    def _file_manager(self, key: str, on: bool):
        from ... import filemanager
        try:
            paths = filemanager.install(key) if on else filemanager.remove(key)
        except OSError as e:
            self.ctx.log("error", f"File manager menu: {e}")
            self.fm[key].setChecked(filemanager.installed(key))
            return
        name = filemanager.MANAGERS[key][0]
        self.ctx.log("info", f"{name} menu {'added' if on else 'removed'}: " + ", ".join(str(p) for p in paths))

    def _autostart(self, on: bool):
        autostart.set_enabled(on)
        self.ctx.settings.set("autostart", on)

    def on_show(self):
        st = self.ctx.service_state
        self.cb_service.setEnabled(st.available)
        self.cb_service.setChecked(st.installed and st.enabled)
        self.cb_daemon.setEnabled(not (st.installed and st.enabled))
        for k, cb in self.sc.items():
            cb.setChecked(shortcuts.exists(k))
        self.cb_autostart.setChecked(autostart.is_enabled())

    def _service(self, on: bool):
        err = self.ctx.set_service(on)
        if err:
            QMessageBox.warning(self, "Background service", err)
        self.on_show()

    def _shortcut(self, kind: str, on: bool):
        try:
            if on:
                p = shortcuts.create(kind, self.ctx.sync_dir())
                self.ctx.log("info", f"Desktop shortcut created: {p}")
            else:
                shortcuts.remove(kind)
                self.ctx.log("info", f"Desktop shortcut removed: {kind}")
        except OSError as e:
            QMessageBox.warning(self, "Desktop shortcuts", str(e))
        self.on_show()

    def _menu_entry(self):
        path = autostart.install_menu_entry()
        self.menu_entry.setText(f"Added: {path}")

    def _hist_limit(self, v):
        self.ctx.settings.set("history_limit", int(v))
        self.ctx.history.limit = int(v)

    def _browse_binary(self):
        p, _ = QFileDialog.getOpenFileName(self, "yandex-disk program", "/usr/bin")
        if p:
            self.binary.setText(p)
            self.ctx.settings.set("binary", p)


# ------------------------------------------------------------------- Account
class AccountPage(Page):
    key = "account"
    title = "Account"
    lead = "The Yandex account this computer syncs with."
    icon_name = "account"

    def build(self):
        ctx = self.ctx
        from ..profile import ProfileCard
        s = self.section("Accounts on this computer",
                         "Every account has its own folder, sign-in and settings. All of them keep syncing; the tray "
                         "and this window show one at a time.")
        self.accounts = QListWidget()
        self.accounts.setMaximumHeight(110)
        s.addWidget(self.accounts)
        b_use = button("Show this account", "check", "Primary")
        b_use.clicked.connect(self._use_account)
        b_add = button("Add an account", "plus")
        b_add.clicked.connect(lambda: (ctx.add_account(), self._fill_accounts()))
        b_del = button("Remove", "minus")
        b_del.clicked.connect(self._remove_account)
        s.addLayout(row(b_use, b_add, b_del))

        s = self.section("Yandex profile",
                         "Your photo, name, e-mail and plan. This is a separate, read-only connection; the "
                         "sync sign-in below only gives the daemon its own encrypted token, which no other "
                         "program can read.")
        self.card = ProfileCard(ctx)
        s.addWidget(self.card)
        self.b_connect = button("Connect profile", "account", "Primary")
        self.b_connect.clicked.connect(self._connect)
        self.b_disconnect = button("Disconnect profile")
        self.b_disconnect.clicked.connect(self._disconnect)
        self.b_reload = button("Refresh", "sync")
        self.b_reload.clicked.connect(lambda: self.card.load())
        s.addLayout(row(self.b_connect, self.b_disconnect, self.b_reload))
        self.oauth_box = QWidget()
        ob = QVBoxLayout(self.oauth_box)
        ob.setContentsMargins(0, 6, 0, 0)
        ob.setSpacing(6)
        ob.addWidget(label("One-time setup: register a free app at oauth.yandex.com (platform: "
                           "\"Web services\", Redirect URI: https://oauth.yandex.com/verification_code) and "
                           "tick these permissions: " + yandex_api.SCOPES_HINT
                           + ". Then paste its ClientID and Client secret here.", "Muted", wrap=True))
        f = _form()
        self.cid = QLineEdit(ctx.settings["oauth_client_id"])
        self.cid.setPlaceholderText("ClientID")
        self.cid.editingFinished.connect(lambda: ctx.settings.set("oauth_client_id", self.cid.text().strip()))
        self.csec = QLineEdit(ctx.settings["oauth_client_secret"])
        self.csec.setEchoMode(QLineEdit.Password)
        self.csec.setPlaceholderText("Client secret")
        self.csec.editingFinished.connect(lambda: ctx.settings.set("oauth_client_secret", self.csec.text().strip()))
        f.addRow("ClientID", self.cid)
        f.addRow("Client secret", self.csec)
        ob.addLayout(f)
        b_reg = button("Register an app at oauth.yandex.com", "external")
        b_reg.clicked.connect(lambda: ctx.open_url("https://oauth.yandex.com/client/new"))
        ob.addLayout(row(b_reg))
        s.addWidget(self.oauth_box)

        s = self.section("Sync sign-in", "The daemon's own token. Signing in here is what lets yandex-disk sync.")
        self.state = label("", "StatValue")
        self.detail = label("", "Muted", wrap=True, select=True)
        s.addWidget(self.state)
        s.addWidget(self.detail)
        self.b_login = button("Sign in", "key", "Primary")
        self.b_login.clicked.connect(ctx.login)
        self.b_logout = button("Sign out", "quit", "Danger")
        self.b_logout.clicked.connect(self._logout)
        b_id = button("Manage account", "external")
        b_id.clicked.connect(lambda: ctx.open_url("https://id.yandex.com"))
        s.addLayout(row(self.b_login, self.b_logout, b_id))

        s = self.section("Storage", "Updated each time the daemon reports its status.")
        f = _form()
        self.st = {k: label("—") for k in ("total", "used", "available", "trash", "max_file")}
        f.addRow("Total", self.st["total"])
        f.addRow("Used", self.st["used"])
        f.addRow("Free", self.st["available"])
        f.addRow("In trash", self.st["trash"])
        f.addRow("Largest file allowed", self.st["max_file"])
        s.addLayout(f)
        b_web = button("Open Yandex Disk on the web", "external")
        b_web.clicked.connect(lambda: ctx.open_url("https://disk.yandex.com/client/disk"))
        b_trash = button("Open trash on the web", "trash")
        b_trash.clicked.connect(lambda: ctx.open_url("https://disk.yandex.com/client/trash"))
        b_plans = button("Get more space", "plus")
        b_plans.clicked.connect(lambda: ctx.open_url("https://360.yandex.com/premium-plans"))
        s.addLayout(row(b_web, b_trash, b_plans))
        ctx.daemon.statusChanged.connect(self._status)
        ctx.accountChanged.connect(self.on_show)
        self.on_show()

    def _fill_accounts(self):
        self.accounts.clear()
        for name in profiles.names():
            folder = ydconfig.load(profiles.daemon_config(name)).dir
            it = QListWidgetItem(icons.icon("check" if name == self.ctx.account else "account", "#8D95A3"),
                                 f"{t(profiles.title(name))}    {folder}")
            it.setData(Qt.UserRole, name)
            self.accounts.addItem(it)
            if name == self.ctx.account:
                self.accounts.setCurrentItem(it)

    def _use_account(self):
        it = self.accounts.currentItem()
        if it is not None and it.data(Qt.UserRole) != self.ctx.account:
            self.ctx.switch_account(it.data(Qt.UserRole))

    def _remove_account(self):
        it = self.accounts.currentItem()
        name = it.data(Qt.UserRole) if it is not None else ""
        if not name or name == self.ctx.account:
            QMessageBox.information(self, "Remove the account", "The first account and the one that is shown cannot be "
                                    "removed. Show another account first.")
            return
        self.ctx.remove_account(name)
        self._fill_accounts()

    def _status(self, st):
        for k, w in self.st.items():
            w.setText(format_size(getattr(st, k)))

    def _connect(self):
        from ..profile import ConnectDialog
        self.ctx.settings.set("oauth_client_id", self.cid.text().strip())
        self.ctx.settings.set("oauth_client_secret", self.csec.text().strip())
        if not self.cid.text().strip() or not self.csec.text().strip():
            QMessageBox.information(self, "Connect profile",
                                    "Paste the ClientID and Client secret of your app first. The setup steps "
                                    "are right below the buttons.")
            self.oauth_box.show()
            return
        if ConnectDialog(self.ctx, self).exec():
            self.card.load()
        self._profile_buttons()

    def _disconnect(self):

        yandex_api.forget()
        self.card.load()
        self._profile_buttons()

    def _profile_buttons(self):

        connected = bool(yandex_api.load_token())
        self.b_connect.setVisible(not connected)
        self.b_disconnect.setVisible(connected)
        self.b_reload.setVisible(connected)
        self.oauth_box.setVisible(not connected)

    def on_show(self):
        self._profile_buttons()
        self._fill_accounts()
        if not self.card.data:
            self.card.load()
        cfg = self.ctx.load_ydconfig()
        auth = Path(cfg.auth).expanduser()
        if self.ctx.signed_in():
            self.state.setText("Signed in")
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(auth.stat().st_mtime))
            self.detail.setText(f"Token saved in {auth} on {when}.")
        else:
            self.state.setText("Not signed in")
            self.detail.setText(f"No token at {auth}. Sign in to let the daemon reach your files.")
        self.b_logout.setEnabled(self.ctx.signed_in())
        self._status(self.ctx.daemon.status)

    def _logout(self):
        if QMessageBox.question(self, "Sign out",
                                "Stop sync and delete the saved token? Files already on this computer stay "
                                "where they are.") == QMessageBox.Yes:
            self.ctx.logout()


# ------------------------------------------------------------------- Folders
class FoldersPage(ConfigPage):
    key = "folders"
    title = "Folders and sync mode"
    lead = "Where files are kept on this computer and which direction changes travel."
    icon_name = "folder"

    def build(self):
        s = self.section("Yandex Disk folder", "Stop sync before moving the folder. The daemon does not "
                                               "move existing files for you.")
        self.dir = QLineEdit()
        b = button("Choose")
        b.clicked.connect(lambda: self._pick(self.dir, True))
        bo = button("Open", "folder")
        bo.clicked.connect(lambda: self.ctx.open_item(self.dir.text()))
        s.addLayout(row(self.dir, b, bo, stretch_last=True))
        self.free = label("", "Faint")
        s.addWidget(self.free)

        s = self.section("Sync mode")
        self.mode = QButtonGroup(self)
        modes = [
            ("Two-way", "Changes on this computer upload; changes on the web download."),
            ("Download only", "Nothing on this computer is uploaded. Local edits stay local."),
            ("Download only, replace local edits",
             "Like download only, but local edits are overwritten by the copy on Yandex Disk."),
        ]
        for i, (t, h) in enumerate(modes):
            rb = QRadioButton(t)
            self.mode.addButton(rb, i)
            s.addWidget(rb)
            hl = label(h, "Faint", wrap=True)
            hl.setContentsMargins(26, 0, 0, 4)
            s.addWidget(hl)

        s = self.section("Files used by the daemon")
        f = _form()
        self.cfg_path = QLineEdit(self.ctx.settings["config_path"])
        bc = button("Choose")
        bc.clicked.connect(lambda: self._pick(self.cfg_path, False))
        self.auth = QLineEdit()
        ba = button("Choose")
        ba.clicked.connect(lambda: self._pick(self.auth, False))
        f.addRow("Config file", row(self.cfg_path, bc, stretch_last=True))
        f.addRow("Token file", row(self.auth, ba, stretch_last=True))
        s.addLayout(f)
        self.apply_bar()
        self.load()

    def _pick(self, edit: QLineEdit, folder: bool):
        start = edit.text() or str(Path.home())
        if folder:
            p = QFileDialog.getExistingDirectory(self, "Choose folder", start)
        else:
            p, _ = QFileDialog.getSaveFileName(self, "Choose file", start,
                                               options=QFileDialog.DontConfirmOverwrite)
        if p:
            edit.setText(p)

    def load(self):
        cfg = self.ctx.load_ydconfig()
        self.dir.setText(cfg.dir)
        self.auth.setText(cfg.auth)
        self.cfg_path.setText(self.ctx.settings["config_path"])
        self.mode.button(2 if cfg.read_only and cfg.overwrite else 1 if cfg.read_only else 0).setChecked(True)
        try:
            import shutil
            target = Path(cfg.dir).expanduser()
            target = target if target.exists() else Path.home()
            self.free.setText(f"{format_size(shutil.disk_usage(target).free)} free on this drive")
        except OSError:
            self.free.setText("")

    def store(self, cfg):
        cfg.dir = os.path.expanduser(self.dir.text().strip() or str(ydconfig.DEFAULT_SYNC_DIR))
        cfg.auth = os.path.expanduser(self.auth.text().strip() or str(ydconfig.DEFAULT_AUTH))
        m = self.mode.checkedId()
        cfg.read_only = m in (1, 2)
        cfg.overwrite = m == 2
        Path(cfg.dir).mkdir(parents=True, exist_ok=True)

    def _apply(self):
        new_cfg = os.path.expanduser(self.cfg_path.text().strip() or str(ydconfig.DEFAULT_CONFIG))
        self.ctx.settings.set("config_path", new_cfg)
        super()._apply()


# ---------------------------------------------------------------- Exclusions
class ExclusionsPage(ConfigPage):
    key = "exclusions"
    title = "Excluded folders"
    lead = ("Folders listed here are never synced in either direction, neither by Yandex's daemon nor by the app's own "
            "engine. Paths are relative to your Yandex Disk folder.")
    icon_name = "exclude"

    def build(self):
        self.list = QListWidget()
        self.list.setMinimumHeight(260)
        self.list.setSelectionMode(QListWidget.ExtendedSelection)
        self.body.addWidget(self.list)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Folder path, for example Photos/Raw")
        self.name.returnPressed.connect(self._add_typed)
        b_add = button("Add", "plus")
        b_add.clicked.connect(self._add_typed)
        b_pick = button("Pick a folder", "folder")
        b_pick.clicked.connect(self._pick)
        b_rm = button("Remove selected", "minus")
        b_rm.clicked.connect(self._remove)
        self.body.addLayout(row(self.name, b_add, b_pick, b_rm, stretch_last=True))
        self.body.addWidget(label("The daemon can exclude folders only, not single files or patterns. "
                                  "Excluding a folder does not delete it from the web.", "Faint", wrap=True))
        self.apply_bar()
        self.load()

    def _items(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def _add(self, rel: str):
        rel = rel.strip().strip("/")
        if rel and rel not in self._items():
            it = QListWidgetItem(icons.icon("exclude", "#8D95A3"), rel)
            if not (Path(self.ctx.sync_dir()) / rel).exists():
                it.setToolTip("This folder does not exist yet.")
            self.list.addItem(it)

    def _add_typed(self):
        self._add(self.name.text())
        self.name.clear()

    def _pick(self):
        base = self.ctx.sync_dir()
        p = QFileDialog.getExistingDirectory(self, "Exclude a folder", base)
        if not p:
            return
        try:
            rel = os.path.relpath(p, base)
        except ValueError:
            rel = ".."
        if rel.startswith(".."):
            QMessageBox.warning(self, "Outside Yandex Disk",
                                f"Pick a folder inside {base}. Only folders being synced can be excluded.")
            return
        self._add(rel)

    def _remove(self):
        for it in self.list.selectedItems():
            self.list.takeItem(self.list.row(it))

    def load(self):
        self.list.clear()
        for d in self.ctx.load_ydconfig().exclude_dirs:
            self._add(d)

    def store(self, cfg):
        cfg.exclude_dirs = self._items()


# ------------------------------------------------------------------- Network
class NetworkPage(ConfigPage):
    key = "network"
    title = "Network"
    lead = "How sync reaches the servers of Yandex. It applies to Yandex's daemon and to the app's own engine."
    icon_name = "network"

    def build(self):
        s = self.section("Proxy")
        self.group = QButtonGroup(self)
        for i, t in enumerate(["Use system settings", "No proxy", "Manual proxy"]):
            rb = QRadioButton(t)
            self.group.addButton(rb, i)
            s.addWidget(rb)
        self.group.idToggled.connect(self._toggle)
        self.manual = QWidget()
        f = _form()
        f.setContentsMargins(26, 4, 0, 0)
        self.manual.setLayout(f)
        self.proto = QComboBox()
        self.proto.addItems(list(ydconfig.PROXY_PROTOCOLS))
        self.host = QLineEdit()
        self.host.setPlaceholderText("proxy.example.com")
        self.port = QSpinBox()
        self.port.setRange(0, 65535)
        self.login = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        f.addRow("Type", self.proto)
        f.addRow("Address", self.host)
        f.addRow("Port", self.port)
        f.addRow("User name", self.login)
        f.addRow("Password", self.password)
        s.addWidget(self.manual)
        s.addWidget(label("The app's own engine can use proxies of the types http and https. With a SOCKS proxy "
                          "set here it does not start.", "Faint", wrap=True))
        s.addWidget(label("The proxy password is stored in config.cfg as plain text, like the daemon expects.",
                          "Faint", wrap=True))

        s = self.section("Connection test")
        self.test_result = label("", "Muted", wrap=True)
        b = button("Test connection", "network")
        b.clicked.connect(self._test)
        s.addLayout(row(b, 10, self.test_result))
        self.apply_bar()
        self.load()

    def _toggle(self, *_):
        self.manual.setEnabled(self.group.checkedId() == 2)

    def load(self):
        p = self.ctx.load_ydconfig().proxy
        self.group.button({"auto": 0, "no": 1}.get(p.mode, 2)).setChecked(True)
        self.proto.setCurrentText(p.protocol or "https")
        self.host.setText(p.host)
        self.port.setValue(p.port)
        self.login.setText(p.login)
        self.password.setText(p.password)
        self._toggle()

    def store(self, cfg):
        m = self.group.checkedId()
        cfg.proxy = ydconfig.Proxy(mode={0: "auto", 1: "no"}.get(m, "manual"),
                                   protocol=self.proto.currentText(), host=self.host.text().strip(),
                                   port=self.port.value(), login=self.login.text(),
                                   password=self.password.text())

    def _test(self):
        import socket
        self.test_result.setText("Testing…")
        self.repaint()
        try:
            t0 = time.time()
            with socket.create_connection(("cloud-api.yandex.net", 443), timeout=5):
                pass
            self.test_result.setText(f"Reached cloud-api.yandex.net in {int((time.time() - t0) * 1000)} ms "
                                     "(direct connection, without the proxy).")
        except OSError as e:
            self.test_result.setText(f"Could not reach cloud-api.yandex.net: {e}")


# ------------------------------------------------------------- Notifications
class NotificationsPage(Page):
    key = "notifications"
    title = "Notifications"
    lead = "Desktop notifications shown by the tray icon."
    icon_name = "bell"

    def build(self):
        ctx = self.ctx
        s = self.section("Tell me when")
        s.addWidget(_check(ctx, "notify_sync_done", "Sync finishes"))
        s.addWidget(_check(ctx, "notify_new_files", "New files arrive (one summary per sync)"))
        s.addWidget(_check(ctx, "notify_errors", "The daemon reports an error or loses connection"))
        s.addWidget(_check(ctx, "notify_start_stop", "Sync starts or stops"))
        s.addWidget(_check(ctx, "notify_publish", "A public link is copied"))
        s = self.section("Quiet")
        s.addWidget(_check(ctx, "do_not_disturb", "Do not disturb: hold every notification"))
        b = button("Send a test notification", "bell")
        b.clicked.connect(lambda: ctx.notify("Yandex Disk", "Notifications are working.", force=True))
        s.addLayout(row(b))


# ---------------------------------------------------------------- Appearance
class AppearancePage(Page):
    key = "appearance"
    title = "Appearance"
    lead = "Colors of this window and the look of the tray icon."
    icon_name = "appearance"

    def build(self):
        ctx = self.ctx
        s = self.section("Language", "The log, the reports and the command line stay in English.")
        self.lang = QComboBox()
        self.lang.addItem("Follow the system", "system")
        for code, name in i18n.available().items():
            self.lang.addItem(name, code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(ctx.settings["language"])))
        self.lang.currentIndexChanged.connect(self._language)
        self.b_restart = button("Restart now", "restart", "Primary")
        self.b_restart.clicked.connect(lambda: ctx.relaunch("--page", "appearance"))
        self.b_restart.hide()
        s.addLayout(row(self.lang, self.b_restart))

        s = self.section("Window theme")
        self.theme = QButtonGroup(self)
        for i, (k, t) in enumerate([("system", "Follow the system"), ("light", "Light"), ("dark", "Dark")]):
            rb = QRadioButton(t)
            rb.setProperty("k", k)
            rb.setChecked(ctx.settings["theme"] == k)
            self.theme.addButton(rb, i)
            s.addWidget(rb)
        self.theme.buttonClicked.connect(lambda b: ctx.set_theme(b.property("k")))

        s = self.section("Tray icon", "Pick the style that reads best on your panel.")
        self.tray = QButtonGroup(self)
        for k, t in [("color", "Colored status"), ("mono-light", "Light, for dark panels"),
                     ("mono-dark", "Dark, for light panels")]:
            rb = QRadioButton(t)
            rb.setProperty("k", k)
            rb.setIcon(icons.tray_icon("idle", k))
            rb.setIconSize(QSize(24, 24))
            rb.setChecked(ctx.settings["tray_style"] == k)
            self.tray.addButton(rb)
            s.addWidget(rb)
        self.tray.buttonClicked.connect(lambda b: ctx.set_tray_style(b.property("k")))
        s.addWidget(_check(ctx, "show_percent_in_tooltip", "Show sync progress in the tray tooltip"))

    def _language(self):
        self.ctx.settings.set("language", self.lang.currentData())
        self.b_restart.show()                     # texts get their language when a window is made
