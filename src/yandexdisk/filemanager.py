"""Right-click actions in the file manager: Dolphin, Nautilus (Files), Nemo, Caja and Thunar.

Every entry runs `yandexdisk fm <action> <paths…>`. When the tray app is running the
command hands the job to it; otherwise it does the job itself.
"""
from __future__ import annotations

import os
import shlex
import shutil
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))

# key, menu text, icon (freedesktop name), works on
ACTIONS = [
    ("link", "Copy public link", "edit-link", "any"),
    ("unlink", "Remove public link", "edit-delete", "any"),
    ("web", "Open on disk.yandex.com", "internet-web-browser", "any"),
    ("repair", "Upload again (repair)", "view-refresh", "file"),
    ("exclude", "Do not sync this folder", "folder-locked", "dir"),
]
ACTION_KEYS = [a[0] for a in ACTIONS]

DOLPHIN = DATA_HOME / "kio" / "servicemenus" / "yandexdisk.desktop"
DOLPHIN_KF5 = DATA_HOME / "kservices5" / "ServiceMenus" / "yandexdisk.desktop"
NAUTILUS_DIR = DATA_HOME / "nautilus" / "scripts" / "Yandex Disk"
CAJA_DIR = CONFIG_HOME / "caja" / "scripts" / "Yandex Disk"
NEMO_DIR = DATA_HOME / "nemo" / "actions"
THUNAR = CONFIG_HOME / "Thunar" / "uca.xml"          # one file for every custom action, other people's too
THUNAR_SYSTEM = Path("/etc/xdg/Thunar/uca.xml")

MANAGERS = {
    "dolphin": ("Dolphin (KDE)", ("dolphin",)),
    "nautilus": ("Files (GNOME)", ("nautilus",)),
    "nemo": ("Nemo (Cinnamon)", ("nemo",)),
    "caja": ("Caja (MATE)", ("caja",)),
    "thunar": ("Thunar (XFCE)", ("thunar",)),
}


def _exec() -> str:
    from .profiles import appimage
    if appimage():
        return appimage()
    exe = shutil.which("yandexdisk")
    return exe if exe else f"{sys.executable} -m yandexdisk"


def present() -> list[str]:
    """File managers found on this computer."""
    return [k for k, (_, bins) in MANAGERS.items() if any(shutil.which(b) for b in bins)]


def dolphin_text() -> str:
    exe = _exec()
    lines = ["[Desktop Entry]", "Type=Service", "X-KDE-ServiceTypes=KonqPopupMenu/Plugin",
             "MimeType=all/all;inode/directory;", "Actions=" + ";".join(f"yd_{k}" for k in ACTION_KEYS) + ";",
             "X-KDE-Submenu=Yandex Disk", "Icon=yandexdisk", ""]
    for key, text, icon, _ in ACTIONS:
        lines += [f"[Desktop Action yd_{key}]", f"Name={text}", f"Icon={icon}", f"Exec={exe} fm {key} %F", ""]
    return "\n".join(lines)


def _script(key: str, var: str) -> str:
    return ("#!/bin/sh\n"
            "# Added by yandexdisk. Remove it from the app: Settings, General, File manager menu.\n"
            f"printf '%s' \"${var}\" | {_exec()} fm {key} --stdin\n")


def nemo_text(key: str, text: str, icon: str, kind: str) -> str:
    ext = {"any": "any;", "file": "nodirs;", "dir": "dir;"}[kind]
    return "\n".join(["[Nemo Action]", "Active=true", f"Name=Yandex Disk: {text}", f"Exec={_exec()} fm {key} %F",
                      f"Icon-Name={icon}", "Selection=notnone", f"Extensions={ext}", "Quote=double", ""])


def _thunar_tree(create: bool = False) -> ET.ElementTree | None:
    """Thunar reads the user's file instead of the system's, so a new one starts as a copy of that."""
    for p in (THUNAR, *([THUNAR_SYSTEM] if create else [])):
        if p.is_file():
            return ET.parse(p, ET.XMLParser(target=ET.TreeBuilder(insert_comments=True)))
    return ET.ElementTree(ET.Element("actions")) if create else None


def _ours(action: ET.Element) -> bool:
    return (action.findtext("unique-id") or "").startswith("yandexdisk-")


def _thunar_save(tree: ET.ElementTree) -> None:
    if THUNAR.is_file():
        shutil.copy2(THUNAR, THUNAR.with_suffix(".xml.before-yandexdisk"))
    THUNAR.parent.mkdir(parents=True, exist_ok=True)
    tmp = THUNAR.with_suffix(".xml.tmp")
    tree.write(tmp, encoding="UTF-8", xml_declaration=True)
    os.replace(tmp, THUNAR)


