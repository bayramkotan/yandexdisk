"""Accounts, global shortcuts, languages, the Thunar menu and the engine in the daemon's place."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def env(tmp_path):
    (tmp_path / "home").mkdir()
    e = dict(os.environ, HOME=str(tmp_path / "home"), XDG_CONFIG_HOME=str(tmp_path / "cfg"),
             XDG_STATE_HOME=str(tmp_path / "state"), XDG_CACHE_HOME=str(tmp_path / "cache"),
             XDG_DATA_HOME=str(tmp_path / "data"), QT_QPA_PLATFORM="offscreen",
             YANDEXDISK_BINARY=str(tmp_path / "none"))
    e["PYTHONPATH"] = str(SRC) + os.pathsep + e.get("PYTHONPATH", "")
    e.pop("YANDEXDISK_PROFILE", None)
    return e


def yd(env, *args):
    p = subprocess.run([sys.executable, "-m", "yandexdisk", *args], env=env, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def test_accounts_have_everything_of_their_own(env, tmp_path):
    assert "* default" in yd(env, "accounts")[1]
    code, out = yd(env, "accounts", "add", "work")
    assert code == 0, out
    cfg = tmp_path / "home/.config/yandex-disk-work/config.cfg"
    assert "Yandex.Disk-work" in cfg.read_text()
    assert yd(env, "accounts", "add", "work")[0] == 1 and yd(env, "accounts", "add", "../x")[0] == 1
    show = "import yandexdisk.settings as s, yandexdisk.service as v; print(s.APP_DIR, s.Settings()['config_path'], v.UNIT)"
    p = subprocess.run([sys.executable, "-c", show], env=dict(env, YANDEXDISK_PROFILE="work"), capture_output=True, text=True)
    a, c, u = p.stdout.split()
    assert a.endswith("yandexdisk/profiles/work") and c == str(cfg) and u == "yandexdisk-daemon-work.service"
    assert yd(env, "accounts", "use", "work")[0] == 0 and "* work" in yd(env, "accounts")[1]
    assert "* default" in yd(env, "--account", "default", "accounts")[1]
    assert yd(env, "--account", "nobody", "status")[0] == 2
    assert yd(env, "accounts", "remove", "work")[0] == 1                    # it is in use
    assert yd(env, "accounts", "use", "default")[0] == 0
    code, out = yd(env, "accounts", "remove", "work")
    assert code == 0 and not cfg.exists() and "work" not in yd(env, "accounts")[1], out
    assert list((tmp_path / "state/yandexdisk/removed-accounts").rglob("config.cfg"))


@pytest.mark.skipif(not shutil.which("dbus-run-session"), reason="no D-Bus here")
@pytest.mark.parametrize("mode", ["", "refuse", "none"])
def test_global_shortcuts_through_the_portal(env, mode):
    pytest.importorskip("jeepney")
    code = f"""
import subprocess, sys
from PySide6.QtCore import QCoreApplication, QTimer
if {mode != "none"}:
    p = subprocess.Popen([sys.executable, {str(Path(__file__).with_name("fake_portal.py"))!r}, {mode!r}], stdout=subprocess.PIPE)
    p.stdout.readline()
