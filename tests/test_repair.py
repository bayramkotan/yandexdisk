from pathlib import Path

from yandexdisk import repair, status as S

LOG = """61205-104402.657 REDUCE "GitHub_Handoff_Files/isnady/isnady_Handoff.md" retry failed item
61205-104616.560 PUT "Docs/a.md" looking for a delta from 56183b9f to 56bb752d
61205-104616.563 PUT "Docs/a.md" delta
61205-104616.930 PUT "Docs/a.md" 500
61205-104628.451 Core ERROR  ("Server failure") at "Docs/a.md"
61205-104630.000 PUT "Docs/ok.md" 500
61205-104640.000 PUT "Docs/ok.md" 201
""".splitlines()


def test_parse_ts():
    assert repair.parse_ts("61205-104628.451") > 0


def test_status_path_line():
    st = S.parse_status("Synchronization core status: error\nError: server failure\nPath: 'Docs/a.md'\n"
                        "Path to Yandex.Disk directory: '/x'\n")
    assert st.error_path == "Docs/a.md" and st.path == "/x" and st.state == S.ERROR


def test_find_stuck(tmp_path):
    (tmp_path / "Docs").mkdir()
    (tmp_path / "Docs" / "a.md").write_text("x")
    found = repair.find_stuck(str(tmp_path), "Docs/a.md", "server failure", LOG,
                              now=repair.parse_ts("61205-104700.000"))
    paths = [f.path for f in found]
    assert paths[0] == "Docs/a.md" and found[0].current and found[0].http == "500"
    assert "GitHub_Handoff_Files/isnady/isnady_Handoff.md" in paths
    assert "Docs/ok.md" not in paths
    assert found[0].exists


def test_park_and_restore(tmp_path, monkeypatch):
    monkeypatch.setattr(repair, "REUPLOAD_DIR", tmp_path / "parked")
    sync = tmp_path / "disk"
    (sync / "Docs").mkdir(parents=True)
    (sync / "Docs" / "a.md").write_text("hello")
    (sync / "Docs" / "b.md").write_text("bee")
    s = repair.new_session(str(sync))
    moved, skipped = repair.park(s, ["Docs/a.md", "Docs/b.md", "Docs/missing.md"])
    assert moved == ["Docs/a.md", "Docs/b.md"] and skipped == ["Docs/missing.md"]
    assert not (sync / "Docs" / "a.md").exists()
    assert len(repair.load_sessions()) == 1
    (sync / "Docs" / "b.md").write_text("newer")      # something new appeared meanwhile
    restored, renamed = repair.restore(s)
    assert (sync / "Docs" / "a.md").read_text() == "hello"
    assert (sync / "Docs" / "b.md").read_text() == "newer"
    assert renamed == ["Docs/b.md"]
    assert any("restored" in p.name for p in (sync / "Docs").iterdir())
    assert repair.load_sessions() == []


def _fake_env(tmp_path, monkeypatch):
    import stat
    import sys
    src = Path(__file__).with_name("fake_yandex_disk.py")
    exe = tmp_path / "yandex-disk"
    exe.write_text(f"#!/bin/sh\nexec {sys.executable} {src} \"$@\"\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    disk = tmp_path / "disk"
    (disk / "Docs").mkdir(parents=True)
    (disk / "Docs" / "a.md").write_text("handoff v1")
    (disk / "Docs" / "keep.md").write_text("fine")
    env = {"FAKE_YD_STATE": str(tmp_path / "st"), "FAKE_YD_DIR": str(disk), "FAKE_YD_SCAN": "1"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    (tmp_path / "st").write_text("stuck")
    monkeypatch.setattr(repair, "REUPLOAD_DIR", tmp_path / "parked")
    monkeypatch.setattr(repair, "HISTORY", tmp_path / "repairs.json")
    import subprocess

    def status():
        p = subprocess.run([str(exe), "status"], capture_output=True, text=True)
        return S.parse_status(p.stdout, p.returncode)
    status()                         # fake server learns the folder
    (disk / "Docs" / "a.md").write_text("handoff v2")   # local edit the server will refuse
    return disk, status


def test_engine_fixes_refused_file(tmp_path, monkeypatch):
    disk, status = _fake_env(tmp_path, monkeypatch)
    st = status()
    assert st.state == S.ERROR and st.error_path == "Docs/a.md"
    monkeypatch.setattr(repair.RepairEngine, "SETTLE", 0)
    monkeypatch.setattr(repair.RepairEngine, "IDLE_GRACE", 0)
    monkeypatch.setattr(repair.RepairEngine, "ERROR_GRACE", 0)
    eng = repair.RepairEngine(str(disk), ["Docs/a.md"], restart_when_stuck=False)
    for _ in range(20):
        if not eng.tick(status()):
            break
    assert eng.finished and eng.fixed == ["Docs/a.md"], (eng.events, [j.detail for j in eng.jobs.values()])
    assert (disk / "Docs" / "a.md").read_text() == "handoff v2"
    assert not list((disk / "Docs").glob("*reupload*"))
    assert status().state == S.IDLE
    assert repair.load_history()[0]["fixed"] == ["Docs/a.md"]


def test_engine_cancel_puts_back(tmp_path, monkeypatch):
    disk, status = _fake_env(tmp_path, monkeypatch)
    eng = repair.RepairEngine(str(disk), ["Docs/a.md"], restart_when_stuck=False)
    assert not (disk / "Docs" / "a.md").exists()
    eng.cancel()
    assert (disk / "Docs" / "a.md").read_text() == "handoff v2"
    assert eng.finished and eng.cancelled


def test_stale_and_repaired_are_not_stuck(tmp_path, monkeypatch):
    monkeypatch.setattr(repair, "HISTORY", tmp_path / "repairs.json")
    (tmp_path / "Docs").mkdir()
    (tmp_path / "Docs" / "a.md").write_text("x")
    late = repair.parse_ts("61205-104628.451")
    # an hour later nothing new happened: history, not stuck
    assert repair.find_stuck(str(tmp_path), "", "", LOG, now=late + 3600) == []
    # a MOVE 201 after the failure clears it
    moved = LOG + ['61205-104700.000 MOVE "Docs/a.reupload-1.md" "Docs/a.md" 201']
    paths = [f.path for f in repair.find_stuck(str(tmp_path), "", "", moved, now=late + 60)]
    assert "Docs/a.md" not in paths
    # a recorded repair after the failure clears it too
    import json
    (tmp_path / "repairs.json").write_text(json.dumps([{"time": late + 10, "seconds": 5, "fixed": ["Docs/a.md"],
                                                        "failed": [], "skipped": [], "cancelled": False}]))
    paths = [f.path for f in repair.find_stuck(str(tmp_path), "", "", LOG, now=late + 60)]
    assert "Docs/a.md" not in paths
