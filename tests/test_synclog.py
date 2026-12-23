"""Parsing of the daemon's own logs, in the formats seen on a real system."""
import locale
import time

from yandexdisk import status as S
from yandexdisk import synclog

CORE = """61205-104402.657 REDUCE "GitHub_Handoff_Files/isnady/isnady_Handoff.md" retry failed item
61205-104616.560 PUT "Docs/a.md" looking for a delta from 56183b9f to 56bb752d
61205-104616.563 PUT "Docs/a.md" delta
61205-104616.930 PUT "Docs/a.md" 500
61205-104617.100 Queueing "12" <pending "Docs/a.md">
61205-104628.451 Core ERROR  ("Server failure") at "Docs/a.md"
61205-104630.000 PUT "Docs/ok.md" 500
61205-104640.000 PUT "Docs/ok.md" 201
61205-104650.000 PUT "Docs/full.bin" 507
61205-175920.480 DIGEST "Books/Go/Learn To Play Go - Volume 1.pdf" read error  ("3, Element not found")
"""
CLI = """[2532] 2026-Dec-05 10:40:00 - Start log
[2532] 2026-Dec-05 10:44:02 - Core set status: index
[2532] 2026-Dec-05 10:44:03 - Core set status: busy
[2532] 2026-Dec-05 10:44:15 - Core set status: error
[2532] 2026-Dec-05 10:46:16 - Core set status: busy
[2532] 2026-Dec-05 10:46:29 - Core set status: error
"""


def make(tmp_path, core=CORE, cli=CLI):
    (tmp_path / ".sync").mkdir(exist_ok=True)
    (tmp_path / ".sync" / "core.log").write_text(core)
    (tmp_path / ".sync" / "cli.log").write_text(cli)
    (tmp_path / "Docs").mkdir(exist_ok=True)
    (tmp_path / "Docs" / "a.md").write_text("x")
    return synclog.SyncLog(str(tmp_path))


def at(stamp: str) -> float:
    return synclog.core_ts(synclog._RE_CORE.match(stamp + " x"))


def test_timestamps():
    t = at("61205-104628.451")
    tm = time.localtime(t)
    assert (tm.tm_year % 10, tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec) == (6, 12, 5, 10, 46, 28)
    assert abs(t % 1 - 0.451) < 0.001
    m = synclog._RE_CLI.match("[2532] 2026-Dec-05 10:44:15 - Core set status: error")
    assert time.localtime(synclog.cli_ts(m))[:6] == (2026, 12, 5, 10, 44, 15)


def test_month_names_do_not_depend_on_the_locale(tmp_path):
    old = locale.setlocale(locale.LC_TIME)
    try:
        for name in ("tr_TR.UTF-8", "ru_RU.UTF-8", "de_DE.UTF-8"):
            try:
                locale.setlocale(locale.LC_TIME, name)
                break
            except locale.Error:
                continue
        log = make(tmp_path)
        assert [s for _, s in log.transitions] == ["index", "busy", "error", "busy", "error"]
        assert len(log.starts) == 1
    finally:
        locale.setlocale(locale.LC_TIME, old)


def test_status_path_line():
    st = S.parse_status("Synchronization core status: error\nError: server failure\nPath: 'Docs/a.md'\n"
                        "Path to Yandex.Disk directory: '/x'\n")
    assert st.error_path == "Docs/a.md" and st.path == "/x" and st.state == S.ERROR


def test_stuck_files(tmp_path):
    log = make(tmp_path)
    found = log.stuck("Docs/a.md", "server failure", now=at("61205-104700.000"))
    by = {f.path: f for f in found}
    a = by["Docs/a.md"]
    assert found[0] is a and a.current and a.http == "500" and a.delta and a.exists
    assert a.attempts == 1 and a.cycles == 1 and a.reason == "Server failure"
    assert "GitHub_Handoff_Files/isnady/isnady_Handoff.md" in by          # known only from its retry line
    assert "Docs/ok.md" not in by                                         # accepted after the refusal
    assert by["Docs/full.bin"].http == "507" and not by["Docs/full.bin"].delta
    assert not by["Docs/full.bin"].exists


def test_old_failures_are_history(tmp_path):
    log = make(tmp_path)
    assert log.stuck(now=at("61205-104700.000") + 3600) == []


