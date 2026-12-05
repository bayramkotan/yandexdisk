#!/usr/bin/env python3
"""Stand-in for the yandex-disk binary, used by tests and CI.

State lives in FAKE_YD_STATE; the sync folder is FAKE_YD_DIR. In the "stuck"
state Docs/a.md is refused (HTTP 500) like the real server did, and it stays
refused when it comes back under the same name, because the daemon's database
still remembers its old version. Any new name uploads fine.
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("FAKE_YD_STATE", "/tmp/fake_yd_state"))
DIR = os.environ.get("FAKE_YD_DIR", "/home/user/Yandex.Disk")
DB = STATE.with_suffix(".db.json")
BAD = "Docs/a.md"


def state() -> str:
    return STATE.read_text().strip() if STATE.exists() else "stopped"


def log(line: str):
    p = Path(DIR) / ".sync" / "core.log"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as fh:
        fh.write(time.strftime("6%m%d-%H%M%S.000 ") + line + "\n")


def files() -> dict:
    out = {}
    base = Path(DIR)
    for f in base.rglob("*"):
        if f.is_file() and ".sync" not in f.parts:
            out[str(f.relative_to(base))] = hashlib.md5(f.read_bytes()).hexdigest()
    return out


def scan() -> bool:
    """Compare the folder with what the fake server has. Returns True if BAD is refused."""
    db = json.loads(DB.read_text()) if DB.exists() else {"server": {}, "remember": [BAD]}
    if not DB.exists():
        db["server"] = files()
    now = files()
    server = db["server"]
    refused = False
    for p in list(server):
        if p not in now:
            moved_to = next((q for q, h in now.items() if h == server[p] and q not in server), None)
            if moved_to:
                log(f'MOVE "{p}" "{moved_to}" 201')
                server[moved_to] = server.pop(p)
            else:
                log(f'DELETE "{p}" 204')
                server.pop(p)
    for p, h in now.items():
        if p not in server or server[p] != h:
            if p in db["remember"] and state() in ("stuck", "error"):
                log(f'PUT "{p}" looking for a delta')
                log(f'PUT "{p}" 500')
                log(f'Core ERROR  ("Server failure") at "{p}"')
                refused = True
            else:
                log(f'PUT "{p}" 201')
                server[p] = h
    DB.write_text(json.dumps(db))
    return refused


def main(argv):
    if not argv:
        print("usage: yandex-disk command")
        return 1
    cmd = argv[0]
    if cmd in ("--version", "-v"):
        print("Yandex.Disk 0.1.6.1080")
        return 0
    if cmd == "start":
        if state() != "stuck":
            STATE.write_text("busy")
        print("Starting daemon process...Done")
        return 0
    if cmd == "stop":
        if state() == "stopped":
            print("Error: daemon not started")
            return 1
        if state() != "stuck":
            STATE.write_text("stopped")
        print("Daemon stopped.")
        return 0
    if cmd == "sync":
        if state() in ("idle", "busy"):
            STATE.write_text("busy_once")
        return 0
    if cmd == "publish":
        print(f"Public link to {argv[-1]}: https://disk.yandex.com/d/FakeLink123")
        return 0
    if cmd == "unpublish":
        print("Publication of the file has been removed")
        return 0
    if cmd == "token":
        print("Go to https://ya.ru/device and enter the code ABCD-1234")
        Path(argv[-1]).write_text("token")
        return 0
    if cmd == "status":
        s = state()
        if s == "stopped":
            print("Error: daemon not started")
            return 1
        refused = scan() if os.environ.get("FAKE_YD_SCAN") else (s == "stuck" and (Path(DIR) / BAD).exists())
        if s == "stuck" and not refused and not (Path(DIR) / BAD).exists() and not os.environ.get("FAKE_YD_SCAN"):
            STATE.write_text("idle")
            s = "idle"
        if s == "stuck" and os.environ.get("FAKE_YD_SCAN") and not refused:
            s = "idle"
        if s == "busy_once":
            STATE.write_text("idle")
            s = "busy"
        lines = [f"Synchronization core status: {'error' if s == 'stuck' else s}"]
        if s == "stuck":
            lines += ["Error: server failure", f"Path: '{BAD}'"]
        if s == "busy":
            lines.append("Sync progress: 12.5 MB/ 50 MB (25 %)")
        lines += [
            f"Path to Yandex.Disk directory: '{DIR}'",
            "\tTotal: 1 TB",
            "\tUsed: 412.38 GB",
            "\tAvailable: 611.62 GB",
            "\tMax file size: 50 GB",
            "\tTrash size: 1.2 GB",
            "",
            "Last synchronized items:",
            "\tfile: 'Projects/dictz/README.md'",
            "\tfile: 'Photos/2026/IMG_2041.jpg'",
            "\tdirectory: 'GitHub_Handoff_Files/kontainy'",
            "\tfile: 'Documents/invoice-november.pdf'",
        ]
        if s == "error":
            lines.append("Error: access error")
        print("\n".join(lines))
        return 0
    print(f"unknown command {cmd}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
