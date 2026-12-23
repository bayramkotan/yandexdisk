"""Storage scan, leftover copies and the file manager menu."""
from pathlib import Path

from yandexdisk import filemanager as fm
from yandexdisk import scan


def tree(base: Path, files: dict):
    for rel, data in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())


def test_sizes_add_up(tmp_path):
    tree(tmp_path, {"a/x.bin": b"1" * 1000, "a/deep/y.bin": b"2" * 3000, "b/z.bin": b"3" * 500,
                    "top.txt": b"4" * 10, ".sync/core.log": b"5" * 9999})
    s = scan.Scan(str(tmp_path)).run()
    assert s.done and s.total == 4510 and s.files == 4
    assert s.sizes["a"] == 4000 and s.sizes["a/deep"] == 3000 and s.sizes["b"] == 500
    rows = s.rows("")
    assert [r[0] for r in rows] == ["a", "b", "Files in this folder"]
    assert rows[2][2] == 10 and rows[2][3] == 1
    assert s.largest[0][:2] == (3000, "a/deep/y.bin")
    assert ".sync" not in s.sizes


def test_classify_names():
    assert scan.classify("a.reupload-1a2b.md") == ("repair", "a.md")
    assert scan.classify("a (restored 20261205-101500).md") == ("restored", "a.md")
    assert scan.classify("TODO (2).md") == ("numbered", "TODO.md")
    assert scan.classify("notes (conflicted copy 2026-12-01).txt") == ("conflict", "notes.txt")
    assert scan.classify("Report 2026.pdf") is None
    assert scan.classify("Plan (final).docx") is None


def test_leftovers_are_compared_with_the_original(tmp_path):
    tree(tmp_path, {"h/p_TODO.md": "same", "h/p_TODO (2).md": "same", "h/p_TODO (3).md": "other",
                    "h/x.reupload-00ff.md": "stranded", "h/Album (2).jpg": "no original here"})
    s = scan.Scan(str(tmp_path)).run()
    got = {lo.path: (lo.kind, lo.verdict) for lo in s.leftovers}
    assert got == {"h/p_TODO (2).md": ("numbered", "identical"), "h/p_TODO (3).md": ("numbered", "different"),
                   "h/x.reupload-00ff.md": ("repair", "alone")}


def test_dolphin_menu_file(tmp_path, monkeypatch):
    monkeypatch.setattr(fm, "DOLPHIN", tmp_path / "kio" / "servicemenus" / "yandexdisk.desktop")
    monkeypatch.setattr(fm, "DOLPHIN_KF5", tmp_path / "kservices5" / "ServiceMenus" / "yandexdisk.desktop")
    made = fm.install("dolphin")
    assert made == [fm.DOLPHIN] and fm.installed("dolphin")
    text = fm.DOLPHIN.read_text()
    assert "Type=Service" in text and "MimeType=all/all;inode/directory;" in text
    assert "X-KDE-Submenu=Yandex Disk" in text and "fm link %F" in text
    assert text.count("[Desktop Action yd_") == len(fm.ACTIONS)
    assert fm.DOLPHIN.stat().st_mode & 0o111, "Plasma 6 ignores service menus that are not executable"
    assert fm.remove("dolphin") == [fm.DOLPHIN] and not fm.installed("dolphin")


def test_nautilus_and_nemo_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(fm, "NAUTILUS_DIR", tmp_path / "nautilus" / "Yandex Disk")
    monkeypatch.setattr(fm, "NEMO_DIR", tmp_path / "nemo")
    scripts = fm.install("nautilus")
    assert len(scripts) == len(fm.ACTIONS)
    body = (fm.NAUTILUS_DIR / "Copy public link").read_text()
    assert body.startswith("#!/bin/sh") and "NAUTILUS_SCRIPT_SELECTED_FILE_PATHS" in body and "fm link --stdin" in body
    fm.install("nemo")
    text = (fm.NEMO_DIR / "yandexdisk-exclude.nemo_action").read_text()
    assert "[Nemo Action]" in text and "Extensions=dir;" in text and "Quote=double" in text
    fm.remove("nautilus")
    assert not fm.NAUTILUS_DIR.exists()


def test_paths_inside_and_outside(tmp_path):
    base = tmp_path / "Yandex.Disk"
    (base / "Docs" / "Sub dir").mkdir(parents=True)
    (base / "Docs" / "a b.md").write_text("x")
    assert fm.rel_in(str(base), str(base / "Docs" / "a b.md")) == "Docs/a b.md"
    assert fm.rel_in(str(base), str(base)) == ""
    assert fm.rel_in(str(base), str(tmp_path / "elsewhere.txt")) is None
    assert fm.rel_in(str(base), str(base / ".." / "x")) is None
    assert fm.web_url(str(base), str(base / "Docs" / "a b.md")) == "https://disk.yandex.com/client/disk/Docs"
    assert fm.web_url(str(base), str(base / "Docs" / "Sub dir")) == \
        "https://disk.yandex.com/client/disk/Docs/Sub%20dir"
    assert fm.web_url(str(base), str(base)) == "https://disk.yandex.com/client/disk"
    assert fm.decode(fm.encode("link", ["/a/b c", "/d"])[3:]) == ("link", ["/a/b c", "/d"])


def test_desktop_entry_has_launcher_actions():
    from yandexdisk import autostart
    text = autostart._desktop(hidden=False)
    assert "Actions=SyncNow;Toggle;OpenFolder;Stuck;Web;" in text
    assert "[Desktop Action Toggle]" in text and " toggle" in text
    assert "Actions=" not in autostart._desktop(hidden=True)
