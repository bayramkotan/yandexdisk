"""Service unit, settings and the Linux packages."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from yandexdisk_engine import service, store


@pytest.fixture
def systemd(monkeypatch, tmp_path):
    calls = []

    def systemctl(*args):
        calls.append(args)
        return 0, "enabled" if args[0] == "is-enabled" else "active" if args[0] == "is-active" else ""
    monkeypatch.setattr(service, "systemctl", systemctl)
    monkeypatch.setattr(service.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    return calls


def test_pip_install_writes_its_own_unit(systemd):
    ok, _ = service.enable()
    text = service.user_unit().read_text()
    assert ok and f"{sys.executable} -m yandexdisk_engine run" in text
    assert "RestartPreventExitStatus=78 75" in text and "WantedBy=default.target" in text
    assert ("enable", "--now", service.UNIT) in systemd
    service.remove()
    assert not service.user_unit().exists() and ("disable", "--now", service.UNIT) in systemd


def test_package_uses_the_unit_it_brings(systemd, monkeypatch):
    service.user_unit().parent.mkdir(parents=True)
    service.user_unit().write_text("left behind by pip")
    monkeypatch.setattr(service, "packaged", lambda: True)
    assert service.enable()[0] and not service.user_unit().exists()


def test_odd_paths_are_quoted():
    text = service.render(["/home/a b/100%/python", "-m", "x"], {"PYTHONPATH": "/x y"})
    assert 'ExecStart="/home/a b/100%%/python" -m x' in text and 'Environment="PYTHONPATH=/x y"' in text


def test_settings_are_checked(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg = store.Config()
    cfg.put("transfers", "8")
    cfg.put("ignore", "*.tmp, *.bak")
    cfg.save()
    got = store.Config.load()
    assert got.transfers == 8 and got.ignore == ["*.tmp", "*.bak"]
    for k, v in (("transfers", 0), ("remote_seconds", "soon"), ("nope", 1), ("max_delete_share", 3)):
        with pytest.raises(ValueError):
            cfg.put(k, v)
    store.write_json(store.config_dir() / "config.json", {"transfers": -5, "remote_seconds": None, "local": "/x"})
    got = store.Config.load()
    assert (got.transfers, got.remote_seconds, got.local) == (4, 30.0, "/x")


@pytest.mark.skipif(not all(map(shutil.which, ("dpkg-deb", "rpmbuild", "bsdtar", "zstd"))),
                    reason="packaging tools are not installed")
def test_linux_packages(tmp_path):
    build = Path(__file__).parents[1] / "packaging" / "build.py"
    subprocess.run([sys.executable, str(build), str(tmp_path)], check=True, capture_output=True)
    subprocess.run(["dpkg-deb", "-x", tmp_path / "yandexdisk-engine.deb", tmp_path / "deb"], check=True)
    names = subprocess.run(["rpm", "-qlp", tmp_path / "yandexdisk-engine.rpm"], capture_output=True, text=True).stdout
    arch = subprocess.run(["bsdtar", "-tf", tmp_path / "yandexdisk-engine.pkg.tar.zst"], capture_output=True,
                          text=True).stdout
    for rel in ("usr/bin/yandexdisk-engine", "usr/lib/systemd/user/yandexdisk-engine.service",
                "usr/lib/yandexdisk-engine/yandexdisk_engine/engine.py"):
        assert (tmp_path / "deb" / rel).is_file() and rel in names and rel in arch
    assert ".PKGINFO" in arch and ".MTREE" in arch
