"""Signing in: OAuth device code flow with the user's own app from oauth.yandex.com."""
from __future__ import annotations

import http.client
import json
import os
import platform
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import store

OAUTH = "https://oauth.yandex.com"
REGISTER_URL = "https://oauth.yandex.com/client/new"
SCOPES = ("cloud_api:disk.info", "cloud_api:disk.read", "cloud_api:disk.write")


class AuthError(Exception):
    pass


def _post(path: str, data: dict) -> dict:
    url = os.environ.get("YANDEXDISK_ENGINE_OAUTH", OAUTH).rstrip("/") + path
    from . import api
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode())
    try:
        with api.opener(store.Config.load().proxy).open(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except ValueError:
            return {"error": f"HTTP {e.code}"}
    except (urllib.error.URLError, socket.timeout, ConnectionError, http.client.HTTPException, ValueError) as e:
        raise AuthError(f"No answer from Yandex: {getattr(e, 'reason', e)}") from e


def _path():
    return store.config_dir() / "token.json"


class Tokens:
    def __init__(self):
        self._lock = threading.Lock()
        self.data = store.read_json(_path(), {})

    def access(self) -> str:
        return os.environ.get("YANDEXDISK_ENGINE_TOKEN") or self.data.get("access_token", "")

    def refresh(self) -> bool:
        """Swap the refresh token for a new access token. False when that is not possible."""
        with self._lock:
            d = self.data
            if os.environ.get("YANDEXDISK_ENGINE_TOKEN") or not (d.get("refresh_token") and d.get("client_id")):
                return False
            if time.time() - d.get("obtained", 0) < 30:
                return time.time() - d.get("obtained", 0) >= 0 and d.get("refreshed", False)
            try:
                out = _post("/token", {"grant_type": "refresh_token", "refresh_token": d["refresh_token"],
                                       "client_id": d["client_id"], "client_secret": d.get("client_secret", "")})
            except AuthError:
                return False
            if "access_token" not in out:
                return False
            self.data = {**d, **out, "obtained": time.time(), "refreshed": True}
            store.write_json(_path(), self.data, private=True)
            return True


def signed_in() -> bool:
    return bool(Tokens().access())


def client() -> tuple[str, str]:
    d = store.read_json(_path(), {})
    return d.get("client_id", ""), d.get("client_secret", "")


def look_at(client_id: str, client_secret: str) -> str:
    """What is wrong with these two, in words, or "". Both are 32 letters and digits from the page of
    the app at oauth.yandex.com; people type their Yandex name and password here instead."""
    for what, v in (("Client ID", client_id), ("Client secret", client_secret)):
        if not v:
            return f"Paste the {what} of your app."
        if not re.fullmatch(r"[0-9a-f]{32}", v):
            return (f"This is not a {what}. It is a code of 32 letters and digits on the page of your app at "
                    "oauth.yandex.com, not the name or password of your Yandex account.")
    if client_id == client_secret:
        return "The two codes are the same. The Client secret stands below the ClientID on the page of your app."
    return ""


def begin(client_id: str) -> dict:
    """Returns user_code, verification_url, device_code, interval, expires_in."""
    out = _post("/device/code", {"client_id": client_id, "device_id": f"yde-{platform.node()}"[:50],
                                 "device_name": f"yandexdisk-engine on {platform.node()}"[:100]})
    if "device_code" not in out:
        raise AuthError(out.get("error_description") or out.get("error") or "No code returned")
    return out


def poll(client_id: str, client_secret: str, device_code: str) -> bool:
    """One question to the server. True once the code was entered and the token is saved."""
    out = _post("/token", {"grant_type": "device_code", "code": device_code, "client_id": client_id,
                           "client_secret": client_secret})
    if "access_token" in out:
        store.write_json(_path(), {**out, "client_id": client_id, "client_secret": client_secret,
                                   "obtained": time.time()}, private=True)
        return True
    if out.get("error") in ("authorization_pending", "slow_down"):
        return False
    raise AuthError(out.get("error_description") or out.get("error") or "Sign-in failed")


def sign_out() -> None:
    try:
        _path().unlink()
    except OSError:
        pass