app = QCoreApplication([])
from yandexdisk.portal import Shortcuts
s = Shortcuts()
s.state.connect(lambda ok, text: (print("STATE", ok, text), ok or app.quit()))
s.pressed.connect(lambda k: (print("PRESSED", k), app.quit()))
QTimer.singleShot(12000, app.quit)
s.start(); app.exec(); s.stop()
if {mode != "none"}: p.kill()
"""
    p = subprocess.run(["dbus-run-session", "--", sys.executable, "-c", code], env=env, capture_output=True, text=True,
                       timeout=60)
    if mode == "":
        assert "STATE True Sync now: Ctrl+Alt+Y" in p.stdout and "PRESSED sync" in p.stdout, p.stdout + p.stderr
    elif mode == "refuse":
        assert "STATE False The shortcuts were not accepted" in p.stdout, p.stdout + p.stderr
    else:
        assert "STATE False This desktop has no portal" in p.stdout, p.stdout + p.stderr


def test_thunar_keeps_other_peoples_actions(tmp_path, monkeypatch):
    from yandexdisk import filemanager as fm
    monkeypatch.setattr(fm, "THUNAR", tmp_path / "Thunar/uca.xml")
    monkeypatch.setattr(fm, "THUNAR_SYSTEM", tmp_path / "system.xml")
    (tmp_path / "system.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<actions>\n<!-- mine -->\n<action><name>Open '
                                         "Terminal Here &amp; now</name><unique-id>1-1</unique-id></action></actions>")
    assert not fm.installed("thunar")
    fm.install("thunar")
    fm.install("thunar")                                      # twice makes no second set
    text = fm.THUNAR.read_text()
    assert fm.installed("thunar") and text.count("yandexdisk-link") == 1
    assert "Here &amp; now" in text and "<!-- mine -->" in text
    fm.remove("thunar")
    text = fm.THUNAR.read_text()
    assert "yandexdisk-" not in text and "Here &amp; now" in text and not fm.installed("thunar")
    fm.THUNAR.write_text("<actions><broken")
    with pytest.raises(OSError):
        fm.install("thunar")
    assert fm.THUNAR.read_text() == "<actions><broken"


def test_translations():
    from yandexdisk import i18n
    try:
        for code in i18n.available():
            if code == "en":
                continue
            data = i18n._load(code)
            assert data["@name"]
            for src, dst in data.items():
                assert set(re.findall(r"\{\d+\}", dst)) <= set(re.findall(r"\{\d+\}", src)), src
                assert dst, src
        i18n.set_language("tr")
        assert i18n.t("Sync now") == "Şimdi eşitle"
        assert i18n.t("Put back 3 files.") == "3 dosya yerine kondu."
        assert i18n.t("Yandex Disk: up to date") == "Yandex Disk: güncel"
        assert i18n.t("1 GB of 2 GB used on Yandex Disk, 5 MB of it in the trash") == \
            "Yandex Disk'te 1 GB / 2 GB kullanılıyor, 5 MB kadarı çöpte"
        assert i18n.t("Both sides are the same. 4 files, 31 B, last sync just now.") == \
            "İki taraf aynı. 4 dosya, 31 B, son eşitleme az önce."
        assert i18n.t("Something nobody translated") == "Something nobody translated"
        assert i18n.t("/home/x/General") == "/home/x/General"
    finally:
        i18n.set_language("en")


def test_proxy_in_the_words_of_the_engine():
    from yandexdisk.engine_state import proxy_url
    from yandexdisk.ydconfig import Proxy
    assert proxy_url(Proxy("no")) == "no" and proxy_url(Proxy()) == "auto"
    assert proxy_url(Proxy("manual", "https", "p.x", 8080, "me", "a:b@c")) == "http://me:a%3Ab%40c@p.x:8080"
    assert proxy_url(Proxy("manual", "socks5", "p.x", 1080)) == "auto"


def test_status_of_the_engine_looks_like_the_daemons():
    from yandexdisk import status as S
    from yandexdisk.engine_state import as_status
    st = as_status({"state": "syncing", "active": [{"size": 100, "done": 25}], "disk": {"total_space": 10, "used_space": 4}},
                   [{"kind": "uploaded", "path": "a"}, {"kind": "started", "path": ""}, {"kind": "downloaded", "path": "b"}], "/d")
    assert (st.state, st.progress_pct, st.available, st.path) == (S.BUSY, 25, 6, "/d")
    assert [p for _, p in st.last_items] == ["b", "a"]
    assert as_status({"state": "checking", "last_sync": 5}, [], "/d").state == S.IDLE
    bad = as_status({"state": "held", "message": "3 files would be deleted"}, [], "/d")
    assert bad.state == S.ERROR and bad.errors == ["3 files would be deleted"]


@pytest.mark.parametrize("lang", ["en", "tr"])
def test_the_engine_takes_the_daemons_place_and_gives_it_back(env, tmp_path, lang):
    from yandexdisk import engine_link
    if not engine_link.version():
        pytest.skip("yandexdisk-engine is not installed")
    env.pop("YANDEXDISK_BINARY")
    p = subprocess.run([sys.executable, str(Path(__file__).with_name("whole_scenario.py")), str(tmp_path)],
                       env=dict(env, UILANG=lang), capture_output=True, text=True, timeout=170)
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("REPORT ")), None)
    assert line, f"no report\n{p.stdout[-2000:]}\n{p.stderr[-3000:]}"
    r = json.loads(line[7:])
    assert r["steps"][-1] == "given back" and len(r["steps"]) == 11, (r, p.stderr[-2000:])
    assert r["excluded"] == ["Books"] and r["left"] == ["Books", "Projects/Raw"] and r["raw_kept"]
    assert r["daemon_list"] == ["Books", "Projects/Raw", ".yandexdisk-engine"]
    assert r["back_err"] == "" and not r["banner"] and "Traceback" not in p.stderr, p.stderr[-3000:]
