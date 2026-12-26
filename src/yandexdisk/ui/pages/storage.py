"""Storage: what takes space in the Yandex Disk folder, and copies that were left behind."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QHBoxLayout, QHeaderView, QMenu, QMessageBox,
                               QPushButton, QStackedWidget, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from ... import engine_link, heal, icons, scan
from ...status import format_size
from ...i18n import t
from ..widgets import Page, ago, button, label, row

SHARE = Qt.UserRole + 1


class _Bridge(QObject):
    done = Signal(object)
    sized = Signal(str, object)
    trash = Signal(str)


class _BarDelegate(QStyledItemDelegate):
    """Draws the size as text over a bar showing its share of the parent folder."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def paint(self, painter: QPainter, option, index):
        share = index.data(SHARE)
        if share is None:
            return super().paint(painter, option, index)
        c = self.page.ctx.colors
        r = QRectF(option.rect).adjusted(6, 9, -10, -9)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(c["raised"]))
        painter.drawRoundedRect(r, 3, 3)
        fill = QRectF(r.x(), r.y(), max(r.width() * float(share), 3.0), r.height())
        painter.setBrush(QColor(c["accent"]))
        painter.drawRoundedRect(fill, 3, 3)
        painter.restore()


def _table(headers: list[str], stretch: tuple[int, ...] = (0,)) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setShowGrid(False)
    t.setTextElideMode(Qt.ElideMiddle)
    t.setMinimumHeight(380)
    hh = t.horizontalHeader()
    hh.setHighlightSections(False)
    hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    for i in range(len(headers)):
        hh.setSectionResizeMode(i, QHeaderView.Stretch if i in stretch else QHeaderView.ResizeToContents)
    return t


