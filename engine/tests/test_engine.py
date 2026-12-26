"""The engine against a pretend Yandex Disk that speaks real HTTP."""
import os
import random
import shutil
import threading
import time

import pytest

from yandexdisk_engine import api, engine, plan, store
from yandexdisk_engine.store import Entry


def test_first_sync_merges_and_deletes_nothing(pair, fake):
    pair.write("here.txt", "a")
    pair.write("sub/deep/x.txt", "b")
    fake.put("/t/there.txt", "c")
    fake.put("/t/other/y.txt", "d")
    fake.put("/t/empty.txt", "")
    assert pair.sync(), pair.status
    assert pair.same() and len(pair.files()) == 5
    assert pair.files()["empty.txt"] == "" and fake.trash == []


def test_edits_go_both_ways_in_full(pair, fake):
    pair.write("a_Handoff.md", "v1\n")
    pair.write("b.md", "v1\n")
    assert pair.sync()
    pair.write("a_Handoff.md", "v1\nv2\n")
    fake.put("/t/b.md", "changed on the web")
    assert pair.sync()
    assert pair.files() == {"a_Handoff.md": "v1\nv2\n", "b.md": "changed on the web"} == fake.files()
    assert pair.trash() == ["b.md"]                     # the replaced local version is kept


def test_nothing_to_do_moves_nothing(pair, fake):
    pair.write("a.md", "x")
    assert pair.sync()
    fake.calls.clear()
    assert pair.sync()
    assert {m for m, _, _ in fake.calls} == {"GET"} and fake.count("GET", "/upload") == 0


def test_deletions_go_to_the_trash_on_both_sides(pair, fake):
    for n in "abc":
        pair.write(f"d/{n}.txt", n)
    assert pair.sync()
    (pair.local / "d/a.txt").unlink()
    fake.rm("/t/d/b.txt")
    assert pair.sync()
    assert pair.files() == {"d/c.txt": "c"} == fake.files()
    assert fake.trash == ["/t/d/a.txt"] and pair.trash() == ["b.txt"]


def test_deleted_folders(pair, fake):
    pair.write("one/x/1.txt", "1")
    pair.write("two/x/2.txt", "2")
    assert pair.sync()
    shutil.rmtree(pair.local / "one")
    fake.rm("/t/two")
    assert pair.sync()
    assert pair.files() == {} == fake.files()
    assert not (pair.local / "two").exists() and "/t/one" not in fake.tree


def test_a_change_beats_a_deletion(pair, fake):
    pair.write("d/a.txt", "1")
    pair.write("e/b.txt", "1")
    assert pair.sync()
    shutil.rmtree(pair.local / "d")
    fake.put("/t/d/a.txt", "edited there")
    fake.rm("/t/e")
    pair.write("e/b.txt", "edited here")
    assert pair.sync()
    assert pair.files() == {"d/a.txt": "edited there", "e/b.txt": "edited here"} == fake.files()


def test_both_changed_keeps_both(pair, fake):
    pair.write("n.md", "start")
    assert pair.sync()
    pair.write("n.md", "mine")
    fake.put("/t/n.md", "theirs")
    assert pair.sync(), pair.status
    got = pair.files()
    assert got.pop("n.md") == "theirs"
    (name, text), = got.items()
    assert text == "mine" and name.startswith("n (conflict ") and name.endswith(").md")
    assert pair.same()


def test_same_edit_on_both_sides_is_no_conflict(pair, fake):
    pair.write("n.md", "start")
    assert pair.sync()
    pair.write("n.md", "equal")
    fake.put("/t/n.md", "equal")
    assert pair.sync()
    assert pair.files() == {"n.md": "equal"}


def test_moves_are_moves(pair, fake):
    pair.write("a/big.bin", "data" * 100)
    pair.write("b/other.bin", "else" * 100)
    assert pair.sync()
    fake.calls.clear()
    (pair.local / "new").mkdir()
    os.rename(pair.local / "a/big.bin", pair.local / "new/renamed.bin")
    with fake.lock:
        fake.tree["/t/b/moved.bin"] = fake.tree.pop("/t/b/other.bin")
    assert pair.sync()
    assert pair.same() and set(pair.files()) == {"new/renamed.bin", "b/moved.bin"}
    assert fake.count("GET", "/upload") == fake.count("GET", "/download") == 0
    assert fake.trash == [] and pair.trash() == []


