"""Search palette (Ctrl+K): find any command or setting by typing a few letters."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (QAbstractButton, QCheckBox, QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QRadioButton, QScrollArea, QVBoxLayout)

from .. import icons
from ..i18n import t


class Palette(QDialog):
    def __init__(self, window):
        super().__init__(window, Qt.Dialog | Qt.FramelessWindowHint)
        self.win = window
        self.ctx = window.ctx
        self.setObjectName("Palette")
        self.setModal(True)
        self.resize(620, 440)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Type to find a command or a setting — for example: service, shortcut, log")
        self.edit.addAction(icons.icon("search", self.ctx.colors["muted"]), QLineEdit.LeadingPosition)
        self.edit.textChanged.connect(self._filter)
        self.edit.installEventFilter(self)
        lay.addWidget(self.edit)
        self.list = QListWidget()
        self.list.setIconSize(QSize(18, 18))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemActivated.connect(self._run)
        lay.addWidget(self.list, 1)
        hint = QLabel("Enter runs it, the arrow keys move, Esc closes")
        hint.setObjectName("Faint")
        lay.addWidget(hint)
        c = self.ctx.colors
        self.setStyleSheet(f"#Palette {{ background: {c['surface']}; border: 1px solid {c['line']}; border-radius: 10px; }}"
                           f"#Palette QListWidget {{ border: none; background: transparent; }}"
                           f"#Palette QListWidget::item {{ padding: 7px 8px; border-radius: 6px; }}"
                           f"#Palette QListWidget::item:disabled {{ color: {c['faint']}; }}")
        self.items = self._collect()
        self._filter("")

    # --------------------------------------------------------------- index
    def _collect(self) -> list[dict]:
        out = []
        for cmd in self.win.hub.entries():
            label = f"{t(cmd.submenu)} › {t(cmd.text)}" if cmd.submenu else t(cmd.text)
            state = ""
            if cmd.checkable and cmd.action is not None:
                state = "on" if cmd.action.isChecked() else "off"
            out.append({"text": label, "where": t(cmd.menu), "keys": cmd.shortcut, "icon": cmd.icon or "general",
                        "hay": f"{label} {cmd.text} {cmd.menu} {cmd.keywords}".lower(), "state": state,
                        "enabled": cmd.action.isEnabled() if cmd.action else True,
                        "run": cmd.action.trigger if cmd.action else cmd.run})
        seen = {o["text"].lower() for o in out}
        for key, page in self.win.pages.items():
            for w in page.findChildren(QAbstractButton) + page.findChildren(QLabel):
                if isinstance(w, QLabel) and w.objectName() != "SectionTitle":
                    continue
                if isinstance(w, QPushButton) and w.objectName() == "Flat":
                    continue
                text = (w.text() or "").replace("&", "").strip()
                if not text or len(text) < 3 or text.lower() in seen:
                    continue
                seen.add(text.lower())
                kind = "setting" if isinstance(w, (QCheckBox, QRadioButton)) else (
                    "section" if isinstance(w, QLabel) else "button")
                state = ""
                if isinstance(w, (QCheckBox, QRadioButton)):
                    state = "on" if w.isChecked() else "off"
                out.append({"text": text, "where": t(page.title), "keys": "", "icon": page.icon_name,
                            "hay": f"{text} {page.title} {t(page.title)} {kind}".lower(), "state": state, "enabled": True,
                            "run": (lambda k=key, wid=w: self._goto(k, wid))})
        return out

    def _filter(self, text: str):
        words = text.lower().split()
        self.list.clear()
        hits = []
        for it in self.items:
            if all(wd in it["hay"] for wd in words):
                score = 0 if not words or it["text"].lower().startswith(words[0]) else 1
                hits.append((score, it))
        hits.sort(key=lambda h: h[0])
        for _score, it in hits[:80]:
            right = "   ".join(x for x in (it["state"], it["keys"]) if x)
            li = QListWidgetItem(icons.icon(it["icon"], self.ctx.colors["muted"], 18),
                                 f"{it['text']}      {it['where']}" + (f"      {right}" if right else ""))
            li.setData(Qt.UserRole, it)
            if not it["enabled"]:
                li.setFlags(li.flags() & ~Qt.ItemIsEnabled)
            self.list.addItem(li)
        for i in range(self.list.count()):
            if self.list.item(i).flags() & Qt.ItemIsEnabled:
                self.list.setCurrentRow(i)
                break

    # -------------------------------------------------------------- actions
    def eventFilter(self, obj, ev):
        from PySide6.QtCore import QEvent
        if obj is self.edit and ev.type() == QEvent.KeyPress:
            k = ev.key()
            if k in (Qt.Key_Down, Qt.Key_Up, Qt.Key_PageDown, Qt.Key_PageUp):
                self.list.keyPressEvent(ev)
                return True
            if k in (Qt.Key_Return, Qt.Key_Enter):
                cur = self.list.currentItem()
                if cur:
                    self._run(cur)
                return True
        return super().eventFilter(obj, ev)

    def _run(self, item: QListWidgetItem):
        if not item.flags() & Qt.ItemIsEnabled:
            return
        it = item.data(Qt.UserRole)
        self.accept()
        QTimer.singleShot(0, it["run"])

    def _goto(self, page_key: str, widget):
        self.ctx.show_page(page_key)
        page = self.win.pages[page_key]
        area = page.findChild(QScrollArea)
        if area:
            area.ensureWidgetVisible(widget, 40, 80)
        widget.setFocus(Qt.ShortcutFocusReason)
        accent = self.ctx.colors["accent"]
        old = widget.styleSheet()
        widget.setStyleSheet(old + f"; background: {self.ctx.colors['sel']}; border-radius: 4px;")
        QTimer.singleShot(1400, lambda: widget.setStyleSheet(old))

    def showEvent(self, e):
        super().showEvent(e)
        g = self.win.geometry()
        self.move(g.x() + (g.width() - self.width()) // 2, g.y() + int(g.height() * 0.14))
        self.edit.setFocus()
