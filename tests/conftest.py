"""Shared fixtures: a real background fake daemon per test, and isolated state folders."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

FAKE = Path(__file__).with_name("fake_yandex_disk.py")


class FakeDisk:
    def __init__(self, base: Path, env: dict):
        self.base = base
        self.env = {**os.environ, "FAKE_YD_DIR": str(base), **env}

    def run(self, *args) -> str:
        r = subprocess.run([sys.executable, str(FAKE), *args], env=self.env, capture_output=True, text=True)
        return r.stdout

    def start(self):
        self.run("start")
        self.wait_state("idle", "error")

    def stop(self):
        self.run("stop")

    def state(self) -> str:
        out = self.run("status")
        for line in out.splitlines():
            if line.startswith("Synchronization core status:"):
                return line.split(":", 1)[1].strip()
        return "stopped"

    def wait_state(self, *states, timeout=15.0) -> str:
        end = time.time() + timeout
        while time.time() < end:
            st = self.state()
            if st in states:
                return st
            time.sleep(0.1)
        raise AssertionError(f"daemon never reached {states}; now {self.state()}\n{self.core()}")

    def core(self) -> str:
        try:
            return (self.base / ".sync" / "core.log").read_text()
        except OSError:
            return ""

    def write(self, rel: str, text: str):
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def break_file(self, rel: str, text="v1\n", more="v2\n"):
        """A file whose server copy is damaged, then changed locally: the daemon gets stuck on it."""
        assert (self.base / rel).exists()
        with open(self.base / rel, "a") as fh:
            fh.write(more)


@pytest.fixture
def state_dirs(tmp_path, monkeypatch):
    """Point every state file of the heal module into the test's folder."""
    from yandexdisk import heal
    st = tmp_path / "state"
    monkeypatch.setattr(heal, "PARK_DIR", st / "parked")
    monkeypatch.setattr(heal, "KEPT_DIR", st / "kept")
    monkeypatch.setattr(heal, "LEGACY_DIR", st / "reupload")
    monkeypatch.setattr(heal, "HISTORY", st / "repairs.json")
    monkeypatch.setattr(heal, "MEMORY", st / "heal-memory.json")
    return st


@pytest.fixture
def fake_disk(tmp_path):
    made = []

    def make(files: dict, broken=(), **env) -> FakeDisk:
        base = tmp_path / "disk"
        for rel, text in files.items():
            p = base / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        e = {"FAKE_YD_BROKEN": ",".join(broken), "FAKE_YD_RETRY": "3", "FAKE_YD_LAG": "0.3",
             "FAKE_YD_INDEX": "0.2"}
        e.update({k: str(v) for k, v in env.items()})
        d = FakeDisk(base, e)
        d.start()
        made.append(d)
        return d

    yield make
    for d in made:
        d.stop()
