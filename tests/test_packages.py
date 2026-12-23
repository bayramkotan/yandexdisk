"""Installing and removing the engines: the right command for every family, and no surprises."""
import hashlib
from pathlib import Path

import pytest

from yandexdisk import cli, engine_link, packages
from yandexdisk.packages import Failed


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A computer whose package manager only writes down what it is told."""
    ran, files = [], {}
    monkeypatch.setattr(packages, "run", lambda cmd, say, ok=(0,): ran.append(cmd) or "")
    monkeypatch.setattr(packages, "root", lambda gui: ["pkexec"])

    def fetch(url, folder, say):
        p = Path(folder) / url.rsplit("/", 1)[1]
        p.write_bytes(files.get(p.name, b"package"))
        return p
    monkeypatch.setattr(packages, "fetch", fetch)
    good = hashlib.sha256(b"package").hexdigest()
    files["yandexdisk-engine.sha256"] = "".join(f"{good}  {n}\n" for n in set(packages.ASSET.values())).encode()
    return ran, files


@pytest.mark.parametrize("words,fam", [
    ("cachyos arch", "arch"), ("arch", "arch"), ("manjaro arch", "arch"), ("ubuntu debian", "deb"), ("debian", "deb"),
    ("linuxmint ubuntu debian", "deb"), ("fedora", "rpm"), ("rocky rhel centos fedora", "rpm"),
    ("opensuse-tumbleweed opensuse suse", "suse"), ("alpine", ""), ("nixos", ""), ("void", "")])
def test_families(monkeypatch, words, fam):
    monkeypatch.setattr(packages, "os_words", words.split)
    monkeypatch.setattr(packages.shutil, "which", lambda n: "/usr/bin/" + n)
    assert packages.family() == fam


@pytest.mark.parametrize("fam,start,asset", [
    ("arch", ["pkexec", "pacman", "-U"], ".pkg.tar.zst"), ("deb", ["pkexec", "apt-get", "install"], ".deb"),
    ("rpm", ["pkexec", "dnf", "install"], ".rpm"), ("suse", ["pkexec", "zypper", "--non-interactive"], ".rpm")])
def test_engine_package(world, monkeypatch, fam, start, asset):
    monkeypatch.setattr(packages, "family", lambda: fam)
    packages.engine_install("package", lambda t: None, gui=True)
    cmd, = world[0]
    assert cmd[:3] == start and cmd[-1].endswith("yandexdisk-engine" + asset)


def test_a_damaged_download_is_not_installed(world, monkeypatch):
    monkeypatch.setattr(packages, "family", lambda: "deb")
    world[1]["yandexdisk-engine.deb"] = b"something else"
    with pytest.raises(Failed, match="checksum"):
        packages.engine_install("package", lambda t: None)
    assert world[0] == []


def test_without_a_family_only_pip_is_offered(monkeypatch):
    monkeypatch.setattr(packages, "family", lambda: "")
    assert [w for w, _ in packages.engine_ways()] == ["pip"]
    with pytest.raises(Failed, match="pip"):
        packages.engine_install("package")
    assert packages.daemon_possible()


def test_daemon_is_removed_by_the_package_that_owns_it(world, monkeypatch, tmp_path):
    binary = tmp_path / "yandex-disk"
    binary.write_text("#!/bin/sh\necho \"$1\" >> " + str(tmp_path / "calls") + "\n")
    binary.chmod(0o755)
    monkeypatch.setattr(packages, "family", lambda: "arch")
    monkeypatch.setattr(packages, "owner", lambda p: "yandex-disk-bin")
    packages.daemon_uninstall(str(binary), lambda t: None, gui=True)
    assert (tmp_path / "calls").read_text().split() == ["stop"]
    assert world[0] == [["pkexec", "pacman", "-R", "--noconfirm", "yandex-disk-bin"]]
    monkeypatch.setattr(packages, "owner", lambda p: "")
    with pytest.raises(Failed, match="does not belong"):
        packages.daemon_uninstall(str(binary))


def test_arch_daemon_goes_through_the_aur_helper_in_a_terminal(monkeypatch):
    opened = []
    monkeypatch.setattr(packages, "family", lambda: "arch")
    monkeypatch.setattr(packages.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(packages.shutil, "which", lambda n: "/usr/bin/" + n if n in ("paru", "konsole") else None)
    monkeypatch.setattr(packages.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 1})())
    monkeypatch.setattr(packages.subprocess, "Popen", lambda cmd, **k: opened.append(cmd))
    note = packages.daemon_install(lambda t: None, gui=True)
    assert "terminal" in note and opened[0][0] == "konsole" and "paru -S yandex-disk" in opened[0][-1]


def test_real_errors_are_told(monkeypatch):
    with pytest.raises(Failed, match="E: no such package"):
        packages.run(["sh", "-c", "echo 'E: no such package'; exit 100"], lambda t: None)
    with pytest.raises(Failed, match="Could not run"):
        packages.run(["no-such-program"], lambda t: None)
    with pytest.raises(Failed, match="https"):
        packages.fetch("http://example.com/x", Path("/tmp"), lambda t: None)


def test_system_copy_is_found_without_pip(monkeypatch, tmp_path):
    lib = tmp_path / "lib"
    (lib / "yandexdisk_engine").mkdir(parents=True)
    (lib / "yandexdisk_engine" / "__init__.py").write_text('__version__ = "9.9.9"\n')
    monkeypatch.setattr(engine_link, "SYSTEM_LIB", lib)
    monkeypatch.setattr(engine_link, "pip_version", lambda: "")
    assert engine_link.installed() == {"package": "9.9.9"} and engine_link.version() == "9.9.9"


def test_daemon_off_and_on_from_the_terminal(monkeypatch, tmp_path, capsys):
    from yandexdisk import service
    calls = []
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    store = cli._settings()
    monkeypatch.setattr(cli, "_settings", lambda: store)
    monkeypatch.setattr(store, "save", lambda: None)
    store.data.update(daemon_off={}, start_daemon_on_launch=True)
    monkeypatch.setattr(cli, "_send", lambda m: False)
    monkeypatch.setattr(cli, "_daemon", lambda args, capture=False: calls.append(args[0]) or (0, ""))
    monkeypatch.setattr(service, "state", lambda: service.ServiceState(available=True, installed=True, enabled=True))
    monkeypatch.setattr(service, "disable", lambda now=True: calls.append("service off") or (True, ""))
    monkeypatch.setattr(service, "frontend_autostarts", lambda: [])
    assert cli.main(["daemon", "off"]) == 0
    assert calls == ["service off", "stop"] and not store["start_daemon_on_launch"] and store["daemon_off"]["service"]
    monkeypatch.setattr(cli, "cmd_service", lambda a: calls.append("service on") or 0)
    store.data["daemon_off"]["service"] = False
    assert cli.main(["daemon", "on"]) == 0
    assert calls[-1] == "start" and store["start_daemon_on_launch"] and not store["daemon_off"]
