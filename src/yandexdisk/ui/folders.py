"""Choosing folders on Yandex Disk: a tree that is read as it is opened, straight from the server."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QDialog, QHeaderView, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout)

from .. import engine_link, icons
from ..status import format_size
from ..i18n import t
from .widgets import button, label, row

PATH, LOADED = Qt.UserRole, Qt.UserRole + 1


class _Bridge(QObject):
    listed = Signal(str, object)
    sized = Signal(str, object)


class FolderTree(QDialog):
    """A tick means the folder is synced. Paths are relative to `remote`, the synced folder."""

    def __init__(self, ctx, remote: str, excluded: list[str], parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.remote = remote.rstrip("/")
        self.excluded = set(excluded)
        self.items: dict[str, QTreeWidgetItem] = {}
        self._closed = False
        self.setWindowTitle("Folders to sync")
        self.resize(640, 620)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(10)
        lay.addWidget(label("Folders to sync", "PageTitle"))
        lay.addWidget(label("Take the tick away from what should not be synced. Nothing is deleted by that: a "
                            "folder that is on Yandex Disk stays there, and one that is here stays here.",
                            "PageLead", wrap=True))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Folder", "Size on Yandex Disk"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.header().setStretchLastSection(False)
        self.tree.setUniformRowHeights(True)
        self.tree.itemExpanded.connect(self._open)
        self.tree.itemChanged.connect(self._ticked)
        lay.addWidget(self.tree, 1)
        self.note = label("", "Muted", wrap=True)
        lay.addWidget(self.note)
        b_size = button("Measure this folder", "folder",
                        tip="Adds up everything inside it on Yandex Disk")
        b_size.clicked.connect(self._measure)
        b_no, b_ok = button("Cancel"), button("Use these folders", "check", "Primary")
        b_no.clicked.connect(self.reject)
        b_ok.clicked.connect(self.accept)
        lay.addLayout(row(b_size, None, b_no, b_ok, stretch_last=True))
        self.bridge = _Bridge()
        self.bridge.listed.connect(self._fill)
        self.bridge.sized.connect(self._sized)
        self._list("")

    def _client(self):
        return engine_link.mod("api").Client(stop=lambda: self._closed)

    def _list(self, rel: str):
        self.note.setText("Reading the folders from Yandex Disk…")

        def work():
            try:
                got = [i["name"] for i in self._client().folder(f"{self.remote}/{rel}".rstrip("/") or "/")
                       if i.get("type") == "dir"]
            except Exception as e:                # noqa: BLE001 - shown to the person
                got = e
            if not self._closed:
                self.bridge.listed.emit(rel, got)
        threading.Thread(target=work, daemon=True).start()

    def _fill(self, rel: str, names):
        self.note.setText("")
        if isinstance(names, Exception):
            self.note.setText(str(names))
            return
        self.tree.blockSignals(True)
        parent = self.items.get(rel)
        if parent is not None:
            parent.takeChildren()
        for name in sorted(names, key=str.casefold):
            path = f"{rel}/{name}" if rel else name
            it = QTreeWidgetItem([name, ""])
            it.setIcon(0, icons.icon("folder", "#8D95A3"))
            it.setData(0, PATH, path)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(0, Qt.Unchecked if path in self.excluded else Qt.Checked)
            it.addChild(QTreeWidgetItem(["…"]))     # makes it openable; replaced by the real content
            (parent.addChild if parent is not None else self.tree.addTopLevelItem)(it)
            self.items[path] = it
        if not names and rel:
            self.note.setText("There are no folders inside.")
        self.tree.blockSignals(False)
        self._mark()

    def _open(self, it):
        if not it.data(0, LOADED):
            it.setData(0, LOADED, True)
            self._list(it.data(0, PATH))

    def _ticked(self, it, column: int):
        path = it.data(0, PATH)
        if column or not path:
            return
        if it.checkState(0) == Qt.Checked:
            self.excluded.discard(path)
        else:                                     # leaving a folder out covers everything in it
            self.excluded = {p for p in self.excluded if not p.startswith(path + "/")} | {path}
        self._mark()

    def _mark(self):
        """Folders inside one that is left out follow it."""
        self.tree.blockSignals(True)
        for path, it in self.items.items():
            above = any(path.startswith(p + "/") for p in self.excluded)
            it.setDisabled(above)
            it.setCheckState(0, Qt.Unchecked if above or path in self.excluded else Qt.Checked)
            inside = sum(1 for p in self.excluded if p.startswith(path + "/"))
            it.setToolTip(0, f"{inside} folders inside are not synced" if inside else "")
        self.tree.blockSignals(False)

    def _measure(self):
        it = self.tree.currentItem()
        path = it and it.data(0, PATH)
        if not path:
            self.note.setText("Choose a folder in the list first.")
            return
        it.setText(1, "…")

        def work():
            try:
                got = self._client().folder_size(f"{self.remote}/{path}")
            except Exception as e:                # noqa: BLE001
                got = e
            if not self._closed:
                self.bridge.sized.emit(path, got)
        threading.Thread(target=work, daemon=True).start()

    def _sized(self, path: str, got):
        it = self.items.get(path)
        if isinstance(got, Exception):
            self.note.setText(str(got))
        if it is not None:
            self.tree.blockSignals(True)
            it.setText(1, "" if isinstance(got, Exception) else f"{format_size(got[1])}, {got[0]:,} file{'' if got[0] == 1 else 's'}")
            self.tree.blockSignals(False)

    def done(self, r):
        self._closed = True
        super().done(r)


WORDS = [("upload", "Upload to Yandex Disk"), ("replace", "Upload, newer here"), ("download", "Download"),
         ("conflict", "Changed on both sides, both are kept"), ("move-remote", "Move on Yandex Disk"),
         ("move-local", "Move here"), ("delete-remote", "Delete on Yandex Disk (to its trash)"),
         ("delete-local", "Delete here (to the engine's trash)")]


class PreviewDialog(QDialog):
    """What the next sync would do, before anything happens."""

    def __init__(self, result: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("What the next sync does")
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(10)
        lay.addWidget(label("What the next sync does", "PageTitle"))
        acts = result["actions"]
        lines = [f"{result['same']:,} files are the same on both sides already."]
        for do, words in WORDS:
            xs = [a for a in acts if a["do"] == do]
            if xs:
                lines.append(f"{words}: {len(xs):,}" + (f", {format_size(sum(x['size'] for x in xs))}"
                                                        if any(x["size"] for x in xs) else ""))
        if len(lines) == 1:
            lines.append("There is nothing to do.")
        for text in lines:
            lay.addWidget(label(text, "" if text is lines[0] else "StatValue", wrap=True))
        shown = [a for a in acts if a["do"] in dict(WORDS)]
        order = [w for w, _ in WORDS]
        shown.sort(key=lambda a: (-order.index(a["do"]), a["path"]))
        table = QTableWidget(min(len(shown), 2000), 3)
        table.setHorizontalHeaderLabels(["What", "File", "Size"])
        table.verticalHeader().hide()
        table.setShowGrid(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setTextElideMode(Qt.ElideMiddle)
        hh = table.horizontalHeader()
        for i, m in enumerate((QHeaderView.ResizeToContents, QHeaderView.Stretch, QHeaderView.ResizeToContents)):
            hh.setSectionResizeMode(i, m)
        for r, a in enumerate(shown[:2000]):
            for c, text in enumerate((t(dict(WORDS)[a["do"]]), a["path"], format_size(a["size"]))):
                table.setItem(r, c, QTableWidgetItem(text))
        table.setVisible(bool(shown))
        lay.addWidget(table, 1)
        if not shown:
            lay.addStretch(1)
        n = len(result["problems"])
        if n:
            lay.addWidget(label(f"{n} items cannot be synced: " + "; ".join(
                f"{p} ({t})" for p, t in list(result["problems"].items())[:3]), "Muted", wrap=True))
        lay.addWidget(label("Nothing was changed yet.", "Faint"))
        b = button("Close", kind="Primary")
        b.clicked.connect(self.accept)
        lay.addLayout(row(None, b, stretch_last=True))
