"""NAS speed: reachability per volume with timeouts, parallel remounts, few syscalls, clean quit."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from cleanname.core import volumes
from cleanname.core.config import Settings
from cleanname.core.models import Mode
from cleanname.core.planner import PlanCancelled
from cleanname.core.session import Session
from cleanname.ui import main_window as mw
from cleanname.ui.main_window import MainWindow
from cleanname.ui.workers import VolumeMonitor, WorkerThread


# -- reachability ---------------------------------------------------------------------------------
def test_is_available_gives_up_on_a_hung_mount(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = threading.Event()
    calls: list[str] = []

    def hang(path, dev):
        calls.append(str(path))
        gate.wait(10)
        return True

    monkeypatch.setattr(volumes, "_is_available_now", hang)
    start = time.monotonic()
    assert volumes.is_available("/Volumes/Dead/x", timeout=0.2) is False
    assert time.monotonic() - start < 1.5
    start = time.monotonic()
    assert volumes.is_available("/Volumes/Dead/x", timeout=0.2) is False  # no second stuck probe
    assert time.monotonic() - start < 0.1 and len(calls) == 1
    gate.set()
    time.sleep(0.3)
    assert volumes.is_available("/Volumes/Dead/x", timeout=1) is True  # the probe finally returned


def test_probe_tests_each_volume_once(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(volumes, "is_available", lambda p, dev=None: seen.append(str(p)) or "Dead" not in str(p))
    monkeypatch.setattr(volumes, "device_of", lambda p: 7)
    monkeypatch.setattr(volumes, "mount_source", lambda p: None)
    monitor = VolumeMonitor()
    paths = ["/Volumes/Films/a", "/Volumes/Films/b", "/Volumes/Dead/c", "/Volumes/Dead/d"]
    out = monitor._probe(paths)
    assert out == {"/Volumes/Films/a": True, "/Volumes/Films/b": True,
                   "/Volumes/Dead/c": False, "/Volumes/Dead/d": False}
    assert seen.count("/Volumes/Films") == 1 and seen.count("/Volumes/Dead") == 1
    assert "/Volumes/Dead/c" not in seen and "/Volumes/Dead/d" not in seen  # a dead volume: no per-shortcut stat


def test_remounts_run_in_parallel_once_per_volume_and_never_block_checks(qtbot, monkeypatch) -> None:
    monkeypatch.setattr(VolumeMonitor, "synchronous", False)
    gate = threading.Event()
    started: list[str] = []
    lock = threading.Lock()

    def remount(url, timeout=0):
        with lock:
            started.append(url)
        gate.wait(10)
        return True

    monkeypatch.setattr(volumes, "try_remount", remount)
    monkeypatch.setattr(volumes, "is_available", lambda p, dev=None: "Local" in str(p))
    monkeypatch.setattr(volumes, "device_of", lambda p: 1)
    monkeypatch.setattr(volumes, "mount_source", lambda p: None)
    monitor = VolumeMonitor()
    answers: list[tuple[str, bool]] = []
    done: list[tuple[str, bool]] = []
    monitor.availability_changed.connect(lambda p, ok: answers.append((p, ok)))
    monitor.remount_finished.connect(lambda n, ok: done.append((n, ok)))
    monitor.check(["/Volumes/Local/z"])
    monitor.remount({"/Volumes/A/1": "smb://a", "/Volumes/A/2": "smb://a", "/Volumes/B/1": "smb://b"},
                    only_offline=False)
    qtbot.waitUntil(lambda: len(started) == 2, timeout=5000)  # both volumes at once, A only once
    assert sorted(started) == ["smb://a", "smb://b"]
    monitor.check(["/Volumes/Local/y"])  # answered while two remounts are still blocked
    qtbot.waitUntil(lambda: monitor.is_known("/Volumes/Local/y"), timeout=5000)
    assert not done
    gate.set()
    qtbot.waitUntil(lambda: len(done) == 2, timeout=5000)
    assert sorted(n for n, _ in done) == ["A", "B"]
    monitor.stop()


# -- syscalls -------------------------------------------------------------------------------------
def _build(root: Path, shows: int = 6, movies: int = 6) -> int:
    n = 0
    for s in range(shows):
        folder = root / f"Show.Number.{s}.S01.1080p.WEB-DL.x264-GRP"
        folder.mkdir(parents=True)
        for e in range(1, 16):
            for ext in ("mkv", "srt"):
                (folder / f"Show.Number.{s}.S01E{e:02d}.1080p.WEB-DL.x264-GRP.{ext}").write_bytes(b"x")
                n += 1
    for m in range(movies):
        folder = root / f"Movie.Title.{m}.{1980 + m}.1080p.BluRay.x264-GRP"
        folder.mkdir(parents=True)
        for ext in ("mkv", "nfo"):
            (folder / f"Movie.Title.{m}.{1980 + m}.1080p.BluRay.x264-GRP.{ext}").write_bytes(b"x")
            n += 1
    return n


def test_verify_costs_few_syscalls_per_item(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "nas"
    root.mkdir()
    files = _build(root)
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([root])
    count = {"n": 0}
    for name in ("stat", "lstat", "scandir", "listdir", "access", "readlink"):
        real = getattr(os, name)

        def wrap(*a, _real=real, **k):
            count["n"] += 1
            return _real(*a, **k)

        monkeypatch.setattr(os, name, wrap)
    result = session.verify()
    session.refresh_plan(use_scan_listing=True)
    session.save_analysis_cache([str(root)])
    items = len(session.items)
    assert result.added and items >= files
    # DirEntry.stat is not counted here; the scan does one scandir per folder; it was about 42 per item (realpath of every item, lstat again in the cache, plan probes)
    assert count["n"] / items < 4, count["n"] / items  # small tree: fixed costs (roots, engines) weigh more


def test_plan_probe_answers_from_the_scan_listing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cleanname.core.planner import _Probe

    folder = tmp_path / "d"
    folder.mkdir()
    (folder / "Film.mkv").write_bytes(b"x")
    (folder / "Sub").mkdir()
    probe = _Probe({folder: {"Film.mkv": "f", "Sub": "d"}})
    monkeypatch.setattr(os.path, "lexists", lambda p: pytest.fail("disk call"))
    monkeypatch.setattr(os.path, "isdir", lambda p: pytest.fail("disk call"))
    assert probe.lexists(folder / "Film.mkv") and not probe.lexists(folder / "Other.mkv")
    assert probe.isdir(folder / "Sub") and not probe.isdir(folder / "Film.mkv")
    monkeypatch.undo()
    # a name that only matches up to case is decided by the disk, as before
    asked: list[Path] = []
    monkeypatch.setattr(os.path, "lexists", lambda p: asked.append(p) or True)
    assert probe.lexists(folder / "film.MKV") and asked == [folder / "film.MKV"]


# -- quit -----------------------------------------------------------------------------------------
@pytest.fixture
def exits(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    codes: list[int] = []
    monkeypatch.setattr(mw, "_hard_exit", codes.append)
    return codes


def _release(threads: list) -> None:
    for t in threads:
        t.quit()
        t.wait(5000)


def test_quit_with_a_worker_stuck_in_a_disk_call_does_not_abort(qtbot, tmp_path: Path, monkeypatch, exits) -> None:
    gate = threading.Event()
    entered = threading.Event()

    def stuck(self, shortcuts):
        entered.set()
        gate.wait(15)  # a blocked SMB call cannot be interrupted
        return []

    monkeypatch.setattr(Session, "load_cached", stuck)
    win = MainWindow(Settings(), state_path=tmp_path / "ui.json", shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    win.worker.load_cache(["/x"])
    assert entered.wait(5)
    mine = list(WorkerThread.leaked)
    start = time.monotonic()
    win.close()
    assert time.monotonic() - start < 3.5
    assert exits == [0]  # the process leaves cleanly instead of "QThread: Destroyed while ... running"
    leaked = [t for t in WorkerThread.leaked if t not in mine]
    assert any(t.objectName() == "cleanname-worker" and t.isRunning() for t in leaked)
    win.shutdown()  # idempotent
    gate.set()
    _release(leaked)
    WorkerThread.leaked[:] = mine


def test_quit_cancels_a_running_plan_check_and_exits_normally(qtbot, tmp_path: Path, monkeypatch, exits) -> None:
    entered = threading.Event()

    def slow_plan(self, *, cancel=None, use_scan_listing=False, origins=None):
        entered.set()
        while True:  # the planner polls cancel between operations
            if cancel is not None and cancel():
                raise PlanCancelled
            time.sleep(0.01)

    monkeypatch.setattr(Session, "load_cached", lambda self, shortcuts: ["/x"])
    monkeypatch.setattr(Session, "refresh_plan", slow_plan)
    win = MainWindow(Settings(), state_path=tmp_path / "ui.json", shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    win.worker.load_cache(["/x"])
    qtbot.waitUntil(entered.is_set, timeout=10000)  # the window's deferred plan check, after the rows
    start = time.monotonic()
    win.close()
    assert time.monotonic() - start < 2.0
    assert exits == []
    assert not win._thread.isRunning()
