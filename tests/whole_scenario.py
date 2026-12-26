"""The engine takes the place of Yandex's daemon in its own folder, and gives it back."""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

root, shots = Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else ""
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine" / "tests"))
from fake_api import Fake  # noqa: E402

fake = Fake()
disk = root / "Yandex.Disk"
for n in ("same.md", "Projects/a.md"):
    fake.put("/" + n, "equal")
    (disk / n).parent.mkdir(parents=True, exist_ok=True)
    (disk / n).write_text("equal")
fake.put("/Books/novel.txt", "x" * 5000)
fake.put("/Projects/Raw/big.bin", "y" * 9000)
fake.put("/from-web.md", "new on the web")
conf = Path.home() / ".config" / "yandex-disk"
conf.mkdir(parents=True)
(conf / "config.cfg").write_text(f'auth="{conf}/passwd"\ndir="{disk}"\nexclude-dirs="Books"\nproxy="no"\n')
(conf / "passwd").write_text("token")
exe = root / "yandex-disk"
exe.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).with_name('fake_yandex_disk.py')} \"$@\"\n")
exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
os.environ.update(YANDEXDISK_ENGINE_API=fake.url, YANDEXDISK_ENGINE_OAUTH=fake.url, YANDEXDISK_ENGINE_TOKEN="good",
                  YANDEXDISK_BINARY=str(exe), FAKE_YD_DIR=str(disk), QT_QPA_PLATFORM="offscreen")
subprocess.run([str(exe), "start"], check=True, stdout=subprocess.DEVNULL)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

app = QApplication([])
from yandexdisk import engine_link, i18n, settings, theme, ydconfig  # noqa: E402
from yandexdisk.app import Context  # noqa: E402
from yandexdisk.ui.folders import FolderTree, PreviewDialog  # noqa: E402

theme.apply_font(app)
s = settings.Settings()
s.data.update(start_daemon_on_launch=False, check_updates=False, poll_interval=1, language=os.environ.get("UILANG", "en"))
s.save()
i18n.install(s["language"])
ctx = Context(app)
asked = []
QMessageBox.question = lambda *a, **k: (asked.append(a[1]), QMessageBox.Yes)[1]
ctx.notify = lambda *a, **k: None
ctx.start(hidden=False, page="engine")
ctx.window.resize(1180, 980)
page = ctx.window.pages["engine"]
report = {"steps": [], "asked": asked}
t0 = time.time()


def shot(name, w=None):
    if shots:
        (w or ctx.window).grab().save(f"{shots}/{name}.png")


def until(what, then, name):
    if what():
        report["steps"].append(name)
        QTimer.singleShot(700, then)
    elif time.time() - t0 > 100:
        report["stuck_at"] = [name, page.setup_text.text(), page.me.note.text(), ctx.daemon.status.state]
        end()
    else:
        QTimer.singleShot(150, lambda: until(what, then, name))


def begin():
    until(lambda: ctx.daemon.status.state == "idle", setup, "daemon runs")


def setup():
    page.b_whole.click()
    page.b_setup.click()
    until(lambda: engine_link.mod("store").Config.load().remote == "/", preview, "taken over")


def preview():
    report["excluded"] = engine_link.mod("store").Config.load().exclude
    report["daemon_state"] = ctx.settings["daemon_off"] != {}
    PreviewDialog.exec = lambda dlg: (shot("whole_preview", dlg), report.update(preview=True))
    page.b_preview.click()
    until(lambda: report.get("preview"), start, "preview")


def start():
    assert "/Books/novel.txt" in fake.tree and not (disk / "from-web.md").exists()
    page.b_start.click()
    until(lambda: (disk / "from-web.md").exists() and (disk / "Projects/Raw/big.bin").exists()
          and ctx.daemon.by_engine and ctx.daemon.status.state == "idle", tree, "synced")


def tree():
    shot("whole_engine")
    report["path"] = ctx.daemon.status.path == str(disk)
    global dlg
    dlg = FolderTree(ctx, "/", engine_link.mod("store").Config.load().exclude, ctx.window)
    dlg.show()
    until(lambda: "Projects" in dlg.items, expand, "tree")


def expand():
    from PySide6.QtCore import Qt
    dlg.items["Projects"].setExpanded(True)
    until(lambda: "Projects/Raw" in dlg.items, lambda: (
        dlg.items["Projects/Raw"].setCheckState(0, Qt.Unchecked), dlg.tree.setCurrentItem(dlg.items["Projects/Raw"]),
        dlg._measure(), measured()), "expanded")


def measured():
    until(lambda: "8.8 KB" in dlg.items["Projects/Raw"].text(1), exclude, "measured")


def exclude():
    shot("whole_tree", dlg)
    report["left"] = sorted(dlg.excluded)
    dlg.accept()
    ctx.set_engine_excludes(sorted(dlg.excluded))
    report["daemon_list"] = ydconfig.load(conf / "config.cfg").exclude_dirs
    (disk / "Projects/Raw/new.bin").write_text("stays here")
    (disk / "note.md").write_text("goes up")
    until(lambda: "/note.md" in fake.tree and ctx.daemon.status.state == "idle", storage, "excluded")


def storage():
    report["raw_kept"] = "/Projects/Raw/new.bin" not in fake.tree and "/Projects/Raw/big.bin" in fake.tree
    ctx.show_page("storage")
    st = ctx.window.pages["storage"]
    st._tab_buttons[3].click()
    st._measure()
    until(lambda: not st._measuring and len(st._away) == 2, overview, "sizes")


def overview():
    shot("whole_storage")
    fake.trash.append("/x")
    ctx.window.pages["storage"]._empty_trash()
    until(lambda: fake.trash == [], back, "trash")


def back():
    ctx.show_page("overview")
    app.processEvents()
    shot("whole_overview")
    report["banner"] = ctx.window.pages["overview"].banner.isVisible()
    err = ctx.turn_daemon_on()
    report["back_err"] = err
    until(lambda: not ctx.daemon.by_engine and ctx.daemon.status.state in ("idle", "busy", "index")
          and not engine_link.mod("store").running(), end, "given back")


def end():
    engine_link.mod("store").send("stop")
    subprocess.run([str(exe), "stop"], stdout=subprocess.DEVNULL)
    print("REPORT " + json.dumps(report))
    app.quit()


QTimer.singleShot(1500, begin)
app.exec()
