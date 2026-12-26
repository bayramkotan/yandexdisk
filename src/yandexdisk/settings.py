"""App settings and local history, all stored as JSON."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from . import profiles, ydconfig

PROFILE = profiles.current()
profiles.activate(PROFILE)                # the engine and every program started from here follow
APP_DIR = profiles.app_dir(PROFILE)
STATE_DIR = profiles.state_dir(PROFILE)
SETTINGS_FILE = APP_DIR / "settings.json"
HISTORY_FILE = STATE_DIR / "activity.json"
PUBLISHED_FILE = STATE_DIR / "published.json"
LOG_FILE = STATE_DIR / "yandexdisk.log"

DEFAULTS: dict[str, Any] = {
    "binary": "",                       # empty = find yandex-disk on PATH
    "config_path": str(profiles.daemon_config(PROFILE) if PROFILE else ydconfig.DEFAULT_CONFIG),
    "start_daemon_on_launch": True,
    "stop_daemon_on_quit": False,
    "poll_interval": 5,                 # seconds when idle
    "poll_interval_busy": 1.5,          # seconds while syncing
    "autostart": False,
    "language": "system",               # system, en, or the name of a file in locale/
    "global_shortcuts": False,          # through the desktop portal
    "theme": "system",                  # system | light | dark
    "tray_style": "color",              # color | mono-light | mono-dark
    "show_percent_in_tooltip": True,
    "notify_sync_done": True,
    "notify_errors": True,
    "notify_start_stop": True,
    "notify_publish": True,
    "notify_new_files": False,
    "do_not_disturb": False,
    "recent_in_menu": 10,
    "history_limit": 500,
    "confirm_quit": False,
    "left_click": "window",             # window | menu | sync
    "middle_click": "sync",             # sync | folder | none
    "window_geometry": "",
    "last_page": "overview",
    "show_hidden_in_activity": False,
    "auto_repair": True,                # upload refused files again without asking
    "auto_repair_after": 1,             # ... once the daemon has given up on a file this many times
    "auto_repair_notify": True,
    "repair_restart_daemon": False,     # restarting makes the daemon index the whole folder again
    "keep_sync_running": True,          # start the daemon again when it dies without being stopped
    "oauth_client_id": "",              # app registered at oauth.yandex.com, for the profile
    "oauth_client_secret": "",
    "daemon_off": {},                   # Yandex's daemon is kept off; what to restore when it is turned on
    "engine_off": {},                   # the same for yandexdisk-engine
    "engine_autostart": False,          # start yandexdisk-engine together with the app
    "check_updates": True,
    "last_update_check": 0.0,
    "skip_version": "",
    "settings_version": 3,
    "shortcut_folder": False,
    "shortcut_app": False,
    "shortcut_service": False,
}


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class Settings:
    def __init__(self, path: Path = SETTINGS_FILE):
        self.path = path
        data = _read_json(path, {})
        self.data: dict[str, Any] = dict(DEFAULTS)
        if isinstance(data, dict):
            self.data.update({k: v for k, v in data.items() if k in DEFAULTS})
            if int(data.get("settings_version", 1)) < 2:
                # 0.1.1: daemon restarts during repairs caused full re-indexing; off by default now
                self.data["repair_restart_daemon"] = False
            if int(data.get("settings_version", 1)) < 3:
                # 0.1.2: the repair is safe to run unattended (journal, recovery, back-off), and the
                # refused uploads come back with every edit, so it is on unless switched off again
                self.data["auto_repair"] = True
                self.data["auto_repair_after"] = 1
                self.data["settings_version"] = 3

    def __getitem__(self, key: str) -> Any:
        return self.data.get(key, DEFAULTS.get(key))

    def get(self, key: str, default=None) -> Any:
        return self.data.get(key, default)

    on_change = None        # callable(key, value), set by the app

    def set(self, key: str, value: Any) -> None:
        if self.data.get(key) != value:
            self.data[key] = value
            self.save()
            if self.on_change:
                self.on_change(key, value)

    def save(self) -> None:
        _write_json(self.path, self.data)


class History:
    """Synced items seen in `yandex-disk status`, newest first."""

    def __init__(self, path: Path = HISTORY_FILE, limit: int = 500):
        self.path = path
        self.limit = limit
        data = _read_json(path, [])
        self.items: list[dict] = data if isinstance(data, list) else []

    def record(self, last_items: list[tuple[str, str]]) -> list[dict]:
        """Add items not seen at the top of the history. Returns the new ones."""
        if not last_items:
            return []
        recent_paths = [i["path"] for i in self.items[: max(len(last_items) * 2, 20)]]
        now = time.time()
        new = []
        for kind, path in reversed(last_items):
            if path in recent_paths:
                continue
            entry = {"path": path, "kind": kind, "time": now}
            new.append(entry)
            recent_paths.insert(0, path)
        if new:
            self.items[:0] = list(reversed(new))
            del self.items[self.limit:]
            _write_json(self.path, self.items)
        return new

    def clear(self) -> None:
        self.items = []
        _write_json(self.path, self.items)


class Published:
    def __init__(self, path: Path = PUBLISHED_FILE):
        self.path = path
        data = _read_json(path, [])
        self.items: list[dict] = data if isinstance(data, list) else []

    def add(self, local_path: str, url: str) -> None:
        self.items = [i for i in self.items if i.get("path") != local_path]
        self.items.insert(0, {"path": local_path, "url": url, "time": time.time()})
        _write_json(self.path, self.items)

    def remove(self, local_path: str) -> None:
        self.items = [i for i in self.items if i.get("path") != local_path]
        _write_json(self.path, self.items)