def test_many_deletions_wait_for_a_yes(pair, fake):
    for i in range(30):
        pair.write(f"f{i}.txt", str(i))
    assert pair.sync()
    for i in range(20):
        (pair.local / f"f{i}.txt").unlink()
    pair.write("new.txt", "goes through anyway")
    assert not pair.sync()
    assert pair.status["state"] == "held" and len(pair.status["held"]) == 20
    assert len(fake.files()) == 31 and fake.trash == []
    assert engine.confirm_deletes() == 20
    assert pair.sync()
    assert len(fake.files()) == 11 and len(fake.trash) == 20 and pair.same()


def test_missing_drive_is_not_a_deletion(pair, fake):
    pair.write("a.txt", "1")
    assert pair.sync()
    os.rename(pair.local, str(pair.local) + ".unmounted")
    pair.local.mkdir()                                   # the empty mount point
    assert not pair.sync()
    assert "marker" in pair.status["message"] and fake.files() == {"a.txt": "1"}


def test_vanished_remote_folder_is_not_a_deletion(pair, fake):
    pair.write("a.txt", "1")
    assert pair.sync()
    fake.rm("/t")
    assert not pair.sync()
    assert pair.status["state"] == "held" and pair.files() == {"a.txt": "1"}


def test_incomplete_listing_is_not_a_deletion(pair, fake):
    for n in "ab":
        pair.write(f"{n}.txt", n)
    assert pair.sync()
    fake.total_lie = 1
    assert not pair.sync()
    assert pair.status["state"] == "waiting" and len(pair.files()) == 2
    fake.total_lie = 0
    assert pair.sync()


def test_long_folders_are_read_page_by_page(pair, fake, monkeypatch):
    monkeypatch.setattr(api, "PAGE", 7)
    for i in range(40):
        fake.put(f"/t/f{i:02}.txt", str(i))
    assert pair.sync() and len(pair.files()) == 40


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a normal user")
def test_unreadable_files_are_left_alone(pair, fake):
    pair.write("a.txt", "1")
    assert pair.sync()
    (pair.local / "a.txt").chmod(0)
    pair.sync()
    assert fake.files() == {"a.txt": "1"}


def test_unreadable_folder_is_not_a_deletion(pair, fake, monkeypatch):
    pair.write("d/a.txt", "1")
    pair.write("b.txt", "1")
    assert pair.sync()
    real = os.scandir

    def scandir(p):
        if os.path.basename(str(p)) == "d":
            raise PermissionError(13, "Permission denied")
        return real(p)
    monkeypatch.setattr(engine.os, "scandir", scandir)
    pair.sync()
    assert fake.files() == {"d/a.txt": "1", "b.txt": "1"} and fake.trash == []
    assert pair.status["problems"][0]["path"] == "d"


def test_server_errors_are_retried(pair, fake):
    pair.write("a.txt", "1")
    fake.fail = [["PUT", "/up/", 500, 2], ["GET", "/resources", 503, 1], ["GET", "/upload", 429, 1]]
    assert pair.sync() and fake.files() == {"a.txt": "1"}


def test_one_refused_file_does_not_stop_the_others(pair, fake):
    pair.write("bad.txt", "1")
    pair.write("good.txt", "2")
    fake.fail = [["GET", "bad.txt&overwrite", 413, 99]]
    assert not pair.sync()
    assert fake.files() == {"good.txt": "2"}
    assert pair.status["problems"][0]["path"] == "bad.txt"
    fake.fail = []
    assert pair.sync() and pair.same()


def test_late_uploads_and_lost_answers(pair, fake):
    pair.write("late.txt", "1")
    fake.late = 0.3
    assert pair.sync() and pair.same()
    fake.late = 0
    pair.write("lost.txt", "2")
    fake.lose_answer = 1
    assert pair.sync() and pair.same()


def test_full_disk_and_bad_token(pair, fake):
    pair.write("a.txt", "1")
    fake.fail = [["PUT", "/up/", 507, 1]]
    assert not pair.sync() and "full" in pair.status["message"]
    fake.token = "other"
    assert not pair.sync() and pair.status["state"] == "login"


def test_offline(pair, fake, monkeypatch):
    pair.write("a.txt", "1")
    monkeypatch.setenv("YANDEXDISK_ENGINE_API", "http://127.0.0.1:9")
    assert not pair.sync() and pair.status["state"] == "offline"


