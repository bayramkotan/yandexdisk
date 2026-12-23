"""The bridge to yandexdisk-engine, a separate package. The app works without it."""
from __future__ import annotations

import importlib
import importlib.metadata
import subprocess
import sys

from PySide6.QtCore import QObject, QProcess, Signal

PACKAGE = "yandexdisk-engine"


def version() -> str:
    """Installed version, or '' when the engine is not installed."""
    importlib.invalidate_caches()
    try:
        return importlib.metadata.version(PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        return ""


def mod(name: str):
    return importlib.import_module(f"yandexdisk_engine.{name}")


def pip_attempts(spec: list[str]) -> list[list[str]]:
    base = ["-m", "pip", "install", "--upgrade", "--disable-pip-version-check", *spec]
    return [base, base + ["--break-system-packages"], base + ["--user", "--break-system-packages"]]


def pip_retry(out: str, attempt: int) -> bool:
    return ("externally-managed-environment" in out and attempt == 0) or \
        (("Permission denied" in out or "Errno 13" in out) and attempt < 2)


def install_now() -> int:
    """For the terminal."""
    for n, args in enumerate(pip_attempts([PACKAGE])):
        p = subprocess.run([sys.executable, *args], capture_output=True, text=True)
        out = p.stdout + p.stderr
        if p.returncode == 0 or not pip_retry(out, n):
            print(out.strip())
            return p.returncode
    return 1


class Installer(QObject):
    line = Signal(str)
    done = Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.proc: QProcess | None = None

    def start(self):
        if self.proc is None:
            self._run(0)

    def _run(self, attempt: int):
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.MergedChannels)
        buf: list[str] = []

        def read():
            text = bytes(p.readAll()).decode("utf-8", "replace")
            buf.append(text)
            last = [ln for ln in text.splitlines() if ln.strip()]
            if last:
                self.line.emit(last[-1].strip())

        def finished(code, _s=None):
            read()
            self.proc = None
            p.deleteLater()
            out = "".join(buf)
            if code == 0:
                self.done.emit(True, "")
            elif pip_retry(out, attempt):
                self._run(attempt + 1)
            else:
                err = [ln for ln in out.splitlines() if ln.startswith("ERROR")]
                self.done.emit(False, err[-1] if err else "pip could not install it.")
        p.readyRead.connect(read)
        p.finished.connect(finished)
        self.proc = p
        p.start(sys.executable, pip_attempts([PACKAGE])[attempt])
