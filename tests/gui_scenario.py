"""Runs the real app offscreen against the background fake daemon and prints a JSON report.

Started by test_gui.py in a process of its own, with HOME and the XDG folders pointing
into a temporary folder, so it never touches the settings of the person running the tests.
"""
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

root = Path(sys.argv[1])
disk = root / "disk"
names = ["Handoff/isnady/isnady_Handoff.md", "Handoff/isnady/isnady_TODO.md", "Handoff/dictz/dictz_Handoff.md"]
for n in names:
    (disk / n).parent.mkdir(parents=True, exist_ok=True)
    (disk / n).write_text("v1\n")
fake = Path(__file__).with_name("fake_yandex_disk.py")
exe = root / "yandex-disk"
exe.write_text(f"#!/bin/sh\nexec {sys.executable} {fake} \"$@\"\n")
exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
os.environ.update(YANDEXDISK_BINARY=str(exe), FAKE_YD_DIR=str(disk), FAKE_YD_BROKEN=",".join(names),
                  FAKE_YD_RETRY="5", QT_QPA_PLATFORM="offscreen")
subprocess.run([str(exe), "start"], check=True, stdout=subprocess.DEVNULL)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from yandexdisk import filemanager, heal, theme  # noqa: E402
from yandexdisk.app import Context  # noqa: E402
from yandexdisk.ui.window import PAGE_KEYS  # noqa: E402

theme.apply_font(app)
if os.environ.get("UILANG"):
    from yandexdisk import i18n
    i18n.install(os.environ["UILANG"], app)
ctx = Context(app)
ctx.settings.data.update(start_daemon_on_launch=False, poll_interval=1, check_updates=False)
report = {"auto_default": bool(ctx.settings["auto_repair"]), "notes": [], "pages": 0, "runs": [], "errors": []}
ctx.notify = lambda title, msg, kind="info", force=False: report["notes"].append(msg)
ctx.start(hidden=False, page="overview")
ctx.healer.finished.connect(lambda r: report["runs"].append({k: r[k] for k in ("fixed", "still", "auto")}))
t0 = time.time()


def fail(msg):
    report["errors"].append(msg)
    finish()


def finish():
    ctx.healer.shutdown()
    subprocess.run([str(exe), "stop"], stdout=subprocess.DEVNULL)
    report["files"] = {n: (disk / n).read_text() for n in names if (disk / n).exists()}
    report["temp_names"] = [str(p.relative_to(disk)) for p in disk.rglob("*reupload*")]
    report["out_of_place"] = sum(len(i) for _, i in heal.pending())
    report["seconds"] = round(time.time() - t0, 1)
    print("REPORT " + json.dumps(report))
    app.quit()


def pages():
    for key in PAGE_KEYS:
        ctx.window.show_page(key)
        app.processEvents()
        report["pages"] += 1
    ctx.window.show_page("stuck")
    for n in names:                                   # every file gets an edit: all three stick
        with open(disk / n, "a") as fh:
            fh.write("v2\n")
    wait_repaired()


def wait_repaired():
    fixed = sum(len(r["fixed"]) for r in report["runs"])
    if fixed >= len(names) and not ctx.stuck and ctx.daemon.status.state == "idle" and not ctx.healer.running:
        return link()
    if time.time() - t0 > 60:
        return fail(f"not repaired in time: stuck={[s.path for s in ctx.stuck]} state={ctx.daemon.status.state}")
    QTimer.singleShot(300, wait_repaired)


def link():
    ctx.handle_message(filemanager.encode("link", [str(disk / names[0])]))
    QTimer.singleShot(1500, kill)


def kill():
    report["published"] = [i["url"] for i in ctx.published.items]
    pid = int((disk / ".sync" / "fake.pid").read_text())
    os.kill(pid, signal.SIGKILL)                      # the daemon dies; nobody asked it to stop
    report["killed_at"] = round(time.time() - t0, 1)
    wait_guardian(time.time())


def wait_guardian(since):
    try:
        pid = int((disk / ".sync" / "fake.pid").read_text())
        os.kill(pid, 0)
        alive = ctx.daemon.status.running
    except (OSError, ValueError):
        alive = False
    if alive and time.time() - since > 2:
        report["guardian_restarted"] = True
        return finish()
    if time.time() - since > 25:
        report["guardian_restarted"] = False
        return finish()
    QTimer.singleShot(300, lambda: wait_guardian(since))


QTimer.singleShot(2500, pages)
QTimer.singleShot(110000, lambda: fail("timeout"))
app.exec()
