"""The part of the Yandex Disk REST API that the engine uses. Standard library only."""
from __future__ import annotations

import datetime
import http.client
import io
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, auth, store

BASE = "https://cloud-api.yandex.net/v1/disk"
PAGE = 500
AGENT = f"yandexdisk-engine/{__version__}"


class ApiError(Exception):
    def __init__(self, message: str, code: int = 0, error: str = ""):
        super().__init__(message)
        self.code, self.error = code, error


class NotFound(ApiError):
    pass


class LoginNeeded(ApiError):
    pass


class Offline(ApiError):
    pass


class NoSpace(ApiError):
    pass


class Unstable(ApiError):
    """The folder kept changing while it was being listed."""


NET_ERRORS = (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, http.client.HTTPException)
RETRY = {423, 429, 500, 502, 503, 504}


def base_url() -> str:
    return os.environ.get("YANDEXDISK_ENGINE_API", BASE).rstrip("/")


def opener(proxy: str = "auto") -> urllib.request.OpenerDirector:
    """auto follows the system's proxy settings, no ignores them, an address is used as it is."""
    if proxy == "auto":
        return urllib.request.build_opener()
    return urllib.request.build_opener(urllib.request.ProxyHandler(
        {} if proxy == "no" else {"http": proxy, "https": proxy}))


def when(text: str) -> float:
    """The time in an answer such as 2026-12-23T17:00:00+00:00, or 0."""
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return 0.0


