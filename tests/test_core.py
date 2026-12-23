import os
import stat
import sys
from pathlib import Path

import pytest

from yandexdisk import cli, status as S, ydconfig
from yandexdisk.settings import History

BUSY = """Synchronization core status: busy
Sync progress: 12.5 MB/ 50 MB (25 %)
Path to Yandex.Disk directory: '/home/u/Yandex.Disk'
\tTotal: 10 GB
\tUsed: 2.5 GB
\tAvailable: 7.5 GB
\tMax file size: 50 GB
\tTrash size: 0 B

Last synchronized items:
\tfile: 'a/b.txt'
\tdirectory: 'photos'
"""


def test_parse_busy():
    st = S.parse_status(BUSY)
    assert st.state == S.BUSY
    assert st.path == "/home/u/Yandex.Disk"
    assert st.total == 10 * 1024**3
    assert st.used_fraction == pytest.approx(0.25)
    assert st.progress_pct == 25
    assert st.trash == 0
    assert st.last_items == [("file", "a/b.txt"), ("dir", "photos")]


def test_parse_stopped():
    assert S.parse_status("Error: daemon not started", 1).state == S.STOPPED


def test_parse_states():
    assert S.parse_status("Synchronization core status: idle").state == S.IDLE
    assert S.parse_status("Synchronization core status: index").state == S.INDEX
    assert S.parse_status("Synchronization core status: no internet access").state == S.NO_NET
    st = S.parse_status("Synchronization core status: idle\nError: access error")
    assert st.state == S.ERROR and st.errors == ["access error"]


def test_sizes():
    assert S.parse_size("1.5 KB") == 1536
    assert S.parse_size("0 B") == 0
    assert S.format_size(None) == "—"
    assert S.format_size(2.5 * 1024**3) == "2.5 GB"


def test_config_roundtrip(tmp_path):
    p = tmp_path / "config.cfg"
    p.write_text('# comment\nproxy="auto"\nauth="/x/passwd"\ndir="/x/Yandex.Disk"\ncustom="keep"\n')
    cfg = ydconfig.load(p)
    assert cfg.dir == "/x/Yandex.Disk" and cfg.extra == {"custom": "keep"}
    cfg.exclude_dirs = ["Photos/Raw", "tmp"]
    cfg.read_only = True
    cfg.proxy = ydconfig.Proxy("manual", "socks5", "h", 1080, "u", "p,w")
    ydconfig.save(cfg)
    text = p.read_text()
    assert "# comment" in text and 'custom="keep"' in text and 'read-only=""' in text
    again = ydconfig.load(p)
    assert again.exclude_dirs == ["Photos/Raw", "tmp"]
    assert again.read_only and not again.overwrite
    assert again.proxy.host == "h" and again.proxy.port == 1080 and again.proxy.password == "p,w"
    again.read_only = False
    ydconfig.save(again)
    assert "read-only" not in p.read_text()
    assert (tmp_path / "config.cfg.bak").exists()


def test_history(tmp_path):
    h = History(tmp_path / "a.json", limit=3)
    assert len(h.record([("file", "x"), ("file", "y")])) == 2
    assert h.record([("file", "x"), ("file", "y")]) == []
    h.record([("file", "z"), ("file", "w")])
    assert [i["path"] for i in h.items] == ["z", "w", "x"]


@pytest.mark.parametrize("flag", ["-v", "-V", "--version", "--Version", "version"])
def test_version_flags(flag, capsys):
    assert cli.main([flag]) == 0
    assert "yandexdisk" in capsys.readouterr().out


@pytest.fixture
def fake(tmp_path, monkeypatch):
    src = Path(__file__).with_name("fake_yandex_disk.py")
    exe = tmp_path / "yandex-disk"
    exe.write_text(f"#!/bin/sh\nexec {sys.executable} {src} \"$@\"\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("YANDEXDISK_BINARY", str(exe))
    monkeypatch.setenv("FAKE_YD_DIR", str(tmp_path / "disk"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    yield tmp_path
    cli.main(["stop"])


def test_cli_status_with_fake(fake, capsys):
    import time
    assert cli.main(["status"]) == 3
    assert cli.main(["start"]) == 0
    time.sleep(1.2)
    capsys.readouterr()
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "Up to date" in out and "412 GB of 1.0 TB" in out


def test_engine_options_are_passed_on(monkeypatch):
    from yandexdisk import engine_link
    got = []

    class Cli:
        @staticmethod
        def main(args):
            got.append(args)
            return 0
    monkeypatch.setattr(engine_link, "version", lambda: "0.1.3")
    monkeypatch.setattr(engine_link, "mod", lambda name: Cli)
    assert cli.main(["engine", "--version"]) == 0 and cli.main(["engine"]) == 0
    assert got == [["--version"], ["status"]]
