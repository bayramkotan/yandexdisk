"""Yandex ID + Disk REST API: the profile (name, photo, e-mail) and the account's Disk numbers.

The daemon's own token (~/.config/yandex-disk/passwd) is encrypted for the daemon and
cannot be used for anything else, so the profile uses a separate token obtained with
the OAuth device-code flow and an app registered by the user at oauth.yandex.com.
"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .settings import APP_DIR, STATE_DIR

OAUTH = "https://oauth.yandex.com"
TOKEN_FILE = APP_DIR / "profile-token.json"
AVATAR_FILE = STATE_DIR / "avatar.png"
SCOPES_HINT = ("Yandex ID: login:info, login:email, login:avatar; "
               "Yandex Disk REST API: cloud_api:disk.info")
REGISTER_URL = "https://oauth.yandex.com/client/new"


class ApiError(Exception):
    pass


def _post(url: str, data: dict, timeout: float = 15) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            payload = json.load(e)
        except ValueError:
            payload = {"error": f"HTTP {e.code}"}
        return payload
    except (urllib.error.URLError, socket.timeout, ValueError) as e:
        raise ApiError(str(e)) from e


def _get(url: str, token: str, timeout: float = 15) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"OAuth {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise ApiError("The profile connection expired or was revoked. Connect again.") from e
        raise ApiError(f"HTTP {e.code} from {urllib.parse.urlparse(url).netloc}") from e
    except (urllib.error.URLError, socket.timeout, ValueError) as e:
        raise ApiError(str(e)) from e


# ----------------------------------------------------------------- device flow
def request_device_code(client_id: str) -> dict:
    import platform
    data = {"client_id": client_id, "device_name": f"yandexdisk on {platform.node()}"[:100],
            "device_id": f"yandexdisk-{platform.node()}"[:50]}
    out = _post(f"{OAUTH}/device/code", data)
    if "device_code" not in out:
        raise ApiError(out.get("error_description") or out.get("error") or "No device code returned")
    return out


def poll_token(client_id: str, client_secret: str, device_code: str) -> dict:
    """One poll. Returns the token dict, or {"pending": True}; raises on a final error."""
    out = _post(f"{OAUTH}/token", {"grant_type": "device_code", "code": device_code,
                                   "client_id": client_id, "client_secret": client_secret})
    if "access_token" in out:
        out["obtained"] = time.time()
        return out
    err = out.get("error", "")
    if err in ("authorization_pending", "slow_down"):
        return {"pending": True}
    raise ApiError(out.get("error_description") or err or "Token request failed")


def save_token(tok: dict) -> None:
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(tok), encoding="utf-8")
    os.chmod(TOKEN_FILE, 0o600)


def load_token() -> str:
    try:
        return json.loads(TOKEN_FILE.read_text(encoding="utf-8")).get("access_token", "")
    except (OSError, ValueError):
        return ""


def forget() -> None:
    for p in (TOKEN_FILE, AVATAR_FILE):
        try:
            p.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------- data
def profile(token: str) -> dict:
    """Name, login, e-mail, avatar and Disk numbers."""
    info = _get("https://login.yandex.ru/info?format=json", token)
    out = {
        "login": info.get("login", ""),
        "name": info.get("real_name") or info.get("display_name") or info.get("login", ""),
        "display_name": info.get("display_name", ""),
        "email": info.get("default_email", ""),
        "avatar_id": "" if info.get("is_avatar_empty") else info.get("default_avatar_id", ""),
    }
    try:
        disk = _get("https://cloud-api.yandex.net/v1/disk/", token)
        out.update({"total": disk.get("total_space"), "used": disk.get("used_space"),
                    "trash": disk.get("trash_size"), "max_file": disk.get("max_file_size"),
                    "paid": disk.get("is_paid"), "reg_time": disk.get("reg_time", ""),
                    "country": (disk.get("user") or {}).get("country", "")})
    except ApiError as e:
        out["disk_error"] = str(e)
    if out["avatar_id"]:
        try:
            url = f"https://avatars.yandex.net/get-yapic/{out['avatar_id']}/islands-200"
            with urllib.request.urlopen(url, timeout=15) as r:
                AVATAR_FILE.parent.mkdir(parents=True, exist_ok=True)
                AVATAR_FILE.write_bytes(r.read())
            out["avatar_file"] = str(AVATAR_FILE)
        except (urllib.error.URLError, socket.timeout, OSError):
            pass
    return out
