"""Desktop shortcuts: the Yandex Disk folder, the control center and the service page."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .autostart import _exec, _install_icon

KINDS = {
    "folder": "Yandex Disk folder",
    "app": "Yandex Disk",
    "service": "Yandex Disk service",
}


def desktop_dir() -> Path:
    if shutil.which("xdg-user-dir"):
        try:
            out = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5).stdout.strip()
            if out and out != str(Path.home()):
                return Path(out)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return Path.home() / "Desktop"


def path_for(kind: str) -> Path:
    d = desktop_dir()
    if kind == "folder":
        return d / "Yandex Disk"                   # symlink to the sync folder
    return d / f"yandexdisk-{kind}.desktop"


def exists(kind: str) -> bool:
    p = path_for(kind)
    return p.is_symlink() or p.exists()


def _trust(p: Path) -> None:
    p.chmod(0o755)
    if shutil.which("gio"):
        subprocess.run(["gio", "set", str(p), "metadata::trusted", "true"], capture_output=True)


def _launcher(kind: str) -> str:
    exe = _exec()
    if kind == "app":
        name, comment, cmd = "Yandex Disk", "Open the Yandex Disk control center", f"{exe} --page overview"
    else:
        name, comment, cmd = ("Yandex Disk service", "Start, stop and check the Yandex Disk background service",
                              f"{exe} --page service")
    return "\n".join(["[Desktop Entry]", "Type=Application", f"Name={name}", f"Comment={comment}",
                      f"Exec={cmd}", "Icon=yandexdisk", "Terminal=false", "Categories=Network;FileTransfer;", ""])


def create(kind: str, sync_dir: str) -> Path:
    p = path_for(kind)
    p.parent.mkdir(parents=True, exist_ok=True)
    if kind == "folder":
        target = Path(sync_dir).expanduser()
        if p.is_symlink() or p.exists():
            if p.is_symlink():
                p.unlink()
            else:
                raise FileExistsError(f"{p} already exists and is not a shortcut")
        p.symlink_to(target, target_is_directory=True)
        return p
    _install_icon()
    p.write_text(_launcher(kind), encoding="utf-8")
    _trust(p)
    return p


def remove(kind: str) -> bool:
    p = path_for(kind)
    if kind == "folder":
        if p.is_symlink():
            p.unlink()
            return True
        return False
    if p.exists():
        p.unlink()
        return True
    return False
