"""The repair engine against a real background fake daemon (see fake_yandex_disk.py)."""
import time

import pytest

from yandexdisk import heal, synclog


def run(engine, timeout=40.0, each=None):
    end = time.time() + timeout
    while engine.tick():
        if each:
            each(engine)
        assert time.time() < end, "repair did not finish\n" + "\n".join(t for _, t in engine.events)
        time.sleep(0.05)
    return engine


def stuck_setup(fake_disk, names=("Docs/a.md",), **env):
    files = {n: "v1\n" for n in names}
    files["Docs/keep.md"] = "keep\n"
    d = fake_disk(files, broken=names, **env)
    for n in names:
        d.break_file(n)
    d.wait_state("error")
    return d


def test_same_name_repair_is_confirmed_by_the_log(fake_disk, state_dirs):
    d = stuck_setup(fake_disk)
    log = synclog.SyncLog(str(d.base))
    assert [s.path for s in log.stuck()] == ["Docs/a.md"]
    assert log.stuck()[0].delta and log.stuck()[0].http == "500"
    e = run(heal.HealEngine(str(d.base), ["Docs/a.md"], log=log))
    assert e.fixed == ["Docs/a.md"], e.events
    assert e.jobs[0].tried == ["same"]
    assert (d.base / "Docs/a.md").read_text() == "v1\nv2\n"
    assert 'PUT "Docs/a.md" 201' in d.core()
    assert d.wait_state("idle") == "idle"
    assert not list((d.base / "Docs").glob("*reupload*"))
    assert not list(heal.PARK_DIR.glob("2*")), "journal must be gone when nothing is out of place"
    assert log.stuck(healed=heal.Memory().healed()) == []
    assert heal.load_history()[0]["fixed"] == ["Docs/a.md"]


def test_falls_back_to_a_fresh_name_when_the_daemon_remembers(fake_disk, state_dirs):
    d = stuck_setup(fake_disk, FAKE_YD_REMEMBER=1)
    e = run(heal.HealEngine(str(d.base), ["Docs/a.md"]))
    assert e.fixed == ["Docs/a.md"], e.events
    assert e.jobs[0].tried == ["same", "fresh"]
    assert (d.base / "Docs/a.md").read_text() == "v1\nv2\n"
    assert not list((d.base / "Docs").glob("*reupload*"))
    assert d.wait_state("idle") == "idle"
    m = heal.Memory()
    assert m.score["same_fail"] == 1 and m.score["fresh_ok"] == 1


def test_learns_to_start_with_the_fresh_name(fake_disk, state_dirs):
    names = ("Docs/a.md", "Docs/b.md", "Docs/c.md")
    d = stuck_setup(fake_disk, names, FAKE_YD_REMEMBER=1)
    run(heal.HealEngine(str(d.base), list(names[:2])))
    assert heal.Memory().prefer == "fresh"
    e = run(heal.HealEngine(str(d.base), [names[2]]))
    assert e.fixed == [names[2]] and e.jobs[0].tried == ["fresh"]


def test_file_refused_even_in_full_is_reported_and_left_in_place(fake_disk, state_dirs):
    d = stuck_setup(fake_disk, FAKE_YD_REFUSE="Docs/a.md")
    e = run(heal.HealEngine(str(d.base), ["Docs/a.md"]))
    assert e.fixed == [] and e.failed == ["Docs/a.md"], e.events
    assert e.jobs[0].result in (heal.REFUSED, heal.STILL)
    assert (d.base / "Docs/a.md").read_text() == "v1\nv2\n"
    assert not list((d.base / "Docs").glob("*reupload*"))


def test_many_files_at_once(fake_disk, state_dirs):
    names = tuple(f"Handoff/p{i}/p{i}_Handoff.md" for i in range(7))
    d = stuck_setup(fake_disk, names)
    t0 = time.time()
    e = run(heal.HealEngine(str(d.base), list(names)), timeout=60)
    assert sorted(e.fixed) == sorted(names), e.events
    assert time.time() - t0 < 30
    assert d.wait_state("idle") == "idle"