def test_healed_files_are_not_reported_again(tmp_path):
    log = make(tmp_path)
    now = at("61205-104700.000")
    paths = [f.path for f in log.stuck(healed={"Docs/a.md": now}, now=now)]
    assert "Docs/a.md" not in paths


def test_delta_counters_and_verdict(tmp_path):
    log = make(tmp_path)
    assert (log.delta_ok, log.delta_fail, log.full_ok, log.full_fail) == (0, 1, 1, 2)
    assert "Every delta upload" in log.delta_verdict()


def test_follows_appended_lines(tmp_path):
    log = make(tmp_path)
    assert not log.poll()
    with open(tmp_path / ".sync" / "core.log", "a") as fh:
        fh.write('61205-105000.000 PUT "Docs/a.md" 201\n61205-105001')       # second line still being written
    assert log.poll()
    assert not log.track("Docs/a.md").failing
    with open(tmp_path / ".sync" / "core.log", "a") as fh:
        fh.write('.000 PUT "Docs/b.md" 500\n')
    assert log.poll() and log.track("Docs/b.md").failing


def test_survives_log_rotation(tmp_path):
    log = make(tmp_path)
    (tmp_path / ".sync" / "core.log").write_text('61205-110000.000 PUT "Docs/new.md" 500\n')
    assert log.poll() and log.track("Docs/new.md").failing


def test_pass_detection(tmp_path):
    log = make(tmp_path)
    m = synclog._RE_CLI.match
    t = synclog.cli_ts(m("[1] 2026-Dec-05 10:44:02 - x"))
    assert log.pass_since(t)                      # index 10:44:02 ... error 10:44:15
    assert log.pass_since(t + 100)                # busy 10:46:16 ... error 10:46:29
    assert not log.pass_since(t + 136)            # 10:46:18: only the end of a pass after this
    assert not log.working()


def test_stop_by_client_is_told_apart_from_a_crash(tmp_path):
    log = make(tmp_path)
    assert not log.stopped_by_client()
    with open(tmp_path / ".sync" / "cli.log", "a") as fh:
        fh.write("[2532] 2026-Dec-05 11:14:33 - Daemon stop by client\n[2532] 2026-Dec-05 11:14:33 - Stop log\n")
    log.poll()
    assert log.stopped_by_client()
    with open(tmp_path / ".sync" / "cli.log", "a") as fh:
        fh.write("[2600] 2026-Dec-05 11:20:00 - Start log\n")
    log.poll()
    assert not log.stopped_by_client()


def test_watched_paths(tmp_path):
    log = make(tmp_path)
    log.watch(["Docs/z.md"])
    with open(tmp_path / ".sync" / "core.log", "a") as fh:
        fh.write('61205-120000.000 Ending "9" <upload of "Docs/z.md"> : removed\n')
    log.poll()
    assert log.mentioned_since("Docs/z.md", at("61205-115959.000"))
    assert not log.mentioned_since("Docs/z.md", at("61205-120001.000"))


def test_file_history(tmp_path):
    make(tmp_path)
    evs = synclog.file_history(str(tmp_path), "Docs/a.md")
    kinds = [e.kind for e in evs]
    assert kinds == ["request", "request", "result", "info", "error"]
    assert evs[2].code == "500" and "server failure" in evs[2].text
    assert "gave up" in evs[-1].text


def test_unreadable_files(tmp_path):
    log = make(tmp_path)
    found = log.find_unreadable(max_age=10 ** 9)
    assert len(found) == 1 and found[0].message == "3, Element not found"
    assert found[0].local == "Not on this computer any more"
    p = tmp_path / "ok.txt"
    p.write_text("x")
    assert synclog.check_readable(p) == "Reads fine here"


def test_index_stats(tmp_path):
    tm = time.localtime()
    mon = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[tm.tm_mon - 1]
    stamp = f"{tm.tm_year}-{mon}-{tm.tm_mday:02d} {tm.tm_hour:02d}:{tm.tm_min:02d}:00"
    cli = "".join(f"[1] {stamp} - Core set status: index\n" for _ in range(8)) + f"[1] {stamp} - Start log\n"
    log = make(tmp_path, cli=cli)
    assert log.index_stats(1.0) == {"index": 8, "restarts": 1, "hours": 1.0}
