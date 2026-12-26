"""The whole disk, folders left out, taking over the daemon's folder, and looking without listing."""
import os
import subprocess
import sys
import time

import pytest
from conftest import Pair

from yandexdisk_engine import api, engine, plan, store


@pytest.fixture
def disk(fake, tmp_path):
    """The folder of Yandex's daemon, with its settings, next to the pretend Yandex Disk."""
    base = tmp_path / "Yandex.Disk"
    base.mkdir()
    conf = tmp_path / "cfg" / "yandex-disk"
    conf.mkdir(parents=True)
    (conf / "config.cfg").write_text(f'auth="x"\ndir="{base}"\nexclude-dirs="Books, Tools,Work/Big"\n')
    return base


def whole(fake, base):
    p = Pair.__new__(Pair)
    p.fake, p.local, p.client = fake, base, api.Client(pause=0.02)
    p.cfg = engine.setup(str(base), "/", p.client)
    p.cfg.settle_seconds = 0
    p.cfg.save()
    return p


def test_the_whole_disk_without_the_daemons_left_out_folders(fake, disk):
    fake.put("/a.txt", "a")
    fake.put("/Books/b.txt", "stays there")
    fake.put("/Work/Big/c.txt", "stays there")
    fake.put("/Work/Tools/d.txt", "another Tools")
    (disk / "here.txt").write_text("h")
    (disk / "Tools").mkdir()
    (disk / "Tools/local.txt").write_text("stays here")
    p = whole(fake, disk)
    assert p.cfg.exclude == ["Books", "Tools", "Work/Big"]
    assert p.sync(), p.status
    assert p.files() == {"a.txt": "a", "here.txt": "h", "Work/Tools/d.txt": "another Tools",
                         "Tools/local.txt": "stays here"}
    assert "/here.txt" in fake.tree and "/Tools" not in fake.tree and "/Books/b.txt" in fake.tree


def test_names_typed_for_the_daemons_folders_become_paths(fake, disk):
    cfg = store.Config.load()
    cfg.put("ignore", ["*.part", "Books", "Tools"])
    cfg.save()
    assert whole(fake, disk).cfg.ignore == ["*.part"]


def test_leaving_a_folder_out_later_deletes_nothing_and_it_can_come_back(pair, fake):
    pair.write("Big/a.txt", "1")
    pair.write("b.txt", "1")
    assert pair.sync()
    pair.cfg.put("exclude", "Big")
    pair.cfg.save()
    assert pair.sync() and pair.same() and len(pair.files()) == 2
    fake.put("/t/Big/new.txt", "2")
    pair.write("Big/a.txt", "changed")
    assert pair.sync()
    assert "Big/new.txt" not in pair.files() and fake.files()["Big/a.txt"] == "1"
    pair.cfg.put("exclude", [])
    pair.cfg.save()
    assert pair.sync()                                    # both versions of a.txt are kept
    assert pair.same() and set(pair.files().values()) == {"1", "2", "changed"}


def test_deleting_a_folder_spares_what_is_left_out_inside_it(pair, fake):
    pair.cfg.put("exclude", "W/Big")
    pair.cfg.save()
    pair.write("W/a.txt", "1")
    fake.put("/t/W/Big/x.bin", "x")
    assert pair.sync()
    import shutil
    shutil.rmtree(pair.local / "W")
    assert pair.sync(), pair.status
    assert fake.files() == {"W/Big/x.bin": "x"} and fake.trash == ["/t/W/a.txt"]


def test_leftovers_go_along_with_their_folder(pair, fake):
    pair.write("d/a.txt", "1")
    assert pair.sync()
    pair.write("d/.directory", "junk")
    fake.rm("/t/d")
    assert pair.sync(), pair.status
    assert not (pair.local / "d").exists() and sorted(pair.trash()) == [".directory", "a.txt"]


def test_taking_over_prefers_the_newer_version_and_keeps_the_other(fake, disk):
    (disk / "note.md").write_text("newer here")
    fake.put("/note.md", "old there")
    fake.modified["/note.md"] = "2020-01-01T00:00:00+00:00"
    (disk / "web.md").write_text("old here")
    os.utime(disk / "web.md", (1e9, 1e9))
    fake.put("/web.md", "newer there")
    fake.modified["/web.md"] = "2025-01-01T00:00:00+00:00"
    p = whole(fake, disk)
    prev = p.engine().preview()
    assert {(a["do"], a["path"]) for a in prev["actions"]} == {("replace", "note.md"), ("download", "web.md")}
    assert fake.tree["/note.md"] == b"old there"
    assert p.sync(), p.status
    assert p.files() == {"note.md": "newer here", "web.md": "newer there"}
    assert fake.tree["/note.md"] == b"newer here"
    kept = {f.name: f.read_text() for f in (disk / engine.PRIVATE / "trash").rglob("*") if f.is_file()}
    assert kept == {"note.md.from-yandex-disk": "old there", "web.md": "old here"}