def test_deaf_daemon_gets_one_nudge(fake_disk, state_dirs, monkeypatch):
    d = fake_disk({"Docs/a.md": "v1\n"}, broken=["Docs/a.md"], FAKE_YD_DEAF=1, FAKE_YD_RETRY=600)
    d.break_file("Docs/a.md")
    d.run("sync")
    d.wait_state("error")
    monkeypatch.setattr(heal.HealEngine, "NUDGE_AFTER", 1.5)
    nudges = []
    e = heal.HealEngine(str(d.base), ["Docs/a.md"], nudge=lambda: (nudges.append(1), d.run("sync")))
    run(e, timeout=60)
    assert e.fixed == ["Docs/a.md"], e.events
    assert 1 <= len(nudges) <= 2


def test_crash_while_parked_is_recovered(fake_disk, state_dirs):
    d = stuck_setup(fake_disk)
    e = heal.HealEngine(str(d.base), ["Docs/a.md"])
    while e.jobs[0].state != heal.PARKED:
        e.tick()
        time.sleep(0.05)
    assert not (d.base / "Docs/a.md").exists()
    e._lock.release()                                  # the process died here
    assert [items for _, items in heal.pending()] == [["Docs/a.md"]]
    res = heal.recover()
    assert res["restored"] == ["Docs/a.md"]
    assert (d.base / "Docs/a.md").read_text() == "v1\nv2\n"
    assert heal.pending() == []


def test_crash_under_a_temporary_name_is_recovered(fake_disk, state_dirs):
    d = stuck_setup(fake_disk)
    e = heal.HealEngine(str(d.base), ["Docs/a.md"], strategy="fresh")
    while e.jobs[0].state != heal.RENAMED:
        e.tick()
    assert list((d.base / "Docs").glob("a.reupload-*.md"))
    e._lock.release()
    assert heal.recover()["restored"] == ["Docs/a.md"]
    assert (d.base / "Docs/a.md").read_text() == "v1\nv2\n"
    assert not list((d.base / "Docs").glob("*reupload*"))


def test_newer_file_wins_and_the_old_copy_is_kept(fake_disk, state_dirs):
    d = stuck_setup(fake_disk)
    done = []

    def each(engine):
        if engine.jobs[0].state == heal.PARKED and not done:
            d.write("Docs/a.md", "written while the repair ran\n")
            done.append(1)

    e = run(heal.HealEngine(str(d.base), ["Docs/a.md"]), each=each)
    assert e.jobs[0].result == heal.KEPT
    assert (d.base / "Docs/a.md").read_text() == "written while the repair ran\n"
    kept = list(heal.KEPT_DIR.rglob("a.md"))
    assert len(kept) == 1 and kept[0].read_text() == "v1\nv2\n"


def test_cancel_puts_everything_back(fake_disk, state_dirs):
    d = stuck_setup(fake_disk, ("Docs/a.md", "Docs/b.md"))
    e = heal.HealEngine(str(d.base), ["Docs/a.md", "Docs/b.md"])
    while e.jobs[0].state != heal.PARKED:
        e.tick()
        time.sleep(0.05)
    e.cancel()
    assert e.finished and e.cancelled
    assert (d.base / "Docs/a.md").exists() and (d.base / "Docs/b.md").exists()
    assert heal.pending() == []


def test_daemon_stopping_mid_repair_rolls_back(fake_disk, state_dirs):
    d = stuck_setup(fake_disk)
    e = heal.HealEngine(str(d.base), ["Docs/a.md"])
    e.started -= 10
    while e.jobs[0].state != heal.PARKED:
        e.tick()
        time.sleep(0.05)

    class Stopped:
        state = "stopped"
    assert e.tick(Stopped()) is False
    assert (d.base / "Docs/a.md").read_text() == "v1\nv2\n"
    assert "stopped" in e.warning.lower()


