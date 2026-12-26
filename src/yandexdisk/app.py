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

from . import __version__, engine_link, heal, i18n, icons, profiles, service, synclog, theme, ydconfig
from . import status as S
from .daemon import Daemon
from .engine_state import EngineDriver, proxy_url
from .settings import LOG_FILE, PROFILE, History, Published, Settings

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
    _serviceRead = Signal(object)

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
        self.account = PROFILE
        os.environ["YANDEXDISK_DAEMON_CONFIG"] = os.path.expanduser(self.settings["config_path"])
        self.daemon.engine = EngineDriver(self)
        self.daemon.logged.connect(self.log)
        self.daemon.statusChanged.connect(self._on_status)
        self.daemon.stateChanged.connect(self._on_state)
        self.daemon.commandFinished.connect(self._on_command)
        self.service_state = service.state()
        self.daemon.use_service = lambda: self.service_state.installed and self.service_state.enabled
        self._svc_busy = False
        self._serviceRead.connect(self._apply_service)
        self._svc_timer = QTimer(self)
        self._svc_timer.timeout.connect(lambda: self.refresh_service())
        self.heal_memory = heal.Memory()
        self._synclog: synclog.SyncLog | None = None
        self._synclog_dir = ""
        self._auto_runs: list[float] = []      # times of recent automatic repairs
        self._auto_pending = False
        self._guard_restarts: list[float] = []
        self.stuck: list = []
        self._stuck_key = None
        from .healer import Healer
        self.healer = Healer(self)
        self.healer.finished.connect(self._heal_finished)
        self._log_timer = QTimer(self)
        self._log_timer.timeout.connect(self._poll_log)
        from .updater import Updater
        self.updater = Updater(self)
        self.updater.checked.connect(self._update_checked)
        from .portal import Shortcuts
        self.shortcuts = Shortcuts(self)
        self.shortcuts.pressed.connect(self._global_key)
        self.shortcuts.state.connect(lambda ok, text: self.log("info" if ok else "warn", f"Global shortcuts: {text}"))
        self.settingChanged.connect(lambda k, v: k == "global_shortcuts" and (
            self.shortcuts.start() if v else self.shortcuts.stop()))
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
        QTimer.singleShot(2500, self.recover_parked)
        self._log_timer.start(1000)
        QTimer.singleShot(20000, self.updater.maybe_check_daily)
        self._upd_timer = QTimer(self)
        self._upd_timer.timeout.connect(self.updater.maybe_check_daily)
        self._upd_timer.start(3 * 3600 * 1000)
        self.daemon.start_polling()
        self._svc_timer.start(15000)
        if self.settings["start_daemon_on_launch"]:
            QTimer.singleShot(1500, self._autostart_daemon)
        if self.settings["engine_autostart"] and not self.settings["engine_off"]:
            QTimer.singleShot(2000, self.start_engine)
        QTimer.singleShot(4000, self._start_others)
        if self.settings["global_shortcuts"]:
            self.shortcuts.start()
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

    # ------------------------------------------------------------ sync log
    def sync_log(self) -> synclog.SyncLog | None:
        """The running picture of what the daemon logs. One instance, shared by everything."""
        d = self.sync_dir()
        if not d or not os.path.isdir(d) or self.daemon.by_engine:
            return None
        if self._synclog is None or self._synclog_dir != d:
            try:
                self._synclog = synclog.SyncLog(d)
                self._synclog_dir = d
            except OSError as e:
                self.log("warn", f"Could not read the daemon log: {e}")
                return None
        return self._synclog

    def _poll_log(self):
        log = self.sync_log()
        if log is None:
            return
        before = log.last_state()
        if log.poll() or self._stuck_key is None:
            if log.last_state() != before:
                self.daemon.refresh()          # the daemon changed state: show it now, not at the next poll
            self.refresh_stuck()

    def recover_parked(self, tell: bool = True) -> dict:
        """Put back whatever an interrupted repair left out of place."""
        if self.healer.running:
            return {"restored": [], "kept": [], "busy": True}
        res = heal.recover()
        if res["restored"] or res["kept"]:
            n = len(res["restored"]) + len(res["kept"])
            msg = f"Put back {n} file{'s' if n != 1 else ''} that an interrupted repair had left out of place."
            if res["kept"]:
                msg += (f" {len(res['kept'])} had been replaced by a newer file meanwhile; the older "
                        f"cop{'ies are' if len(res['kept']) != 1 else 'y is'} kept in "
                        f"{heal.kept_dir(self.sync_dir())}.")
            self.log("warn", msg)
            if tell:
                self.notify("Yandex Disk", msg, "warn", force=True)
        return res

    def refresh_stuck(self, force: bool = False):
        st = self.daemon.status
        log = self.sync_log()
        found = []
        if log is not None:
            log.poll()
            in_error = st.state == S.ERROR
            found = log.stuck(st.error_path if in_error else "",
                              st.errors[-1] if in_error and st.errors else "",
                              healed=self.heal_memory.healed())
            # "idle" means the daemon has nothing left to send
            if st.state == S.IDLE and log.last_state()[1] in ("idle", ""):
                found = []
            busy = self.healer.busy_paths()
            if busy:
                found = [f for f in found if f.path not in busy]
        key = tuple((f.path, f.attempts, f.cycles, f.current, f.exists) for f in found)
        if key == self._stuck_key and not force:
            return
        old_paths = {k[0] for k in (self._stuck_key or ())}
        self._stuck_key = key
        self.stuck = found
        fresh = [f.path for f in found if f.path not in old_paths]
        if fresh:
            self.log("warn", f"{len(found)} stuck file{'s' if len(found) != 1 else ''}: " + ", ".join(fresh[:5]))
        self.stuckChanged.emit(found)
        self._schedule_auto()

    # ---------------------------------------------------------- auto repair
    AUTO_PER_HOUR = 60          # more automatic repairs than this in an hour means something else is wrong

    def auto_state(self, f) -> tuple[bool, str]:
        """(will the automatic repair take this file now?, why not)"""
        if not f.exists:
            return False, "Not on this computer"
        if f.http and not f.delta:
            return False, "Refused as a full upload; sending it again will not help"
        if not f.http and f.reason and "server failure" not in f.reason.lower() and not f.current:
            return False, "Not a server failure; a repair is not the cure"
        if f.cycles < int(self.settings["auto_repair_after"]) and not (f.current and not f.http):
            return False, "Waiting for the daemon's own retry first"
        ok, _wait, why = self.heal_memory.due(f.path, heal.signature(self.sync_dir(), f.path))
        return ok, why

    def _schedule_auto(self):
        if self.settings["auto_repair"] and self.stuck and not self._auto_pending and not self.healer.running:
            self._auto_pending = True
            QTimer.singleShot(2500, self._auto_heal)     # let one sync pass report all its files first

    def _auto_heal(self):
        self._auto_pending = False
        if not self.settings["auto_repair"] or self.healer.running or not self.stuck:
            return
        log = self.sync_log()
        if not self.daemon.status.running or log is None:
            return
        if self.daemon.status.state in (S.NO_NET, S.PAUSED):
            return
        if log.working():
            self._schedule_auto()
            return
        now = time.time()
        self._auto_runs = [t for t in self._auto_runs if now - t < 3600]
        if len(self._auto_runs) >= self.AUTO_PER_HOUR:
            if not getattr(self, "_auto_limit_told", False):
                self._auto_limit_told = True
                self.log("warn", f"Automatic repair paused for a while: {self.AUTO_PER_HOUR} runs in the last hour")
            return
        self._auto_limit_told = False
        picks = [f.path for f in self.stuck if self.auto_state(f)[0]]
        if not picks:
            return
        err = self.healer.start(picks, auto=True)
        if err:
            self.log("warn", f"Automatic repair did not start: {err}")
            return
        self._auto_runs.append(now)

    def _heal_finished(self, res: dict):
        self.log("info" if not res["still"] else "warn", f"Repair finished: {res['summary']}")
        if res["auto"]:
            n = len(res["fixed"])
            if res["still"]:
                self.notify("Yandex Disk", f"{len(res['still'])} file{'s are' if len(res['still']) != 1 else ' is'} "
                                           "still refused by the server. Open Stuck files to see why.", "warn")
            elif n and self.settings["auto_repair_notify"]:
                self.notify("Yandex Disk", f"{n} file{'s' if n != 1 else ''} the server kept refusing "
                                           f"{'were' if n != 1 else 'was'} uploaded again.")
        self.refresh_stuck(force=True)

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

    def refresh_service(self, wait: bool = False):
        """Ask systemd how the service is doing. The periodic check runs in a thread, because
        systemctl can take its time and must never freeze the window; `wait` is for the moment
        right after the user changed something."""
        if wait:
            self._apply_service(service.state())
            return
        if self._svc_busy:
            return
        self._svc_busy = True

        def work():
            try:
                st = service.state()
            except Exception:                   # noqa: BLE001 - a failed check is simply skipped
                st = None
            self._serviceRead.emit(st)
        import threading
        threading.Thread(target=work, daemon=True).start()

    def _apply_service(self, n):
        self._svc_busy = False
        if n is None:
            return
        old = self.service_state
        self.service_state = n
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
            self.daemon.stop_asked_at = time.time()
            ok, out = service.disable(now=True)
            self.log("info" if ok else "error", "Service disabled" if ok else f"Could not disable service: {out}")
            if ok and self.settings["start_daemon_on_launch"]:
                QTimer.singleShot(1500, lambda: self.daemon.start())
        self.refresh_service(wait=True)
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
        self.tray.showMessage(i18n.t(title), i18n.t(msg), icon, 6000)

    # --------------------------------------------------------------- daemon
    def _on_status(self, st: S.DaemonStatus):
        self.refresh_stuck()
        new = self.history.record(st.last_items)
        if new:
            self._new_this_sync += new
            self.historyChanged.emit()
        if st.errors and self.settings["notify_errors"]:
            err = st.errors[-1]
            if err != self._last_error_notified:
                self._last_error_notified = err
                where = f"\n{st.error_path}" if st.error_path else ""
                self.log("error", f"Daemon error: {err}" + (f" at {st.error_path}" if st.error_path else ""))
                # a file the automatic repair is about to take is not an alarm; its outcome is the news
                mine = next((f for f in self.stuck if f.path == st.error_path), None)
                handled = self.healer.running or (
                    self.settings["auto_repair"] and mine is not None and self.auto_state(mine)[0])
                if not handled:
                    self.notify("Yandex Disk error", err + where, "error")
        elif not st.errors:
            self._last_error_notified = ""

    def _on_state(self, old: str, new: str):
        self.log("info", f"State: {S.STATE_TITLES.get(old, old)} → {S.STATE_TITLES.get(new, new)}")
        s = self.settings
        self._guard(old, new)
        if self.healer.running:
            return          # a repair moves files on purpose; stay quiet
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

    def _guard(self, old: str, new: str):
        """Sync guardian: if the daemon dies without anyone having stopped it, start it again."""
        if new != S.STOPPED or old not in S.ACTIVE_STATES or not self.settings["keep_sync_running"] \
                or self.settings["daemon_off"]:
            return
        if self.daemon.use_service():
            return                              # systemd restarts it
        now = time.time()
        if now - self.daemon.stop_asked_at < 90:
            return                              # stopped from this app
        log = self.sync_log()
        if log is not None:
            log.poll()
            if log.stopped_by_client():
                return                          # stopped from a terminal or another front end
        self._guard_restarts = [t for t in self._guard_restarts if now - t < 3600]
        if len(self._guard_restarts) >= 3:
            self.log("error", "The daemon stopped on its own three times within an hour; not starting it again")
            self.notify("Yandex Disk", "Sync keeps stopping on its own. Open Diagnostics to see why.", "error",
                        force=True)
            return
        self._guard_restarts.append(now)
        self.log("warn", "The daemon stopped without being asked to; starting it again")
        QTimer.singleShot(3000, lambda: self.daemon.status.state == S.STOPPED and self.daemon.start())

    def _on_command(self, name: str, code: int, out: str):
        if code != 0 and name in ("start", "stop", "sync") and self.settings["notify_errors"]:
            self.notify(f"Could not {name} sync", (out.splitlines() or ["Unknown error"])[-1], "error")

    def toggle_daemon(self):
        st = self.daemon.status.state
        if st in S.ACTIVE_STATES or st == S.STARTING:
            self.daemon.stop()
        else:
            if not self.daemon.by_engine and not self.signed_in():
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
        if self.daemon.by_engine:
            return self.daemon.engine.config().local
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

    def _global_key(self, key: str):
        {"sync": self.daemon.sync, "toggle": self.toggle_daemon, "window": self.toggle_window,
         "folder": self.open_sync_folder}.get(key, lambda: None)()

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
        elif cmd == "toggle":
            self.toggle_daemon()
        elif cmd in ("daemon-off", "daemon-on"):
            err = self.keep_daemon_off() if cmd == "daemon-off" else self.turn_daemon_on()
            if err:
                self.notify("Yandex Disk", err, "warn", force=True)
        elif cmd == "account":
            if arg != self.account:
                self.switch_account(arg)
        elif cmd == "fm":
            from . import filemanager
            self.file_action(*filemanager.decode(arg))

    def file_action(self, action: str, paths: list[str]):
        """An action picked in the file manager's right-click menu."""
        from . import filemanager as fm
        base = self.sync_dir()
        inside = [p for p in paths if fm.rel_in(base, p) is not None]
        if not inside:
            self.notify("Yandex Disk", f"That is not inside the Yandex Disk folder ({base}).", "warn", force=True)
            return
        if action == "link":
            for p in inside:
                self.publish_path(p)
        elif action == "unlink":
            for p in inside:
                self.unpublish_path(p)
        elif action == "web":
            self.open_url(fm.web_url(base, inside[0]))
        elif action == "repair":
            rels = [r for r in (fm.rel_in(base, p) for p in inside) if r]
            self.show_page("stuck")
            err = self.healer.start(rels)
            if err:
                self.notify("Yandex Disk", err, "warn", force=True)
        elif action == "exclude":
            if self.daemon.by_engine:
                return self._exclude_from_engine(inside)
            cfg = self.load_ydconfig()
            rels = [r for r in (fm.rel_in(base, p) for p in inside if os.path.isdir(p))
                    if r and r not in cfg.exclude_dirs]
            if not rels:
                self.notify("Yandex Disk", "Only folders inside the Yandex Disk folder can be excluded.", "warn",
                            force=True)
                return
            if QMessageBox.question(None, "Do not sync this folder",
                                    "Stop syncing " + ", ".join(rels) + "?\n\nThe folder stays on Yandex Disk "
                                    "and on this computer, but changes are no longer synced.") != QMessageBox.Yes:
                return
            cfg.exclude_dirs += rels
            self.save_ydconfig(cfg)

    # -------------------------------------------------------------- the engine
    def _exclude_from_engine(self, paths: list[str]):
        from . import filemanager as fm
        cfg = self.daemon.engine.config()
        rels = [r for r in (fm.rel_in(cfg.local, p) for p in paths) if r and r not in cfg.exclude]
        if rels and QMessageBox.question(
                None, "Do not sync this folder", "Stop syncing " + ", ".join(rels) + "?\n\nThe folder stays on "
                "Yandex Disk and on this computer, but changes are no longer synced.") == QMessageBox.Yes:
            self.set_engine_excludes(cfg.exclude + rels)

    def engine_shares_folder(self) -> bool:
        """The engine works on the folder that Yandex's daemon used."""
        if not engine_link.ready():
            return False
        cfg = engine_link.mod("store").Config.load()
        return bool(cfg.local) and engine_link.mod("engine").shared_with_daemon(Path(cfg.local).resolve())

    def set_engine_excludes(self, paths: list[str]) -> None:
        """What the engine leaves out. On the daemon's own folder its settings get the folders too, so that
        both lists stay the same and turning the daemon on again brings nothing back."""
        store = engine_link.mod("store")
        cfg = store.Config.load()
        cfg.put("exclude", list(paths))
        cfg.save()
        store.send("reload")
        if self.engine_shares_folder():
            yd = self.load_ydconfig()
            private = engine_link.mod("engine").PRIVATE
            head = store.clean_rel(cfg.remote)
            mine = [f"{head}/{p}" if head else p for p in cfg.exclude]
            keep = [d for d in yd.exclude_dirs if d == private or (head and not d.startswith(head + "/"))]
            dirs = [p for p in mine if not os.path.isfile(os.path.join(os.path.expanduser(yd.dir), p))]
            yd.exclude_dirs = list(dict.fromkeys([*dirs, *keep, private]))
            ydconfig.save(yd)
        self.settingChanged.emit("excludes", None)

    def push_to_engine(self, cfg: ydconfig.YDConfig, was: list[str] | None = None) -> None:
        """The daemon's proxy and left-out folders apply to the engine as well."""
        if not engine_link.ready():
            return
        store = engine_link.mod("store")
        eng = store.Config.load()
        if cfg.proxy.mode == "manual" and proxy_url(cfg.proxy) == "auto":
            self.log("warn", "The app's own engine cannot use a SOCKS proxy; its proxy setting was left as it was")
        else:
            eng.put("proxy", proxy_url(cfg.proxy))
        if was is not None and eng.local:
            head = store.clean_rel(eng.remote)

            def inside(dirs):
                dirs = [store.clean_rel(d) for d in dirs if d != engine_link.mod("engine").PRIVATE]
                return [d[len(head) + 1:] for d in dirs if d.startswith(head + "/")] if head else dirs
            new, old = inside(cfg.exclude_dirs), inside(was)
            eng.put("exclude", [p for p in eng.exclude if p not in old or p in new] + new)
        eng.save()
        store.send("reload")

    # -------------------------------------------------------------- accounts
    def switch_account(self, name: str) -> None:
        profiles.use(name)
        self.log("info", f"Switching to {profiles.title(name)}")
        self.relaunch("--account", name or "default")

    def add_account(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self.window, "Add an account", "A short name for the account, for example work.\n"
                                        "It gets its own Yandex Disk folder, its own sign-in and its own settings.")
        name = name.strip().lower()
        if not ok or not name:
            return
        try:
            cfg = profiles.add(name)
        except (ValueError, OSError) as e:
            QMessageBox.warning(self.window, "Add an account", str(e))
            return
        self.log("info", f"Added the account {name}, settings in {cfg}")
        if QMessageBox.question(self.window, "Add an account", f"The account {name} is ready. Its files go to "
                                f"{ydconfig.load(cfg).dir}.\n\nSwitch to it now and sign in?") == QMessageBox.Yes:
            self.switch_account(name)
        elif self.tray:
            self.tray.rebuild()

    def remove_account(self, name: str) -> None:
        if QMessageBox.question(self.window, "Remove the account", f"Remove {name} from this app? Its sync is stopped. "
                                "Its files stay in their folder and on Yandex Disk, and its settings are moved aside."
                                ) != QMessageBox.Yes:
            return
        import subprocess
        for args in (["stop"], ["engine", "stop"]):
            subprocess.run(profiles.command("--account", name, *args), capture_output=True, timeout=60)
        self.log("info", f"Removed the account {name}; its settings are in {profiles.remove(name)}")

    def relaunch(self, *args: str) -> None:
        """Start a fresh copy once this one has quit; it holds the single-instance lock."""
        from PySide6.QtCore import QProcess
        cmd = profiles.command(*args)
        if sys.platform == "win32" or not os.path.exists("/bin/sh"):
            code = "import subprocess,sys,time;time.sleep(1.5);subprocess.Popen(sys.argv[1:])"
            QProcess.startDetached(sys.executable, ["-c", code, *cmd])
        else:                                     # no program of ours may be needed while an AppImage unmounts
            QProcess.startDetached("/bin/sh", ["-c", 'sleep 1.5; exec "$@"', "sh", *cmd])
        self.settings.data["confirm_quit"] = False    # not saved: the question was answered by the click
        self.quit(stop_daemon=False)

    def _start_others(self):
        """The other accounts keep syncing next to the one that is shown."""
        from PySide6.QtCore import QProcess
        for name in profiles.names():
            if name != self.account:
                program, *args = profiles.command("--account", name or "default", "background")
                QProcess.startDetached(program, args)

    def keep_daemon_off(self) -> str:
        """Stop Yandex's daemon and everything that would start it again. Returns an error text or ''."""
        from .diagnostics import scan_processes
        st = self.service_state
        fronts = [str(p) for p, active in service.frontend_autostarts() if active]
        if not self.settings["daemon_off"]:
            self.settings.set("daemon_off", {"service": bool(st.installed and st.enabled), "frontends": fronts,
                                             "launch": bool(self.settings["start_daemon_on_launch"])})
        self.settings.set("start_daemon_on_launch", False)
        self.daemon.stop_asked_at = time.time()
        for p in fronts:
            service.disable_frontend_autostart(Path(p))
        service.quit_frontends([pid for pid, _ in scan_processes()[1]])
        err = self.set_service(False) if st.installed and st.enabled else ""
        if self.daemon.status.running:
            self.daemon.stop()
        self.log("info", "Yandex's daemon is off and stays off")
        return err

    def turn_daemon_on(self) -> str:
        """Undo keep_daemon_off: everything is as it was before."""
        if self.engine_shares_folder():
            # two engines on the same files would undo each other's work: the app's own one steps back
            if not engine_link.mod("cli").stop(10):
                return "The app's own engine works on this folder and did not stop yet. Try again in a moment."
            sv = engine_link.mod("service")
            if sv.enabled():
                sv.disable()
            self.settings.set("engine_autostart", False)
            self.log("info", "yandexdisk-engine gave the Yandex Disk folder back to Yandex's daemon")
        was = self.settings["daemon_off"] or {}
        self.settings.set("daemon_off", {})
        self.settings.set("start_daemon_on_launch", bool(was.get("launch", True)))
        for p in was.get("frontends", []):
            service.enable_frontend_autostart(Path(p))
        self.log("info", "Yandex's daemon is on again")
        if was.get("service"):
            return self.set_service(True)
        self.daemon.start()
        return ""

    def start_engine(self) -> str:
        """Start yandexdisk-engine in the background. Returns an error text, or ''."""
        if not engine_link.version():
            return "yandexdisk-engine is not installed."
        if not engine_link.ready():
            return "This engine is older than the app. Update it on the Sync engine page."
        eng, store = engine_link.mod("engine"), engine_link.mod("store")
        if store.running():
            return ""
        try:
            if not engine_link.mod("auth").signed_in():
                return "The engine is not signed in yet."
            cfg = store.Config.load()
            yd = self.load_ydconfig()
            if yd.exists and yd.proxy.mode == "manual" and proxy_url(yd.proxy) == "auto":
                return "The engine cannot use a SOCKS proxy. Change it on the Network page."
            if yd.exists and cfg.proxy != proxy_url(yd.proxy):
                cfg.put("proxy", proxy_url(yd.proxy))
                cfg.save()
            eng.check_pair(cfg.local, cfg.remote)
            engine_link.mod("cli").start()
        except (eng.Refused, OSError) as e:
            self.log("warn", f"The engine did not start: {e}")
            return str(e)
        self.log("info", f"yandexdisk-engine started for {cfg.local}")
        return ""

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
        self.shortcuts.stop()
        self.healer.shutdown()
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
    from .locks import lock_file
    profiles.root_state().mkdir(parents=True, exist_ok=True)
    lock = open(profiles.root_state() / "app.lock", "a+")
    if not lock_file(lock):
        print("yandexdisk is already running.", file=sys.stderr)
        return 0
    app._yd_lock = lock
    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer()
    server.listen(SERVER_NAME)

    i18n.install(Settings()["language"], app)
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
