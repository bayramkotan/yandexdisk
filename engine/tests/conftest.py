import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fake_api import Fake  # noqa: E402

from yandexdisk_engine import api, engine  # noqa: E402


class Pair:
    """A local folder and a folder on the pretend Yandex Disk, already set up."""

    def __init__(self, fake, local):
        self.fake, self.local = fake, local
        self.client = api.Client(pause=0.02)
        self.cfg = engine.setup(str(local), "/t", self.client)
        self.cfg.settle_seconds = 0
        self.cfg.save()

    def engine(self):
        return engine.Engine(client=api.Client(pause=0.02))

    def sync(self):
        e = self.engine()
        ok, _ = e.attempt()
        self.status = dict(e.status)
        e.close()
        return ok

    def write(self, rel, text):
        p = self.local / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode())

    def files(self):
        return {p.relative_to(self.local).as_posix(): p.read_bytes().decode() for p in self.local.rglob("*")
                if p.is_file() and engine.PRIVATE not in p.parts}

    def trash(self):
        return sorted(p.name for p in (self.local / engine.PRIVATE / "trash").rglob("*") if p.is_file())

    def same(self):
        return self.files() == self.fake.files()


@pytest.fixture
def fake(monkeypatch, tmp_path):
    f = Fake()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "cfg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    monkeypatch.delenv("YANDEXDISK_PROFILE", raising=False)
    monkeypatch.setenv("YANDEXDISK_ENGINE_API", f.url)
    monkeypatch.setenv("YANDEXDISK_ENGINE_OAUTH", f.url)
    monkeypatch.setenv("YANDEXDISK_ENGINE_TOKEN", "good")
    yield f
    f.httpd.shutdown()


@pytest.fixture
def pair(fake, tmp_path):
    return Pair(fake, tmp_path / "folder")