class Client:
    def __init__(self, tokens: "auth.Tokens | None" = None, stop=None, pause: float = 1.0,
                 proxy: str | None = None):
        self.proxy = proxy if proxy is not None else store.Config.load().proxy
        self._opener = opener(self.proxy)
        self._local = threading.local()          # one open connection per thread, for the many small questions
        self.tokens = tokens or auth.Tokens()
        self.stop = stop or (lambda: False)
        self.pause = pause                       # first wait between tries; doubles every time

    # ------------------------------------------------------------- requests
    def _error(self, e: urllib.error.HTTPError) -> ApiError:
        try:
            data = json.loads(e.read() or b"{}")
        except (ValueError, OSError):
            data = {}
        text = data.get("description") or data.get("message") or f"HTTP {e.code}"
        cls = {401: LoginNeeded, 404: NotFound, 507: NoSpace}.get(e.code, ApiError)
        return cls(f"{text} (HTTP {e.code})", e.code, data.get("error", ""))

    def _sleep(self, n: int, retry_after: str | None = None) -> None:
        wait = self.pause * 2 ** n
        if retry_after and retry_after.isdigit():
            wait = max(wait, min(int(retry_after), 120))
        end = time.time() + wait
        while time.time() < end and not self.stop():
            time.sleep(min(0.2, max(end - time.time(), 0)))

    def _direct(self) -> bool:
        host = urllib.parse.urlsplit(base_url()).hostname or ""
        return self.proxy == "no" or (self.proxy == "auto" and (
            not urllib.request.getproxies() or bool(urllib.request.proxy_bypass(host))))

    def _get(self, url: str, headers: dict) -> tuple[int, bytes]:
        """GET over a connection that stays open: a new TLS handshake for every folder of a big disk
        would take longer than the listing itself."""
        u = urllib.parse.urlsplit(url)
        for fresh in (False, True):
            conn = getattr(self._local, "conn", None)
            if conn is None or fresh:
                kind = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
                conn = self._local.conn = kind(u.netloc, timeout=60)
                fresh = True
            try:
                conn.request("GET", u.path + ("?" + u.query if u.query else ""), headers=headers)
                r = conn.getresponse()
                body = r.read()
            except (OSError, http.client.HTTPException):
                conn.close()
                self._local.conn = None
                if fresh:                         # not an old connection that the server had closed
                    raise
                continue
            if r.status >= 400 or r.status in (301, 302, 303, 307, 308):
                raise urllib.error.HTTPError(url, r.status, r.reason, r.headers, io.BytesIO(body))
            return r.status, body
        raise http.client.HTTPException("no answer")

    def call(self, method: str, where: str, /, *, tries: int = 4, **query) -> tuple[int, dict]:
        url = base_url() + where
        if query:
            url += "?" + urllib.parse.urlencode(query)
        refreshed = False
        n = 0
        while True:
            headers = {"Authorization": f"OAuth {self.tokens.access()}", "Accept": "application/json",
                       "User-Agent": AGENT}
            try:
                if method == "GET" and self._direct():
                    code, body = self._get(url, headers)
                    return code, json.loads(body) if body else {}
                with self._opener.open(urllib.request.Request(url, method=method, headers=headers), timeout=60) as r:
                    body = r.read()
                    return r.status, json.loads(body) if body else {}
            except urllib.error.HTTPError as e:
                if e.code == 401 and not refreshed and self.tokens.refresh():
                    refreshed = True
                    continue
                if e.code not in RETRY or n + 1 >= tries or self.stop():
                    raise self._error(e) from e
                self._sleep(n, e.headers.get("Retry-After"))
            except (*NET_ERRORS, ValueError) as e:
                if n + 1 >= tries or self.stop():
                    raise Offline(f"No answer from Yandex Disk: {getattr(e, 'reason', e)}") from e
                self._sleep(n)
            n += 1

    # ---------------------------------------------------------------- facts
    def disk(self) -> dict:
        return self.call("GET", "/")[1]

    def revision(self) -> str:
        """A number that grows with every change on the disk, or "" when Yandex does not tell it."""
        return str(self.call("GET", "/", fields="revision")[1].get("revision") or "")

    def publish(self, path: str) -> str:
        """Share a file or folder. Returns the public link."""
        self.call("PUT", "/resources/publish", path=path)
        return self.call("GET", "/resources", path=path, fields="public_url")[1].get("public_url", "")

    def unpublish(self, path: str) -> None:
        self.call("PUT", "/resources/unpublish", path=path)

    def empty_trash(self) -> None:
        """Deletes everything in the trash on Yandex Disk for good."""
        self._finish(*self.call("DELETE", "/trash/resources"))

    def folder_size(self, path: str, on_step=None) -> tuple[int, int]:
        """(files, bytes) in a folder on Yandex Disk, with everything below it."""
        files = total = 0
        stack = [path]
        while stack and not self.stop():
            cur = stack.pop()
            for it in self.folder(cur):
                if it.get("type") == "dir":
                    stack.append(f"{cur.rstrip('/')}/{it['name']}")
                else:
                    files += 1
                    total += int(it.get("size") or 0)
            if on_step:
                on_step(files, total)
        return files, total

    def meta(self, path: str) -> dict | None:
        """Type, md5 and size of one item, or None when it is not there."""
        try:
            return self.call("GET", "/resources", path=path, fields="type,md5,size")[1]
        except NotFound:
            return None

    def folder(self, path: str) -> list[dict]:
        """Everything directly inside a folder. A list that shifted while it was read page by
        page is thrown away and read again: a file missing from it would look deleted."""
        fields = ("_embedded.total,_embedded.items.name,_embedded.items.type,"
                  "_embedded.items.md5,_embedded.items.size,_embedded.items.modified")
        for attempt in range(4):
            items: dict[str, dict] = {}
            total, offset, steady = None, 0, True
            while True:
                data = self.call("GET", "/resources", path=path, limit=PAGE, offset=offset, sort="name",
                                 fields=fields)[1]
                emb = data.get("_embedded")
                if not isinstance(emb, dict) or not isinstance(emb.get("total"), int) \
                        or not isinstance(emb.get("items"), list):
                    raise ApiError(f"Unexpected answer while listing {path}")
                if total is None:
                    total = emb["total"]
                steady = steady and total == emb["total"]
                for it in emb["items"]:
                    items[it["name"]] = it
                offset += len(emb["items"])
                if not emb["items"] or offset >= emb["total"]:
                    break
            if steady and len(items) == total:
                return list(items.values())
            self._sleep(attempt)
        raise Unstable(f"{path} kept changing while it was being listed")

    # -------------------------------------------------------------- changes
    def _finish(self, code: int, data: dict) -> None:
        """Wait for an operation that the server carries on in the background."""
        href = data.get("href", "")
        if code != 202 or "/operations" not in href:
            return
        parts = urllib.parse.urlsplit(href)
        tail = parts.path[parts.path.index("/operations"):]
        query = dict(urllib.parse.parse_qsl(parts.query))
        end = time.time() + 600
        while time.time() < end and not self.stop():
            st = self.call("GET", tail, **query)[1].get("status", "")
            if st == "success":
                return
            if st == "failed":
                raise ApiError("Yandex Disk reported that the operation failed")
            time.sleep(min(self.pause, 1.0))
        raise ApiError("The operation on Yandex Disk did not finish in time")

    def mkdir(self, path: str) -> None:
        try:
            self.call("PUT", "/resources", path=path)
        except ApiError as e:
            m = self.meta(path) if e.code == 409 else None
            if not m or m.get("type") != "dir":
                raise

    def mkdirs(self, path: str) -> None:
        cur = ""
        for part in filter(None, path.split("/")):
            cur += "/" + part
            m = self.meta(cur)
            if m is None:
                self.mkdir(cur)
            elif m.get("type") != "dir":
                raise ApiError(f"{cur} on Yandex Disk is a file, not a folder")

    def delete(self, path: str) -> None:
        """Moves the item to the Yandex Disk trash. The engine never deletes for good."""
        self._finish(*self.call("DELETE", "/resources", path=path, permanently="false"))

    def move(self, src: str, dst: str) -> None:
        self._finish(*self.call("POST", "/resources/move", **{"from": src, "path": dst, "overwrite": "false"}))

    # ------------------------------------------------------------ transfers
    @staticmethod
    def _checked(href: str) -> str:
        scheme = urllib.parse.urlsplit(href).scheme
        if scheme != "https" and not (scheme == "http" and base_url().startswith("http://127.0.0.1")):
            raise ApiError("Yandex Disk answered with an address that is not https")
        return href

    def upload(self, file, size: int, path: str, overwrite: bool) -> str:
        """Send the whole file and return once Yandex Disk shows exactly the bytes that were
        sent. `file` keeps the md5 of what was read (file.md5()); that md5 is returned."""
        for n in range(4):
            if n and file.sent() == size and (self.meta(path) or {}).get("md5") == file.md5():
                return file.md5()                 # it had arrived; only the answer was lost
            href = self._checked(self.call("GET", "/resources/upload", path=path,
                                           overwrite=str(overwrite).lower())[1]["href"])
            file.seek(0)
            req = urllib.request.Request(href, data=file, method="PUT", headers={
                "Content-Length": str(size), "Content-Type": "application/octet-stream", "User-Agent": AGENT})
            try:
                with self._opener.open(req, timeout=300):
                    pass
            except urllib.error.HTTPError as e:
                if e.code not in RETRY or n == 3 or self.stop():
                    raise self._error(e) from e
                self._sleep(n)
                continue
            except NET_ERRORS as e:
                if n == 3 or self.stop():
                    raise Offline(f"The upload broke off: {getattr(e, 'reason', e)}") from e
                self._sleep(n)
                continue
            md5 = file.md5()
            end = time.time() + 60 + size / 2_000_000
            while True:                           # 202: received, not in its place yet
                m = self.meta(path)
                if m and m.get("md5") == md5:
                    return md5
                if time.time() > end or self.stop():
                    raise ApiError("Uploaded, but Yandex Disk does not show the new content yet")
                time.sleep(min(self.pause, 1.0))
        raise ApiError("The upload did not go through")

    def download(self, path: str, out, on_bytes=None) -> None:
        href = self._checked(self.call("GET", "/resources/download", path=path)[1]["href"])
        for n in range(4):
            out.seek(0)
            out.truncate()
            try:
                with self._opener.open(urllib.request.Request(href, headers={"User-Agent": AGENT}),
                                       timeout=300) as r:
                    while chunk := r.read(256 * 1024):
                        if self.stop():
                            raise Offline("Stopped")
                        out.write(chunk)
                        if on_bytes:
                            on_bytes(len(chunk))
                return
            except urllib.error.HTTPError as e:
                if e.code not in RETRY or n == 3 or self.stop():
                    raise self._error(e) from e
            except NET_ERRORS as e:
                if n == 3 or self.stop():
                    raise Offline(f"The download broke off: {getattr(e, 'reason', e)}") from e
            self._sleep(n)
