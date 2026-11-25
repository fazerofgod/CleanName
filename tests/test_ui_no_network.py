"""The UI never touches the network: a dead NAS freezes nothing (reads come from the monitor's cache,
stats of a volume run in workers, the launch remount follows the monitor's first answer)."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QObject, QTimer, QUrl

from cleanname.core import volumes
from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.session import Session
from cleanname.core.shortcut_state import ShortcutRecord, load_shortcut_state, save_shortcut_state
from cleanname.ui.finder import resolve_reveal_path
from cleanname.ui.main_window import MainWindow
from cleanname.ui.workers import VolumeMonitor, WorkerThread

FAKE = "/Volumes/FakeNAS"
ALIVE = "/Volumes/AliveNAS"


@pytest.fixture
def real_monitor(monkeypatch: pytest.MonkeyPatch) -> None:
    """A real checking thread (the suite checks inline), its own registry of stuck probes, a short timeout."""
    monkeypatch.setattr(VolumeMonitor, "synchronous", False)
    monkeypatch.setattr(volumes, "STAT_TIMEOUT", 0.3)
    monkeypatch.setattr(volumes, "_hung", {})
    monkeypatch.setattr(volumes, "device_of", lambda p: 1)
    monkeypatch.setattr(volumes, "mount_source", lambda p: None)


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch):
    """A fresh process-wide state cache (what widgets without a reference to the monitor read)."""
    from cleanname.core import volume_state

    fresh = volume_state.VolumeStateCache()
    monkeypatch.setattr(volume_state, "_active", fresh)
    return fresh


def _window(qtbot, tmp_path: Path, favorites: list[str]) -> MainWindow:
    win = MainWindow(Settings(bookmarks=list(favorites), verify_shortcuts_on_startup=False),
                     state_path=tmp_path / "ui.json", shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    return win


def _dead_volume(monkeypatch: pytest.MonkeyPatch, seconds: float = 2.0) -> list[str]:
    """Every probe of a path on FAKE sleeps like a hung SMB stat (the probe gives up after STAT_TIMEOUT)."""
    probed: list[str] = []
    real = volumes._is_available_now

    def probe(path, expected_dev):
        if str(path).startswith(FAKE):
            probed.append(str(path))
            time.sleep(seconds)
            return True
        return real(path, expected_dev)

    monkeypatch.setattr(volumes, "_is_available_now", probe)
    return probed


def _hung_stats(monkeypatch: pytest.MonkeyPatch, prefix: str = FAKE, delay: float = 0.3) -> list[tuple[str, bool]]:
    """is_dir / lexists / resolve of a path under ``prefix`` block like a hung mount; the list records
    (call, made on the UI thread)."""
    seen: list[tuple[str, bool]] = []
    real_is_dir, real_lexists, real_resolve = Path.is_dir, os.path.lexists, Path.resolve

    def hang(name: str, path) -> bool:
        if not str(path).startswith(prefix):
            return False
        seen.append((name, threading.current_thread() is threading.main_thread()))
        time.sleep(delay)
        return True

    monkeypatch.setattr(Path, "is_dir", lambda self, *a, **k: False if hang("is_dir", self) else real_is_dir(self, *a, **k))
    monkeypatch.setattr(os.path, "lexists", lambda p: False if hang("lexists", p) else real_lexists(p))
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **k: self if hang("resolve", self) else real_resolve(self, *a, **k))
    return seen


def _on_ui(seen: list[tuple[str, bool]]) -> list[str]:
    return [name for name, ui in seen if ui]


# -- the window never waits for a dead volume -------------------------------------------------------
def test_dead_volume_never_freezes_the_ui(qtbot, tmp_path: Path, monkeypatch, real_monitor) -> None:
    probed = _dead_volume(monkeypatch)
    favorites = [f"{FAKE}/Show{i}" for i in range(5)]
    win = _window(qtbot, tmp_path, favorites)
    ticks: list[float] = []
    t0 = time.monotonic()
    QTimer.singleShot(0, lambda: ticks.append(time.monotonic() - t0))
    start = time.monotonic()
    for path in favorites:  # five favorites on a volume whose probe is asleep
        win._is_available(path)
    asking = time.monotonic() - start
    qtbot.waitUntil(lambda: bool(ticks), timeout=1000)  # the event loop answered while the probe sleeps
    qtbot.waitUntil(lambda: all(win.shortcuts.is_missing(p) for p in favorites), timeout=5000)  # the monitor reported
    reported = time.monotonic() - t0
    start = time.monotonic()
    later = [win._is_available(p) for p in favorites]
    reading = time.monotonic() - start
    print(f"\n[dead volume, 5 favorites] 5 x _is_available: {asking * 1000:.1f} ms; event loop tick: "
          f"{ticks[0] * 1000:.1f} ms; monitor report after {reported:.2f} s; 5 reads then: {reading * 1000:.1f} ms")
    assert asking < 0.2 and reading < 0.2 and ticks[0] < 0.1
    assert not any(later) and all(win.shortcuts.is_missing(p) for p in favorites)  # the UI followed the report
    assert probed == [FAKE]  # one probe for the volume, none for the five favorites


def test_adding_shortcuts_on_a_dead_volume_does_not_stat_it_on_the_ui_thread(
        qtbot, tmp_path: Path, monkeypatch, real_monitor) -> None:
    _dead_volume(monkeypatch)
    win = _window(qtbot, tmp_path, [f"{FAKE}/Show0"])
    qtbot.waitUntil(lambda: not win._is_available(f"{FAKE}/Show0"), timeout=5000)
    stats = _hung_stats(monkeypatch)
    start = time.monotonic()
    added = win.add_shortcuts([Path(f"{FAKE}/New{i}") for i in range(5)])
    elapsed = time.monotonic() - start
    print(f"\n[dead volume, add_shortcuts x5] UI thread blocked {elapsed * 1000:.0f} ms")
    assert elapsed < 0.2, f"UI frozen for {elapsed:.2f} s by is_dir on a dead volume"
    assert _on_ui(stats) == [] and added == []  # a volume known to be gone takes no new shortcut


def test_local_shortcuts_keep_the_direct_check(qtbot, tmp_path: Path, real_monitor) -> None:
    win = _window(qtbot, tmp_path, [])
    folder = tmp_path / "Films"
    folder.mkdir()
    (tmp_path / "file.mkv").write_bytes(b"x")
    assert win.add_shortcuts([folder, tmp_path / "file.mkv", tmp_path / "nope"]) == [str(folder)]
    assert str(folder) in win.session.bookmarks and str(tmp_path / "file.mkv") not in win.session.bookmarks


def test_dropped_folders_on_a_volume_follow_the_monitor(qtbot, tmp_path: Path, monkeypatch, real_monitor) -> None:
    monkeypatch.setattr(volumes, "_is_available_now",
                        lambda path, dev: str(path) == ALIVE or Path(str(path)).name.startswith("Drop"))
    win = _window(qtbot, tmp_path, [])
    local = tmp_path / "LocalDrop"
    local.mkdir()
    drop = Path(f"{ALIVE}/Drop1")
    stats = _hung_stats(monkeypatch, ALIVE)
    win.session.input_paths = [drop, Path(f"{ALIVE}/clip.mkv"), local]
    start = time.monotonic()
    first = win._dropped_dirs()
    assert time.monotonic() - start < 0.2
    assert first == [local]  # local: the disk, as before; on the volume: left out until the monitor answers
    qtbot.waitUntil(lambda: win._dropped_dirs() == [drop, local], timeout=5000)  # the file never becomes a folder
    assert _on_ui(stats) == []


def test_dropping_folders_on_the_shortcuts_panel_never_stats_a_volume(tmp_path: Path, monkeypatch, cache) -> None:
    from cleanname.ui.shortcuts_panel import ShortcutsPanel

    stats = _hung_stats(monkeypatch)
    local = tmp_path / "Films"
    local.mkdir()
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(f"{FAKE}/Films"), QUrl.fromLocalFile(str(local))])
    start = time.monotonic()
    assert ShortcutsPanel._dropped_folders(mime) == [Path(f"{FAKE}/Films"), local]  # unknown: taken, checked after
    cache.set_volume(FAKE, False)  # the monitor found the volume gone
    assert ShortcutsPanel._dropped_folders(mime) == [local]
    assert time.monotonic() - start < 0.2 and _on_ui(stats) == []


def test_reveal_never_stats_a_volume(tmp_path: Path, monkeypatch, cache) -> None:
    stats = _hung_stats(monkeypatch)
    target = Path(f"{FAKE}/Films/a.mkv")
    assert resolve_reveal_path(target) == target  # Finder shows it (or says it cannot): no stat of ours
    cache.set_volume(FAKE, False)
    assert resolve_reveal_path(target) in (None, Path("/Volumes"))  # nothing to show on a dead volume
    assert _on_ui(stats) == []
    local = tmp_path / "x.mkv"
    local.write_bytes(b"x")
    assert resolve_reveal_path(local) == local  # a local path: the disk, as before
    assert resolve_reveal_path(tmp_path / "gone" / "x.mkv") == tmp_path


def test_volume_root_confirmation_does_not_resolve_a_volume_path(qtbot, monkeypatch) -> None:
    from cleanname.ui import cleanup_dialog

    asked: list[str] = []
    monkeypatch.setattr(cleanup_dialog, "whole_root_kind", lambda raw, settings: "volume")
    dialog = cleanup_dialog.CleanupDialog(Session(Settings()), HistoryStore(), roots=[Path(FAKE)],
                                          confirm_scan=lambda text: asked.append(text) or False)
    qtbot.addWidget(dialog)
    stats = _hung_stats(monkeypatch)
    start = time.monotonic()
    assert dialog._confirm_whole_roots([Path(FAKE)]) is False
    elapsed = time.monotonic() - start
    assert elapsed < 0.2, f"UI frozen for {elapsed:.2f} s by resolve() on a volume"
    assert asked and asked[0].startswith(f"{FAKE} is the root of volume FakeNAS.") and _on_ui(stats) == []


def test_sizes_stat_runs_on_the_sizes_thread(qtbot, monkeypatch) -> None:
    from cleanname.ui.sizes_view import STATE_MISSING, SizesWorker

    stats = _hung_stats(monkeypatch, delay=0)
    worker = SizesWorker(lambda: None)  # the index is never reached: the folder does not exist
    host = QObject()
    runner = WorkerThread(worker, host, "test-sizes")
    got: list[dict] = []
    worker.loaded.connect(lambda _id, results: got.append(results))
    worker.load(1, [f"{FAKE}/Films"], {})
    qtbot.waitUntil(lambda: bool(got), timeout=3000)
    runner.stop()
    assert stats == [("is_dir", False)]  # the stat is made by the worker, never by the UI thread
    assert got[0][f"{FAKE}/Films"].state == STATE_MISSING


# -- launch: the remount follows the monitor's first answer --------------------------------------------
def test_launch_remount_follows_the_monitors_first_answer(qtbot, tmp_path: Path, monkeypatch, real_monitor) -> None:
    from cleanname.core import volume_state

    url = "smb://user@nas.local/FakeNAS"
    favorites = [f"{FAKE}/Films", f"{FAKE}/Series", f"{FAKE}/Docs"]
    state = load_shortcut_state(tmp_path / "sc.json")
    for path in favorites:
        state.set(path, ShortcutRecord(mount_url=url))
    save_shortcut_state(state, tmp_path / "sc.json")
    up = {"now": False}
    monkeypatch.setattr(volumes, "is_available", lambda path, dev=None: up["now"] or not str(path).startswith(FAKE))
    mounts: list[tuple[str, list]] = []

    def remount(link, timeout=0):
        # what the monitor had reported when the mount started
        mounts.append((link, [volume_state.active().get(p) for p in favorites]))  # as the UI sees them (volume-wide)
        up["now"] = True
        return True

    monkeypatch.setattr(volumes, "try_remount", remount)
    win = _window(qtbot, tmp_path, favorites)
    qtbot.waitUntil(lambda: len(mounts) == 1, timeout=5000)
    assert mounts[0] == (url, [False, False, False])  # decided on the report, not on a probe of its own
    qtbot.waitUntil(lambda: all(win._is_available(p) for p in favorites), timeout=5000)
    qtbot.wait(200)
    assert len(mounts) == 1  # one mount for the three shortcuts of the volume, once per launch
    assert not any(win.shortcuts.is_missing(p) for p in favorites)
