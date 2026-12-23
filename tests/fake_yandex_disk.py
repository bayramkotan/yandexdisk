#!/usr/bin/env python3
"""Stand-in for the yandex-disk console client, used by the tests and by CI.

Unlike a stub, this is a real background process: `start` launches a daemon that
watches the folder, keeps a pretend server, and writes `.sync/core.log` and
`.sync/cli.log` in the formats the real daemon was seen to use on a live system:

    61205-104616.560 PUT "Docs/a.md" looking for a delta from 56183b9f to 56bb752d
    61205-104616.563 PUT "Docs/a.md" delta
    61205-104616.930 PUT "Docs/a.md" 500
    61205-104628.451 Core ERROR  ("Server failure") at "Docs/a.md"
    61205-104615.559 REDUCE "Docs/a.md" retry failed item
    [2532] 2026-Dec-05 10:44:15 - Core set status: error

What it models, because the real daemon did it:
  * a changed file is uploaded as a delta against the server copy;
  * a delta against a damaged server copy is refused with HTTP 500, three times,
    then the daemon goes to the error state and retries every FAKE_YD_RETRY seconds;
  * a file the server has never seen is uploaded in full and accepted;
  * `start --no-daemon` without --dir fails with "Error: option 'dir' is missing".

What it deliberately does NOT do by default: log deletions and moves in a form a
parser could rely on. Their real format is unknown, so the app must work without it.

Environment:
  FAKE_YD_DIR       sync folder used when no --dir / -c is given
  FAKE_YD_BROKEN    comma list of files whose server copy is damaged (first start only)
  FAKE_YD_REFUSE    comma list of files the server refuses even as a full upload
  FAKE_YD_RETRY     seconds between retries in the error state (default 120)
  FAKE_YD_LAG       seconds before the daemon reacts to a local change (default 0.3)
  FAKE_YD_REMEMBER  1 = remember a file's old digest after it was deleted, so the same
                    name is uploaded as a delta again when it comes back
  FAKE_YD_DEAF      1 = miss local changes until the retry timer or `sync`
  FAKE_YD_LOG_OPS   1 = also log DELETE / MOVE lines with a 2xx code
  FAKE_YD_DELTA_DOWN 1 = the server refuses every delta, whatever the file
  FAKE_YD_STOP_AT_FIRST 1 = end a pass at the first refused file (the others wait their turn)
"""
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
ENV = os.environ


def envf(name, default):
    try:
        return float(ENV.get(name, default))
    except ValueError:
        return float(default)


def envset(name):
    return {p.strip() for p in ENV.get(name, "").split(",") if p.strip()}


def parse_args(argv):
    opts, rest = {}, []
    it = iter(argv)
    for a in it:
        if a in ("-c", "-d", "-a"):
            opts[{"-c": "config", "-d": "dir", "-a": "auth"}[a]] = next(it, "")
        elif a.startswith("--") and "=" in a:
            k, v = a[2:].split("=", 1)
            opts[k] = v.strip('"')
        elif a.startswith("--"):
            opts[a[2:]] = True
        else:
            rest.append(a)
    return opts, rest


def config_dir(opts):
    cfg = opts.get("config")
    if cfg and os.path.isfile(cfg):
        for line in Path(cfg).read_text().splitlines():
            if line.strip().startswith("dir"):
                return line.split("=", 1)[1].strip().strip('"')
    return ""


def resolve_dir(opts, explicit_only=False):
    if opts.get("dir"):
        return opts["dir"]
    if explicit_only:
        return ""
    return config_dir(opts) or ENV.get("FAKE_YD_DIR", "")


class Paths:
    def __init__(self, base):
        self.base = Path(base)
        self.sync = self.base / ".sync"
        self.pid = self.sync / "fake.pid"
        self.state = self.sync / "fake_state.json"
        self.server = self.sync / "fake_server.json"
        self.kick = self.sync / "fake_kick"
        self.core = self.sync / "core.log"
        self.cli = self.sync / "cli.log"


