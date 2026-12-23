"""The whole app, offscreen, against the background fake daemon."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")


def test_app_repairs_on_its_own_and_keeps_sync_alive(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path / "home"), XDG_CONFIG_HOME=str(tmp_path / "cfg"),
               XDG_STATE_HOME=str(tmp_path / "state"), XDG_CACHE_HOME=str(tmp_path / "cache"),
               XDG_DATA_HOME=str(tmp_path / "data"), QT_QPA_PLATFORM="offscreen")
    env.pop("YANDEXDISK_BINARY", None)
    (tmp_path / "home").mkdir()
    src = Path(__file__).resolve().parents[1] / "src"
    env["PYTHONPATH"] = str(src) + os.pathsep + env.get("PYTHONPATH", "")
    p = subprocess.run([sys.executable, str(Path(__file__).with_name("gui_scenario.py")), str(tmp_path)],
                       env=env, capture_output=True, text=True, timeout=180)
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("REPORT ")), None)
    assert line, f"no report\nstdout:\n{p.stdout[-3000:]}\nstderr:\n{p.stderr[-3000:]}"
    r = json.loads(line[7:])
    assert r["errors"] == [], r
    assert "Traceback" not in p.stderr, p.stderr[-3000:]
    assert r["auto_default"] is True
    assert r["pages"] >= 17
    assert sum(len(x["fixed"]) for x in r["runs"]) == 3 and all(x["auto"] for x in r["runs"])
    assert all(not x["still"] for x in r["runs"])
    assert r["files"] == {n: "v1\nv2\n" for n in r["files"]} and len(r["files"]) == 3
    assert r["temp_names"] == [] and r["out_of_place"] == 0
    assert any("uploaded again" in n for n in r["notes"])
    assert not any("server failure" in n for n in r["notes"]), "a file that is repaired on its own is not an alarm"
    assert r["published"] == ["https://disk.yandex.com/d/FakeLink123"]
    assert r["guardian_restarted"] is True
