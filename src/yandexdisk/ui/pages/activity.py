from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHeaderView, QLineEdit, QMenu,
                               QMessageBox, QTableWidget, QTableWidgetItem)

from ... import icons
from ...i18n import t
from ..widgets import Page, ago, button, label, row


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setShowGrid(False)
    t.setAlternatingRowColors(False)
    t.setMinimumHeight(360)
    t.setContextMenuPolicy(Qt.CustomContextMenu)
    hh = t.horizontalHeader()
    hh.setSectionResizeMode(0, QHeaderView.Stretch)
    for i in range(1, len(headers)):
        hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
    hh.setHighlightSections(False)
    return t


class ActivityPage(Page):
    key = "activity"
    title = "Activity"
    lead = "Every file and folder the daemon reported as synced, newest first. Kept on this computer only."
    icon_name = "activity"

    def build(self):
        ctx = self.ctx
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by name or folder")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", "#8D95A3"), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self.reload)
        self.kind = QComboBox()
        self.kind.addItems(["Files and folders", "Files", "Folders"])
        self.kind.currentIndexChanged.connect(self.reload)
        self.count = label("", "Muted")
        self.body.addLayout(row(self.search, self.kind, None, self.count, stretch_last=True))

        self.table = _table(["Name", "Folder", "Synced"])
        self.table.itemDoubleClicked.connect(lambda *_: self._open())
        self.table.customContextMenuRequested.connect(self._menu)
        self.body.addWidget(self.table, 1)

        b_open = button("Open", "file")
        b_open.clicked.connect(self._open)
        b_reveal = button("Show in folder", "folder")
        b_reveal.clicked.connect(self._reveal)
        b_pub = button("Copy public link", "link")
        b_pub.clicked.connect(self._publish)
        b_copy = button("Copy path", "copy")
        b_copy.clicked.connect(self._copy_path)
        b_clear = button("Clear history", "trash", "Danger")
        b_clear.clicked.connect(self._clear)
        self.body.addLayout(row(b_open, b_reveal, b_pub, b_copy, None, b_clear, stretch_last=True))
        ctx.historyChanged.connect(self.reload)
        self.reload()

    def reload(self):
        q = self.search.text().strip().lower()
        kind = {1: "file", 2: "dir"}.get(self.kind.currentIndex())
        items = [i for i in self.ctx.history.items
                 if (not q or q in i["path"].lower()) and (not kind or i["kind"] == kind)]
        self.table.setRowCount(len(items))
        now = time.time()
        for r, e in enumerate(items):
            name = os.path.basename(e["path"].rstrip("/")) or e["path"]
            it = QTableWidgetItem(icons.icon("folder" if e["kind"] == "dir" else "file", "#8D95A3"), name)
            it.setData(Qt.UserRole, e["path"])
            it.setToolTip(e["path"])
            self.table.setItem(r, 0, it)
            self.table.setItem(r, 1, QTableWidgetItem(os.path.dirname(e["path"]) or "—"))
            when = QTableWidgetItem(t(ago(e["time"], now)))
            when.setToolTip(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["time"])))
            self.table.setItem(r, 2, when)
        total = len(self.ctx.history.items)
        self.count.setText(f"{len(items)} of {total} items" if q or kind else f"{total} items")

    def _selected(self) -> list[str]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        base = self.ctx.sync_dir()
        return [os.path.join(base, self.table.item(r, 0).data(Qt.UserRole)) for r in rows]

    def _open(self):
        for p in self._selected()[:10]:
            self.ctx.open_item(p)

    def _reveal(self):
        sel = self._selected()
        if sel:
            self.ctx.reveal(sel[0])

    def _publish(self):
        for p in self._selected()[:1]:
            self.ctx.publish_path(p)

    def _copy_path(self):
        sel = self._selected()
        if sel:
            self.ctx.copy("\n".join(sel), "Path copied")

    def _clear(self):
        if QMessageBox.question(self, "Clear history",
                                "Remove all entries from the activity list? Your files are not touched.") \
                == QMessageBox.Yes:
            self.ctx.history.clear()
            self.ctx.historyChanged.emit()

    def _menu(self, pos):
        if not self._selected():
            return
        m = QMenu(self)
        m.addAction(icons.icon("file"), "Open", self._open)
        m.addAction(icons.icon("folder"), "Show in folder", self._reveal)
        m.addAction(icons.icon("link"), "Copy public link", self._publish)
        m.addAction(icons.icon("copy"), "Copy path", self._copy_path)
        m.exec(self.table.viewport().mapToGlobal(pos))

    def on_show(self):
        self.reload()


