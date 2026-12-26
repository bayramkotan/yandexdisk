"""Opens the app without a screen, walks through every page and leaves. For systems without Yandex's daemon."""
import os
import sys
import tempfile

base = tempfile.mkdtemp()
os.environ.update(QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=base, XDG_STATE_HOME=base, XDG_DATA_HOME=base, APPDATA=base,
                  LOCALAPPDATA=base, YANDEXDISK_BINARY="")
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from yandexdisk import i18n, theme  # noqa: E402
from yandexdisk.app import Context  # noqa: E402
from yandexdisk.ui.window import PAGE_KEYS  # noqa: E402

theme.apply_font(app)
i18n.install("en", app)
ctx = Context(app)
ctx.settings.data.update(check_updates=False)
ctx.start(hidden=False, page="overview")
seen = []


def walk():
    for key in PAGE_KEYS:
        ctx.show_page(key)
        app.processEvents()
        seen.append(key)
    QTimer.singleShot(1500, app.quit)


QTimer.singleShot(800, walk)
app.exec()
print("state", ctx.daemon.status.state, "pages", len(seen))
sys.exit(0 if len(seen) == len(PAGE_KEYS) else 1)