def _thunar_install() -> None:
    tree = _thunar_tree(create=True)
    root = tree.getroot()
    for a in [a for a in root.findall("action") if _ours(a)]:
        root.remove(a)
    for key, text, icon, kind in ACTIONS:
        a = ET.SubElement(root, "action")
        for tag, value in (("icon", icon), ("name", text), ("submenu", "Yandex Disk"),
                           ("unique-id", f"yandexdisk-{key}"), ("command", f"{_exec()} fm {key} %F"),
                           ("description", f"Yandex Disk: {text}"), ("patterns", "*")):
            ET.SubElement(a, tag).text = value
        if kind != "file":
            ET.SubElement(a, "directories")
        if kind != "dir":
            for tag in ("audio-files", "image-files", "other-files", "text-files", "video-files"):
                ET.SubElement(a, tag)
    _thunar_save(tree)


def _thunar_installed() -> bool:
    try:
        tree = _thunar_tree()
    except ET.ParseError:
        return False
    return tree is not None and any(_ours(a) for a in tree.getroot().findall("action"))


def _write(path: Path, text: str, executable: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if executable:
        path.chmod(0o755)


def install(manager: str) -> list[Path]:
    made: list[Path] = []
    if manager == "dolphin":
        _write(DOLPHIN, dolphin_text())            # Plasma 6 ignores service menus that are not executable
        made.append(DOLPHIN)
        if DOLPHIN_KF5.parent.is_dir():
            _write(DOLPHIN_KF5, dolphin_text())
            made.append(DOLPHIN_KF5)
    elif manager in ("nautilus", "caja"):
        folder = NAUTILUS_DIR if manager == "nautilus" else CAJA_DIR
        var = "NAUTILUS_SCRIPT_SELECTED_FILE_PATHS" if manager == "nautilus" else "CAJA_SCRIPT_SELECTED_FILE_PATHS"
        for key, text, _icon, _kind in ACTIONS:
            p = folder / text
            _write(p, _script(key, var))
            made.append(p)
    elif manager == "nemo":
        for key, text, icon, kind in ACTIONS:
            p = NEMO_DIR / f"yandexdisk-{key}.nemo_action"
            _write(p, nemo_text(key, text, icon, kind), executable=False)
            made.append(p)
    elif manager == "thunar":
        try:
            _thunar_install()
        except ET.ParseError as e:                # leave a file alone that Thunar itself cannot read
            raise OSError(f"{THUNAR} is damaged: {e}") from e
        made.append(THUNAR)
    else:
        raise ValueError(manager)
    return made


def _paths(manager: str) -> list[Path]:
    if manager == "dolphin":
        return [DOLPHIN, DOLPHIN_KF5]
    if manager == "nautilus":
        return [NAUTILUS_DIR / a[1] for a in ACTIONS]
    if manager == "caja":
        return [CAJA_DIR / a[1] for a in ACTIONS]
    if manager == "nemo":
        return [NEMO_DIR / f"yandexdisk-{a[0]}.nemo_action" for a in ACTIONS]
    return []


def installed(manager: str) -> bool:
    if manager == "thunar":
        return _thunar_installed()
    return any(p.exists() for p in _paths(manager))


def remove(manager: str) -> list[Path]:
    if manager == "thunar":
        if not _thunar_installed():
            return []
        tree = _thunar_tree()
        for a in [a for a in tree.getroot().findall("action") if _ours(a)]:
            tree.getroot().remove(a)
        _thunar_save(tree)
        return [THUNAR]
    gone = []
    for p in _paths(manager):
        if p.exists():
            p.unlink()
            gone.append(p)
    for folder in (NAUTILUS_DIR, CAJA_DIR):
        try:
            folder.rmdir()
        except OSError:
            pass
    return gone


# ----------------------------------------------------------------- the actions
def rel_in(sync_dir: str, path: str) -> str | None:
    """Path relative to the Yandex Disk folder, or None when it is outside of it."""
    base = Path(sync_dir).expanduser().resolve()
    try:
        p = Path(path).expanduser()
        p = p.parent.resolve() / p.name            # do not follow a link at the last step
        rel = p.relative_to(base)
    except (ValueError, OSError):
        return None
    return str(rel) if str(rel) != "." else ""


def web_url(sync_dir: str, path: str) -> str | None:
    """The folder on disk.yandex.com that holds this file (or is this folder)."""
    rel = rel_in(sync_dir, path)
    if rel is None:
        return None
    full = Path(sync_dir).expanduser() / rel
    folder = rel if full.is_dir() else str(Path(rel).parent)
    folder = "" if folder == "." else folder
    return "https://disk.yandex.com/client/disk" + ("/" + urllib.parse.quote(folder) if folder else "")


def encode(action: str, paths: list[str]) -> str:
    return "fm:" + action + "\n" + "\n".join(os.path.abspath(os.path.expanduser(p)) for p in paths)


def decode(arg: str) -> tuple[str, list[str]]:
    action, _, rest = arg.partition("\n")
    return action, [p for p in rest.split("\n") if p]


def shell_line(action: str, paths: list[str]) -> str:
    return "yandexdisk fm " + action + " " + " ".join(shlex.quote(p) for p in paths)
