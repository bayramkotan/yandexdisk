"""yandexdisk-engine: set up, run and watch the sync from a terminal."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import signal
import subprocess
import sys
import time

from . import __version__, api, auth, engine, store

STATES = {"idle": "Up to date", "checking": "Checking", "syncing": "Syncing", "paused": "Paused",
          "stopped": "Stopped", "offline": "No connection", "login": "Sign-in needed", "held": "Waiting for you",
          "error": "Problem", "waiting": "Waiting for things to settle", "starting": "Starting"}


def size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def cmd_login(a) -> int:
    cid, secret = auth.client()
    if a.client_id:
        cid, secret = a.client_id, ""
    if not cid:
        print("The engine signs in with an app of your own. Register one at\n"
              f"  {auth.REGISTER_URL}\nwith these Yandex Disk REST API permissions:\n  "
              + "\n  ".join(auth.SCOPES))
        cid = input("Client ID: ").strip()
    if not secret:
        secret = os.environ.get("YANDEXDISK_ENGINE_SECRET") or getpass.getpass("Client secret (not shown): ").strip()
    code = auth.begin(cid)
    print(f"\nOpen {code.get('verification_url', 'https://ya.ru/device')} and enter this code:  {code['user_code']}")
    end = time.time() + int(code.get("expires_in", 300))
    while time.time() < end:
        time.sleep(max(int(code.get("interval", 5)), 1))
        if auth.poll(cid, secret, code["device_code"]):
            print("Signed in.")
            return 0
    print("The code expired. Run login again.")
    return 1


def cmd_logout(a) -> int:
    auth.sign_out()
    print("The token was removed from this computer.")
    return 0


def _need_login() -> bool:
    if auth.signed_in():
        return False
    print("Not signed in. Run: yandexdisk-engine login")
    return True


def cmd_setup(a) -> int:
    engine.check_pair(a.local, a.remote)
    if _need_login():
        return 1
    cfg = engine.setup(a.local, a.remote, api.Client())
    print(f"{cfg.local}\n  is kept the same as\n{cfg.remote} on Yandex Disk")
    print("Start with: yandexdisk-engine sync (once) or yandexdisk-engine start (keeps running)")
    return 0


def _locked():
    lock = store.Lock()
    for _ in range(5):                            # somebody may just be asking whether we run
        if lock.acquire():
            return lock
        time.sleep(0.1)
    return None


def cmd_sync(a) -> int:
    lock = _locked()
    if lock is None:
        store.send("sync")
        print("The engine is running; asked it to sync now.")
        return 0
    try:
        if _need_login():
            return 1
        e = engine.Engine()
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, lambda *_: e.stop())
        t0 = time.time()
        ok, _ = e.attempt()
        print(e.status["message"])
        for ev in store.read_events():
            if ev["t"] >= t0:
                print(f"  {ev['kind']:10} {ev['path']}  {ev['note']}".rstrip())
        for p in e.status["problems"]:
            print(f"  not synced {p['path']}  {p['text']}")
        e.close()
        return 0 if ok else 1
    finally:
        lock.release()


def cmd_run(a) -> int:
    lock = _locked()
    if lock is None:
        print("The engine is already running.")
        return 1
    try:
        if _need_login():
            return 1
        e = engine.Engine()
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, lambda *_: e.stop())
        e.run()
        e.close()
        return 0
    finally:
        lock.release()


def start_detached() -> None:
    kw = {"creationflags": 0x00000208} if sys.platform == "win32" else {"start_new_session": True}
    log = store.state_dir() / "engine.out"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "wb") as out:
        subprocess.Popen([sys.executable, "-m", "yandexdisk_engine", "run"], stdin=subprocess.DEVNULL,
                         stdout=out, stderr=out, **kw)


def cmd_start(a) -> int:
    if store.running():
        print("The engine is already running.")
        return 0
    if _need_login():
        return 1
    engine.check_pair(store.Config.load().local, store.Config.load().remote)
    start_detached()
    for _ in range(50):
        time.sleep(0.1)
        if store.running():
            print("Started.")
            return 0
    print(f"It did not start. See {store.state_dir() / 'engine.out'}")
    return 1


def cmd_stop(a) -> int:
    if not store.running():
        print("The engine is not running.")
        return 0
    store.send("stop")
    pid = store.read_json(store.state_dir() / "status.json", {}).get("pid")
    if pid and sys.platform != "win32":
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    for _ in range(300):
        if not store.running():
            print("Stopped.")
            return 0
        time.sleep(0.1)
    print("It is still finishing a request.")
    return 1


def cmd_command(a) -> int:
    if not store.running():
        print("The engine is not running.")
        return 1
    store.send(a.command)
    return 0


def cmd_status(a) -> int:
    st = store.read_status()
    if a.json:
        print(json.dumps(st, indent=1, ensure_ascii=False))
        return 0
    cfg = store.Config.load()
    print(f"{STATES.get(st['state'], st['state'])}. {st.get('message', '')}".strip())
    if cfg.local:
        print(f"  {cfg.local}\n  {cfg.remote} on Yandex Disk\n  {st.get('files', 0)} files, {size(st.get('bytes', 0))}")
    if st.get("last_sync"):
        print("  last sync " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st["last_sync"])))
    for x in st.get("active", []):
        print(f"  {x['do']:9} {x['path']}  {size(x['done'])} of {size(x['size'])}")
    for p in st.get("problems", []):
        print(f"  not synced: {p['path']}  ({p['text']})")
    if st.get("held"):
        print(f"  {len(st['held'])} deletions wait for a yes:")
        for h in st["held"][:20]:
            side, _, path = h.partition(":")
            print(f"    {'on Yandex Disk' if side == 'delete-remote' else 'here'}: {path}")
        print("  Allow them with yandexdisk-engine confirm-deletes, or bring the files back with keep-files")
    return 0


def cmd_confirm(a) -> int:
    n = engine.confirm_deletes()
    print(f"{n} deletions allowed. Deleted files go to the trash." if n else "Nothing is waiting.")
    return 0


def cmd_keep(a) -> int:
    if not store.running():
        print("Start the engine first: yandexdisk-engine start")
        return 1
    engine.keep_held()
    print("The files are copied back to the side where they are missing.")
    return 0


def cmd_reset(a) -> int:
    lock = _locked()
    if lock is None:
        print("Stop the engine first: yandexdisk-engine stop")
        return 1
    try:
        engine.forget()
    finally:
        lock.release()
    print("Forgotten. The next sync compares both sides afresh; it deletes nothing.")
    return 0


def cmd_log(a) -> int:
    for ev in store.read_events(a.lines):
        t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ev["t"]))
        print(f"{t}  {ev['kind']:10} {ev['path']}  {ev['note']}".rstrip())
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="yandexdisk-engine", description="Two-way folder sync for Yandex Disk "
                                 "over its REST API. Works alone or under the yandexdisk tray app.")
    ap.add_argument("--version", action="version", version=f"yandexdisk-engine {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    def add(name, func, text):
        p = sub.add_parser(name, help=text)
        p.set_defaults(func=func)
        return p
    add("login", cmd_login, "sign in").add_argument("--client-id", help="ID of your app at oauth.yandex.com")
    add("logout", cmd_logout, "remove the token from this computer")
    p = add("setup", cmd_setup, "choose the two folders")
    p.add_argument("local", help="folder on this computer")
    p.add_argument("remote", nargs="?", default=store.DEFAULT_REMOTE,
                   help=f"folder on Yandex Disk (default {store.DEFAULT_REMOTE})")
    add("sync", cmd_sync, "sync once and leave")
    add("run", cmd_run, "keep syncing in this terminal")
    add("start", cmd_start, "keep syncing in the background")
    add("stop", cmd_stop, "stop the background sync")
    for c, t in (("pause", "hold the running sync"), ("resume", "go on after a pause")):
        add(c, cmd_command, t).set_defaults(command=c)
    add("status", cmd_status, "what is going on").add_argument("--json", action="store_true")
    add("confirm-deletes", cmd_confirm, "allow the deletions that are waiting")
    add("keep-files", cmd_keep, "say no to the deletions that are waiting; the files are copied back")
    add("reset", cmd_reset, "forget the last known state; the next sync deletes nothing")
    add("log", cmd_log, "what was done").add_argument("-n", "--lines", type=int, default=50)
    a = ap.parse_args(argv)
    try:
        return a.func(a)
    except (engine.Refused, engine.Hold, auth.AuthError, api.ApiError) as e:
        print(e)
        return 1
    except KeyboardInterrupt:
        return 130