def alive(paths):
    try:
        pid = int(paths.pid.read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return 0


# --------------------------------------------------------------------- daemon
class Daemon:
    def __init__(self, base):
        self.p = Paths(base)
        self.p.sync.mkdir(parents=True, exist_ok=True)
        self.retry = envf("FAKE_YD_RETRY", 120)
        self.lag = envf("FAKE_YD_LAG", 0.3)
        self.remember = ENV.get("FAKE_YD_REMEMBER") == "1"
        self.deaf = ENV.get("FAKE_YD_DEAF") == "1"
        self.log_ops = ENV.get("FAKE_YD_LOG_OPS") == "1"
        self.refuse = envset("FAKE_YD_REFUSE")
        self.delta_down = ENV.get("FAKE_YD_DELTA_DOWN") == "1"
        self.stop_at_first = ENV.get("FAKE_YD_STOP_AT_FIRST") == "1"
        self.state = "index"
        self.error_path = ""
        self.failed = []
        self.next_retry = 0.0
        self.stop = False
        first = not self.p.server.exists()
        if first:
            files = self.scan()
            self.server = dict(files)
            self.db = dict(files)
            self.broken = set(envset("FAKE_YD_BROKEN"))
        else:
            data = json.loads(self.p.server.read_text())
            self.server, self.db = data["server"], data["db"]
            self.broken = set(data["broken"])
        self.save()

    # ------------------------------------------------------------- plumbing
    def save(self):
        tmp = self.p.server.with_suffix(".tmp")
        tmp.write_text(json.dumps({"server": self.server, "db": self.db, "broken": sorted(self.broken)}))
        tmp.replace(self.p.server)

    def core(self, text):
        t = time.time()
        tm = time.localtime(t)
        stamp = f"{tm.tm_year % 10}{tm.tm_mon:02d}{tm.tm_mday:02d}-{tm.tm_hour:02d}{tm.tm_min:02d}{tm.tm_sec:02d}"
        with open(self.p.core, "a") as fh:
            fh.write(f"{stamp}.{int(t * 1000) % 1000:03d} {text}\n")

    def cli(self, text):
        tm = time.localtime()
        stamp = (f"{tm.tm_year}-{MONTHS[tm.tm_mon - 1]}-{tm.tm_mday:02d} "
                 f"{tm.tm_hour:02d}:{tm.tm_min:02d}:{tm.tm_sec:02d}")
        with open(self.p.cli, "a") as fh:
            fh.write(f"[{os.getpid()}] {stamp} - {text}\n")

    def set_state(self, state, path=""):
        if state != self.state or path != self.error_path:
            if state != self.state:
                self.cli(f"Core set status: {state}")
            self.state, self.error_path = state, path
            tmp = self.p.state.with_suffix(".tmp")
            tmp.write_text(json.dumps({"state": state, "path": path}))
            tmp.replace(self.p.state)

    def scan(self):
        out = {}
        for root, dirs, files in os.walk(self.p.base):
            dirs[:] = [d for d in dirs if d != ".sync"]
            for name in files:
                full = Path(root) / name
                try:
                    out[str(full.relative_to(self.p.base))] = hashlib.md5(full.read_bytes()).hexdigest()
                except OSError:
                    pass
        return out

    # ------------------------------------------------------------- one pass
    def upload(self, p, md5):
        """Returns True when the server accepted the file."""
        if p in self.db:                                    # known file: send a delta
            delta = True
            ok = p not in self.broken and p not in self.refuse and not self.delta_down
        else:                                               # new file: send all of it
            delta = False
            ok = p not in self.refuse
        tries = 1 if ok else 3
        for _ in range(tries):
            if delta:
                self.core(f'PUT "{p}" looking for a delta from {self.db[p][:8]} to {md5[:8]}')
                self.core(f'PUT "{p}" delta')
            time.sleep(0.05)
            self.core(f'PUT "{p}" {("200" if delta else "201") if ok else "500"}')
        if ok:
            self.server[p] = self.db[p] = md5
            self.broken.discard(p)
            return True
        self.core(f'PROP "{p}" lh={md5[:8]},rh={self.db.get(p, "0" * 8)[:8]},e=6')
        self.core(f'Core ERROR  ("Server failure") at "{p}"')
        return False

    def one_pass(self, retrying):
        files = self.scan()
        self.seen = dict(files)          # what this pass knows about; later changes start another pass
        if retrying:
            for p in self.failed:
                self.core(f'REDUCE "{p}" retry failed item')
        else:
            self.set_state("index", self.error_path)
            time.sleep(0.15)
        self.set_state("busy", self.error_path)

        gone = [p for p in self.db if p not in files and p in self.server]
        fresh = {p: h for p, h in files.items() if p not in self.server}
        for p in gone:
            target = next((q for q, h in fresh.items() if h == self.server.get(p)), None)
            if target:                                      # a local rename: move on the server
                if self.log_ops:
                    self.core(f'MOVE "{p}" "{target}" 201')
                self.server[target] = self.db[target] = self.server.pop(p)
                self.broken.discard(target)
                if p in self.broken:
                    self.broken.discard(p)
                    self.broken.add(target)
                self.db.pop(p, None)
                fresh.pop(target)
            else:
                if self.log_ops:
                    self.core(f'DELETE "{p}" 204')
                self.server.pop(p, None)
                if not self.remember:
                    self.db.pop(p, None)
                    self.broken.discard(p)
        self.failed = [p for p in self.failed if p in files]

        todo = [p for p in sorted(files) if self.db.get(p) != files[p] or p not in self.server]
        todo.sort(key=lambda p: p in self.failed)           # files that failed before go last
        failed_now = ""
        for p in todo:
            if self.upload(p, files[p]):
                if p in self.failed:
                    self.failed.remove(p)
            else:
                if p not in self.failed:
                    self.failed.append(p)
                failed_now = p
                if self.stop_at_first:
                    break
        self.save()
        if self.failed:
            self.next_retry = time.time() + self.retry
            self.set_state("error", failed_now or self.failed[0])
        else:
            self.set_state("idle")

    def serve(self):
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stop", True))
        self.p.pid.write_text(str(os.getpid()))
        self.cli("Start log")
        self.cli("Core set status: index")
        self.state = "index"
        time.sleep(envf("FAKE_YD_INDEX", 0.4))
        self.one_pass(retrying=False)
        changed_at = 0.0
        while not self.stop:
            time.sleep(0.1)
            now = time.time()
            kicked = self.p.kick.exists()
            if kicked:
                self.p.kick.unlink()
            if not self.deaf:
                cur = self.scan()
                if cur != self.seen:
                    self.seen = cur
                    changed_at = now
            due = changed_at and now - changed_at >= self.lag
            retry = self.state == "error" and now >= self.next_retry
            if kicked or due or retry:
                changed_at = 0.0
                self.one_pass(retrying=bool(retry and not due and not kicked))
        self.cli("Daemon stop by client")
        self.cli("Core set status: paused")
        self.cli("Stop log")
        try:
            self.p.pid.unlink()
        except OSError:
            pass


# ------------------------------------------------------------------- commands
def cmd_start(opts):
    no_daemon = bool(opts.get("no-daemon"))
    base = resolve_dir(opts, explicit_only=no_daemon)
    if not base:
        print("Error: option 'dir' is missing")
        return 1
    paths = Paths(base)
    Path(base).mkdir(parents=True, exist_ok=True)
    if alive(paths):
        print("Daemon is already running")
        return 0
    if no_daemon:
        Daemon(base).serve()
        return 0
    paths.sync.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([sys.executable, __file__, "_serve", base], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    for _ in range(50):
        if alive(paths):
            break
        time.sleep(0.05)
    print("Starting daemon process...Done")
    return 0


def cmd_stop(opts):
    paths = Paths(resolve_dir(opts) or ".")
    pid = alive(paths)
    if not pid:
        print("Error: daemon not started")
        return 1
    os.kill(pid, signal.SIGTERM)
    for _ in range(60):
        if not alive(paths):
            break
        time.sleep(0.05)
    print("Daemon stopped.")
    return 0


def cmd_status(opts):
    base = resolve_dir(opts)
    paths = Paths(base or ".")
    if not base or not alive(paths):
        print("Error: daemon not started")
        return 1
    try:
        st = json.loads(paths.state.read_text())
    except (OSError, ValueError):
        st = {"state": "index", "path": ""}
    lines = [f"Synchronization core status: {st['state']}"]
    if st["state"] == "error":
        lines += ["Error: server failure", f"Path: '{st['path']}'"]
    if st["state"] == "busy":
        lines.append("Sync progress: 12.5 MB/ 50 MB (25 %)")
    lines += [f"Path to Yandex.Disk directory: '{base}'", "\tTotal: 1 TB", "\tUsed: 412.38 GB",
              "\tAvailable: 611.62 GB", "\tMax file size: 50 GB", "\tTrash size: 1.2 GB", "",
              "Last synchronized items:", "\tfile: 'Projects/dictz/README.md'",
              "\tfile: 'Photos/2026/IMG_2041.jpg'", "\tdirectory: 'GitHub_Handoff_Files/kontainy'",
              "\tfile: 'Documents/invoice-november.pdf'"]
    print("\n".join(lines))
    return 0


def main(argv):
    if not argv:
        print("usage: yandex-disk command")
        return 1
    cmd, args = argv[0], argv[1:]
    if cmd == "_serve":
        Daemon(args[0]).serve()
        return 0
    opts, rest = parse_args(args)
    if cmd in ("--version", "-v"):
        print("Yandex.Disk 0.1.6.1081")
        return 0
    if cmd in ("--help", "-h"):
        print("Yandex.Disk 0.1.6.1081\nUsage:\n yandex-disk start [OPTION]\n yandex-disk stop [OPTION]")
        return 0
    if cmd == "start":
        return cmd_start(opts)
    if cmd == "stop":
        return cmd_stop(opts)
    if cmd == "status":
        return cmd_status(opts)
    if cmd == "sync":
        base = resolve_dir(opts)
        if not base or not alive(Paths(base)):
            print("Error: daemon not started")
            return 1
        Paths(base).kick.write_text("1")
        return 0
    if cmd == "publish":
        print(f"Public link to {rest[-1] if rest else ''}: https://disk.yandex.com/d/FakeLink123")
        return 0
    if cmd == "unpublish":
        print("Publication of the file has been removed")
        return 0
    if cmd == "token":
        print("Go to https://ya.ru/device and enter the code ABCD-1234")
        Path(rest[-1]).write_text("token")
        return 0
    print(f"unknown command {cmd}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
