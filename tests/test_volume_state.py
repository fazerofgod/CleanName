"""Volume state cache and monitor: reads never do I/O, answers are shared per volume, one probe per mount,
unknown paths are asked once, polling paces reachable and unreachable folders."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from cleanname.core import volume_state, volumes
from cleanname.core.volume_state import Reach, VolumeStateCache, on_volume, ui_is_dir, ui_lexists, volume_key
from cleanname.ui.workers import VolumeMonitor

NAS = "/Volumes/NAS"


# -- the cache ------------------------------------------------------------------------------------
def test_unknown_until_answered() -> None:
    cache = VolumeStateCache()
    path = f"{NAS}/Films"
    assert cache.state(path) is Reach.UNKNOWN and cache.get(path) is None
    assert cache.answered(path) is None and cache.age(path) is None and cache.volume(path) is None
    assert cache.set_path(path, True) is None  # first answer: no previous one
    assert cache.state(path) is Reach.AVAILABLE
    assert cache.set_path(path, False) is True and cache.state(path) is Reach.UNAVAILABLE


def test_reads_never_touch_the_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def spy(real):
        def wrapper(*args, **kwargs):
            if args and "FakeNAS" in str(args[0]):
                seen.append(str(args[0]))
            return real(*args, **kwargs)
        return wrapper

    for owner, name in [(os, "stat"), (os, "lstat"), (os.path, "exists"), (os.path, "isdir"), (os.path, "ismount"),
                        (os.path, "lexists"), (Path, "stat"), (Path, "exists"), (Path, "is_dir"), (Path, "resolve")]:
        monkeypatch.setattr(owner, name, spy(getattr(owner, name)))
    cache = VolumeStateCache()
    monkeypatch.setattr(volume_state, "_active", cache)
    path = "/Volumes/FakeNAS/Films/a"
    cache.set_volume(path, True)
    cache.set_path(path, True)
    cache.set_volume(path, False)
    assert cache.get(path) is False and cache.state(path) is Reach.UNAVAILABLE and cache.volume(path) is False
    assert cache.answered(path) is True and cache.age(path) is not None
    assert cache.paths() == [path] and cache.due(0, 0) == [path]
    assert ui_is_dir(path) is False and ui_lexists(path) is False and ui_is_dir("/Volumes/FakeNAS/new") is False
    assert seen == []


def test_answers_are_shared_by_volume_not_by_favorite() -> None:
    cache = VolumeStateCache()
    cache.set_volume(f"{NAS}/Films", False)  # one probe of /Volumes/NAS...
    assert cache.get(f"{NAS}/Films") is False and cache.get(f"{NAS}/Series/S01") is False  # ...answers for all
    assert cache.get("/Volumes/Other/x") is None and volume_key(f"{NAS}/Films/a") == NAS
    cache.set_volume(NAS, True)
    assert cache.get(f"{NAS}/Series") is None and cache.get(NAS) is True  # up: its folders have their own answer
    cache.set_path(f"{NAS}/Series", True)
    cache.set_path(f"{NAS}/Gone", False)
    assert (cache.get(f"{NAS}/Series"), cache.get(f"{NAS}/Gone")) == (True, False)
    cache.set_volume(NAS, False)
    assert cache.get(f"{NAS}/Series") is False and cache.answered(f"{NAS}/Series") is True  # the volume wins


def test_local_paths_are_keyed_by_themselves(tmp_path: Path) -> None:
    cache = VolumeStateCache()
    assert volume_key(tmp_path) == str(tmp_path) and not on_volume(tmp_path) and on_volume(f"{NAS}/x")
    cache.set_path(tmp_path, True)
    assert cache.get(tmp_path) is True and cache.get(tmp_path / "sub") is None


def test_age_and_due_follow_the_clock() -> None:
    now = [100.0]
    cache = VolumeStateCache(clock=lambda: now[0])
    cache.set_path("/up", True)
    cache.set_path("/down", False)
    now[0] = 109.0
    assert cache.age("/up") == 9.0 and cache.due(10, 30) == []
    now[0] = 110.0
    assert cache.due(10, 30) == ["/up"]  # reachable ones are retested sooner
    now[0] = 130.0
    assert sorted(cache.due(10, 30)) == ["/down", "/up"]
    cache.set_path("/up", True)  # retested
    assert cache.due(10, 30) == ["/down"] and cache.age("/up") == 0.0
    assert cache.paths(ok=False) == ["/down"] and sorted(cache.paths()) == ["/down", "/up"]
    cache.forget(["/down"])
    assert cache.answered("/down") is None


def test_concurrent_writes_and_reads_stay_consistent() -> None:
    cache = VolumeStateCache()
    errors: list[BaseException] = []
    writers = 4
    mid = threading.Barrier(writers)

    def write(n: int) -> None:
        try:
            for i in range(1500):
                path = f"/Volumes/V{i % 3}/w{n}/p{i % 50}"
                cache.set_volume(path, i % 2 == 0)
                cache.set_path(path, i % 2 == 1)
            mid.wait(10)  # nobody writes a "gone" answer after this point
            for i in range(50):
                cache.set_volume(f"/Volumes/V{i % 3}/x", True)
                cache.set_path(f"/Volumes/V{i % 3}/w{n}/p{i}", True)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def read() -> None:
        try:
            for i in range(3000):
                cache.get(f"/Volumes/V{i % 3}/w{i % 4}/p{i % 50}")
                cache.state(f"/Volumes/V{i % 3}/w{i % 4}/p{i % 50}")
                cache.paths()
                cache.due(0.0, 0.0)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(writers)]
    threads += [threading.Thread(target=read) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors and not any(t.is_alive() for t in threads)
    assert all(cache.get(f"/Volumes/V{i % 3}/w{n}/p{i}") is True for n in range(writers) for i in range(50))


def test_ui_helpers_ask_the_disk_only_for_local_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = VolumeStateCache()
    monkeypatch.setattr(volume_state, "_active", cache)
    (tmp_path / "d").mkdir()
    (tmp_path / "f").write_bytes(b"x")
    assert ui_is_dir(tmp_path / "d") and not ui_is_dir(tmp_path / "f") and not ui_is_dir(tmp_path / "none")  # disk
    assert ui_lexists(tmp_path / "f") and not ui_lexists(tmp_path / "none")
    path = f"{NAS}/x"
    assert ui_is_dir(path) is True and ui_is_dir(path, unknown=False) is False and ui_lexists(path)  # no stat
    cache.set_volume(NAS, True)
    cache.set_path(path, False)  # reachable volume, but a file (or a deleted folder) there
    assert not ui_is_dir(path) and ui_lexists(path)  # Finder may still be asked to show it
    cache.set_path(path, True)
    assert ui_is_dir(path, unknown=False)
    cache.set_volume(NAS, False)
    assert not ui_is_dir(path) and not ui_lexists(path)


# -- the monitor ----------------------------------------------------------------------------------
def test_unknown_path_counts_as_available_and_is_asked_once(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(VolumeMonitor, "synchronous", False)
    gate = threading.Event()
    asked: list[list[str]] = []

    def checker(paths):
        asked.append(list(paths))
        gate.wait(5)
        return {p: False for p in paths}

    monitor = VolumeMonitor(checker=checker)
    changed: list[tuple[str, bool]] = []
    monitor.availability_changed.connect(lambda p, ok: changed.append((p, ok)))
    path = f"{NAS}/Films"
    try:
        start = time.monotonic()
        answers = [monitor.is_available(path) for _ in range(5)]
        elapsed = time.monotonic() - start
        qtbot.waitUntil(lambda: len(asked) == 1, timeout=3000)
        assert answers == [True] * 5 and elapsed < 0.2  # optimistic: the checker is not waited for
        qtbot.wait(100)
        assert asked == [[path]]  # five reads, one check
        gate.set()
        qtbot.waitUntil(lambda: changed == [(path, False)], timeout=3000)
        assert monitor.is_available(path) is False and monitor.is_known(path)
    finally:
        gate.set()
        monitor.stop()


def test_a_read_never_starts_an_inline_check() -> None:
    monitor = VolumeMonitor()  # the suite's inline mode: a read must not re-enter the UI
    assert monitor.synchronous and monitor.is_available(f"{NAS}/x") is True
    assert not monitor.is_known(f"{NAS}/x")


def test_probe_publishes_the_volume_answer_for_every_folder_on_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(volumes, "is_available", lambda p, dev=None: "Dead" not in str(p))
    monkeypatch.setattr(volumes, "device_of", lambda p: 7)
    monkeypatch.setattr(volumes, "mount_source", lambda p: None)
    monitor = VolumeMonitor()
    assert monitor._probe(["/Volumes/Dead/a", "/Volumes/Films/b"]) == {"/Volumes/Dead/a": False, "/Volumes/Films/b": True}
    assert monitor.state.get("/Volumes/Dead/never-listed") is False  # one probe answers for the whole volume
    assert monitor.state.get("/Volumes/Films/never-listed") is None  # a live volume says nothing of its other folders
    monitor.state.set_path("/Volumes/Films/c", True)  # known on the volume, not retested below...
    monkeypatch.setattr(volumes, "is_available", lambda p, dev=None: False)
    # ...yet it follows when the volume's answer changes
    assert monitor._probe(["/Volumes/Films/b"]) == {"/Volumes/Films/b": False, "/Volumes/Films/c": False}


def test_polling_retests_reachable_folders_sooner_than_unreachable_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    monitor = VolumeMonitor()
    now = [0.0]
    monitor.state = VolumeStateCache(clock=lambda: now[0])
    monitor.state.set_path(f"{NAS}/up", True)
    monitor.state.set_path("/Volumes/Gone/down", False)
    asked: list[list[str]] = []
    monkeypatch.setattr(monitor, "refresh", lambda paths: asked.append(sorted(paths)))
    for t in (5, 10, 20, 30):
        now[0] = float(t)
        monitor._poll_due()
    assert asked == [[], [f"{NAS}/up"], [f"{NAS}/up"], ["/Volumes/Gone/down", f"{NAS}/up"]]


def test_polling_runs_only_with_a_real_checking_thread(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    inline = VolumeMonitor()
    inline.start_polling()
    assert inline._poll is None  # the suite's inline mode: nothing polls by itself
    monkeypatch.setattr(VolumeMonitor, "synchronous", False)
    monitor = VolumeMonitor()
    monitor.start_polling()
    assert monitor._poll is not None and monitor._poll.isActive()
    assert (monitor._poll.interval(), VolumeMonitor.INTERVAL_MS) == (10_000, 30_000)
    monitor.stop()
    assert not monitor._poll.isActive()


def test_forget_stops_retesting_dropped_paths() -> None:
    monitor = VolumeMonitor()
    monitor.state.set_path(f"{NAS}/drop", True)
    monitor.forget([f"{NAS}/drop"])
    assert monitor.state.paths() == [] and not monitor.is_known(f"{NAS}/drop")