def test_edit_during_the_upload_is_no_conflict(pair, fake):
    p = pair.local / "log.md"
    pair.write("log.md", "x" * 50)
    done = []

    def hook(method, path, q):
        if path.startswith("/up/") and not done:         # the bytes are out, the file changes now
            done.append(1)
            p.write_text("y" * 60)
    fake.hook = hook
    assert pair.sync()
    assert fake.files() == {"log.md": "y" * 60} == pair.files()


def test_edit_on_the_web_between_look_and_upload_is_not_overwritten(pair, fake):
    pair.write("a.md", "1")
    assert pair.sync()
    pair.write("a.md", "mine")
    looked = []

    def hook(method, path, q):
        if path == "/resources" and q.get("path") == "/t" and "_embedded" in q.get("fields", ""):
            looked.append(1)
        elif path == "/resources" and q.get("path") == "/t/a.md" and len(looked) == 1 and not looked[1:]:
            looked.append(2)
            fake.put("/t/a.md", "theirs")
    fake.hook = hook
    assert pair.sync()
    assert sorted(fake.files().values()) == ["mine", "theirs"] and pair.same()


def test_edit_here_during_a_download_survives(pair, fake):
    pair.write("a.md", "1")
    assert pair.sync()
    fake.put("/t/a.md", "theirs")
    done = []

    def hook(method, path, q):
        if path.startswith("/down/") and not done:
            done.append(1)
            pair.write("a.md", "mine, typed just now")
    fake.hook = hook
    assert pair.sync()
    assert sorted(pair.files().values()) == ["mine, typed just now", "theirs"] and pair.same()


def test_unfinished_download_leaves_no_trace(pair, fake):
    fake.put("/t/a.bin", "x" * 1000)
    fake.fail = [["GET", "/down/", 500, 99]]
    assert not pair.sync()
    assert pair.files() == {} and not list((pair.local / engine.PRIVATE / "tmp").iterdir())


def test_hostile_names_stay_outside(pair, fake, tmp_path):
    fake.put("/t/ok.txt", "1")
    e = pair.engine()
    real = e.client.folder
    e.client.folder = lambda p: real(p) + [
        {"name": "..", "type": "dir"}, {"name": "../../evil.txt", "type": "file", "md5": "0" * 32, "size": 1}]
    e.attempt()
    assert not (tmp_path / "evil.txt").exists() and pair.files() == {"ok.txt": "1"}
    assert len(e.status["problems"]) == 2
    e.close()


def test_file_here_folder_there(pair, fake):
    pair.write("x", "a file")
    fake.put("/t/x/inside.txt", "1")
    pair.sync()
    assert pair.files() == {"x": "a file"} and fake.files() == {"x/inside.txt": "1"}
    assert "folder on the other" in pair.status["problems"][0]["text"]


def test_links_and_temporary_files_are_not_synced(pair, fake):
    pair.write("a.txt", "1")
    pair.write(".~lock.a.odt#", "x")
    os.symlink("/etc/passwd", pair.local / "link")
    assert pair.sync()
    assert fake.files() == {"a.txt": "1"}


def test_reset_forgets_without_deleting(pair, fake):
    pair.write("a.txt", "1")
    assert pair.sync()
    (pair.local / "a.txt").unlink()
    engine.forget()
    assert pair.sync() and pair.files() == {"a.txt": "1"}


def test_unsuitable_folders_are_refused(fake, tmp_path):
    home = tmp_path / "home"
    daemon = home / "Yandex.Disk"
    daemon.mkdir(parents=True)
    cfg = tmp_path / "cfg" / "yandex-disk"
    cfg.mkdir(parents=True)
    (cfg / "config.cfg").write_text(f'auth="x"\ndir="{daemon}"\n')
    for bad in ("", "/", str(home), str(home.parent), str(daemon), str(daemon / "sub"), str(tmp_path / "cfg")):
        with pytest.raises(engine.Refused):
            engine.check_pair(bad, "/t")
    for bad in ("", " ", "/a/../b"):
        with pytest.raises(engine.Refused):
            engine.check_pair(str(home / "ok"), bad)
    assert engine.check_pair(str(home / "ok"), "disk:/a//b/")[1] == "/a/b"


