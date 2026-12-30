"""Lot 2: the plan is kept per origin; a drop / an edit only probes the disk for its own origin."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from cleanname.core.config import Settings
from cleanname.core.models import MediaItem, Mode
from cleanname.core.session import Session
from cleanname.ui.main_window import MainWindow

pytestmark = pytest.mark.usefixtures("tick_all")

DUNE = "Dune.2021.1080p.BluRay.x264-GRP.mkv"
HEAT = "Heat.1995.1080p.BluRay.x264-GRP.mkv"
ALIEN = "Alien.1979.1080p.BluRay.x264-GRP.mkv"
SHOW = "Show.Name.S01E01.1080p.WEB-DL-GRP.mkv"


def _tree(root: Path) -> tuple[Path, Path]:
    root = root.resolve()  # the scanner resolves paths: keep them comparable
    one, two = root / "dl1", root / "dl2"
    for folder, names in ((one, (DUNE, HEAT)), (two, (ALIEN, SHOW))):
        folder.mkdir(parents=True)
        for name in names:
            (folder / name).write_bytes(b"x" * 10)
    return one, two


def _session(tmp_path: Path) -> tuple[Session, Path, Path]:
    one, two = _tree(tmp_path / "root")
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([one, two])
    assert session.verify().added
    return session, one, two


def _drop_colliding(session: Session, folder: Path) -> None:
    """A dropped file that lands on the same target as the Dune of the shortcut (cross-origin collision)."""
    twin = folder / "Dune.2021.720p.WEB-DL.x264-OTHER.mkv"
    twin.write_bytes(b"y" * 5)
    assert session.add_paths([twin]).items
    dune = next(i for i in session.items if i.source.name == DUNE)
    for item in session.items:
        if item.origin is None:  # forced: the analysis would treat it as another edition of the movie
            item.target_path = dune.target_path


def _ops(plan) -> list[tuple]:
    return [(op.source, op.target, op.selected, op.op_type, op.state,
             tuple(sorted((c.kind.value, c.message) for c in op.conflicts)),
             tuple(op.warnings), tuple(op.errors), tuple(op.dirs_to_create)) for op in plan.operations]


def _reference(session: Session):
    """The classic single pass over every item, on items cleared of the previous conflict flags."""
    session._clear_conflicts()
    return session.build_plan()


def _statuses(session: Session) -> list[tuple]:
    return [(i.source, i.status, tuple(i.errors)) for i in session.items]


def test_incremental_plan_equals_a_full_rebuild(tmp_path: Path) -> None:
    session, one, _ = _session(tmp_path)
    _drop_colliding(session, one)
    reference = _reference(session)  # the classic single pass (before the items are flagged)
    full = session.refresh_plan()  # every origin probed
    assert _ops(full) == _ops(reference) and full.dirs_to_create == reference.dirs_to_create
    assert full.cleanup_dirs == reference.cleanup_dirs
    assert any(c.kind.value == "duplicate_target" for op in full.operations for c in op.conflicts)
    expected_status, expected_pending = _statuses(session), dict(session.pending_by_origin)

    incremental = session.refresh_plan(origins={None})  # only the drops are probed
    assert _ops(incremental) == _ops(reference)
    assert _statuses(session) == expected_status and session.pending_by_origin == expected_pending

    only_other = session.refresh_plan(origins=set())  # nothing dirty: everything is reused
    assert _ops(only_other) == _ops(reference) and _statuses(session) == expected_status


def test_a_change_of_a_clean_origin_is_still_noticed(tmp_path: Path) -> None:
    session, one, two = _session(tmp_path)
    _drop_colliding(session, one)
    session.refresh_plan()
    dune = next(i for i in session.items if i.origin == str(one) and "Dune" in i.source.name)
    dune.included = False
    reference = _reference(session)
    plan = session.refresh_plan(origins={None})  # not announced: the fingerprint catches it
    assert _ops(plan) == _ops(reference)
    assert [op.selected for op in plan.operations][0] is False  # the unchecked Dune is seen
    never = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "other.json")
    session._clear_conflicts()  # the items shared with the other session carry no conflict flags
    never.items.extend(session.items)
    assert _ops(never.refresh_plan(origins=set())) == _ops(plan)  # never planned: dirty


def test_the_collision_follows_a_removed_drop(tmp_path: Path) -> None:
    session, one, _ = _session(tmp_path)
    _drop_colliding(session, one)
    session.refresh_plan()
    dropped = [i.id for i in session.items if i.origin is None]
    session.remove(dropped)
    reference = _reference(session)
    plan = session.refresh_plan(origins={None})
    assert not any(c.kind.value == "duplicate_target" for op in plan.operations for c in op.conflicts)
    assert _ops(plan) == _ops(reference)


def test_a_one_file_drop_next_to_2000_cached_items_probes_o1(tmp_path: Path, monkeypatch) -> None:
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    nas = tmp_path / "nas"  # never created
    for n in range(2000):
        item = MediaItem(source=nas / f"Show{n}" / f"Show{n}.S01E01.mkv", is_dir=False, origin=str(nas))
        item.target_path = nas / f"Show{n}" / f"Show {n} - S01E01.mkv"
        session.items.append(item)
    session.refresh_plan()
    assert len(session.plan.operations) == 2000  # (sources are missing: all blocked, which is fine here)

    dropped = tmp_path / "dropped" / "Heat.1995.mkv"
    dropped.parent.mkdir()
    dropped.write_bytes(b"x")
    assert session.add_paths([dropped]).items
    for item in session.items:
        if item.origin is None:
            item.target_path = dropped.with_name("Heat (1995).mkv")

    calls: list[str] = []

    def spy(name: str):
        real = getattr(os.path, name)

        def wrapper(path, *a, **k):
            calls.append(os.fspath(path))
            return real(path, *a, **k)

        monkeypatch.setattr(os.path, name, wrapper)

    for name in ("lexists", "isdir", "realpath"):
        spy(name)
    monkeypatch.setattr(os, "access", lambda path, *a, **k: calls.append(os.fspath(path)) or True)
    plan = session.refresh_plan(origins={None})
    assert len(plan.operations) == 2001 and session.pending_count == 1
    assert not [c for c in calls if "/nas" in c]
    assert len(calls) < 30


def test_apply_is_available_while_the_plan_is_checked(qtbot, tmp_path: Path, monkeypatch) -> None:
    win = MainWindow(Settings(), state_path=tmp_path / "ui.json", shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    item = MediaItem(source=tmp_path / "a.mkv", is_dir=False)
    item.target_path = tmp_path / "A.mkv"
    win.session.items.append(item)
    win.session.check_all(True)
    started: list[object] = []
    monkeypatch.setattr(win.worker, "apply", lambda *a, **k: started.append(a))
    win._invalidate_plan({None}, fast=True)
    assert win._plan_stale and win._plan_timer.interval() == win.PLAN_FAST_DEBOUNCE_MS
    assert win.apply_button.isEnabled()  # count unknown, but Apply is not dead
    win.apply()
    assert started and not win._plan_stale and not win._plan_timer.isActive()
    win._executing = False  # the patched worker never reports back: let the window close and stop its threads
    win._set_busy(False)


def test_dirty_origins_accumulate_across_the_debounce(qtbot, tmp_path: Path, monkeypatch) -> None:
    win = MainWindow(Settings(), state_path=tmp_path / "ui.json", shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    sent: list[object] = []
    monkeypatch.setattr(win.worker, "refresh_plan_later", lambda gen, origins=None: sent.append(origins))
    win._invalidate_plan({"/a"})
    win._invalidate_plan({None})
    assert win._plan_timer.interval() == win.PLAN_DEBOUNCE_MS
    win._request_plan_check()
    assert sent == [frozenset({"/a", None})]
    win._invalidate_plan(None)  # naming settings: everything
    win._request_plan_check()
    assert sent[-1] is None
