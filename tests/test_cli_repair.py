"""`yandexdisk repair` from the terminal, against the background fake daemon."""
import stat
import sys
from pathlib import Path

import pytest

from yandexdisk import cli, heal


@pytest.fixture
def term(tmp_path, monkeypatch, fake_disk, state_dirs):
    d = fake_disk({"Docs/a.md": "v1\n", "Docs/b.md": "v1\n"}, broken=["Docs/a.md", "Docs/b.md"])
    exe = tmp_path / "yandex-disk"
    exe.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).with_name('fake_yandex_disk.py')} \"$@\"\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("YANDEXDISK_BINARY", str(exe))
    for k, v in d.env.items():
        if k.startswith("FAKE_YD_"):
            monkeypatch.setenv(k, v)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    return d


def test_lists_then_repairs_all(term, capsys):
    assert cli.main(["repair"]) == 0
    assert "No stuck files" in capsys.readouterr().out
    term.break_file("Docs/a.md")
    term.break_file("Docs/b.md")
    term.wait_state("error")
    assert cli.main(["repair"]) == 1
    out = capsys.readouterr().out
    assert "2 stuck files" in out and "Docs/a.md" in out and "delta" in out
    assert cli.main(["repair", "--all"]) == 0
    out = capsys.readouterr().out
    assert out.count("  ok  ") == 2 and "2 uploaded again" in out
    assert term.wait_state("idle") == "idle"
    assert cli.main(["repair"]) == 0


def test_log_of_one_file(term, capsys):
    term.break_file("Docs/a.md")
    term.wait_state("error")
    assert cli.main(["repair", "--log", "Docs/a.md"]) == 0
    out = capsys.readouterr().out
    assert "HTTP 500" in out and "delta" in out


def test_restore_after_a_crash(term, capsys):
    term.break_file("Docs/a.md")
    term.wait_state("error")
    e = heal.HealEngine(str(term.base), ["Docs/a.md"], strategy="fresh")
    while e.jobs[0].state != heal.RENAMED:
        e.tick()
    e._lock.release()
    assert cli.main(["repair", "--restore"]) == 0
    assert "back  Docs/a.md" in capsys.readouterr().out
    assert (term.base / "Docs/a.md").exists()
    assert cli.main(["repair", "--restore"]) == 0
    assert "Nothing is out of place" in capsys.readouterr().out