def test_run_follows_both_sides_and_obeys(pair, fake):
    pair.cfg.local_seconds, pair.cfg.remote_seconds = 0.2, 1.0
    pair.cfg.save()
    e = pair.engine()
    t = threading.Thread(target=e.run)
    t.start()

    def until(what, seconds=10):
        end = time.time() + seconds
        while not what():
            assert time.time() < end, (e.status, pair.files(), fake.files())
            time.sleep(0.05)
    try:
        pair.write("here.md", "1")
        until(lambda: fake.files() == {"here.md": "1"})
        fake.put("/t/there.md", "2")
        until(lambda: pair.files().get("there.md") == "2")
        store.send("pause")
        until(lambda: e.status["state"] == "paused")
        pair.write("later.md", "3")
        time.sleep(1.5)
        assert "later.md" not in fake.files()
        store.send("resume")
        until(lambda: "later.md" in fake.files())
        store.send("stop")
        t.join(10)
        assert not t.is_alive() and e.status["state"] == "stopped"
    finally:
        e.stop()
        t.join()
        e.close()


def test_random_edits_always_end_equal_and_lose_nothing(pair, fake):
    """Two people and a lot of luck: after every round both sides are the same, and every text that
    somebody wrote still exists here, there, or in a trash."""
    rnd = random.Random(7)
    names = [f"{d}{n}.txt" for d in ("", "a/", "a/b/", "c/") for n in range(4)]
    for step in range(25):
        lost_check = set()
        for side in ("here", "there"):
            for _ in range(rnd.randint(0, 4)):
                n, text = rnd.choice(names), f"{side} {step} {rnd.random()}"
                what = rnd.choice(["write", "write", "delete", "move"])
                have = pair.files() if side == "here" else fake.files()
                if what == "write":
                    pair.write(n, text) if side == "here" else fake.put(f"/t/{n}", text)
                    have[n] = text
                elif n in have and what == "delete":
                    (pair.local / n).unlink() if side == "here" else fake.rm(f"/t/{n}")
                elif n in have:
                    m = rnd.choice(names)
                    if m in have:
                        continue
                    if side == "here":
                        (pair.local / m).parent.mkdir(parents=True, exist_ok=True)
                        os.rename(pair.local / n, pair.local / m)
                    else:
                        fake.put(f"/t/{m}", have[n])
                        fake.rm(f"/t/{n}")
            lost_check |= {t for t in (pair.files() if side == "here" else fake.files()).values()
                           if t.startswith(f"{side} {step} ")}
        pair.sync()
        assert pair.sync(), pair.status
        assert pair.same(), step
        assert lost_check <= set(pair.files().values()), step


def test_plan_without_a_base_never_deletes():
    f = Entry("file", "1", 1)
    p = plan.make({"a": f}, {"b": Entry("file", "2", 1)}, {})
    assert [(a.do, a.path) for a in p.actions] == [("download", "b"), ("upload", "a")]


def test_no_to_waiting_deletions_brings_the_files_back(pair, fake):
    for i in range(15):
        pair.write(f"f{i}.txt", str(i))
    assert pair.sync()
    for i in range(14):
        (pair.local / f"f{i}.txt").unlink()
    e = pair.engine()
    t = threading.Thread(target=e.run)
    t.start()
    try:
        end = time.time() + 15
        while e.status["state"] != "held" and time.time() < end:
            time.sleep(0.05)
        assert e.status["state"] == "held"
        engine.keep_held()
        while len(pair.files()) < 15 and time.time() < end:
            time.sleep(0.05)
        assert len(pair.files()) == 15 and fake.trash == []
    finally:
        e.stop()
        t.join()
        e.close()


@pytest.mark.parametrize("change", ["new file", "saved again"])
def test_saved_while_the_engine_looks_at_the_other_side(pair, fake, change):
    """A file saved between the look at this folder and the end of the pass goes up soon, and not only
    when Yandex Disk is listed again."""
    pair.write("old.md", "1")
    assert pair.sync()
    pair.cfg.local_seconds, pair.cfg.remote_seconds = 0.2, 600.0
    pair.cfg.save()
    e = pair.engine()
    look, name, late = e.look_remote, "new.md" if change == "new file" else "old.md", []

    def look_remote(full):
        out = look(full)
        if not late:
            late.append(1)
            pair.write(name, "saved meanwhile")
        return out
    e.look_remote = look_remote
    t = threading.Thread(target=e.run)
    t.start()
    try:
        end = time.time() + 8
        while fake.files().get(name) != "saved meanwhile":
            assert time.time() < end, (e.status, fake.files())
            time.sleep(0.05)
    finally:
        e.stop()
        t.join(10)
        e.close()