def test_only_one_repair_at_a_time(fake_disk, state_dirs):
    d = stuck_setup(fake_disk)
    e = heal.HealEngine(str(d.base), ["Docs/a.md"])
    with pytest.raises(heal.Busy):
        heal.HealEngine(str(d.base), ["Docs/keep.md"])
    assert heal.recover()["busy"] is True
    e.cancel()
    assert heal.recover()["busy"] is False


def test_skips_what_cannot_be_repaired(fake_disk, state_dirs):
    d = stuck_setup(fake_disk)
    e = heal.HealEngine(str(d.base), ["Docs", "nope.md", "../outside.md", ".sync/core.log"])
    assert e.finished and len(e.skipped) == 4 and e.fixed == []


def test_delta_down_every_change_needs_a_repair_and_gets_one(fake_disk, state_dirs):
    """The server refuses every delta: each edit sticks, each repair passes, and the
    automatic policy treats a changed file as a new case (no back-off)."""
    d = fake_disk({"Docs/a.md": "v1\n"}, FAKE_YD_DELTA_DOWN=1)
    mem = heal.Memory()
    for n in range(3):
        d.break_file("Docs/a.md", more=f"edit {n}\n")
        d.wait_state("error")
        sig = heal.signature(str(d.base), "Docs/a.md")
        assert mem.due("Docs/a.md", sig)[0], f"round {n}"
        e = run(heal.HealEngine(str(d.base), ["Docs/a.md"], memory=mem))
        assert e.fixed == ["Docs/a.md"], e.events
        d.wait_state("idle")
        assert not mem.due("Docs/a.md", sig)[0]         # same content: wait before another go


def test_memory_backs_off_and_then_stops(tmp_path):
    m = heal.Memory(tmp_path / "m.json")
    now = 1000.0
    assert m.due("a", "1:1", now) == (True, 0.0, "")
    for i, wait in enumerate([300, 1800, 10800]):
        m.record("a", "1:1", heal.STILL, ["same", "fresh"], now)
        ok, left, _ = m.due("a", "1:1", now + 1)
        assert not ok and wait - 2 <= left <= wait
        now += wait + 1
        assert m.due("a", "1:1", now)[0]
    m.record("a", "1:1", heal.STILL, ["fresh"], now)
    ok, left, why = m.due("a", "1:1", now + 10 ** 6)
    assert not ok and left < 0 and "changes" in why
    assert m.due("a", "2:2", now)[0]                   # the file changed: a new case
    assert m.strategy_for("a", "1:1") == "fresh"


def test_legacy_session_from_older_versions_is_recovered(tmp_path, state_dirs):
    import json
    sync = tmp_path / "disk"
    (sync / "Docs").mkdir(parents=True)
    old = heal.LEGACY_DIR / "20261205-101500"
    (old / "files" / "Docs").mkdir(parents=True)
    (old / "files" / "Docs" / "a.md").write_text("parked by 0.1.1")
    (sync / "Docs" / "b.reupload-1a2b.md").write_text("temp by 0.1.1")
    (old / "manifest.json").write_text(json.dumps({
        "sync_dir": str(sync), "files": ["Docs/a.md", "Docs/b.md"],
        "temp": {"Docs/b.md": "Docs/b.reupload-1a2b.md"}, "created": 1.0, "phase": "out"}))
    res = heal.recover()
    assert sorted(res["restored"]) == ["Docs/a.md", "Docs/b.md"]
    assert (sync / "Docs/a.md").read_text() == "parked by 0.1.1"
    assert (sync / "Docs/b.md").read_text() == "temp by 0.1.1"
    assert not old.exists()


def test_other_disk_means_rename_inside_the_folder(fake_disk, state_dirs, monkeypatch):
    """When the parking place is on another filesystem, moving out would copy the file.
    The engine then renames inside the folder instead, which is always atomic."""
    d = stuck_setup(fake_disk)
    monkeypatch.setattr(heal, "_same_fs", lambda a, b: False)
    e = run(heal.HealEngine(str(d.base), ["Docs/a.md"]))
    assert e.fixed == ["Docs/a.md"] and e.jobs[0].tried == ["fresh"], e.events
    assert heal.kept_dir(str(d.base)) == d.base.parent / ".yandexdisk-kept"
