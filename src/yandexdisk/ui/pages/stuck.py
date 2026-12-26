"""Stuck files: what the server refuses, why, and the repair that gets them through."""
from __future__ import annotations

import os
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QFrame, QHBoxLayout, QHeaderView, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from ... import heal, icons, synclog
from ...i18n import t
from ..widgets import Page, ago, button, label, row

OK, WARN, ERR, MUTED = "#2FB487", "#E0A526", "#EE5A5E", "#8D95A3"


def _table(headers: list[str], stretch: tuple[int, ...] = (0,), height: int = 160) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setShowGrid(False)
    t.setTextElideMode(Qt.ElideMiddle)
    t.setMinimumHeight(height)
    hh = t.horizontalHeader()
    hh.setHighlightSections(False)
    hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    for i in range(len(headers)):
        hh.setSectionResizeMode(i, QHeaderView.Stretch if i in stretch else QHeaderView.ResizeToContents)
    return t


def _clock(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


class StuckPage(Page):
    key = "stuck"
    title = "Stuck files"
    lead = ("When a file that is already on Yandex Disk changes, the daemon sends only the difference. For some "
            "files the server answers that with an error every time, and sync stays stuck on them. A repair "
            "makes the daemon upload the whole file again, which the server accepts.")
    icon_name = "warn"

    def build(self):
        ctx = self.ctx
        self._conv_rel = ""
        self._conv_events: list = []
        self._unread: list = []
        self._last_result: dict | None = None

        # ---- the situation in one line, and the one thing to do about it
        self.card = QFrame()
        self.card.setObjectName("Banner")
        cv = QVBoxLayout(self.card)
        cv.setContentsMargins(18, 14, 18, 14)
        cv.setSpacing(8)
        top = QHBoxLayout()
        self.headline = label("", "StatValue", wrap=True)
        self.b_all = button("Repair all", "upload", "Primary")
        self.b_all.clicked.connect(self._repair_all)
        self.b_cancel = button("Cancel", "stop", "Danger", tip="Stop and put every file back under its own name")
        self.b_cancel.clicked.connect(self._cancel)
        top.addWidget(self.headline, 1)
        top.addWidget(self.b_all)
        top.addWidget(self.b_cancel)
        cv.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        cv.addWidget(self.bar)
        self.subline = label("", "Muted", wrap=True, select=True)
        cv.addWidget(self.subline)
        self.body.addWidget(self.card)

        self.cb_auto = QCheckBox("Repair refused files automatically")
        self.cb_auto.setChecked(bool(ctx.settings["auto_repair"]))
        self.cb_auto.toggled.connect(lambda v: ctx.settings.set("auto_repair", bool(v)))
        ctx.settingChanged.connect(lambda k, v: k == "auto_repair" and self.cb_auto.setChecked(bool(v)))
        self.b_refresh = button("Check again", "sync")
        self.b_refresh.clicked.connect(lambda: (ctx.daemon.refresh(), ctx.refresh_stuck(force=True)))
        self.body.addLayout(row(self.cb_auto, None, self.b_refresh, stretch_last=True))

        # ---- the files
        self.table = _table(["File", "What the server said", "Refused", "Last try", "Automatic repair", ""],
                            height=200)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.table.itemSelectionChanged.connect(self._select)
        self.body.addWidget(self.table)
        self.b_sel = button("Repair selected", "upload")
        self.b_sel.clicked.connect(lambda: self._start(self._selected()))
        self.b_show = button("Show in folder", "folder")
        self.b_show.clicked.connect(self._show)
        self.body.addLayout(row(self.b_sel, self.b_show))

        # ---- a running or finished repair
        self.run_title = label("Repair", "SectionTitle")
        self.body.addSpacing(14)
        self.body.addWidget(self.run_title)
        self.jobs = _table(["File", "Where it is now"], stretch=(0, 1), height=130)
        self.jobs.setSelectionMode(QAbstractItemView.SingleSelection)
        self.jobs.itemClicked.connect(lambda it: self._show_rel(self.jobs.item(it.row(), 0).data(Qt.UserRole)))
        self.body.addWidget(self.jobs)
        self.events = QPlainTextEdit()
        self.events.setReadOnly(True)
        self.events.setObjectName("Mono")
        self.events.setMaximumHeight(130)
        self.body.addWidget(self.events)
        self.b_report = button("Copy report", "copy")
        self.b_report.clicked.connect(self._copy_report)
        self.run_row = row(self.b_report)
        self.body.addLayout(self.run_row)
        self._run_widgets = [self.run_title, self.jobs, self.events, self.b_report]

        # ---- what the daemon sent and what came back
        fbox = self.section("Conversation with the server",
                            "Everything the daemon logged about the selected file, newest first.")
        self.f_title = label("Select a file to see what was sent and what came back.", "Muted", wrap=True,
                             select=True)
        fbox.addWidget(self.f_title)
        self.conv = _table(["Time", "What happened", "HTTP"], stretch=(1,), height=190)
        fbox.addWidget(self.conv)
        self.b_f_repair = button("Repair this file", "upload")
        self.b_f_repair.clicked.connect(lambda: self._conv_rel and self._start([self._conv_rel]))
        self.b_f_raw = button("Copy raw log lines", "copy")
        self.b_f_raw.clicked.connect(self._copy_raw)
        self.b_f_open = button("Open", "file")
        self.b_f_open.clicked.connect(lambda: self._conv_rel and ctx.open_item(
            os.path.join(ctx.sync_dir(), self._conv_rel)))
        fbox.addLayout(row(self.b_f_repair, self.b_f_raw, self.b_f_open))
        self._conv_timer = QTimer(self)
        self._conv_timer.timeout.connect(self._load_conversation)

        # ---- files the daemon cannot read (DIGEST read error)
        ubox = self.section("Files the daemon can't read",
                            "The daemon reads a file to fingerprint it before syncing. Each file listed in its "
                            "log is also test-read here, so you can tell whether the file or the daemon is at "
                            "fault.")
        self.unread_sum = label("", "Muted", wrap=True)
        ubox.addWidget(self.unread_sum)
        self.unread = _table(["File", "The daemon says", "Times", "Read test here"], height=130)
        ubox.addWidget(self.unread)
        b_touch = button("Make the daemon read it again", "sync",
                         tip="Gives the file a new modification time, so the daemon reads it from scratch")
        b_touch.clicked.connect(self._touch)
        b_perm = button("Fix read permission", "key")
        b_perm.clicked.connect(self._fix_perm)
        b_excl = button("Exclude its folder", "exclude")
        b_excl.clicked.connect(self._exclude_folder)
        self.unread_row = row(b_touch, b_perm, b_excl)
        ubox.addLayout(self.unread_row)
        self._unread_widgets = [self.unread, b_touch, b_perm, b_excl]

        hbox = self.section("Recent repairs")
        self.hist = _table(["When", "Uploaded again", "Still refused", "Took"], stretch=(1, 2), height=120)
        hbox.addWidget(self.hist)
        self.body.addWidget(label("Nothing is ever deleted. Every move of a repair is written to a journal in "
                                  f"{heal.PARK_DIR} first and undone at the next start if the repair is "
                                  "interrupted. A copy replaced by a newer file is kept in "
                                  f"{heal.kept_dir(ctx.sync_dir())}.", "Faint", wrap=True, select=True))

        self._tick = QTimer(self)
        self._tick.timeout.connect(self._refresh_card)
        ctx.stuckChanged.connect(self.reload)
        ctx.healer.changed.connect(self._progress)
        ctx.healer.finished.connect(self._done)
        ctx.daemon.statusChanged.connect(lambda _st: self._refresh_card())
        self.reload(ctx.stuck)
        self._progress()

    # ------------------------------------------------------------------ data
    def on_show(self):
        self._load_unreadable()
        self._load_history()
        self.cb_auto.setChecked(bool(self.ctx.settings["auto_repair"]))
        self.ctx.refresh_stuck(force=True)
        self._progress()
        self._tick.start(1000)

    def hideEvent(self, e):
        self._tick.stop()
        self._conv_timer.stop()
        super().hideEvent(e)

    def reload(self, stuck=None):
        ctx = self.ctx
        stuck = ctx.stuck if stuck is None else stuck
        busy = ctx.healer.running
        self.table.setRowCount(len(stuck))
        for r, sf in enumerate(stuck):
            name = QTableWidgetItem(icons.icon("warn" if sf.current else "file", WARN if sf.current else MUTED),
                                    sf.path)
            name.setData(Qt.UserRole, sf.path)
            name.setToolTip(sf.path + ("\nThe daemon is stuck on this one right now" if sf.current else "")
                            + ("" if sf.exists else "\nNot on this computer"))
            self.table.setItem(r, 0, name)
            said = (f"HTTP {sf.http}" if sf.http else sf.reason or "Upload failed") + (", delta" if sf.delta else "")
            it = QTableWidgetItem(t(said))
            it.setToolTip(heal.explain(sf.http, sf.delta, sf.reason))
            self.table.setItem(r, 1, it)
            self.table.setItem(r, 2, QTableWidgetItem(f"{sf.attempts}×" if sf.attempts else "—"))
            when = QTableWidgetItem(t(ago(sf.last_seen)) if sf.last_seen else "—")
            if sf.last_seen:
                when.setToolTip(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sf.last_seen)))
            self.table.setItem(r, 3, when)
            will, why = ctx.auto_state(sf)
            auto = "Off" if not ctx.settings["auto_repair"] else ("In a moment" if will else why)
            self.table.setItem(r, 4, QTableWidgetItem(t(auto)))
            rb = button("Repair", "upload")
            rb.setMinimumWidth(104)
            rb.setEnabled(sf.exists and not busy)
            rb.setToolTip("Upload this file again in full" if sf.exists else "Not on this computer")
            rb.clicked.connect(lambda _=False, p=sf.path: self._start([p]))
            self.table.setCellWidget(r, 5, rb)
            self.table.setRowHeight(r, 38)
        self.table.setVisible(bool(stuck))
        self.b_sel.setVisible(bool(stuck))
        self.b_show.setVisible(bool(stuck))
        self._refresh_card()

    def _refresh_card(self):
        """The one-line situation at the top."""
        ctx = self.ctx
        e = ctx.healer.engine
        stuck = ctx.stuck
        running = ctx.healer.running
        self.b_cancel.setVisible(running)
        self.bar.setVisible(running)
        self.b_all.setVisible(bool(stuck) and not running)
        self.b_sel.setEnabled(not running)
        if running:
            done, total = e.progress
            self.bar.setRange(0, max(total, 1))
            self.bar.setValue(done)
            n = total
            self.headline.setText(f"Repairing {n} file{'s' if n != 1 else ''}, {_clock(e.elapsed)}")
            self.subline.setText(f"{e.phase}. Daemon: {ctx.daemon.status.title.lower()}.")
            return
        log = ctx.sync_log()
        verdict = log.delta_verdict() if log is not None else ""
        if stuck:
            n = len(stuck)
            self.headline.setText(f"{n} file{'s are' if n != 1 else ' is'} refused by the server")
            if not ctx.daemon.status.running:
                self.subline.setText("Sync is stopped. Start it to repair them.")
            elif ctx.settings["auto_repair"] and any(ctx.auto_state(f)[0] for f in stuck):
                self.subline.setText("The automatic repair takes them as soon as the daemon is quiet.")
            elif ctx.settings["auto_repair"]:
                self.subline.setText("The automatic repair is waiting; see the last column for each file.")
            else:
                self.subline.setText("Automatic repair is off. Repair them here, or switch it on below.")
            return
        res = self._last_result
        if res and time.time() - res["at"] < 600:
            self.headline.setText(("Repair finished: " if not res["cancelled"] else "") + res["summary"])
            self.subline.setText(res.get("warning") or verdict)
            return
        if not ctx.daemon.status.running:
            self.headline.setText("Sync is not running")
            self.subline.setText("Stuck files show up here while the daemon runs.")
        else:
            self.headline.setText("Nothing is stuck")
            self.subline.setText(verdict or "Every upload the daemon tried recently went through.")

    def _selected(self) -> list[str]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.table.item(r, 0).data(Qt.UserRole) for r in rows]

    # --------------------------------------------------------------- actions
    def _repair_all(self):
        self._start([sf.path for sf in self.ctx.stuck if sf.exists])

    def _start(self, paths: list[str], strategy: str = ""):
        if not paths:
            return
        err = self.ctx.healer.start(paths, strategy=strategy)
        if err:
            QMessageBox.warning(self, "Repair", err)
            return
        self.ctx.refresh_stuck(force=True)
        self._progress()

    def _cancel(self):
        self.ctx.healer.cancel()

    def _menu(self, pos):
        sel = self._selected()
        if not sel:
            return
        full = os.path.join(self.ctx.sync_dir(), sel[0])
        m = QMenu(self)
        many = len(sel) > 1
        m.addAction(icons.icon("upload"), f"Repair these {len(sel)} files" if many else "Repair this file",
                    lambda: self._start(sel))
        sub = m.addMenu("Repair with…")
        sub.addAction("Same name: move out, wait, move back", lambda: self._start(sel, heal.SAME))
        sub.addAction("Fresh name: upload under a temporary name, rename back", lambda: self._start(sel, heal.FRESH))
        m.addSeparator()
        m.addAction(icons.icon("file"), "Open", lambda: self.ctx.open_item(full))
        m.addAction(icons.icon("folder"), "Show in folder", lambda: self.ctx.reveal(full))
        m.addAction(icons.icon("copy"), "Copy path", lambda: self.ctx.copy(full, "Path copied"))
        m.addAction(icons.icon("log"), "Copy raw log lines", self._copy_raw)
        m.addAction("Forget earlier tries for this file", lambda: (self.ctx.heal_memory.forget(sel[0]),
                                                                    self.ctx.refresh_stuck(force=True)))
        m.exec(self.table.viewport().mapToGlobal(pos))

    def _show(self):
        sel = self._selected()
        if sel:
            self.ctx.reveal(os.path.join(self.ctx.sync_dir(), sel[0]))

    # ---------------------------------------------------------- conversation
    def _show_rel(self, rel: str):
        self._conv_rel = rel or ""
        self._conv_timer.start(2000)
        self._load_conversation()

    def _select(self):
        sel = self._selected()
        if sel:
            self._show_rel(sel[0])

    def _load_conversation(self):
        rel = self._conv_rel
        if not rel:
            self.f_title.setText("Select a file to see what was sent and what came back.")
            self.conv.setRowCount(0)
            self.b_f_repair.setEnabled(False)
            return
        if not self.isVisible():
            return
        base = self.ctx.sync_dir()
        events = synclog.file_history(base, rel)
        self._conv_events = events
        exists = os.path.exists(os.path.join(base, rel))
        self.f_title.setText(f"{rel}  ({'on this computer' if exists else 'not on this computer right now'})")
        self.conv.setRowCount(max(len(events), 1))
        for r, ev in enumerate(reversed(events)):
            at = QTableWidgetItem(time.strftime("%H:%M:%S", time.localtime(ev.when)) if ev.when else "—")
            if ev.when:
                at.setToolTip(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ev.when)))
            good = ev.code.startswith("2")
            name = {"request": "upload", "result": "check" if good else "fail", "error": "fail",
                    "retry": "restart"}.get(ev.kind, "info")
            color = {"result": OK if good else ERR, "error": ERR, "retry": WARN}.get(ev.kind, MUTED)
            what = QTableWidgetItem(icons.icon(name, color), t(ev.text))
            what.setToolTip(ev.raw)
            self.conv.setItem(r, 0, at)
            self.conv.setItem(r, 1, what)
            self.conv.setItem(r, 2, QTableWidgetItem(ev.code or ""))
        if not events:
            empty = QTableWidgetItem(t("The recent part of the daemon's log has nothing about this file."))
            empty.setFlags(Qt.NoItemFlags)
            self.conv.setItem(0, 0, QTableWidgetItem(""))
            self.conv.setItem(0, 1, empty)
            self.conv.setItem(0, 2, QTableWidgetItem(""))
        self.b_f_repair.setEnabled(exists and not self.ctx.healer.running)

    def _copy_raw(self):
        rel = self._conv_rel or (self._selected() or [""])[0]
        if rel:
            evs = synclog.file_history(self.ctx.sync_dir(), rel)
            self.ctx.copy("\n".join(e.raw for e in evs) or "(nothing in the log)", "Log lines copied")

    # ------------------------------------------------------- unreadable files
    def _load_unreadable(self):
        log = self.ctx.sync_log()
        found = log.find_unreadable() if log is not None else []
        self._unread = found
        self.unread.setRowCount(len(found))
        for r, u in enumerate(found):
            it = QTableWidgetItem(icons.icon("file", MUTED), u.path)
            it.setData(Qt.UserRole, u.path)
            it.setToolTip(u.path)
            self.unread.setItem(r, 0, it)
            self.unread.setItem(r, 1, QTableWidgetItem(u.message))
            self.unread.setItem(r, 2, QTableWidgetItem(str(u.count)))
            self.unread.setItem(r, 3, QTableWidgetItem(t(u.local)))
        for w in self._unread_widgets:
            w.setVisible(bool(found))
        if found:
            fine = sum(1 for u in found if u.local == "Reads fine here")
            self.unread_sum.setText(f"{len(found)} file{'s' if len(found) != 1 else ''} in the last week of the "
                                    f"log. {fine} read fine here; for those, making the daemon read them again "
                                    "usually clears the error.")
        else:
            self.unread_sum.setText("No read errors in the recent daemon log.")

    def _unread_sel(self) -> list[str]:
        rows = sorted({i.row() for i in self.unread.selectedIndexes()})
        return [self.unread.item(r, 0).data(Qt.UserRole) for r in rows]

    def _touch(self):
        base = Path(self.ctx.sync_dir())
        done = 0
        for rel in self._unread_sel() or [u.path for u in self._unread]:
            try:
                synclog.touch(base / rel)
                done += 1
            except OSError as e:
                self.ctx.log("warn", f"Could not touch {rel}: {e}")
        self.ctx.log("info", f"Asked the daemon to read {done} files again")
        self.unread_sum.setText(f"The daemon will read {done} file{'s' if done != 1 else ''} again.")

    def _fix_perm(self):
        import stat
        base = Path(self.ctx.sync_dir())
        for rel in self._unread_sel():
            p = base / rel
            try:
                p.chmod(p.stat().st_mode | stat.S_IRUSR | stat.S_IWUSR)
                self.ctx.log("info", f"Read permission fixed for {rel}")
            except OSError as e:
                QMessageBox.warning(self, "Fix read permission",
                                    f"{rel}: {e}\n\nIf the file belongs to another user, run:\n"
                                    f"sudo chown \"$USER\": \"{p}\"")
        self._load_unreadable()

    def _exclude_folder(self):
        sel = self._unread_sel()
        if not sel:
            return
        folder = os.path.dirname(sel[0])
        if not folder:
            QMessageBox.information(self, "Exclude", "The file is in the top folder; only folders can be excluded.")
            return
        if QMessageBox.question(self, "Exclude its folder",
                                f"Stop syncing the folder {folder}? It stays on Yandex Disk and on this computer, "
                                "but changes are no longer synced.") != QMessageBox.Yes:
            return
        cfg = self.ctx.load_ydconfig()
        if folder not in cfg.exclude_dirs:
            cfg.exclude_dirs.append(folder)
            self.ctx.save_ydconfig(cfg)

    # -------------------------------------------------------------- progress
    def _progress(self):
        e = self.ctx.healer.engine
        for w in self._run_widgets:
            w.setVisible(e is not None)
        if e is None:
            self._refresh_card()
            return
        self.run_title.setText("Repair in progress" if not e.finished else "Last repair")
        self.jobs.setRowCount(len(e.jobs))
        for r, j in enumerate(e.jobs):
            if j.done:
                good = j.result in (heal.FIXED, heal.UNCONFIRMED)
                bad = j.result in (heal.REFUSED, heal.STILL, heal.TIMEOUT)
                ic, col = ("check", OK) if good else ("fail", ERR) if bad else ("info", MUTED)
            else:
                ic, col = "sync", "#5B8DFF"
            it = QTableWidgetItem(icons.icon(ic, col), j.rel)
            it.setData(Qt.UserRole, j.rel)
            it.setToolTip(j.rel)
            self.jobs.setItem(r, 0, it)
            d = QTableWidgetItem(t(j.text))
            d.setToolTip(j.text)
            self.jobs.setItem(r, 1, d)
        text = "\n".join(f"{time.strftime('%H:%M:%S', time.localtime(ts))}  {t(what)}" for ts, what in e.events)
        if self.events.toPlainText() != text:
            self.events.setPlainText(text)
            self.events.verticalScrollBar().setValue(self.events.verticalScrollBar().maximum())
        self._refresh_card()

    def _copy_report(self):
        e = self.ctx.healer.engine
        if e is None:
            return
        lines = [f"{time.strftime('%H:%M:%S', time.localtime(ts))}  {t}" for ts, t in e.events]
        lines += [""] + [f"{j.result or j.state:11} {j.rel}  [{' then '.join(j.tried)}]  {j.text}" for j in e.jobs]
        for j in e.jobs:
            evs = synclog.file_history(self.ctx.sync_dir(), j.rel, limit=40)
            if evs:
                lines += ["", f"daemon log for {j.rel}:"] + [f"  {ev.raw}" for ev in evs]
        self.ctx.copy("\n".join(lines), "Repair report copied")

    def _load_history(self):
        rows = heal.load_history()[:20]
        self.hist.setRowCount(len(rows))
        for r, h in enumerate(rows):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(h.get("time", 0)))
            tag = "  automatic" if h.get("auto") else ""
            tag += "  cancelled" if h.get("cancelled") else ""
            self.hist.setItem(r, 0, QTableWidgetItem(when + tag))
            fixed = list(h.get("fixed", [])) + list(h.get("unconfirmed", []))
            for col, items in ((1, fixed), (2, h.get("failed", []))):
                it = QTableWidgetItem(", ".join(os.path.basename(p) for p in items) or "—")
                it.setToolTip("\n".join(items))
                self.hist.setItem(r, col, it)
            self.hist.setItem(r, 3, QTableWidgetItem(_clock(h.get("seconds", 0))))

    def _done(self, res: dict):
        self._last_result = dict(res, at=time.time())
        self._load_history()
        self._progress()
        self.reload()
