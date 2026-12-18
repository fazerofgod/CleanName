"""Lot 1: dropping a file costs O(dropped items), never O(session); drops preempt automatic work."""

from __future__ import annotations

import os
from pathlib import Path

from cleanname.core.config import Settings
from cleanname.core.models import MediaItem
from cleanname.core.session import Session
from cleanname.ui.main_window import MainWindow


def _session_with(n: int, root: Path) -> Session:
    session = Session(Settings())
    nas = root / "nas"  # never created: any disk call on these would be a miss
    session.items.extend(
        MediaItem(source=nas / f"Show{i}" / f"Show{i}.S01E01.1080p-GRP.mkv", is_dir=False, origin=str(nas))
        for i in range(n))
    return session


def _count_realpath(monkeypatch) -> list[str]:
    calls: list[str] = []
    real = os.path.realpath

    def counting(path, *a, **k):
        calls.append(os.fspath(path))
        return real(path, *a, **k)

    monkeypatch.setattr(os.path, "realpath", counting)
    return calls


def _drop_cost(monkeypatch, tmp_path: Path, n: int) -> int:
    session = _session_with(n, tmp_path)
    dropped = tmp_path / "dropped" / "Heat.1995.1080p.BluRay-GRP.mkv"
    dropped.parent.mkdir(parents=True, exist_ok=True)
    dropped.write_bytes(b"x")
    calls = _count_realpath(monkeypatch)
    result = session.add_paths([dropped])
    assert len(result.items) == 1
    assert not any("/nas/" in c for c in calls)  # the existing items are never resolved on disk
    return len(calls)


def test_dropping_one_file_costs_the_same_with_2000_items_as_with_20(monkeypatch, tmp_path: Path) -> None:
    small = _drop_cost(monkeypatch, tmp_path / "a", 20)
    large = _drop_cost(monkeypatch, tmp_path / "b", 2000)
    assert large == small and large < 20


def test_dropping_the_same_file_twice_is_still_a_duplicate(tmp_path: Path) -> None:
    session = _session_with(50, tmp_path)
    dropped = tmp_path / "dropped" / "Heat.1995.1080p.BluRay-GRP.mkv"
    dropped.parent.mkdir()
    dropped.write_bytes(b"x")
    twin = tmp_path / "dropped" / ".." / "dropped" / dropped.name  # same file, written differently
    result = session.add_paths([dropped, twin])  # the same file twice within one drop
    assert len(result.items) == 1 and len(result.duplicates) == 1
    again = session.add_paths([dropped])  # and against the session
    assert not again.items and len(again.duplicates) == 1


def _window(qtbot, tmp_path: Path) -> MainWindow:
    win = MainWindow(Settings(), state_path=tmp_path / "ui.json", shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    return win


def test_a_drop_cancels_automatic_background_work_and_goes_first(qtbot, tmp_path: Path, monkeypatch) -> None:
    win = _window(qtbot, tmp_path)
    cancelled: list[bool] = []
    monkeypatch.setattr(win.worker, "cancel", lambda: cancelled.append(True))
    win._busy = True
    win._preemptible = ("verify", ["/nas/lib"])
    win._queued_drops.append(([Path("/x/earlier.mkv")], False, None))
    win.add_paths([Path("/x/new.mkv")])
    assert cancelled == [True] and win._preempted
    assert win._queued_drops[0][0] == [Path("/x/new.mkv")]  # at the head
    win.add_paths([Path("/x/third.mkv")])  # cancelled once only; the next one queues normally
    assert cancelled == [True] and win._queued_drops[2][0] == [Path("/x/third.mkv")]
    win._busy = False


def test_a_user_task_is_never_preempted(qtbot, tmp_path: Path, monkeypatch) -> None:
    win = _window(qtbot, tmp_path)
    cancelled: list[bool] = []
    monkeypatch.setattr(win.worker, "cancel", lambda: cancelled.append(True))
    win._busy = True
    win._preemptible = None
    win.add_paths([Path("/x/new.mkv")])
    assert not cancelled and not win._preempted and len(win._queued_drops) == 1
    win._busy = False


def test_hidden_jobs_see_a_waiting_user_request(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path)
    worker = win.worker
    assert not worker.user_waiting()
    worker._pending_user = 1
    assert worker.user_waiting()
    worker._user_done()
    assert not worker.user_waiting()