def test_the_daemons_folder_only_goes_with_its_own_place(fake, disk):
    with pytest.raises(engine.Refused):
        engine.check_pair(str(disk), "/somewhere")
    with pytest.raises(engine.Refused):
        engine.check_pair(str(disk / "Sub"), "/")
    assert engine.check_pair(str(disk / "Sub"), "/Sub")[1] == "/Sub"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the daemon exists on Linux only")
def test_never_next_to_a_running_daemon(fake, disk, tmp_path):
    p = whole(fake, disk)
    assert p.sync()
    fakebin = tmp_path / "yandex-disk"
    fakebin.write_text("#!/bin/sh\nread line\n")          # stays until its input ends
    fakebin.chmod(0o755)
    e = p.engine()
    d = subprocess.Popen([str(fakebin)], stdin=subprocess.PIPE)
    try:
        time.sleep(0.2)
        assert engine.daemon_running()
        (disk / "x.txt").write_text("x")
        assert e.attempt() == (False, "hold") and "/x.txt" not in fake.tree
        with pytest.raises(engine.Refused):
            engine.check_pair(str(disk), "/")
    finally:
        d.kill()
        d.wait()
        e.close()
    assert p.sync() and "/x.txt" in fake.tree


def test_a_quiet_disk_is_not_listed_again(pair, fake):
    for i in range(12):
        pair.write(f"d{i}/a.txt", str(i))
    e = pair.engine()
    assert e.attempt()[0]
    e._seen_remote.due = 0                                # our own uploads: looked at once more, later
    assert not e.quiet() and e.attempt()[0]
    fake.calls.clear()
    assert e.quiet() and len(fake.calls) == 1
    pair.write("d3/a.txt", "edited")
    fake.calls.clear()
    assert e.attempt()[0] and pair.same()
    lists = [q for m, u, q in fake.calls if u == "/resources" and "limit" in q]
    assert lists == []                                    # one edit does not walk through every folder
    fake.put("/t/d5/new.txt", "n")
    e._seen_remote.due = 0
    assert not e.quiet()
    assert e.attempt()[0] and pair.same()
    fake.revisions = False                                # a server that does not tell: look every time
    e._seen_remote = None
    assert e.attempt()[0] and not e.quiet()
    e.close()


def test_a_full_drive_stops_the_sync_before_it_starts(pair, fake, monkeypatch):
    fake.put("/t/big.bin", "x" * 1000)
    monkeypatch.setattr(engine.shutil, "disk_usage", lambda p: type("U", (), {"free": 10})())
    assert not pair.sync() and pair.status["state"] == "held" and pair.files() == {}


def test_accounts_are_apart(fake, monkeypatch):
    a = store.config_dir()
    monkeypatch.setenv("YANDEXDISK_PROFILE", "work")
    assert store.config_dir() == a / "profiles" / "work" and "profiles" in str(store.state_dir())
    monkeypatch.setenv("YANDEXDISK_PROFILE", "../x")
    with pytest.raises(ValueError):
        store.config_dir()


def test_through_a_proxy(pair, fake, monkeypatch):
    cfg = store.Config.load()
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("NO_PROXY", "")
    cfg.put("proxy", "http://127.0.0.1:9")
    cfg.save()
    with pytest.raises(api.Offline):
        api.Client(pause=0.01).disk()
    cfg.put("proxy", "no")
    cfg.save()
    assert api.Client(pause=0.01).disk()
    with pytest.raises(ValueError):
        cfg.put("proxy", "host:1")


def test_sizes_and_the_trash(pair, fake):
    fake.put("/B/a", "12")
    fake.put("/B/c/d", "345")
    assert pair.client.folder_size("/B") == (2, 5)
    fake.trash.append("/x")
    pair.client.empty_trash()
    assert fake.trash == []


def test_newest_only_counts_without_a_base():
    F = lambda m, t: store.Entry("file", m, 1, mtime=t)                                   # noqa: E731
    one = plan.make({"a": F("1", 9)}, {"a": F("2", 5)}, {"a": F("3", 0)}, newest=True)
    assert one.actions[0].do == plan.CONFLICT
