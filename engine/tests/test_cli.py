"""The command line in processes of its own, the way people use it."""
import json
import subprocess
import sys
import time

from yandexdisk_engine import auth, store


def cli(*args):
    p = subprocess.run([sys.executable, "-m", "yandexdisk_engine", *args], capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def test_setup_start_status_stop(fake, tmp_path):
    local = tmp_path / "folder"
    assert cli("setup", str(local), "/t/deep")[0] == 0
    (local / "a.txt").write_text("1")
    code, out = cli("start")
    assert code == 0, out
    end = time.time() + 20
    while fake.files("/t/deep") != {"a.txt": "1"}:
        assert time.time() < end, cli("status")
        time.sleep(0.2)
    code, out = cli("run")
    assert code == 75 and "already" in out
    assert json.loads(cli("status", "--json")[1])["remote"] == "/t/deep"
    assert "uploaded" in cli("log")[1]
    assert cli("stop")[0] == 0 and not store.running()
    assert "Stopped" in cli("status")[1]
    code, out = cli("sync")
    assert code == 0 and "same" in out


def test_refusals_are_plain_words(fake, tmp_path):
    code, out = cli("setup", str(tmp_path / "home"), "/t")
    assert code == 1 and "too broad" in out and "Traceback" not in out
    code, out = cli("sync")
    assert code == 1 and "Choose a folder" in out and "Traceback" not in out


def test_an_old_token_is_renewed(fake, monkeypatch):
    monkeypatch.delenv("YANDEXDISK_ENGINE_TOKEN")
    store.write_json(auth._path(), {"access_token": "old", "refresh_token": "r", "client_id": "c",
                                    "client_secret": "s", "obtained": 1}, private=True)
    monkeypatch.setattr(auth, "_post", lambda path, data: {"access_token": "good", "refresh_token": "r2"})
    from yandexdisk_engine import api
    assert api.Client(pause=0.01).meta("/")["type"] == "dir"
    if sys.platform != "win32":                           # there the folder of the user is private already
        assert auth._path().stat().st_mode & 0o777 == 0o600
    assert store.read_json(auth._path(), {})["refresh_token"] == "r2"


def test_preview_and_exclude(pair, fake):
    pair.write("a.txt", "1")
    fake.put("/t/Big/b.bin", "22")
    code, out = cli("preview")
    assert code == 0 and "upload: 1" in out and "download: 1" in out and "/t/a.txt" not in fake.tree
    code, out = cli("exclude", "add", "/Big/")
    assert code == 0 and "Big" in out
    assert cli("sync")[0] == 0 and pair.files() == {"a.txt": "1"}
    assert cli("exclude", "remove", "Big")[0] == 0 and cli("sync")[0] == 0
    assert set(pair.files()) == {"a.txt", "Big/b.bin"}


def test_another_account(pair):
    assert "/t on Yandex Disk" in cli("status")[1]
    code, out = cli("--account", "work", "status")
    assert code == 0 and "/t on Yandex Disk" not in out
    assert cli("--account", "../x", "status")[0] == 1
