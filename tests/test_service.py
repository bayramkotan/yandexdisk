from pathlib import Path

from yandexdisk import diagnostics, service, shortcuts, ydconfig


def test_unit_text():
    text = service.render_unit("/usr/bin/yandex-disk", "/home/u/.config/yandex-disk/config.cfg")
    assert "ExecStart=/usr/bin/yandex-disk start --no-daemon --config=\"/home/u/.config/yandex-disk/config.cfg\"" in text
    assert "Restart=on-failure" in text and "WantedBy=default.target" in text


def test_frontend_autostart_override(tmp_path, monkeypatch):
    user, system = tmp_path / "user", tmp_path / "etc"
    user.mkdir()
    system.mkdir()
    (system / "yandex-disk-indicator.desktop").write_text(
        "[Desktop Entry]\nType=Application\nExec=yandex-disk-indicator\n")
    monkeypatch.setattr(service, "AUTOSTART_DIRS", [user, system])
    entries = service.frontend_autostarts()
    assert len(entries) == 1 and entries[0][1] is True
    service.disable_frontend_autostart(entries[0][0])
    entries = service.frontend_autostarts()
    assert entries[0][0].parent == user and entries[0][1] is False
    monkeypatch.setattr(service, "Path", Path)
    service.enable_frontend_autostart(entries[0][0])
    text = (user / "yandex-disk-indicator.desktop").read_text() if (user / "yandex-disk-indicator.desktop").exists() else ""
    assert "Hidden=true" not in text


def test_shortcuts(tmp_path, monkeypatch):
    monkeypatch.setattr(shortcuts, "desktop_dir", lambda: tmp_path / "Desktop")
    sync = tmp_path / "Yandex.Disk"
    sync.mkdir()
    p = shortcuts.create("folder", str(sync))
    assert p.is_symlink() and p.resolve() == sync.resolve()
    a = shortcuts.create("service", str(sync))
    assert "--page service" in a.read_text() and a.stat().st_mode & 0o111
    assert shortcuts.exists("folder") and shortcuts.remove("folder") and not shortcuts.exists("folder")


def test_exclude_spacing(tmp_path, monkeypatch):
    cfg = tmp_path / "config.cfg"
    cfg.write_text('dir="%s"\nexclude-dirs="Books, Tools"\nauth="%s"\n' % (tmp_path, tmp_path / "passwd"))
    loaded = ydconfig.load(cfg)
    assert loaded.exclude_dirs == ["Books", "Tools"]
    ydconfig.save(loaded)
    assert 'exclude-dirs="Books,Tools"' in cfg.read_text()
