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
    found = repair.find_stuck(str(tmp_path), "Docs/a.md", "server failure", LOG)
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
