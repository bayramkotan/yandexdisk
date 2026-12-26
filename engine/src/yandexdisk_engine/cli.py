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

from . import __version__, api, auth, engine, service, store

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
    print(f"{cfg.local}\n  is kept the same as\n{cfg.remote} on Yandex Disk"
          + (" (the whole disk)" if cfg.remote == "/" else ""))
    if cfg.exclude:
        print("Left out: " + ", ".join(cfg.exclude))
    print("See what the first sync would do with: yandexdisk-engine preview")
    print("Start with: yandexdisk-engine sync (once) or yandexdisk-engine start (keeps running)")
    return 0


def cmd_preview(a) -> int:
    if _need_login():
        return 1
    e = engine.Engine()
    e.report = lambda *_, **__: None              # a running engine keeps its own status
    try:
        out = e.preview()
    finally:
        e.close()
    if a.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0
    kinds: dict[str, list] = {}
    for x in out["actions"]:
        kinds.setdefault(x["do"], []).append(x)
    print(f"{out['same']} files are the same on both sides already.")
    for do, xs in kinds.items():
        print(f"{do}: {len(xs)}, {size(sum(x['size'] for x in xs))}")
        for x in xs[:a.lines]:
            print(f"  {x['path']}")
        if len(xs) > a.lines:
            print(f"  and {len(xs) - a.lines} more")
    for p, t in out["problems"].items():
        print(f"not synced: {p}  ({t})")
    print("Nothing was changed.")
    return 0


def cmd_exclude(a) -> int:
    cfg = store.Config.load()
    if a.action in ("add", "remove") and not a.paths:
        print("Which paths?")
        return 2
    paths = [store.clean_rel(p) for p in a.paths]
    if a.action == "add":
        cfg.put("exclude", cfg.exclude + paths)
    elif a.action == "remove":
        cfg.put("exclude", [p for p in cfg.exclude if p not in paths])
    elif a.action == "import":
        new = engine.take_excludes(cfg, cfg.remote)
        print(f"{len(new)} folders taken over from the settings of Yandex's daemon.")
    if a.action != "list":
        cfg.save()
        store.send("reload")
    print("\n".join(cfg.exclude) if cfg.exclude else "Nothing is left out by path.")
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
        ok, _ = e.attempt(True)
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
        return service.BUSY
    try:
        if _need_login():
            return service.NOT_READY
        try:
            e = engine.Engine()
        except engine.Refused as err:
            print(err)
            return service.NOT_READY
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, lambda *_: e.stop())
        e.run()
        e.close()
        return 0
    finally:
        lock.release()


def start_detached() -> None:
    kw = {"creationflags": 0x00000208} if sys.platform == "win32" else {"start_new_session": True}
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        [str(service.lib_dir()), *filter(None, [os.environ.get("PYTHONPATH")])]), PYTHONDONTWRITEBYTECODE="1")
    log = store.state_dir() / "engine.out"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "wb") as out:
        subprocess.Popen([*service.command(), "run"], stdin=subprocess.DEVNULL,
                         stdout=out, stderr=out, env=env, **kw)


def start() -> None:
    """Through systemd when the service is on, on our own otherwise."""
    if service.enabled():
        service.systemctl("reset-failed", service.UNIT)
        if service.systemctl("start", service.UNIT)[0] == 0:
            return
    start_detached()


def cmd_start(a) -> int:
    if store.running():
        print("The engine is already running.")
        return 0
    if _need_login():
        return 1
    engine.check_pair(store.Config.load().local, store.Config.load().remote)
    start()
    for _ in range(50):
        time.sleep(0.1)
        if store.running():
            print("Started.")
            return 0
    print(f"It did not start. See {store.state_dir() / 'engine.out'}")
    return 1


