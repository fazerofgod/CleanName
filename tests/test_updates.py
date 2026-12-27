"""Update check and installation, without network."""

from __future__ import annotations

import io
import json
import subprocess
import urllib.error
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

from cleanname import __version__
from cleanname.core import updates
from cleanname.core.config import Settings
from cleanname.ui.main_window import MainWindow


@pytest.mark.parametrize(("remote", "local", "newer"), [
    ("0.4.0", "0.3.0", True), ("0.10.0", "0.9.9", True), ("v1.0.0", "0.3.0", True),
    ("0.3.0", "0.3.0", False), ("0.2.9", "0.3.0", False), ("0.4.0-beta", "0.3.0", False),
    ("nonsense", "0.3.0", False), ("0.3.0", "0.3.0-beta", False),
])
def test_is_newer(remote: str, local: str, newer: bool) -> None:
    assert updates.is_newer(remote, local) is newer


def test_latest_release(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"tag_name": "v9.0.0", "html_url": "https://github.com/x", "assets": [
        {"name": "a.dmg", "browser_download_url": "https://github.com/a"}]}
    monkeypatch.setattr(updates.urllib.request, "urlopen",
                        lambda *a, **k: io.BytesIO(json.dumps(payload).encode()))
    assert updates.latest_release() == ("9.0.0", "https://github.com/x", {"a.dmg": "https://github.com/a"})
    for error in (urllib.error.HTTPError(updates.LATEST_URL, 404, "Not Found", None, None),
                  urllib.error.URLError("offline")):
        def fail(*a, _error=error, **k):
            raise _error
        monkeypatch.setattr(updates.urllib.request, "urlopen", fail)
        assert updates.latest_release() is None


def test_checksum_mismatch_installs_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(updates.platform, "machine", lambda: "arm64")
    name = "CleanName-v9.0.0-arm64.dmg"
    files = {"dmg": b"tampered", "sums": f"{'0' * 64}  {name}\n".encode()}

    class Response(io.BytesIO):
        headers: dict = {}

    monkeypatch.setattr(updates, "_open", lambda url, timeout: Response(files[url]))
    monkeypatch.setattr(updates.tempfile, "mkdtemp", lambda **k: str(tmp_path))
    ran: list = []
    monkeypatch.setattr(updates.subprocess, "run", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(updates.subprocess, "Popen", lambda *a, **k: ran.append(a))
    with pytest.raises(updates.UpdateError, match="checksum"):
        updates.install_frozen(updates.Release("9.0.0", "", {name: "dmg", updates.SUMS: "sums"}))
    assert not ran and not tmp_path.exists()


def test_update_source_refuses_a_dirty_tree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "mine.txt").write_text("work in progress")
    updated, message = updates.update_source(repo)
    assert not updated and "local changes" in message
    assert (repo / "mine.txt").read_text() == "work in progress"


@pytest.mark.parametrize(("version", "offered"), [("999.0.0", True), (__version__, False)])
def test_startup_check_offers_only_a_newer_release(qtbot, monkeypatch: pytest.MonkeyPatch,
                                                   version: str, offered: bool) -> None:
    monkeypatch.setattr(updates, "latest_release",
                        lambda: updates.Release(version, "https://github.com/x", {}))
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append(box.text()))
    window = MainWindow(Settings())
    qtbot.addWidget(window)
    window.run_startup_update_check()
    qtbot.waitUntil(lambda: not window.updater.running)
    assert bool(shown) is offered
    window.run_startup_update_check()  # once a day
    assert not window.updater.running
