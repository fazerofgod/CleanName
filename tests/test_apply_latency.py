"""Lot 3: Apply costs O(what is renamed), never O(session); one plan, no model reset."""

from __future__ import annotations

import os
from pathlib import Path

from cleanname.core import session as session_mod
from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.models import MediaItem, Mode, OpState
from cleanname.core.session import Session
from cleanname.ui.main_window import MainWindow


def _session(tmp_path: Path, n: int = 2000) -> tuple[Session, Path, Path]:
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    nas = tmp_path / "nas"  # never created: any disk call on these would be a miss
    for i in range(n):
        item = MediaItem(source=nas / f"Show{i}" / f"Show{i}.S01E01.mkv", is_dir=False, origin=str(nas))
        item.target_path = nas / f"Show{i}" / f"Show {i} - S01E01.mkv"
        session.items.append(item)
    session.refresh_plan()
    dropped = (tmp_path / "dropped").resolve() / "Heat.1995.1080p.BluRay-GRP.mkv"
    dropped.parent.mkdir()
    dropped.write_bytes(b"x")
    assert session.add_paths([dropped]).items
    return session, nas, dropped


def _spy(monkeypatch) -> list[str]:
    calls: list[str] = []
    for name in ("lexists", "realpath"):
        real = getattr(os.path, name)

        def wrapper(path, *a, _real=real, **k):
            calls.append(os.fspath(path))
            return _real(path, *a, **k)

        monkeypatch.setattr(os.path, name, wrapper)
    return calls


def _drops(item: MediaItem) -> bool:
    return item.origin is None


def test_apply_of_one_drop_never_touches_the_cached_items(tmp_path: Path, monkeypatch) -> None:
    session, nas, dropped = _session(tmp_path)
    builds: list[int] = []
    real_build = session_mod.build_plan
    monkeypatch.setattr(session_mod, "build_plan",
                        lambda *a, **k: builds.append(1) or real_build(*a, **k))
    groups: list[int] = []
    real_groups = session_mod.build_group_plans
    monkeypatch.setattr(session_mod, "build_group_plans",
                        lambda *a, **k: groups.append(len(a[0])) or real_groups(*a, **k))
    calls = _spy(monkeypatch)
    target = dropped.with_name("Heat (1995).mkv")
    next(i for i in session.items if _drops(i)).target_path = target
    report = session.apply(HistoryStore(tmp_path / "hist"), item_filter=_drops)
    assert report.summary()["done"] == 1 and target.exists() and not dropped.exists()
    assert not [c for c in calls if "/nas" in c]
    assert len(builds) == 1 and groups == [1]  # one plan; only the drop re-planned afterwards
    renamed = next(i for i in session.items if _drops(i))
    assert renamed.source == target
    assert len(session.items) == 2001 and all(i.source.parent.parent == nas for i in session.items if i.origin)


def test_apply_updates_the_window_without_a_model_reset(qtbot, tmp_path: Path, monkeypatch) -> None:
    win = MainWindow(Settings(), state_path=tmp_path / "ui.json", shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    session, _nas, dropped = _session(tmp_path, n=30)
    win.session.items = session.items
    win.session.input_paths = session.input_paths
    win.model.reset(win.session.tree())
    target = dropped.with_name("Heat (1995).mkv")
    next(i for i in win.session.items if _drops(i)).target_path = target
    report = win.session.apply(HistoryStore(tmp_path / "hist"), item_filter=_drops, defer_cache=True)
    resets: list[int] = []
    real_reset = win.model.reset
    monkeypatch.setattr(win.model, "reset", lambda *a, **k: resets.append(1) or real_reset(*a, **k))
    win.worker.prebuilt_rows = win.session.tree()
    win._on_apply_finished(report)
    win._on_finished(False)
    assert not resets
    row = next(i for i in win.session.items if _drops(i))
    assert win.model.index_of_id(row.id).isValid() and row.source == target
    assert len(win.session.items) == 31


def test_a_target_that_appeared_keeps_its_message(tmp_path: Path) -> None:
    session, _nas, dropped = _session(tmp_path, n=3)
    target = dropped.with_name("Heat (1995).mkv")
    item = next(i for i in session.items if _drops(i))
    item.target_path = target
    plan = session.build_plan(_drops)
    target.write_bytes(b"precious")  # appears between the plan and the move
    from cleanname.core.executor import execute
    report = execute(plan, session.settings, history=HistoryStore(tmp_path / "hist"),
                     validated=True, probe=None)
    result = report.results[0]
    assert result.state is OpState.FAILED and "target already exists" in result.message
    assert target.read_bytes() == b"precious" and dropped.exists()


def test_naming_preview_keeps_the_sibling_listings(tmp_path: Path) -> None:
    session, _nas, _dropped = _session(tmp_path, n=3)
    session.analyze()
    session._siblings[(tmp_path, None)] = ["kept"]
    session.apply_naming(session.settings.naming)
    assert session._siblings.get((tmp_path, None)) == ["kept"]
