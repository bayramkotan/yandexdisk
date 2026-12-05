from __future__ import annotations

import os
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ... import icons, repair
from ..widgets import Page, StatusDot, ago, button, label, row
from .settings_pages import _check as _check_setting


class StuckPage(Page):
    key = "stuck"
    title = "Stuck files"
    lead = ("Files the Yandex server keeps refusing. The daemon sends a changed file as a delta against the "
            "copy on the server; when the server rejects it, sync stays in error. A repair takes the file out "
            "so the old copy leaves the server, uploads it fresh under a temporary name the daemon has never "
            "seen, then gives it its own name back.")
    icon_name = "warn"

    def build(self):
        ctx = self.ctx
        # leftover parked files from an interrupted repair
        self.leftover = QFrame()
        self.leftover.setObjectName("BannerErr")
        lh = QHBoxLayout(self.leftover)
        lh.setContentsMargins(14, 10, 14, 10)
        self.leftover_text = label("", wrap=True)
        b_restore = button("Put them back", "restart")
        b_restore.clicked.connect(self._restore_leftovers)
        lh.addWidget(self.leftover_text, 1)
        lh.addWidget(b_restore)
        self.body.addWidget(self.leftover)

        from PySide6.QtWidgets import QCheckBox
        self.cb_auto = QCheckBox("Repair stuck files automatically")
        self.cb_auto.setChecked(bool(ctx.settings["auto_repair"]))
        self.cb_auto.toggled.connect(lambda v: ctx.settings.set("auto_repair", bool(v)))
        ctx.settingChanged.connect(lambda k, v: k == "auto_repair" and self.cb_auto.setChecked(bool(v)))
        b_more = button("Repair settings", kind="Flat")
        b_more.clicked.connect(lambda: ctx.show_page("general"))
        self.body.addLayout(row(self.cb_auto, b_more))
        self.summary = label("", "StatValue")
        self.body.addWidget(self.summary)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["File", "Problem", "Last failure", "Failures", ""])
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.table.itemSelectionChanged.connect(self._select)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(240)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for i in (1, 2, 3, 4):
            hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        hh.setHighlightSections(False)
        self.body.addWidget(self.table)

        self.b_all = button("Repair all", "upload", "Primary")
        self.b_all.clicked.connect(lambda: self._run(all_rows=True))
        self.b_one = button("Repair all, one by one", "upload",
                            tip="Repair the files one after another, so you see each result on its own")
        self.b_one.clicked.connect(lambda: self._run(all_rows=True, one_by_one=True))
        self.b_sel = button("Repair selected", "upload")
        self.b_sel.clicked.connect(lambda: self._run(all_rows=False))
        self.b_show = button("Show in folder", "folder")
        self.b_show.clicked.connect(self._show)
        self.b_refresh = button("Check again", "sync")
        self.b_refresh.clicked.connect(lambda: ctx.refresh_stuck(force=True))
        self.body.addLayout(row(self.b_all, self.b_one, self.b_sel, self.b_show, None, self.b_refresh,
                                stretch_last=True))

        self.body.addWidget(label("Your files are never deleted. During the repair they wait in "
                                  f"{repair.REUPLOAD_DIR} and the old copies on Yandex Disk go to the Trash.",
                                  "Faint", wrap=True))
        # files the daemon cannot read (DIGEST read error)
        ubox = self.section("Files the daemon can't read",
                            "The daemon must read a file to fingerprint it before syncing. When reading fails it "
                            "keeps retrying and indexing. Each file is also test-read here, so you can see "
                            "whether the problem is the file or the daemon.")
        self.unread_sum = label("", "Muted")
        ubox.addWidget(self.unread_sum)
        self.unread = QTableWidget(0, 4)
        self.unread.setHorizontalHeaderLabels(["File", "The daemon says", "Times", "Read test here"])
        self.unread.verticalHeader().hide()
        self.unread.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.unread.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.unread.setShowGrid(False)
        self.unread.setMinimumHeight(160)
        uh = self.unread.horizontalHeader()
        uh.setSectionResizeMode(0, QHeaderView.Stretch)
        for k in (1, 2, 3):
            uh.setSectionResizeMode(k, QHeaderView.ResizeToContents)
        ubox.addWidget(self.unread)
        b_touch = button("Make the daemon read it again", "sync",
                         tip="Gives the file a new modification time, so the daemon reads it from scratch")
        b_touch.clicked.connect(self._touch)
        b_perm = button("Fix read permission", "key")
        b_perm.clicked.connect(self._fix_perm)
        b_excl = button("Exclude its folder", "exclude")
        b_excl.clicked.connect(self._exclude_folder)
        b_ushow = button("Show in folder", "folder")
        b_ushow.clicked.connect(lambda: self._unread_sel() and self.ctx.reveal(
            os.path.join(self.ctx.sync_dir(), self._unread_sel()[0])))
        b_uscan = button("Check again", "sync")
        b_uscan.clicked.connect(self._load_unreadable)
        ubox.addLayout(row(b_touch, b_perm, b_excl, b_ushow, None, b_uscan, stretch_last=True))

        # what the daemon sent and what came back, for the selected file
        fbox = self.section("Selected file",
                            "Everything the daemon logged about this file: what it sent to the server and what "
                            "came back. Updates live.")
        self.f_title = label("Select a file above to see its conversation with the server.", "Muted", wrap=True,
                             select=True)
        fbox.addWidget(self.f_title)
        self.conv = QTableWidget(0, 3)
        self.conv.setHorizontalHeaderLabels(["Time", "What happened", "HTTP"])
        self.conv.verticalHeader().hide()
        self.conv.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.conv.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.conv.setShowGrid(False)
        self.conv.setMinimumHeight(200)
        ch = self.conv.horizontalHeader()
        ch.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        ch.setSectionResizeMode(1, QHeaderView.Stretch)
        ch.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        fbox.addWidget(self.conv)
        self.b_f_repair = button("Repair this file", "upload", "Primary")
        self.b_f_repair.clicked.connect(self._repair_selected_one)
        self.b_f_raw = button("Copy raw log lines", "copy")
        self.b_f_raw.clicked.connect(self._copy_raw)
        self.b_f_open = button("Open", "file")
        self.b_f_open.clicked.connect(lambda: getattr(self, "_conv_rel", "") and self.ctx.open_item(
            os.path.join(self.ctx.sync_dir(), self._conv_rel)))
        fbox.addLayout(row(self.b_f_repair, self.b_f_raw, self.b_f_open))
        self._conv_events = []
        self._conv_timer = QTimer(self)
        self._conv_timer.timeout.connect(self._load_conversation)

        from PySide6.QtWidgets import QCheckBox, QPlainTextEdit
        opt = _check_setting(ctx, "repair_restart_daemon",
                             "Restart the daemon during a repair to skip its two-minute retry delay")
        self.body.addWidget(opt)

        # progress of a running repair
        box = self.section("Progress")
        top = QHBoxLayout()
        self.elapsed = label("No repair is running.", "StatValue")
        self.daemon_lbl = label("", "Muted")
        self.b_cancel = button("Cancel and put the files back", "stop", "Danger")
        self.b_cancel.clicked.connect(self._cancel)
        self.b_cancel.hide()
        top.addWidget(self.elapsed)
        top.addSpacing(14)
        top.addWidget(self.daemon_lbl, 1)
        top.addWidget(self.b_cancel)
        self.b_report = button("Copy repair report", "copy")
        self.b_report.clicked.connect(self._copy_report)
        self.b_report.hide()
        top.addWidget(self.b_report)
        box.addLayout(top)
        self.steps = []
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        for i, text in enumerate(repair.PHASES[:4]):
            dot = StatusDot(10)
            dot.set_state("stopped")
            lb = label(f"{i + 1}. {text}", "Muted")
            grid.addWidget(dot, i, 0, Qt.AlignVCenter)
            grid.addWidget(lb, i, 1)
            self.steps.append((dot, lb))
        grid.setColumnStretch(1, 1)
        box.addLayout(grid)
        self.jobs = QTableWidget(0, 2)
        self.jobs.setHorizontalHeaderLabels(["File", "Where it is now"])
        self.jobs.verticalHeader().hide()
        self.jobs.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.jobs.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.jobs.setSelectionMode(QAbstractItemView.SingleSelection)
        self.jobs.setWordWrap(True)
        self.jobs.setToolTip("Click a file to see its conversation with the server")
        self.jobs.itemClicked.connect(lambda it: self._show_rel(self.jobs.item(it.row(), 0).data(Qt.UserRole)))
        self.jobs.setShowGrid(False)
        self.jobs.setMinimumHeight(150)
        jh = self.jobs.horizontalHeader()
        jh.setSectionResizeMode(0, QHeaderView.Stretch)
        jh.setSectionResizeMode(1, QHeaderView.Stretch)
        box.addWidget(self.jobs)
        self.events = QPlainTextEdit()
        self.events.setReadOnly(True)
        self.events.setObjectName("Mono")
        self.events.setMaximumHeight(150)
        self.events.setPlaceholderText("What the repair does and what the daemon reports appears here.")
        box.addWidget(self.events)
        self.detail = label("", "Faint", wrap=True, select=True)
        box.addWidget(self.detail)

        hbox = self.section("Recent repairs")
        self.hist = QTableWidget(0, 4)
        self.hist.setHorizontalHeaderLabels(["When", "Fixed", "Still failing", "Took"])
        self.hist.verticalHeader().hide()
        self.hist.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.hist.setShowGrid(False)
        self.hist.setMinimumHeight(120)
        hh2 = self.hist.horizontalHeader()
        for k in range(4):
            hh2.setSectionResizeMode(k, QHeaderView.Stretch if k in (1, 2) else QHeaderView.ResizeToContents)
        hbox.addWidget(self.hist)

        self._clock = QTimer(self)
        self._clock.timeout.connect(self._progress)
        ctx.stuckChanged.connect(self.reload)
        ctx.repairer.changed.connect(self._progress)
        ctx.repairer.finished.connect(self._done)
        ctx.daemon.statusChanged.connect(lambda st: self.daemon_lbl.setText(
            f"Daemon: {st.title.lower()}" + (f", at {st.error_path}" if st.error_path else "")))
        self.reload(ctx.stuck)

    # ------------------------------------------------------------------ data
    def _load_unreadable(self):
        found = repair.find_unreadable(self.ctx.sync_dir())
        self._unread = found
        self.unread.setRowCount(len(found))
        for r, u in enumerate(found):
            it = QTableWidgetItem(icons.icon("file", "#8D95A3"), u.path)
            it.setData(Qt.UserRole, u.path)
            it.setToolTip(u.path)
            self.unread.setItem(r, 0, it)
            self.unread.setItem(r, 1, QTableWidgetItem(u.message))
            self.unread.setItem(r, 2, QTableWidgetItem(str(u.count)))
            self.unread.setItem(r, 3, QTableWidgetItem(u.local))
        fine = sum(1 for u in found if u.local == "Reads fine here")
        if found:
            self.unread_sum.setText(f"{len(found)} files in the recent log. {fine} of them read fine here: for "
                                    "those, 'Make the daemon read it again' usually clears the error.")
        else:
            self.unread_sum.setText("No read errors in the recent daemon log.")

    def _unread_sel(self) -> list[str]:
        rows = sorted({i.row() for i in self.unread.selectedIndexes()})
        return [self.unread.item(r, 0).data(Qt.UserRole) for r in rows]

    def _touch(self):
        base = self.ctx.sync_dir()
        done = 0
        for rel in self._unread_sel() or [u.path for u in getattr(self, "_unread", [])]:
            try:
                repair.touch(Path(base) / rel)
                done += 1
            except OSError as e:
                self.ctx.log("warn", f"Could not touch {rel}: {e}")
        self.ctx.log("info", f"Asked the daemon to read {done} files again")
        QMessageBox.information(self, "Read again", f"{done} files will be read again by the daemon.")

    def _fix_perm(self):
        import stat
        base = self.ctx.sync_dir()
        for rel in self._unread_sel():
            p = Path(base) / rel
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
            QMessageBox.information(self, "Exclude", "The file is in the root folder; only folders can be excluded.")
            return
        if QMessageBox.question(self, "Exclude its folder",
                                f"Stop syncing the folder {folder}? It stays on Yandex Disk and on this computer, "
                                "but changes are no longer synced.") != QMessageBox.Yes:
            return
        cfg = self.ctx.load_ydconfig()
        if folder not in cfg.exclude_dirs:
            cfg.exclude_dirs.append(folder)
            self.ctx.save_ydconfig(cfg)

    def on_show(self):
        self._load_unreadable()
        self._load_history()
        self._progress()
        self.cb_auto.setChecked(bool(self.ctx.settings["auto_repair"]))
        self.ctx.refresh_stuck(force=True)

    def reload(self, stuck=None):
        stuck = self.ctx.stuck if stuck is None else stuck
        sessions = repair.load_sessions()
        if sessions and not self.ctx.repairer.running:
            n = sum(len(s.parked()) for s in sessions)
            self.leftover_text.setText(f"{n} files are still parked from an earlier repair that did not finish. "
                                       "Put them back into your Yandex Disk folder.")
            self.leftover.show()
        else:
            self.leftover.hide()
        self.table.setRowCount(len(stuck))
        for r, sf in enumerate(stuck):
            name = QTableWidgetItem(icons.icon("warn" if sf.current else "file", "#E0A526" if sf.current else "#8D95A3"),
                                    sf.path)
            name.setData(Qt.UserRole, sf.path)
            name.setToolTip(sf.path + ("" if sf.exists else "\nNot found on this computer"))
            self.table.setItem(r, 0, name)
            prob = sf.reason + (f" (HTTP {sf.http})" if sf.http and sf.http not in sf.reason else "")
            self.table.setItem(r, 1, QTableWidgetItem(prob or "Upload failed"))
            when = QTableWidgetItem(ago(sf.last_seen) if sf.last_seen else "—")
            if sf.last_seen:
                when.setToolTip(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sf.last_seen)))
            self.table.setItem(r, 2, when)
            self.table.setItem(r, 3, QTableWidgetItem(str(sf.attempts or "—")))
            rb = button("Repair", "upload")
            rb.setMinimumWidth(96)
            self.table.setRowHeight(r, 38)
            rb.setEnabled(sf.exists and not self.ctx.repairer.running)
            rb.setToolTip("Repair only this file" if sf.exists else "Not on this computer")
            rb.clicked.connect(lambda _=False, p=sf.path: self._start([p]))
            self.table.setCellWidget(r, 4, rb)
        if stuck:
            self.summary.setText(f"{len(stuck)} file{'' if len(stuck) == 1 else 's'} can't upload")
        else:
            self.summary.setText("No stuck files. Everything the daemon tried to upload went through.")
        busy = self.ctx.repairer.running
        for b in (self.b_all, self.b_one, self.b_sel):
            b.setEnabled(bool(stuck) and not busy)

    def _selected(self) -> list[str]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.table.item(r, 0).data(Qt.UserRole) for r in rows]

    # --------------------------------------------------------------- actions
    def _run(self, all_rows: bool, one_by_one: bool = False):
        paths = [sf.path for sf in self.ctx.stuck if sf.exists] if all_rows else self._selected()
        if not paths:
            return
        if one_by_one:
            return self._start(paths, one_by_one=True, ask=True)
        names = "\n".join(paths[:12]) + (f"\n… and {len(paths) - 12} more" if len(paths) > 12 else "")
        if QMessageBox.question(self, "Repair files",
                                f"Repair {len(paths)} files?\n\n{names}\n\n"
                                "They are moved out of the Yandex Disk folder for a moment and put back. "
                                "The old copies on the server go to the Trash.") != QMessageBox.Yes:
            return
        self._start(paths)

    def _start(self, paths: list[str], one_by_one: bool = False, ask: bool = False):
        if ask and QMessageBox.question(self, "Repair one by one",
                                        f"Repair {len(paths)} files one after another?") != QMessageBox.Yes:
            return
        err = self.ctx.repairer.start(paths, one_by_one=one_by_one)
        if err:
            QMessageBox.warning(self, "Repair", err)
            return
        for b in (self.b_all, self.b_one, self.b_sel):
            b.setEnabled(False)
        self.reload()
        self._progress()

    def _repair_selected_one(self):
        sel = [getattr(self, "_conv_rel", "")] if getattr(self, "_conv_rel", "") else self._selected()
        if sel:
            self._start(sel[:1])

    def _menu(self, pos):
        sel = self._selected()
        if not sel:
            return
        from PySide6.QtWidgets import QMenu
        full = os.path.join(self.ctx.sync_dir(), sel[0])
        m = QMenu(self)
        m.addAction(icons.icon("upload"), "Repair this file", lambda: self._start(sel[:1]))
        if len(sel) > 1:
            m.addAction(icons.icon("upload"), f"Repair these {len(sel)} files", lambda: self._start(sel))
            m.addAction(icons.icon("upload"), f"Repair these {len(sel)} one by one",
                        lambda: self._start(sel, one_by_one=True))
        m.addSeparator()
        m.addAction(icons.icon("file"), "Open", lambda: self.ctx.open_item(full))
        m.addAction(icons.icon("folder"), "Show in folder", lambda: self.ctx.reveal(full))
        m.addAction(icons.icon("copy"), "Copy path", lambda: self.ctx.copy(full, "Path copied"))
        m.addAction(icons.icon("log"), "Copy raw log lines", self._copy_raw)
        m.exec(self.table.viewport().mapToGlobal(pos))

    def _show_rel(self, rel: str):
        self._conv_rel = rel
        self._conv_timer.start(3000)
        self._load_conversation()

    def _select(self):
        sel = self._selected()
        self._conv_rel = sel[0] if sel else ""
        if sel:
            self._conv_timer.start(3000)
        else:
            self._conv_timer.stop()
        self._load_conversation()

    def _load_conversation(self):
        rel = getattr(self, "_conv_rel", "")
        sel = [rel] if rel else []
        if not sel or not self.isVisible():
            if not sel:
                self.f_title.setText("Select a file above to see its conversation with the server.")
                self.conv.setRowCount(0)
            return
        rel = sel[0]
        events = repair.file_history(self.ctx.sync_dir(), rel)
        self._conv_events = events
        sf = next((s for s in self.ctx.stuck if s.path == rel), None)
        exists = os.path.exists(os.path.join(self.ctx.sync_dir(), rel))
        bits = [rel, "on this computer" if exists else "not on this computer"]
        if events:
            bits.append(f"{len(events)} log lines")
        self.f_title.setText("  —  ".join(bits))
        colors = {"error": "#EE5A5E", "result": None, "retry": "#E0A526"}
        self.conv.setRowCount(len(events))
        for r, ev in enumerate(reversed(events)):
            t = QTableWidgetItem(time.strftime("%H:%M:%S", time.localtime(ev.when)) if ev.when else "—")
            t.setToolTip(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ev.when)) if ev.when else "")
            what = QTableWidgetItem(icons.icon({"request": "upload", "result": "check" if ev.code.startswith("2")
                                                else "fail", "error": "fail", "retry": "restart"}.get(ev.kind, "info"),
                                               {"result": "#2FB487" if ev.code.startswith("2") else "#EE5A5E"}.get(
                                                   ev.kind, colors.get(ev.kind) or "#8D95A3")), ev.text)
            what.setToolTip(ev.raw)
            self.conv.setItem(r, 0, t)
            self.conv.setItem(r, 1, what)
            self.conv.setItem(r, 2, QTableWidgetItem(ev.code or ""))
        if not events:
            self.conv.setRowCount(1)
            empty = QTableWidgetItem("The daemon's log has nothing about this file in its recent part.")
            empty.setFlags(Qt.NoItemFlags)
            self.conv.setItem(0, 1, empty)
        self.b_f_repair.setEnabled(exists and not self.ctx.repairer.running)

    def _copy_raw(self):
        sel = [getattr(self, "_conv_rel", "")] if getattr(self, "_conv_rel", "") else self._selected()
        if sel:
            evs = repair.file_history(self.ctx.sync_dir(), sel[0])
            self.ctx.copy("\n".join(e.raw for e in evs) or "(nothing in the log)", "Log lines copied")

    def _show(self):
        sel = self._selected()
        if sel:
            self.ctx.reveal(os.path.join(self.ctx.sync_dir(), sel[0]))

    def _restore_leftovers(self):
        restored, renamed = 0, 0
        for s in repair.load_sessions():
            r, n = repair.restore(s)
            restored += len(r)
            renamed += len(n)
        msg = f"Put back {restored} files."
        if renamed:
            msg += f" {renamed} came back with a '(restored …)' suffix because a newer file had the same name."
        self.ctx.log("info", msg)
        QMessageBox.information(self, "Parked files", msg)
        self.reload()

    # -------------------------------------------------------------- progress
    def _progress(self):
        e = self.ctx.repairer.engine
        if e is None:
            return
        running = not e.finished
        self.b_cancel.setVisible(running)
        self.b_report.setVisible(True)
        if running and not self._clock.isActive():
            self._clock.start(1000)
        elif not running:
            self._clock.stop()
        m, sec = divmod(int(e.elapsed), 60)
        self.elapsed.setText(("Repairing, " if running else "Finished in ") + f"{m}:{sec:02d}")
        for i, (dot, lb) in enumerate(self.steps):
            state = "idle" if e.phase > i else ("busy" if e.phase == i and running else "stopped")
            dot.set_state(state)
            lb.setObjectName("StatValue" if state == "busy" else ("" if state == "idle" else "Muted"))
            lb.style().unpolish(lb)
            lb.style().polish(lb)
        jobs = list(e.jobs.values())
        self.jobs.setRowCount(len(jobs))
        colors = {"done": "#2FB487", "failed": "#EE5A5E"}
        for r, j in enumerate(jobs):
            it = QTableWidgetItem(icons.icon("check" if j.step == "done" else "fail" if j.step == "failed" else "sync",
                                             colors.get(j.step, "#8D95A3")), j.rel)
            it.setToolTip("\n".join(j.seen[-12:]) or j.rel)
            it.setData(Qt.UserRole, j.rel)
            self.jobs.setItem(r, 0, it)
            d = QTableWidgetItem(j.detail)
            d.setToolTip("\n".join(j.seen) or j.detail)
            self.jobs.setItem(r, 1, d)
        text = "\n".join(e.events)
        if self.events.toPlainText() != text:
            self.events.setPlainText(text)
            self.events.verticalScrollBar().setValue(self.events.verticalScrollBar().maximum())
        busy = self.ctx.repairer.running
        for b in (self.b_all, self.b_one, self.b_sel):
            b.setEnabled(bool(self.ctx.stuck) and not busy)
        k, n = self.ctx.repairer.position
        if running and n > 1:
            self.elapsed.setText(self.elapsed.text() + f"  —  file {k} of {n}")

    def _copy_report(self):
        e = self.ctx.repairer.engine
        if e is None:
            return
        lines = list(e.events) + [""] + [f"{j.step:9} {j.rel}  {j.detail}" for j in e.jobs.values()]
        for j in e.jobs.values():
            if j.seen:
                lines += ["", f"daemon log for {j.rel}:"] + [f"  {s}" for s in j.seen]
        self.ctx.copy("\n".join(lines), "Repair report copied")

    def _cancel(self):
        if QMessageBox.question(self, "Cancel the repair",
                                "Stop the repair and put every file back under its own name?") == QMessageBox.Yes:
            self.ctx.repairer.cancel()

    def _load_history(self):
        rows = repair.load_history()[:20]
        self.hist.setRowCount(len(rows))
        for r, h in enumerate(rows):
            self.hist.setItem(r, 0, QTableWidgetItem(time.strftime("%Y-%m-%d %H:%M", time.localtime(h["time"]))
                                                     + ("  (cancelled)" if h.get("cancelled") else "")))
            self.hist.setItem(r, 1, QTableWidgetItem(", ".join(os.path.basename(p) for p in h["fixed"]) or "—"))
            self.hist.setItem(r, 2, QTableWidgetItem(", ".join(os.path.basename(p) for p in h["failed"]) or "—"))
            m, sec = divmod(int(h.get("seconds", 0)), 60)
            self.hist.setItem(r, 3, QTableWidgetItem(f"{m}:{sec:02d}"))

    def _done(self, res: dict):
        fixed, still = res["fixed"], res["still"]
        def n(k, word="file"):
            return f"{k} {word}{'' if k == 1 else 's'}"
        parts = []
        if fixed:
            parts.append(f"{n(len(fixed))} uploaded fresh.")
        if still:
            parts.append(f"{n(len(still))} still {'fails' if len(still) == 1 else 'fail'}: " + ", ".join(still[:5]))
        if res.get("skipped"):
            parts.append(f"{n(len(res['skipped']))} skipped because {'it is' if len(res['skipped']) == 1 else 'they are'} "
                         "not on this computer.")
        if res.get("renamed"):
            parts.append(f"{n(len(res['renamed']))} came back with a '(restored …)' suffix.")
        if res.get("warning"):
            parts.append(res["warning"])
        text = " ".join(parts) or "Nothing to do."
        self.detail.setText(text)
        self._load_history()
        self.ctx.notify("Stuck files", text, "warn" if still else "info", force=True)
        self.ctx.refresh_stuck(force=True)
