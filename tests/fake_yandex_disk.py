#!/usr/bin/env python3
"""Stand-in for the yandex-disk binary, used by tests and CI.

State lives in the file named by FAKE_YD_STATE (default /tmp/fake_yd_state).
"""
import os
import sys
from pathlib import Path

STATE = Path(os.environ.get("FAKE_YD_STATE", "/tmp/fake_yd_state"))
DIR = os.environ.get("FAKE_YD_DIR", "/home/user/Yandex.Disk")


def state() -> str:
    return STATE.read_text().strip() if STATE.exists() else "stopped"


def main(argv):
    if not argv:
        print("usage: yandex-disk command")
        return 1
    cmd = argv[0]
    if cmd in ("--version", "-v"):
        print("Yandex.Disk 0.1.6.1080")
        return 0
    if cmd == "start":
        STATE.write_text("busy")
        print("Starting daemon process...Done")
        return 0
    if cmd == "stop":
        if state() == "stopped":
            print("Error: daemon not started")
            return 1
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
        stuck_file = Path(DIR) / "Docs" / "a.md"
        if s == "stuck" and not stuck_file.exists():
            STATE.write_text("idle")
            s = "idle"
        if s == "busy_once":
            STATE.write_text("idle")
            s = "busy"
        if s == "stopped":
            print("Error: daemon not started")
            return 1
        lines = [f"Synchronization core status: {'error' if s == 'stuck' else s}"]
        if s == "stuck":
            lines += ["Error: server failure", "Path: 'Docs/a.md'"]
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