class PublishedPage(Page):
    key = "published"
    title = "Public links"
    lead = "Share a file or folder with a link. Anyone with the link can open it until you remove the link."
    icon_name = "link"

    def build(self):
        ctx = self.ctx
        b_file = button("Share a file", "upload", "Primary")
        b_file.clicked.connect(self._pick_file)
        b_dir = button("Share a folder", "folder")
        b_dir.clicked.connect(self._pick_dir)
        self.body.addLayout(row(b_file, b_dir))
        self.body.addWidget(label("Files outside your Yandex Disk folder are copied into it before sharing.",
                                  "Faint", wrap=True))
        self.body.addSpacing(6)
        self.table = _table(["Item", "Link", "Shared"])
        self.table.itemDoubleClicked.connect(lambda *_: self._open_link())
        self.table.customContextMenuRequested.connect(self._menu)
        self.body.addWidget(self.table, 1)
        b_copy = button("Copy link", "copy")
        b_copy.clicked.connect(self._copy)
        b_open = button("Open link", "external")
        b_open.clicked.connect(self._open_link)
        b_un = button("Remove link", "trash", "Danger")
        b_un.clicked.connect(self._unpublish)
        b_forget = button("Forget", tip="Remove from this list without touching the link")
        b_forget.clicked.connect(self._forget)
        self.body.addLayout(row(b_copy, b_open, None, b_forget, b_un, stretch_last=True))
        ctx.publishedChanged.connect(self.reload)
        self.reload()

    def reload(self):
        items = self.ctx.published.items
        self.table.setRowCount(len(items))
        for r, e in enumerate(items):
            it = QTableWidgetItem(icons.icon("folder" if os.path.isdir(e["path"]) else "file", "#8D95A3"),
                                  os.path.basename(e["path"].rstrip("/")) or e["path"])
            it.setToolTip(e["path"])
            it.setData(Qt.UserRole, e["path"])
            self.table.setItem(r, 0, it)
            self.table.setItem(r, 1, QTableWidgetItem(e.get("url", "")))
            self.table.setItem(r, 2, QTableWidgetItem(t(ago(e.get("time", 0)))))
        if not items:
            self.table.setRowCount(1)
            empty = QTableWidgetItem(t("No public links yet. Share a file to get one."))
            empty.setFlags(Qt.NoItemFlags)
            self.table.setItem(0, 0, empty)

    def _current(self) -> dict | None:
        r = self.table.currentRow()
        if r < 0 or r >= len(self.ctx.published.items):
            return None
        return self.ctx.published.items[r]

    def _pick_file(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Share a file", self.ctx.sync_dir())
        for p in paths:
            self.ctx.publish_path(p)

    def _pick_dir(self):
        p = QFileDialog.getExistingDirectory(self, "Share a folder", self.ctx.sync_dir())
        if p:
            self.ctx.publish_path(p)

    def _copy(self):
        e = self._current()
        if e:
            self.ctx.copy(e["url"], "Link copied")

    def _open_link(self):
        e = self._current()
        if e:
            self.ctx.open_url(e["url"])

    def _unpublish(self):
        e = self._current()
        if e and QMessageBox.question(self, "Remove link",
                                      f"Remove the public link for {os.path.basename(e['path'])}? "
                                      "People with the old link lose access.") == QMessageBox.Yes:
            self.ctx.unpublish_path(e["path"])

    def _forget(self):
        e = self._current()
        if e:
            self.ctx.published.remove(e["path"])
            self.ctx.publishedChanged.emit()

    def _menu(self, pos):
        if not self._current():
            return
        m = QMenu(self)
        m.addAction(icons.icon("copy"), "Copy link", self._copy)
        m.addAction(icons.icon("external"), "Open link", self._open_link)
        m.addAction(icons.icon("folder"), "Show in folder", lambda: self.ctx.reveal(self._current()["path"]))
        m.addSeparator()
        m.addAction(icons.icon("trash"), "Remove link", self._unpublish)
        m.exec(self.table.viewport().mapToGlobal(pos))
