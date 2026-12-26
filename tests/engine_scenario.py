"""The Sync engine page, offscreen, with the real engine and a pretend Yandex Disk."""
import json
import os
import sys
import time
from pathlib import Path

root, shots = Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else ""
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine" / "tests"))
from fake_api import Fake  # noqa: E402

fake = Fake()
fake.put("/work/from-web.md", "written on the web")
os.environ.update(YANDEXDISK_ENGINE_API=fake.url, YANDEXDISK_ENGINE_OAUTH=fake.url, YANDEXDISK_ENGINE_TOKEN="good",
                  YANDEXDISK_BINARY=str(root / "no-such-daemon"), QT_QPA_PLATFORM="offscreen")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from yandexdisk import engine_link, theme  # noqa: E402
from yandexdisk.app import Context  # noqa: E402
from yandexdisk.ui.pages.engine import EnginePage  # noqa: E402

theme.apply_font(app)
if os.environ.get("UILANG"):
    from yandexdisk import i18n
    i18n.install(os.environ["UILANG"], app)
ctx = Context(app)
ctx.settings.data.update(start_daemon_on_launch=False, check_updates=False)
ctx.notify = lambda *a, **k: None
ctx.start(hidden=False, page="engine")
ctx.window.resize(1180, 900)
page = ctx.window.findChild(EnginePage)
report = {"steps": []}
local = root / "folder"
t0 = time.time()


def shot(name):
    if shots:
        ctx.window.grab().save(f"{shots}/{name}.png")


def until(what, then, name):
    if what():
        report["steps"].append(name)
        QTimer.singleShot(1200, then)
    elif time.time() - t0 > 90:
        report["stuck_at"] = name
        end()
    else:
        QTimer.singleShot(150, lambda: until(what, then, name))


def setup():
    shot("engine_1_setup")
    page.e_local.setText(str(local))
    page.e_remote.setText("/work")
    page.b_setup.click()
    until(lambda: "belong together" in page.setup_text.text(), start, "setup")


def start():
    page.b_start.click()
    until(lambda: (local / "from-web.md").exists() and page.state.text() == "Up to date", write, "download")


def write():
    for i in range(14):
        (local / f"note {i}.md").write_text(str(i))
    until(lambda: len(fake.files("/work")) == 15 and page.state.text() == "Up to date", remove, "upload")


def remove():
    shot("engine_2_synced")
    for i in range(13):
        (local / f"note {i}.md").unlink()
    until(lambda: page.held.isVisible(), keep, "held")


def keep():
    shot("engine_3_held")
    page._bring_back()
    until(lambda: len(list(local.glob("*.md"))) == 15, stop, "kept")


def stop():
    page.b_stop.click()
    until(lambda: page.state.text() == "Stopped" and page.b_start.isVisible(), end, "stopped")


def end():
    engine_link.mod("store").send("stop")
    report["remote"] = len(fake.files("/work"))
    print("REPORT " + json.dumps(report))
    app.quit()


QTimer.singleShot(1500, setup)
app.exec()
