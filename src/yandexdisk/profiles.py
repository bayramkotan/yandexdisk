"""Accounts. The first one has no name and uses the usual places. Every other account has its own
settings, its own sign-in, its own Yandex Disk folder and its own sync, and all share one tray icon."""
from __future__ import annotations

import os
import re
import shutil
import sys
import time
from pathlib import Path

ENV = "YANDEXDISK_PROFILE"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


def appimage() -> str:
    """The AppImage this program runs from, or "". Programs started from here often outlive the mounted
    image, so they have to go through the file itself."""
    img, mounted = os.environ.get("APPIMAGE", ""), os.environ.get("APPDIR", "")
    return img if img and mounted and str(Path(__file__).resolve()).startswith(str(Path(mounted).resolve())) else ""


def command(*args: str) -> list[str]:
    """How to start this program again."""
    return [appimage(), *args] if appimage() else [sys.executable, "-m", "yandexdisk", *args]


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def root_config() -> Path:
    return _config_home() / "yandexdisk"


def root_state() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "yandexdisk"


def valid(name: str) -> bool:
    return bool(NAME.fullmatch(name)) and name != "default"


def current() -> str:
    """The account in use: what the command line said, or else the one used last."""
    if ENV in os.environ:
        name = os.environ[ENV]
    else:
        try:
            name = (root_config() / "account").read_text(encoding="utf-8").strip()
        except OSError:
            name = ""
    return name if valid(name) and name in names() else ""


def names() -> list[str]:
    """Every account; "" is the first."""
    try:
        more = sorted(p.name for p in (root_config() / "profiles").iterdir() if p.is_dir() and valid(p.name))
    except OSError:
        more = []
    return ["", *more]


def use(name: str) -> None:
    root_config().mkdir(parents=True, exist_ok=True)
    (root_config() / "account").write_text(name, encoding="utf-8")


def activate(name: str) -> None:
    """For this process and everything it starts. Has to come before the settings are read."""
    os.environ[ENV] = name


def app_dir(name: str) -> Path:
    return root_config() / "profiles" / name if name else root_config()


def state_dir(name: str) -> Path:
    return root_state() / "profiles" / name if name else root_state()


def daemon_config(name: str) -> Path:
    # the daemon itself looks in ~/.config, whatever XDG_CONFIG_HOME says
    return Path.home() / ".config" / (f"yandex-disk-{name}" if name else "yandex-disk") / "config.cfg"


def add(name: str, folder: str = "") -> Path:
    """Make a new account. Returns the settings file for its Yandex daemon."""
    if not valid(name):
        raise ValueError("Use up to 32 small letters, digits, - and _, for example work.")
    if name in names():
        raise ValueError(f"There is an account called {name} already.")
    cfg = daemon_config(name)
    sync = Path(folder).expanduser() if folder else Path.home() / f"Yandex.Disk-{name}"
    if not cfg.exists():
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(f'auth="{cfg.parent / "passwd"}"\ndir="{sync}"\nproxy="auto"\n', encoding="utf-8")
    app_dir(name).mkdir(parents=True, exist_ok=True)
    return cfg


def remove(name: str) -> Path:
    """Forget an account. Its settings are moved aside, its files are not touched."""
    if not name or name not in names():
        raise ValueError("There is no such account.")
    aside = root_state() / "removed-accounts" / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
    aside.mkdir(parents=True)
    for what, d in (("app", app_dir(name)), ("daemon", daemon_config(name).parent), ("state", state_dir(name)),
                    ("engine", _config_home() / "yandexdisk-engine" / "profiles" / name),
                    ("engine-state", root_state().parent / "yandexdisk-engine" / "profiles" / name)):
        if d.is_dir():
            shutil.move(str(d), aside / what)
    if (root_config() / "account").exists() and current() == name:
        use("")
    return aside


def title(name: str) -> str:
    return name or "First account"