class StoragePage(Page):
    key = "storage"
    title = "Storage"
    lead = "What takes space in your Yandex Disk folder on this computer, and copies that were left behind."
    icon_name = "folder"

    def build(self):
        ctx = self.ctx
        self.result: scan.Scan | None = None
        self._running: scan.Scan | None = None
        self._cwd = ""
        self._bridge = _Bridge()
        self._bridge.done.connect(self._scanned)

        self.totals = label("", "StatValue", wrap=True)
        self.sub = label("", "Muted", wrap=True)
        self.b_scan = button("Scan the folder", "sync", "Primary")
        self.b_scan.clicked.connect(self.start_scan)
        self.b_trash = button("Open the trash on the web", "trash")
        self.b_trash.clicked.connect(lambda: ctx.open_url("https://disk.yandex.com/client/trash"))
        head = QHBoxLayout()
        tv = QVBoxLayout()
        tv.setSpacing(2)
        tv.addWidget(self.totals)
        tv.addWidget(self.sub)
        head.addLayout(tv, 1)
        self.b_empty = button("Empty the trash", "trash", "Danger", tip="Deletes what is in the trash on Yandex Disk "
                              "for good")
        self.b_empty.clicked.connect(self._empty_trash)
        self._bridge.trash.connect(self._trash_done)
        head.addWidget(self.b_trash)
        head.addWidget(self.b_empty)
        head.addWidget(self.b_scan)
        self.body.addLayout(head)
        self.body.addSpacing(6)

        # view switch
        self.tabs = QButtonGroup(self)
        self.tabs.setExclusive(True)
        tab_row = QHBoxLayout()
        tab_row.setSpacing(6)
        self._tab_buttons = []
        for i, text in enumerate(["Folders", "Largest files", "Leftover copies", "Not synced"]):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setObjectName("Tab")
            b.setCursor(Qt.PointingHandCursor)
            self.tabs.addButton(b, i)
            tab_row.addWidget(b)
            self._tab_buttons.append(b)
        tab_row.addStretch(1)
        self.body.addLayout(tab_row)
        self.stack = QStackedWidget()
        self.body.addWidget(self.stack)
        self.tabs.idClicked.connect(self.stack.setCurrentIndex)
        self._tab_buttons[0].setChecked(True)

        # ---- folders
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 6, 0, 0)
        self.crumbs = QHBoxLayout()
        self.crumbs.setSpacing(2)
        v.addLayout(self.crumbs)
        self.folders = _table(["Name", "Share", "Size", "Files"], stretch=(0,))
        self.folders.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.folders.setColumnWidth(1, 220)
        self.folders.setItemDelegateForColumn(1, _BarDelegate(self))
        self.folders.itemDoubleClicked.connect(self._enter)
        self.folders.setContextMenuPolicy(Qt.CustomContextMenu)
        self.folders.customContextMenuRequested.connect(lambda pos: self._file_menu(self.folders, pos))
        v.addWidget(self.folders)
        v.addWidget(label("Double-click a folder to look inside.", "Faint"))
        self.stack.addWidget(w)

        # ---- largest files
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 6, 0, 0)
        self.files = _table(["File", "Size", "Changed"], stretch=(0,))
        self.files.itemDoubleClicked.connect(
            lambda it: ctx.reveal(os.path.join(ctx.sync_dir(), self.files.item(it.row(), 0).data(Qt.UserRole))))
        self.files.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files.customContextMenuRequested.connect(lambda pos: self._file_menu(self.files, pos))
        v.addWidget(self.files)
        self.stack.addWidget(w)

        # ---- leftovers
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 6, 0, 0)
        self.left_sum = label("", "Muted", wrap=True)
        v.addWidget(self.left_sum)
        self.left = _table(["File", "What it is", "Compared with the original", "Size", "Changed"], stretch=(0,))
        self.left.setContextMenuPolicy(Qt.CustomContextMenu)
        self.left.customContextMenuRequested.connect(lambda pos: self._file_menu(self.left, pos))
        v.addWidget(self.left)
        self.b_same = button("Move identical copies out", "trash",
                             tip="Copies with exactly the same content as their original")
        self.b_same.clicked.connect(lambda: self._move_out(identical_only=True))
        self.b_sel = button("Move selected out", "trash")
        self.b_sel.clicked.connect(lambda: self._move_out(identical_only=False))
        self.b_name = button("Give the original name back", "restart",
                             tip="For a file left under a temporary name whose original is not there")
        self.b_name.clicked.connect(self._rename_back)
        self.b_lshow = button("Show in folder", "folder")
        self.b_lshow.clicked.connect(lambda: self._sel(self.left) and ctx.reveal(
            os.path.join(ctx.sync_dir(), self._sel(self.left)[0])))
        v.addLayout(row(self.b_same, self.b_sel, self.b_name, self.b_lshow))
        v.addWidget(label(f"Nothing is deleted here. Files moved out go to {heal.kept_dir(ctx.sync_dir())}, "
                          "outside the synced folder; on Yandex Disk they go to the trash.", "Faint", wrap=True,
                          select=True))
        self.stack.addWidget(w)

        # ---- folders that are left out: only the server knows their size
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 6, 0, 0)
        self.away_text = label("", "Muted", wrap=True)
        v.addWidget(self.away_text)
        self.away = _table(["Folder", "Size on Yandex Disk", "Files"], stretch=(0,))
        v.addWidget(self.away)
        self.b_measure = button("Measure them", "sync", "Primary")
        self.b_measure.clicked.connect(self._measure)
        b_ex = button("Excluded folders", "exclude")
        b_ex.clicked.connect(lambda: ctx.show_page("exclusions"))
        v.addLayout(row(self.b_measure, b_ex))
        self._bridge.sized.connect(self._away_sized)
        self._away: dict[str, object] = {}
        self._measuring = 0
        self.stack.addWidget(w)

        ctx.daemon.statusChanged.connect(self._on_status)
        self._totals()
        self._fill()

    def _on_status(self, _st):
        self._totals()
        if self.result is None and self._running is None and self.isVisible():
            self.start_scan()                 # the folder became known after the page opened

    # ------------------------------------------------------------------ scan
    def _api(self) -> bool:
        """The server can be asked: the engine is installed and signed in."""
        return engine_link.ready() and engine_link.mod("auth").signed_in()

    def _fill_away(self):
        dirs = [d for d in self.ctx.load_ydconfig().exclude_dirs if d != ".yandexdisk-engine"]
        api = self._api()
        self.b_empty.setVisible(api)
        self.b_measure.setEnabled(api and bool(dirs) and not self._measuring)
        if not dirs:
            text = "No folder is left out: everything on Yandex Disk is synced."
        elif not api:
            text = ("These folders are not synced. To see how big they are on Yandex Disk, sign in on the Sync engine page; the "
                    "engine does not have to run for that.")
        else:
            text = "These folders are not synced. The size is what they take on Yandex Disk."
            known = [v for v in (self._away.get(d) for d in dirs) if isinstance(v, tuple)]
            if known:
                text += f" Together they hold {format_size(sum(v[1] for v in known))}."
        self.away_text.setText(text)
        self.away.setRowCount(len(dirs))
        for i, d in enumerate(dirs):
            v = self._away.get(d)
            self.away.setItem(i, 0, QTableWidgetItem(icons.icon("folder", "#8D95A3"), d))
            self.away.setItem(i, 1, QTableWidgetItem(format_size(v[1]) if isinstance(v, tuple) else str(v or "")))
            self.away.setItem(i, 2, QTableWidgetItem(f"{v[0]:,}" if isinstance(v, tuple) else ""))

    def _measure(self):
        dirs = [d for d in self.ctx.load_ydconfig().exclude_dirs if d != ".yandexdisk-engine"]
        self._measuring = len(dirs)
        self._away = {d: "…" for d in dirs}
        self._fill_away()

        def work():
            client = engine_link.mod("api").Client()
            for d in dirs:
                try:
                    got = client.folder_size("/" + d.strip("/"))
                except Exception as e:            # noqa: BLE001 - shown in the table
                    got = str(e)
                self._bridge.sized.emit(d, got)
        threading.Thread(target=work, daemon=True).start()

    def _away_sized(self, d: str, got):
        self._away[d] = got
        self._measuring = max(self._measuring - 1, 0)
        self._fill_away()

    def _empty_trash(self):
        size = self.ctx.daemon.status.trash
        if QMessageBox.question(self, "Empty the trash", "Delete everything in the trash on Yandex Disk"
                                + (f" ({format_size(size)})" if size else "") + " for good? This cannot be undone. "
                                "Files that the app or the engine deleted can only be brought back from there.") \
                != QMessageBox.Yes:
            return
        self.b_empty.setEnabled(False)

        def work():
            try:
                engine_link.mod("api").Client().empty_trash()
                self._bridge.trash.emit("")
            except Exception as e:                # noqa: BLE001
                self._bridge.trash.emit(str(e))
        threading.Thread(target=work, daemon=True).start()

    def _trash_done(self, err: str):
        self.b_empty.setEnabled(True)
        self.ctx.log("error" if err else "info", err or "The trash on Yandex Disk is empty")
        if err:
            QMessageBox.warning(self, "Empty the trash", err)
        self.ctx.daemon.refresh()

    def on_show(self):
        self._totals()
        self._fill_away()
        if self.result is None and self._running is None:
            self.start_scan()

    def start_scan(self):
        if self._running is not None:
            self._running.cancel()
            return
        base = self.ctx.sync_dir()
        if not base or not os.path.isdir(base):
            self._note = "The Yandex Disk folder is not set up yet."
            self._totals()
            return
        self._note = ""
        job = scan.Scan(base)
        self._running = job
        self.b_scan.setText("Stop")
        self.sub.setText(f"Scanning {base}…")
        threading.Thread(target=lambda: self._bridge.done.emit(job.run()), daemon=True).start()

    def _scanned(self, job: scan.Scan):
        if job is not self._running:
            return
        self._running = None
        self.b_scan.setText("Scan again")
        if not job.done:
            self.sub.setText("Scan stopped.")
            return
        self.result = job
        self._scanned_at = time.time()
        if self._cwd not in job.sizes:
            self._cwd = ""
        self._totals()
        self._fill()

    def _totals(self):
        st = self.ctx.daemon.status
        r = self.result
        if st.total:
            text = f"{format_size(st.used)} of {format_size(st.total)} used on Yandex Disk"
            if st.trash:
                text += f", {format_size(st.trash)} of it in the trash"
        else:
            text = "Yandex Disk usage is known once sync runs"
        self.totals.setText(text)
        if self._running is not None:
            return
        if r is None:
            self.sub.setText(getattr(self, "_note", ""))
            return
        note = f"{format_size(r.total)} in {r.files:,} files and {r.folders:,} folders on this computer"
        note += f", scanned in {r.seconds:.1f} s"
        if r.errors:
            note += f". {r.errors} items could not be read"
        if st.used and r.total < st.used * 0.98 and self.ctx.load_ydconfig().exclude_dirs:
            note += ". Folders that are not synced are not counted here; see Not synced"
        self.sub.setText(note + ".")

    # ------------------------------------------------------------------ fill
    def _fill(self):
        r = self.result
        self._crumbs()
        rows = r.rows(self._cwd) if r else []
        parent = max(r.sizes.get(self._cwd, 0), 1) if r else 1
        self.folders.setRowCount(len(rows))
        for i, (name, rel, size, count, is_dir) in enumerate(rows):
            it = QTableWidgetItem(icons.icon("folder" if is_dir else "file", "#8D95A3"), t(name) if not rel else name)
            it.setData(Qt.UserRole, rel if is_dir else None)
            it.setToolTip(rel or name)
            self.folders.setItem(i, 0, it)
            bar = QTableWidgetItem("")
            bar.setData(SHARE, size / parent)
            bar.setToolTip(f"{100 * size / parent:.1f}% of this folder")
            self.folders.setItem(i, 1, bar)
            self.folders.setItem(i, 2, QTableWidgetItem(format_size(size)))
            self.folders.setItem(i, 3, QTableWidgetItem(f"{count:,}"))
            self.folders.setRowHeight(i, 32)
        big = r.largest if r else []
        self.files.setRowCount(len(big))
        for i, (size, rel, mtime) in enumerate(big):
            it = QTableWidgetItem(icons.icon("file", "#8D95A3"), rel)
            it.setData(Qt.UserRole, rel)
            it.setToolTip(rel)
            self.files.setItem(i, 0, it)
            self.files.setItem(i, 1, QTableWidgetItem(format_size(size)))
            self.files.setItem(i, 2, QTableWidgetItem(t(ago(mtime))))
        self._fill_leftovers()

    def _fill_leftovers(self):
        los = self.result.leftovers if self.result else []
        self.left.setRowCount(len(los))
        for i, lo in enumerate(los):
            it = QTableWidgetItem(icons.icon("copy", "#8D95A3"), lo.path)
            it.setData(Qt.UserRole, lo.path)
            it.setToolTip(f"{lo.path}\nOriginal: {lo.base}")
            self.left.setItem(i, 0, it)
            self.left.setItem(i, 1, QTableWidgetItem(t(scan.KIND_TEXT[lo.kind])))
            self.left.setItem(i, 2, QTableWidgetItem(t(lo.text)))
            self.left.setItem(i, 3, QTableWidgetItem(format_size(lo.size)))
            self.left.setItem(i, 4, QTableWidgetItem(t(ago(lo.mtime))))
        same = [lo for lo in los if lo.verdict == "identical"]
        self._tab_buttons[2].setText(f"Leftover copies ({len(los)})" if los else "Leftover copies")
        if not self.result:
            self.left_sum.setText("")
        elif los:
            self.left_sum.setText(f"{len(los)} file{'s look' if len(los) != 1 else ' looks'} like a leftover copy: "
                                  "numbered copies such as “name (2)”, conflict copies, and temporary names from "
                                  f"repairs. {len(same)} {'have' if len(same) != 1 else 'has'} exactly the same "
                                  f"content as the original ({format_size(sum(lo.size for lo in same))}).")
        else:
            self.left_sum.setText("No leftover copies found.")
        self.b_same.setEnabled(bool(same))
        for b in (self.b_sel, self.b_name, self.b_lshow):
            b.setEnabled(bool(los))

    def _crumbs(self):
        while self.crumbs.count():
            it = self.crumbs.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        parts = [p for p in self._cwd.split(os.sep) if p]
        path = ""
        for i, name in enumerate(["Yandex Disk"] + parts):
            if i:
                path = os.path.join(path, name)
                self.crumbs.addWidget(label("/", "Faint"))
            b = button(name, kind="Flat")
            b.clicked.connect(lambda _=False, p=path: self._go(p))
            b.setEnabled(i != len(parts))
            self.crumbs.addWidget(b)
        self.crumbs.addStretch(1)

    def _go(self, rel: str):
        self._cwd = rel
        self._fill()

    def _enter(self, item):
        rel = self.folders.item(item.row(), 0).data(Qt.UserRole)
        if rel is not None and self.result and rel in self.result.children:
            self._go(rel)

    # --------------------------------------------------------------- actions
    def _sel(self, table) -> list[str]:
        rows = sorted({i.row() for i in table.selectedIndexes()})
        return [p for p in (table.item(r, 0).data(Qt.UserRole) for r in rows) if p is not None]

    def _file_menu(self, table, pos):
        sel = self._sel(table)
        if not sel:
            return
        full = os.path.join(self.ctx.sync_dir(), sel[0])
        m = QMenu(self)
        m.addAction(icons.icon("file"), "Open", lambda: self.ctx.open_item(full))
        m.addAction(icons.icon("folder"), "Show in folder", lambda: self.ctx.reveal(full))
        m.addAction(icons.icon("copy"), "Copy path", lambda: self.ctx.copy(full, "Path copied"))
        if os.path.isdir(full):
            m.addAction(icons.icon("exclude"), "Do not sync this folder",
                        lambda: self.ctx.file_action("exclude", [full]))
        m.exec(table.viewport().mapToGlobal(pos))

    def _move_out(self, identical_only: bool):
        if not self.result:
            return
        base = Path(self.ctx.sync_dir())
        if identical_only:
            picks = [lo for lo in self.result.leftovers if lo.verdict == "identical"]
        else:
            chosen = set(self._sel(self.left))
            picks = [lo for lo in self.result.leftovers if lo.path in chosen]
        if not picks:
            return
        differ = [lo for lo in picks if lo.verdict != "identical"]
        text = f"Move {len(picks)} file{'s' if len(picks) != 1 else ''} out of the Yandex Disk folder?"
        if differ:
            text += (f"\n\n{len(differ)} of them {'are' if len(differ) != 1 else 'is'} not identical to the "
                     "original, so this may be the only copy with that content.")
        text += f"\n\nThey are kept in {heal.kept_dir(base)}."
        if QMessageBox.question(self, "Move copies out", text) != QMessageBox.Yes:
            return
        moved = 0
        for lo in picks:
            src = base / lo.path
            try:
                if identical_only and not (base / lo.base).is_file():
                    continue                          # the original went away since the scan
                heal._keep_aside(src, lo.path, base)
                moved += 1
            except OSError as e:
                self.ctx.log("warn", f"Could not move {lo.path}: {e.strerror or e}")
        self.ctx.log("info", f"Moved {moved} leftover copies to {heal.kept_dir(base)}")
        gone = {lo.path for lo in picks}
        self.result.leftovers = [lo for lo in self.result.leftovers
                                 if lo.path not in gone or (base / lo.path).exists()]
        self._fill_leftovers()

    def _rename_back(self):
        if not self.result:
            return
        base = Path(self.ctx.sync_dir())
        chosen = set(self._sel(self.left))
        picks = [lo for lo in self.result.leftovers if lo.path in chosen and lo.verdict == "alone"]
        if not picks:
            QMessageBox.information(self, "Give the original name back",
                                    "Select copies whose original is not there. A copy that sits next to its "
                                    "original cannot take its name.")
            return
        done = 0
        for lo in picks:
            src, dst = base / lo.path, base / lo.base
            try:
                if dst.exists():
                    continue
                os.rename(src, dst)
                done += 1
            except OSError as e:
                self.ctx.log("warn", f"Could not rename {lo.path}: {e.strerror or e}")
        self.ctx.log("info", f"Gave {done} files their original name back")
        self.result.leftovers = [lo for lo in self.result.leftovers if (base / lo.path).exists()]
        self._fill_leftovers()
