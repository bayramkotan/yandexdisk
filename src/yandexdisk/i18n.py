"""Interface languages. The program is written in English; locale/<code>.json maps each English text to
another language. Texts with changing parts are kept as templates, {0} {1} … stand for those parts:

    "Put back {0} file{1}.": "{0} dosya yerine kondu."

Texts are translated at the moment they reach a widget, so nothing else in the program knows about
languages: logs, reports, the command line and comparisons stay in English. A text without a translation
is shown in English. A file in ~/.config/yandexdisk/locale/ adds a language or replaces one that ships."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).with_name("locale")

_exact: dict[str, str] = {}
_templates: list[tuple[str, re.Pattern, str]] = []       # longest fixed piece, pattern, translation
_tails: list[tuple[str, re.Pattern, str]] = []           # templates that continue a sentence: ", {0} of it …"
language = "en"


def _folders() -> list[Path]:
    from .profiles import root_config
    return [root_config() / "locale", HERE]


def available() -> dict[str, str]:
    """Code and name of every language, English first."""
    out = {"en": "English"}
    for d in reversed(_folders()):
        for p in sorted(d.glob("*.json")) if d.is_dir() else ():
            try:
                out[p.stem] = json.loads(p.read_text(encoding="utf-8")).get("@name", p.stem)
            except (OSError, ValueError, AttributeError):
                pass
    return out


def _load(code: str) -> dict[str, str]:
    for d in _folders():
        try:
            data = json.loads((d / f"{code}.json").read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            continue
    return {}


def set_language(code: str) -> None:
    global language
    data = {k: v for k, v in _load(code).items() if not k.startswith("@")} if code != "en" else {}
    _exact.clear()
    _templates.clear()
    _tails.clear()
    language = code if data else "en"
    for src, dst in data.items():
        if not re.search(r"\{\d+\}", src):
            _exact[src] = dst
        pieces = re.split(r"\{\d+\}", src)
        entry = (max(pieces, key=len), re.compile("(.*?)".join(map(re.escape, pieces)), re.S), dst)
        if len(pieces) > 1:
            _templates.append(entry)
        if src[:1] in " ,.\n;" and len(max(pieces, key=len)) > 4:
            _tails.append(entry)
    for group in (_templates, _tails):
        group.sort(key=lambda e: -sum(len(x) for x in e[1].pattern.split("(.*?)")))
    t.cache_clear()


def _lower(text: str) -> str:
    first = {"İ": "i", "I": "ı"}.get(text[0], text[0].lower()) if language == "tr" else text[0].lower()
    return first + text[1:]


def _fill(dst: str, parts: tuple) -> str:
    return re.sub(r"\{(\d+)\}", lambda m: t(parts[int(m[1])]) if int(m[1]) < len(parts) else "", dst)


@lru_cache(maxsize=4000)
def t(text: str) -> str:
    if not text or not _exact:
        return text
    got = _exact.get(text)
    if got is not None:
        return got
    if len(text) < 3 or not any(c.isalpha() for c in text):
        return text
    if text != text.strip():                      # keep the spaces around a known text
        core = text.strip()
        done = t(core)
        if done != core:
            return text.replace(core, done, 1)
    for piece, pattern, dst in _tails:            # a sentence that something was added to
        i = text.find(piece)
        if i > 0:
            first = pattern.pattern[1] if pattern.pattern[0] == "\\" else pattern.pattern[0]
            for start in {i, text.rfind(first, 0, i + 1)}:
                if start > 0 and (m := pattern.fullmatch(text, start)):
                    return t(text[:start]) + _fill(dst, m.groups())
    for piece, pattern, dst in _templates:
        if piece in text and (m := pattern.fullmatch(text)):
            return _fill(dst, m.groups())
    if text[-1] in ".:" and (done := t(text[:-1])) != text[:-1]:
        return done + text[-1]
    other = _exact.get(text[0].upper() + text[1:])  # "Yandex Disk: up to date"
    if other is not None:
        return _lower(other)
    for cut, joint in ((r"\n", "\n"), (r"(?<=[.!?…]) (?=\S)", " "), (r"(?<=[;:,]) (?=\S)", " ")):
        parts = re.split(cut, text)
        if len(parts) > 1:
            done = [t(p) for p in parts]
            if done != parts:
                return joint.join(done)
    return text


# ------------------------------------------------------------------ widgets
def _wrap(cls, name: str, only: tuple | None = None, lists: bool = False) -> None:
    """Translate the texts among the arguments of cls.name."""
    real = getattr(cls, name)

    def call(self, *args, **kw):
        args = [t(a) if isinstance(a, str) and (only is None or i in only)
                else [t(x) if isinstance(x, str) else x for x in a] if lists and isinstance(a, (list, tuple)) else a
                for i, a in enumerate(args)]
        return real(self, *args, **kw)
    setattr(cls, name, call)


def _wrap_static(cls, name: str, positions: tuple) -> None:
    real = getattr(cls, name)

    def call(*args, **kw):
        return real(*[t(a) if i in positions and isinstance(a, str) else a for i, a in enumerate(args)], **kw)
    setattr(cls, name, staticmethod(call))


_patched = False


def _patch() -> None:
    global _patched
    if _patched:
        return
    _patched = True
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QComboBox, QFileDialog, QFormLayout, QInputDialog,
                                   QLabel, QLineEdit, QMenu, QMenuBar, QMessageBox, QPlainTextEdit, QPushButton,
                                   QRadioButton, QTableWidget, QTreeWidget, QWidget)
    for cls in (QLabel, QPushButton, QCheckBox, QRadioButton, QAction):
        _wrap(cls, "__init__")
        _wrap(cls, "setText")
    _wrap(QAbstractButton, "setText")
    _wrap(QWidget, "setToolTip")
    _wrap(QAction, "setToolTip")
    _wrap(QWidget, "setWindowTitle")
    for cls in (QLineEdit, QPlainTextEdit):
        _wrap(cls, "setPlaceholderText")
    for cls in (QMenu, QMenuBar):
        _wrap(cls, "addMenu")
        _wrap(cls, "addAction")
    _wrap(QMessageBox, "setText")
    _wrap(QComboBox, "addItem", only=(0,))
    _wrap(QFormLayout, "addRow")
    _wrap(QTableWidget, "setHorizontalHeaderLabels", lists=True)
    _wrap(QTreeWidget, "setHeaderLabels", lists=True)
    for name in ("question", "information", "warning", "critical"):
        _wrap_static(QMessageBox, name, (1, 2))
    _wrap_static(QFileDialog, "getOpenFileName", (1, 3))
    _wrap_static(QFileDialog, "getSaveFileName", (1, 3))
    _wrap_static(QFileDialog, "getExistingDirectory", (1,))
    _wrap_static(QInputDialog, "getText", (1, 2))


def install(choice: str = "system", app=None) -> str:
    """Set the language before the first window is made. Returns the code in use."""
    from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
    code = choice
    if choice in ("", "system"):
        code = QLocale.system().name().split("_")[0]
    if code != "en" and code in available():
        set_language(code)
    else:
        set_language("en")
    if language != "en":
        _patch()
        if app is not None:                       # the buttons that Qt itself makes: Yes, No, Cancel
            tr = QTranslator(app)
            if tr.load(f"qtbase_{language}", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
                app.installTranslator(tr)
    return language
