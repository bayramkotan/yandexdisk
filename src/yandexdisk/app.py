"""Application controller: owns the daemon, tray, window and shared state."""
from __future__ import annotations

import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from . import __version__, icons, repair, service, theme, ydconfig
from . import status as S
from .daemon import Daemon
from .settings import LOG_FILE, History, Published, Settings

SERVER_NAME = f"yandexdisk-{os.getuid() if hasattr(os, 'getuid') else 'user'}"


def send_to_running(message: str, timeout: int = 800) -> bool:
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if not sock.waitForConnected(timeout):
        return False
    sock.write(message.encode())
    sock.flush()
    sock.waitForBytesWritten(timeout)
    sock.disconnectFromServer()
    return True


class Context(QObject):
    historyChanged = Signal()
    publishedChanged = Signal()
    themeChanged = Signal(dict)
    logAdded = Signal(tuple)
    accountChanged = Signal()
    diagnosticsDone = Signal(int, int)
    stuckChanged = Signal(list)
    serviceChanged = Signal(object)
    settingChanged = Signal(str, object)
    logCleared = Signal()

    def __init__(self, app: QApplication):
        super().__init__()
        self.app = app
        self.settings = Settings()
        self.settings.on_change = lambda k, v: self.settingChanged.emit(k, v)
        self.history = History(limit=int(self.settings["history_limit"]))
        self.published = Published()
        self.logs: list[tuple] = []
        self._file_log = self._make_file_logger()
        self.colors = theme.apply(app, self.settings["theme"])
        self.daemon = Daemon(self.settings, self)
        self.daemon.logged.connect(self.log)
        self.daemon.statusChanged.connect(self._on_status)
        self.daemon.stateChanged.connect(self._on_state)
        self.daemon.commandFinished.connect(self._on_command)
        self.service_state = service.state()
        self.daemon.use_service = lambda: self.service_state.installed and self.service_state.enabled
        self._svc_timer = QTimer(self)
        self._svc_timer.timeout.connect(self.refresh_service)
        self._auto_tried: dict[str, float] = self._load_auto_state()
        self._auto_last_run = max(self._auto_tried.values(), default=0.0)
        self._auto_streak = 0          # automatic runs in a row that did not clear the error
        self._auto_paused = False
        self._auto_running = False
        self.stuck: list = []
        self._stuck_checked = 0.0
        self._stuck_key = ""
        from .repair_runner import Repairer
        self.repairer = Repairer(self)
        self.repairer.finished.connect(self._repair_finished)
        from .updater import Updater
        self.updater = Updater(self)
        self.updater.checked.connect(self._update_checked)
        self.window = None
        self.tray = None
        self._new_this_sync: list[dict] = []
        self._last_error_notified = ""

    # ------------------------------------------------------------------ setup
    def _make_file_logger(self):
        lg = logging.getLogger("yandexdisk")
        lg.setLevel(logging.INFO)
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            h = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            lg.addHandler(h)
        except OSError:
            pass
        return lg

    def start(self, hidden: bool, page: str | None):
        from .ui.tray import Tray
        from .ui.window import ControlCenter
        self.window = ControlCenter(self)
        self.tray = Tray(self)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        else:
            self.log("warn", "No system tray found. Install an AppIndicator/StatusNotifier extension "
                             "(GNOME) or use KDE, XFCE, Cinnamon. The control center stays open instead.")
            hidden = False
        self.log("info", f"yandexdisk {__version__} started")
        QTimer.singleShot(4000, self._check_leftovers)
        QTimer.singleShot(20000, self.updater.maybe_check_daily)
        self._upd_timer = QTimer(self)
        self._upd_timer.timeout.connect(self.updater.maybe_check_daily)
        self._upd_timer.start(3 * 3600 * 1000)
        self.daemon.start_polling()
        self._svc_timer.start(15000)
        if self.settings["start_daemon_on_launch"]:
            QTimer.singleShot(1500, self._autostart_daemon)
        if not hidden or page:
            self.show_page(page)
        self.app.aboutToQuit.connect(self._about_to_quit)

    def _update_checked(self, latest: str, msg: str):
        if self.updater.available and latest != self.settings["skip_version"]:
            if getattr(self, "_told_update", "") != latest:
                self._told_update = latest
                self.notify("Yandex Disk", f"Version {latest} is ready. Open About to update with one click.",
                            force=True)
        if self.tray:
            self.tray.set_update(latest if self.updater.available else "")

    def _check_leftovers(self):
        sessions = repair.load_sessions()
        if sessions:
            n = sum(len(s.parked()) for s in sessions)
            self.log("warn", f"{n} files are still parked from an unfinished re-upload")
            self.notify("Yandex Disk", f"{n} files are still parked from an unfinished repair. "
                                       "Open Stuck files to put them back.", "warn", force=True)

    def refresh_stuck(self, force: bool = False):
        st = self.daemon.status
        now = time.time()
        if not force and now - self._stuck_checked < 30:
            return
        self._stuck_checked = now
        try:
            found = repair.find_stuck(self.sync_dir(), st.error_path, st.errors[-1] if st.errors else "")
        except OSError as e:
            self.log("warn", f"Could not read the daemon log: {e}")
            found = []
        # while sync is healthy, only report files the daemon still names
        if st.state == S.IDLE and not st.error_path:
            found = []
        key = "|".join(f.path for f in found)
        self.stuck = found
        if key != self._stuck_key:
            self._stuck_key = key
            if found:
                self.log("warn", f"{len(found)} stuck files: " + ", ".join(f.path for f in found[:5]))
        self.stuckChanged.emit(found)
        self._maybe_auto_repair(found)

    # ---------------------------------------------------------- auto repair
    AUTO_GAP = 10 * 60          # at most one automatic repair every ten minutes
    AUTO_MAX_STREAK = 2         # then stop and ask the user

    def _load_auto_state(self) -> dict:
        import json
        from .settings import STATE_DIR
        try:
            data = json.loads((STATE_DIR / "autorepair.json").read_text(encoding="utf-8"))
            return {k: float(v) for k, v in data.items()}
        except (OSError, ValueError, AttributeError):
            return {}

    def _save_auto_state(self):
        import json
        from .settings import STATE_DIR
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            (STATE_DIR / "autorepair.json").write_text(json.dumps(self._auto_tried), encoding="utf-8")
        except OSError:
            pass

    def _repair_finished(self, res: dict):
        if not self._auto_running:
            self._auto_streak = 0          # a manual repair resets the automatic one
            self._auto_paused = False
            return
        self._auto_running = False
        if res.get("still"):
            self._auto_streak += 1
        else:
            self._auto_streak = 0
        if self._auto_streak >= self.AUTO_MAX_STREAK:
            self._auto_paused = True
            self.log("warn", "Automatic repair paused: two automatic repairs in a row did not clear the error")
            self.notify("Yandex Disk", "Automatic repair is paused because the same files keep failing. "
                                       "Open Stuck files to look at them.", "warn", force=True)

    def _maybe_auto_repair(self, found: list):
        s = self.settings
        if not s["auto_repair"] or not found or self.repairer.running or self._auto_paused:
            return
        if time.time() - self._auto_last_run < self.AUTO_GAP:
            return
        st = self.daemon.status
        if st.state != S.ERROR or not st.running:
            return
        now = time.time()
        cooldown = float(s["auto_repair_cooldown"]) * 60
        after = int(s["auto_repair_after"])
        picks = [f.path for f in found
                 if f.exists and (f.attempts >= after or (f.current and f.attempts == 0))
                 and now - self._auto_tried.get(f.path, 0) > cooldown]
        if not picks:
            return
        for p in picks:
            self._auto_tried[p] = now
        self._auto_last_run = now
        self._auto_running = True
        self._save_auto_state()
        self.log("info", f"Automatic repair: re-uploading {len(picks)} stuck files")
        if s["auto_repair_notify"]:
            self.notify("Yandex Disk", f"Re-uploading {len(picks)} stuck file{'s' if len(picks) != 1 else ''} "
                                       "automatically.")
        err = self.repairer.start(picks)
        if err:
            self._auto_running = False
            self.log("warn", f"Automatic repair did not start: {err}")

    # -------------------------------------------------------------- service
    def take_over(self) -> str:
        """Quit other Yandex Disk tray apps, stop them starting at login, and run the service."""
        from .diagnostics import scan_processes
        _daemons, frontends = scan_processes()
        service.quit_frontends([p for p, _ in frontends])
        for path, active in service.frontend_autostarts():
            if active:
                service.disable_frontend_autostart(path)
        err = self.set_service(True)
        if not err:
            self.log("info", "The service now runs the Yandex Disk daemon")
        return err

    def refresh_service(self):
        old = self.service_state
        self.service_state = service.state()
        n = self.service_state
        self._service_watchdog(n)
        if (old.active, old.enabled, old.installed, old.linger) != (n.active, n.enabled, n.installed, n.linger):
            self.serviceChanged.emit(n)

    def _service_watchdog(self, n):
        """If the service keeps failing, never leave the computer without sync:
        switch the service off and start the daemon the normal way."""
        failing = n.installed and n.enabled and (n.active == "failed" or n.sub == "auto-restart")
        now = time.time()
        if not failing:
            self._svc_failing_since = 0.0
            return
        if not getattr(self, "_svc_failing_since", 0.0):
            self._svc_failing_since = now
            return
        if now - self._svc_failing_since < 60:
            return
        self._svc_failing_since = 0.0
        why = service.last_error() or "it keeps exiting"
        self.log("error", f"The background service could not start ({why}); switched it off and "
                          "started the daemon the normal way")
        service.disable(now=True)
        self.daemon.start()
        self.notify("Yandex Disk", f"The background service could not start: {why}. "
                                   "Sync was started the normal way instead.", "warn", force=True)

    def set_service(self, on: bool) -> str:
        """Run the daemon under systemd (on) or from this app (off). Returns an error text or ''."""
        if not service.available():
            return "systemd user services are not available on this system."
        if on:
            binary = self.daemon.binary
            if not binary:
                return "yandex-disk is not installed."
            if self.daemon.status.running and not self.service_state.running:
                # hand the running daemon over to systemd
                import subprocess
                subprocess.run([binary, "stop"], capture_output=True, timeout=30,
                               env=dict(os.environ, LC_ALL="C"))
            cfg = os.path.expanduser(self.settings["config_path"])
            cfg = cfg if os.path.isfile(cfg) else ""
            self.log("info", "Testing the service command in the foreground before enabling it")
            ok, out = service.preflight(binary, cfg)
            if not ok:
                self.log("error", f"Service test failed: {out}")
                QTimer.singleShot(500, lambda: self.daemon.start())
                return ("The daemon does not start with the service command, so the service was not "
                        f"enabled. The daemon said: {out}")
            ok, out = service.install(binary, cfg)
            if not ok:
                return out
            ok, out = service.enable(now=True)
            self.log("info" if ok else "error", f"Service enabled: {out}" if ok else f"Could not enable service: {out}")
        else:
            ok, out = service.disable(now=True)
            self.log("info" if ok else "error", "Service disabled" if ok else f"Could not disable service: {out}")
            if ok and self.settings["start_daemon_on_launch"]:
                QTimer.singleShot(1500, lambda: self.daemon.start())
        self.refresh_service()
        QTimer.singleShot(1500, self.daemon.refresh)
        return "" if ok else out

    def _autostart_daemon(self):
        st = self.daemon.status.state
        if self.daemon.use_service():
            return          # systemd starts the daemon
        if st == S.STOPPED and self.signed_in() and self.load_ydconfig().exists:
            self.log("info", "Starting the daemon (start sync when the app opens is on)")
            self.daemon.start()

    # ------------------------------------------------------------------- log
    def log(self, level: str, msg: str):
        entry = (time.time(), level, msg)
        self.logs.append(entry)
        del self.logs[:-5000]
        getattr(self._file_log, {"warn": "warning"}.get(level, level), self._file_log.info)(msg)
        self.logAdded.emit(entry)

    def clear_log(self):
        self.logs.clear()
        for h in self._file_log.handlers:
            try:
                h.flush()
                h.stream.seek(0)
                h.stream.truncate()
            except (AttributeError, OSError, ValueError):
                pass
        self.logCleared.emit()

    # ----------------------------------------------------------- notifications
    def notify(self, title: str, msg: str, kind: str = "info", force: bool = False):
        if not force and self.settings["do_not_disturb"]:
            return
        if self.tray is None or not self.tray.isVisible():
            return
        self._last_notice = title
        icon = {"error": QSystemTrayIcon.Critical, "warn": QSystemTrayIcon.Warning}.get(
            kind, QSystemTrayIcon.Information)
        self.tray.showMessage(title, msg, icon, 6000)

    # --------------------------------------------------------------- daemon
    def _on_status(self, st: S.DaemonStatus):
        if st.state == S.ERROR or st.error_path:
            self.refresh_stuck(force=st.error_path not in self._stuck_key)
        elif self.stuck and st.state == S.IDLE:
            self.refresh_stuck(force=True)
        new = self.history.record(st.last_items)
        if new:
            self._new_this_sync += new
            self.historyChanged.emit()
        if st.errors and self.settings["notify_errors"]:
            err = st.errors[-1]
            if err != self._last_error_notified:
                self._last_error_notified = err
                where = f"\n{st.error_path}" if st.error_path else ""
                self.notify("Yandex Disk error", err + where, "error")
                self.log("error", f"Daemon error: {err}")
        elif not st.errors:
            self._last_error_notified = ""

    def _on_state(self, old: str, new: str):
        self.log("info", f"State: {S.STATE_TITLES.get(old, old)} → {S.STATE_TITLES.get(new, new)}")
        s = self.settings
        if self.repairer.running:
            return          # a repair moves files and restarts the daemon on purpose; stay quiet
        if new == S.IDLE and old in (S.BUSY, S.INDEX):
            items = self._new_this_sync
            if s["notify_new_files"] and items:
                names = ", ".join(os.path.basename(i["path"]) for i in items[:3])
                more = f" and {len(items) - 3} more" if len(items) > 3 else ""
                self.notify("New in Yandex Disk", names + more)
            elif s["notify_sync_done"]:
                self.notify("Yandex Disk", "Sync finished. Everything is up to date.")
            self._new_this_sync = []
        elif new == S.NO_NET and s["notify_errors"]:
            self.notify("Yandex Disk", "No connection to Yandex. Sync will resume on its own.", "warn")
        if s["notify_start_stop"]:
            if new == S.STOPPED and old in S.ACTIVE_STATES:
                self.notify("Yandex Disk", "Sync stopped.")
            elif old in (S.STOPPED, S.STARTING) and new in (S.IDLE, S.BUSY, S.INDEX):
                self.notify("Yandex Disk", "Sync started.")

    def _on_command(self, name: str, code: int, out: str):
        if code != 0 and name in ("start", "stop", "sync") and self.settings["notify_errors"]:
            self.notify(f"Could not {name} sync", (out.splitlines() or ["Unknown error"])[-1], "error")

    def toggle_daemon(self):
        st = self.daemon.status.state
        if st in S.ACTIVE_STATES or st == S.STARTING:
            self.daemon.stop()
        else:
            if not self.signed_in():
                self.login()
                return
            self.daemon.start()

    # ---------------------------------------------------------------- config
    def load_ydconfig(self) -> ydconfig.YDConfig:
        return ydconfig.load(os.path.expanduser(self.settings["config_path"]))

    def save_ydconfig(self, cfg: ydconfig.YDConfig, ask_restart: bool = True):
        path = ydconfig.save(cfg)
        self.log("info", f"Saved daemon config {path}")
        self.accountChanged.emit()
        if ask_restart and self.daemon.status.running:
            r = QMessageBox.question(self.window, "Restart sync",
                                     "The daemon reads its settings when it starts. Restart it now?")
            if r == QMessageBox.Yes:
                self.daemon.restart()

    def sync_dir(self) -> str:
        if self.daemon.status.path:
            return self.daemon.status.path
        return os.path.expanduser(self.load_ydconfig().dir)

    def signed_in(self) -> bool:
        auth = Path(self.load_ydconfig().auth).expanduser()
        return auth.is_file() and auth.stat().st_size > 0

    def login(self):
        from .ui.login import LoginDialog
        cfg = self.load_ydconfig()
        if not cfg.exists:
            # create a minimal config so the daemon knows where to sync
            Path(cfg.dir).expanduser().mkdir(parents=True, exist_ok=True)
            ydconfig.save(cfg)
            self.log("info", f"Created daemon config {cfg.path}")
        dlg = LoginDialog(self, self.window if self.window and self.window.isVisible() else None)
        dlg.exec()

    def after_login(self):
        self.accountChanged.emit()
        self.notify("Yandex Disk", "Signed in. Starting sync.", force=True)
        self.daemon.start()

    def logout(self):
        def remove(*_):
            auth = Path(self.load_ydconfig().auth).expanduser()
            try:
                auth.unlink()
                self.log("info", f"Signed out, removed {auth}")
            except OSError as e:
                self.log("error", f"Could not remove {auth}: {e}")
            self.accountChanged.emit()
        if self.daemon.status.running:
            self.daemon.stop(remove)
        else:
            remove()

    # ------------------------------------------------------------- shell ops
    def open_url(self, url: str):
        QDesktopServices.openUrl(QUrl(url))

    def open_item(self, path: str):
        if path and os.path.exists(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        else:
            self.log("warn", f"Not found on this computer: {path}")
            self.notify("Yandex Disk", f"Not found on this computer: {os.path.basename(path)}", "warn", force=True)

    def reveal(self, path: str):
        import shutil
        import subprocess
        if shutil.which("dbus-send"):
            uri = QUrl.fromLocalFile(path).toString()
            r = subprocess.run(["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.FileManager1",
                                "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1.ShowItems",
                                f"array:string:{uri}", "string:"], capture_output=True)
            if r.returncode == 0:
                return
        self.open_item(os.path.dirname(path) or path)

    def open_sync_folder(self):
        self.open_item(self.sync_dir())

    def copy(self, text: str, toast: str = ""):
        QGuiApplication.clipboard().setText(text)
        if toast:
            self.log("info", f"{toast}: {text}")

    def publish_path(self, path: str):
        def done(code, out, url):
            if code == 0 and url:
                self.published.add(path, url)
                self.publishedChanged.emit()
                self.copy(url)
                self.log("info", f"Public link for {path}: {url}")
                if self.settings["notify_publish"]:
                    self.notify("Link copied", f"{os.path.basename(path)}\n{url}")
            else:
                self.notify("Could not share", (out.splitlines() or ["Unknown error"])[-1], "error", force=True)
        self.daemon.publish(path, done)

    def unpublish_path(self, path: str):
        def done(code, out):
            if code == 0:
                self.published.remove(path)
                self.publishedChanged.emit()
                self.notify("Link removed", os.path.basename(path))
            else:
                self.notify("Could not remove link", (out.splitlines() or ["Unknown error"])[-1], "error",
                            force=True)
        self.daemon.unpublish(path, done)

    # ------------------------------------------------------------- window
    def show_page(self, page: str | None):
        w = self.window
        if page:
            w.show_page(page)
        w.show()
        w.setWindowState(w.windowState() & ~Qt.WindowMinimized)
        w.raise_()
        w.activateWindow()

    def toggle_window(self):
        if self.window.isVisible() and self.window.isActiveWindow():
            self.window.close()
        else:
            self.show_page(None)

    def set_theme(self, mode: str):
        self.settings.set("theme", mode)
        self.colors = theme.apply(self.app, mode)
        self.themeChanged.emit(self.colors)
        if self.tray:
            self.tray.rebuild()

    def set_tray_style(self, style: str):
        self.settings.set("tray_style", style)
        if self.tray:
            self.tray.rebuild()

    def handle_message(self, msg: str):
        cmd, _, arg = msg.partition(":")
        if cmd == "show":
            self.show_page(arg or None)
        elif cmd == "quit":
            self.quit(stop_daemon=arg == "stop")
        elif cmd == "sync":
            self.daemon.sync()

    def quit(self, stop_daemon: bool | None = None):
        if self.settings["confirm_quit"]:
            if QMessageBox.question(None, "Quit Yandex Disk",
                                    "Quit the tray app? The daemon keeps its current state.") != QMessageBox.Yes:
                return
        stop = self.settings["stop_daemon_on_quit"] if stop_daemon is None else stop_daemon
        if stop and self.daemon.status.running:
            self.daemon.stop(lambda *_: self.app.quit())
            QTimer.singleShot(5000, self.app.quit)
        else:
            self.app.quit()

    def _about_to_quit(self):
        if self.window:
            self.settings.set("window_geometry", bytes(self.window.saveGeometry().toBase64()).decode())
        self.daemon.stop_polling()
        if self.tray:
            self.tray.hide()


def run_gui(hidden: bool = False, page: str | None = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("yandexdisk")
    app.setApplicationDisplayName("Yandex Disk")
    app.setDesktopFileName("yandexdisk")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(icons.app_icon())
    theme.apply_font(app)

    if send_to_running(f"show:{page or ''}" if (page or not hidden) else "noop"):
        return 0
    import fcntl
    from .settings import STATE_DIR
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(STATE_DIR / "app.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("yandexdisk is already running.", file=sys.stderr)
        return 0
    app._yd_lock = lock
    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer()
    server.listen(SERVER_NAME)

    ctx = Context(app)

    def on_conn():
        sock = server.nextPendingConnection()
        if sock is None:
            return

        def read():
            ctx.handle_message(bytes(sock.readAll()).decode(errors="replace"))
        sock.readyRead.connect(read)
        sock.disconnected.connect(sock.deleteLater)
    server.newConnection.connect(on_conn)

    ctx.start(hidden=hidden, page=page)
    app._yd_ctx = ctx  # keep alive
    return app.exec()
