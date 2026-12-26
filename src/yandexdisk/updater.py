"""In-app updates: check PyPI, install with pip in the background, restart the app."""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request

from PySide6.QtCore import QObject, QProcess, QUrl, Signal
from PySide6.QtGui import QDesktopServices

from . import __version__, engine_link, profiles

PYPI = "https://pypi.org/pypi/yandexdisk/json"


def vtuple(v: str) -> tuple:
    out = []
    for part in v.split("."):
        num = "".join(ch for ch in part if ch.isdigit())
        out.append(int(num) if num else 0)
    return tuple(out)


def newer(a: str, b: str) -> bool:
    return vtuple(a) > vtuple(b)


class Updater(QObject):
    checked = Signal(str, str)        # latest version ("" when unknown), message
    output = Signal(str)              # pip output lines
    installed = Signal(bool, str)     # success, message

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.latest = ""
        self.proc: QProcess | None = None
        self._attempt = 0

    @property
    def available(self) -> bool:
        return bool(self.latest) and newer(self.latest, __version__)

    # --------------------------------------------------------------- check
    def check(self, quiet: bool = False):
        def work():
            try:
                with urllib.request.urlopen(PYPI, timeout=10) as r:
                    latest = json.load(r)["info"]["version"]
            except Exception as e:  # noqa: BLE001
                self.checked.emit("", f"Could not reach PyPI: {e}")
                return
            self.latest = latest
            self.ctx.settings.set("last_update_check", time.time())
            if newer(latest, __version__):
                self.checked.emit(latest, f"Version {latest} is available. You have {__version__}.")
            else:
                self.checked.emit(latest, f"You have the latest version, {__version__}.")
        threading.Thread(target=work, daemon=True).start()

    def maybe_check_daily(self):
        s = self.ctx.settings
        if s["check_updates"] and time.time() - float(s["last_update_check"] or 0) > 86400:
            self.check(quiet=True)

    # ------------------------------------------------------------- install
    def install(self):
        if self.proc is not None:
            return
        if profiles.appimage():
            QDesktopServices.openUrl(QUrl("https://github.com/bayramkotan/yandexdisk/releases/latest"))
            self.installed.emit(False, "Download the new AppImage from the page that opened and use it in place of this one.")
            return
        self._attempt = 0
        self._run_pip()

    def _pip_args(self) -> list[str]:
        spec = f"yandexdisk=={self.latest}" if self.latest else "yandexdisk"
        base = ["-m", "pip", "install", "--upgrade", "--disable-pip-version-check", spec]
        if engine_link.pip_version():
            base.append(engine_link.PACKAGE)
        return [base,
                base + ["--break-system-packages"],
                base + ["--user", "--break-system-packages"]][self._attempt]

    def _run_pip(self):
        args = self._pip_args()
        self.output.emit(f"$ {sys.executable} {' '.join(args)}")
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.MergedChannels)
        p.readyRead.connect(lambda: self._read(p))
        p.finished.connect(lambda code, _s=None: self._finished(p, code))
        self.proc = p
        p.start(sys.executable, args)

    def _read(self, p: QProcess):
        text = bytes(p.readAll()).decode("utf-8", errors="replace")
        self._buf = getattr(self, "_buf", "") + text
        for line in text.splitlines():
            if line.strip():
                self.output.emit(line)

    def _finished(self, p: QProcess, code: int):
        out = getattr(self, "_buf", "")
        self._buf = ""
        self.proc = None
        p.deleteLater()
        if code == 0:
            self.ctx.log("info", f"Updated to {self.latest or 'the latest version'}")
            self.installed.emit(True, f"Version {self.latest} is installed. Restart the app to use it.")
            return
        retry = ("externally-managed-environment" in out and self._attempt == 0) or \
                (("Permission denied" in out or "Errno 13" in out) and self._attempt < 2)
        if retry:
            self._attempt += 1
            self.output.emit("Trying again with different pip options…")
            self._run_pip()
            return
        self.installed.emit(False, "The update did not install. The pip output above says why.")

    def restart_app(self):
        self.ctx.relaunch("--page", "about")
