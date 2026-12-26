"""XDG autostart and application-menu entries."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from .icons import app_icon_svg

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
AUTOSTART = CONFIG_HOME / "autostart" / "yandexdisk.desktop"
MENU = DATA_HOME / "applications" / "yandexdisk.desktop"
ICON = DATA_HOME / "icons" / "hicolor" / "scalable" / "apps" / "yandexdisk.svg"


def _exec() -> str:
    from .profiles import appimage
    if appimage():
        return appimage()
    exe = shutil.which("yandexdisk")
    return exe if exe else f"{sys.executable} -m yandexdisk"


def _desktop(hidden: bool) -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=Yandex Disk",
        "GenericName=Cloud sync",
        "Comment=Tray control center for the Yandex Disk sync daemon",
        f"Exec={_exec()}" + (" --hidden" if hidden else ""),
        "Icon=yandexdisk",
        "Terminal=false",
        "Categories=Network;FileTransfer;Utility;",
        "Keywords=yandex;disk;cloud;sync;",
        "StartupNotify=false",
        "X-GNOME-Autostart-enabled=true",
        "X-GNOME-Autostart-Delay=5",
    ] + ([] if hidden else _actions()) + [""])


# Launcher actions: they show up on a right-click of the app icon, and desktops that let you
# bind a key to an application action (KDE: Shortcuts, Yandex Disk) list them there.
DESKTOP_ACTIONS = [
    ("SyncNow", "Sync now", "sync"),
    ("Toggle", "Start or stop sync", "toggle"),
    ("OpenFolder", "Open the Yandex Disk folder", "open"),
    ("Stuck", "Show stuck files", "settings stuck"),
    ("Web", "Open disk.yandex.com", "web"),
]


def _actions() -> list[str]:
    lines = ["Actions=" + ";".join(k for k, _, _ in DESKTOP_ACTIONS) + ";"]
    for key, name, cmd in DESKTOP_ACTIONS:
        lines += ["", f"[Desktop Action {key}]", f"Name={name}", f"Exec={_exec()} {cmd}"]
    return lines


def _install_icon() -> None:
    ICON.parent.mkdir(parents=True, exist_ok=True)
    ICON.write_text(app_icon_svg(), encoding="utf-8")


def is_enabled() -> bool:
    return AUTOSTART.is_file()


def set_enabled(on: bool) -> None:
    if on:
        _install_icon()
        AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
        AUTOSTART.write_text(_desktop(hidden=True), encoding="utf-8")
    elif AUTOSTART.exists():
        AUTOSTART.unlink()


def install_menu_entry() -> Path:
    _install_icon()
    MENU.parent.mkdir(parents=True, exist_ok=True)
    MENU.write_text(_desktop(hidden=False), encoding="utf-8")
    return MENU