def stop(wait: float = 30.0) -> bool:
    """True once the engine is not running any more."""
    if not store.running():
        return True
    store.send("stop")                            # it ends the request in hand and leaves with code 0
    end = time.time() + wait
    while time.time() < end:
        if not store.running():
            return True
        time.sleep(0.1)
    pid = store.read_json(store.state_dir() / "status.json", {}).get("pid")
    if pid and sys.platform != "win32":
        try:
            os.kill(pid, signal.SIGTERM)          # a long transfer: break it off, the next start repeats it
        except OSError:
            pass
        time.sleep(3)
    return not store.running()


def cmd_stop(a) -> int:
    if not store.running():
        print("The engine is not running.")
        return 0
    ok = stop(3.0)
    print("Stopped." if ok else "It is still finishing a request.")
    return 0 if ok else 1


def cmd_service(a) -> int:
    if a.action == "status":
        print("starts at login" if service.enabled() else "off", "and runs" if service.active() else "")
        return 0
    if a.action == "enable" and not store.Config.load().local:
        print("Choose the folders first: yandexdisk-engine setup LOCAL [REMOTE]")
        return 1
    if a.action == "enable":
        stop()
        ok, out = service.enable()
        text = "The engine runs as a service now and starts at every login."
    else:
        stop()
        ok, out = service.disable()
        text = "The service is off and the engine is stopped."
    print(text if ok else out)
    return 0 if ok else 1


def cmd_config(a) -> int:
    cfg = store.Config.load()
    if a.key and a.value is not None:
        if a.key in ("local", "remote"):
            print("Change the folders with: yandexdisk-engine setup LOCAL [REMOTE]")
            return 1
        cfg.put(a.key, a.value)
        cfg.save()
        store.send("reload")
    for k in cfg.__dataclass_fields__:
        if not a.key or k == a.key:
            v = getattr(cfg, k)
            print(f"{k} = {', '.join(v) if isinstance(v, list) else v}")
    return 0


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
    ap.add_argument("--account", metavar="NAME", help="use another account; every account is separate")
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
                   help=f"folder on Yandex Disk, / for the whole disk (default {store.DEFAULT_REMOTE})")
    p = add("preview", cmd_preview, "show what the next sync would do, without doing it")
    p.add_argument("--json", action="store_true")
    p.add_argument("-n", "--lines", type=int, default=10, help="names to show of every kind")
    p = add("exclude", cmd_exclude, "folders and files left out, by their path in the synced folder")
    p.add_argument("action", choices=["list", "add", "remove", "import"], nargs="?", default="list")
    p.add_argument("paths", nargs="*")
    add("sync", cmd_sync, "sync once and leave")
    add("run", cmd_run, "keep syncing in this terminal")
    add("start", cmd_start, "keep syncing in the background")
    add("stop", cmd_stop, "stop the background sync")
    add("service", cmd_service, "start at every login, as a systemd user service").add_argument(
        "action", choices=["enable", "disable", "status"], nargs="?", default="status")
    p = add("config", cmd_config, "show or change settings: config, config KEY, config KEY VALUE")
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    for c, t in (("pause", "hold the running sync"), ("resume", "go on after a pause")):
        add(c, cmd_command, t).set_defaults(command=c)
    add("status", cmd_status, "what is going on").add_argument("--json", action="store_true")
    add("confirm-deletes", cmd_confirm, "allow the deletions that are waiting")
    add("keep-files", cmd_keep, "say no to the deletions that are waiting; the files are copied back")
    add("reset", cmd_reset, "forget the last known state; the next sync deletes nothing")
    add("log", cmd_log, "what was done").add_argument("-n", "--lines", type=int, default=50)
    a = ap.parse_args(argv)
    try:
        if a.account is not None:
            os.environ["YANDEXDISK_PROFILE"] = a.account
            store.profile()
            import importlib
            importlib.reload(service)             # its unit carries the name of the account
        return a.func(a)
    except (engine.Refused, engine.Hold, auth.AuthError, api.ApiError, ValueError) as e:
        print(e)
        return 1
    except KeyboardInterrupt:
        return 130
