from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from cleanname.cli import main
from cleanname.core import watch
from cleanname.core.config import Settings, save_settings


def _folder(tmp_path: Path) -> Path:
    folder = tmp_path.resolve() / "watched"
    folder.mkdir()
    (folder / "Heat.1995.mkv").write_bytes(b"x" * 10)
    settings = Settings()
    settings.watch.folders = [{"path": str(folder), "type": "film"}]
    save_settings(settings)
    return folder


def test_no_valid_folder(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["watch", "run", "--once"]) == 2
    assert "No valid watched folder" in capsys.readouterr().err


def test_once_status_log_pause(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                               capsys: pytest.CaptureFixture[str]) -> None:
    folder = _folder(tmp_path)
    monkeypatch.setattr(watch, "MIN_GRACE", 0.2)
    monkeypatch.setattr(watch, "MIN_INTERVAL", 0.1)
    settings = Settings()
    settings.watch.folders = [{"path": str(folder), "type": "film"}]
    settings.watch.grace_seconds = 0
    settings.watch.interval_seconds = 0
    save_settings(settings)
    assert main(["watch", "run", "--once", "--dry-run"]) == 0
    assert (folder / "Heat.1995.mkv").exists() and not watch.db_path().exists()
    assert main(["watch", "run", "--once"]) == 0
    assert (folder / "Heat (1995)/Heat (1995).mkv").exists()
    capsys.readouterr()
    assert main(["watch", "status", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert not data["paused"] and {e["state"] for e in data["entries"]} == {"done"}
    assert main(["watch", "log", "--limit", "1", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
    assert main(["watch", "pause"]) == 0 and watch.is_paused()
    assert main(["watch", "resume"]) == 0 and not watch.is_paused()
    assert main(["watch", "retry", "nope"]) == 2
    assert main(["watch", "accept", data["entries"][0]["id"]]) == 2


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_signal_stops_cleanly(tmp_path: Path, signum: int) -> None:
    _folder(tmp_path)
    src = str(Path(watch.__file__).parents[2])
    proc = subprocess.Popen([sys.executable, "-m", "cleanname.cli", "watch", "run"], stderr=subprocess.PIPE,
                            text=True, env={**os.environ, "PYTHONPATH": src})
    try:
        for line in proc.stderr:
            if line.startswith("watching "):
                break
        proc.send_signal(signum)
        assert proc.wait(timeout=20) == 0
    finally:
        proc.kill()
        proc.communicate()
