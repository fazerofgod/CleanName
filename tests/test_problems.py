"""Errors explained in plain words, and what Fix Errors solves."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from helpers import make_tree, snapshot_tree
from PySide6.QtCore import Qt

from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.models import ItemStatus, MediaItem
from cleanname.core.problems import ERROR_STATUSES, REFRESH, RENAME, explain, repair_of
from cleanname.core.session import MSG_CHANGED, MSG_MISSING, Session
from cleanname.ui.main_window import MainWindow
from cleanname.ui.structural_banner import SHOW_TEXT

DARK = "Dark - S01E02"


def _session(root: Path, names: list[str]) -> Session:
    make_tree(root, names)
    s = Session(Settings())
    s.add_paths([root])
    s.analyze()
    s.refresh_plan()
    return s


def _errors(s: Session) -> list[MediaItem]:
    return [i for i in s.items if i.status in ERROR_STATUSES]


def _fix(s: Session) -> list[MediaItem]:
    changed = s.fix_errors([i.id for i in _errors(s) if repair_of(i)])
    s.refresh_plan()
    return changed


def _named(s: Session, name: str) -> MediaItem:
    return next(i for i in s.items if i.source.name == name)


def test_existing_target_is_explained_fixed_applied_and_undone(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "dl"
    s = _session(root, [f"Dark S01/{DARK}.mkv", "Dark S01/Dark.S01E02.720p.mkv", "Dark S01/Dark.S01E02.720p.en.srt"])
    before = snapshot_tree(root)
    video = _named(s, "Dark.S01E02.720p.mkv")
    (problem,) = explain(video)
    assert f"“{DARK}.mkv” already exists" in problem.cause and repair_of(video) == RENAME
    _fix(s)
    assert not _errors(s) and snapshot_tree(root) == before  # names only: the disk is untouched
    assert video.final_name == f"{DARK} - 720p.mkv"
    assert _named(s, "Dark.S01E02.720p.en.srt").final_name == f"{DARK} - 720p.en.srt"
    history = HistoryStore()
    report = s.apply(history)
    assert not report.summary()["failed"] and not report.summary()["skipped"] and not _errors(s)
    names = {p.name for p in root.rglob("*") if p.is_file()}
    assert names == {f"{DARK}.mkv", f"{DARK} - 720p.mkv", f"{DARK} - 720p.en.srt"}
    s.undo_last(history)
    files = lambda tree: {k: v for k, v in tree.items() if k.endswith((".mkv", ".srt"))}
    assert files(snapshot_tree(root)) == files(before)


def test_duplicates_the_biggest_keeps_the_name(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "dl"
    names = [f"Dark S01/Dark.S01E02.{tag}.mkv" for tag in ("WEB", "BluRay", "HDTV")]
    make_tree(root, names)
    (root / names[1]).write_bytes(b"x" * 5000)
    s = _session(root, [])
    assert len(_errors(s)) == 3
    small = _named(s, "Dark.S01E02.WEB.mkv")
    assert "“Dark.S01E02.BluRay.mkv”" in explain(small)[0].cause
    _fix(s)
    assert not _errors(s)
    finals = {i.source.name: i.final_name for i in s.items if not i.is_dir}
    assert finals["Dark.S01E02.BluRay.mkv"] == f"{DARK}.mkv"
    assert set(finals.values()) == {f"{DARK}.mkv", f"{DARK} - Version 2.mkv", f"{DARK} - Version 3.mkv"}


def test_swapped_names_and_folders_are_left_to_the_user(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "dl"
    s = _session(root, ["Dark S01/Dark.S01E01.mkv", "Dark S01/Dark.S01E02.mkv", "Dune.2021/Dune.2021.mkv",
                        "Heat (1995)/Heat (1995).mkv"])
    s.set_user_name(_named(s, "Dark.S01E01.mkv").id, "Dark.S01E02.mkv")
    s.set_user_name(_named(s, "Dune.2021").id, "Heat (1995)")
    s.refresh_plan()
    first, folder = _named(s, "Dark.S01E01.mkv"), _named(s, "Dune.2021")
    assert repair_of(first) is None and "Click Apply, then Refresh" in explain(first)[0].solution
    assert repair_of(folder) is None and "Merge the two folders" in explain(folder)[0].solution
    assert s.fix_errors([]) == []


def test_unknown_title_and_rights_say_what_to_do(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "dl"
    s = _session(root, ["a/1080p.mkv", "b/Dune.2021.mkv"])
    assert "Type the name" in explain(_named(s, "1080p.mkv"))[0].solution
    os.chmod(root / "b", 0o555)
    try:
        s.refresh_plan(use_scan_listing=False)
        dune = _named(s, "Dune.2021.mkv")
        assert str(root / "b") in explain(dune)[0].cause and "Sharing & Permissions" in explain(dune)[0].solution
        assert repair_of(dune) is None
    finally:
        os.chmod(root / "b", 0o755)


def test_vanished_dropped_file_leaves_the_list(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "dl"
    s = _session(root, ["Dune.2021.mkv", "Heat.1995.mkv"])
    (root / "Dune.2021.mkv").unlink()
    s.refresh_plan(use_scan_listing=False)
    assert repair_of(_named(s, "Dune.2021.mkv")) == REFRESH
    _fix(s)
    assert not _errors(s) and {i.source.name for i in s.items if not i.is_dir} == {"Heat.1995.mkv"}


def test_failed_apply_is_fixed_once_the_name_is_free(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "dl"
    s = _session(root, ["Dune.2021.mkv"])
    item = _named(s, "Dune.2021.mkv")
    s.apply_alerts[str(item.source)] = (ItemStatus.FAILED, "FileExistsError: [Errno 17] target already exists: 'x'")
    s.refresh_plan()
    assert item.status is ItemStatus.FAILED and repair_of(item) == RENAME
    _fix(s)
    assert not _errors(s) and item.final_name == "Dune (2021).mkv" and item.user_name is None


@pytest.mark.parametrize(("message", "words", "repair"), [
    (MSG_MISSING, "connect it", REFRESH), (MSG_CHANGED, "reads the folder again", REFRESH),
    ("OSError: [Errno 28] No space left on device", "Free some space", None),
    ("OSError: [Errno 30] Read-only file system", "Disk Utility", None),
    ("PermissionError: [Errno 13] Permission denied: '/x'", "Sharing & Permissions", None),
    ("PermissionError: [Errno 1] Operation not permitted", "Privacy & Security", None),
    ("name exceeds 255 bytes", "shorter name", None), ("something new", "Refresh", None)])
def test_messages(message: str, words: str, repair: str | None) -> None:
    item = MediaItem(source=Path("/d/a.mkv"), errors=[message], status=ItemStatus.FAILED)
    (problem,) = explain(item)
    assert words in problem.solution and problem.repair == repair
    assert explain(MediaItem(source=Path("/d/a.mkv"))) == []


def test_banner_button_and_tooltips(qtbot, tmp_path: Path) -> None:
    root = tmp_path.resolve() / "dl"
    make_tree(root, [f"Dark S01/{DARK}.mkv", "Dark S01/Dark.S01E02.720p.mkv", "x/1080p.mkv"])
    window = MainWindow(Settings(), state_path=tmp_path / "ui.json", shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(window)
    window.show()
    banner = window.errors_banner
    assert not banner.isVisible()
    window.add_paths([root])

    def idle() -> bool:
        return not window.is_busy and not window._plan_stale and window.session.plan is not None

    qtbot.waitUntil(lambda: idle() and banner.count == 2, timeout=10000)
    assert banner.isVisible() and banner.review_button.text() == "Fix Errors"
    assert "can fix 1" in banner.label.text()
    video = _named(window.session, "Dark.S01E02.720p.mkv")
    tip = window.model.index_of_id(video.id).data(Qt.ItemDataRole.ToolTipRole)
    assert "already exists" in tip and "→ Fix Errors keeps both files" in tip
    banner.review_button.click()
    qtbot.waitUntil(lambda: idle() and banner.count == 1, timeout=10000)
    assert video.final_name == f"{DARK} - 720p.mkv" and (root / "Dark S01/Dark.S01E02.720p.mkv").exists()
    qtbot.waitUntil(lambda: [i.id for i in window.selected_items()] == [video.id])
    assert banner.review_button.text() == SHOW_TEXT
    banner.review_button.click()  # nothing left the app can solve: lists the errors
    assert window.status_combo.currentData() == "problems"


def test_missing_file_of_a_shortcut_is_read_again(qtbot, tmp_path: Path) -> None:
    root = tmp_path.resolve() / "dl"
    make_tree(root, ["Dune.2021.mkv", "Heat.1995.mkv"])
    window = MainWindow(Settings(bookmarks=[str(root)]), state_path=tmp_path / "ui.json",
                        shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(window)
    window.shortcuts.select_path(str(root))
    qtbot.waitUntil(lambda: not window.is_busy and not window._plan_stale and len(window.session.items) > 1,
                    timeout=10000)
    item = _named(window.session, "Dune.2021.mkv")
    item.source.unlink()
    window.session.apply_alerts[str(item.source)] = (ItemStatus.CONFLICT, MSG_MISSING)
    window.session.refresh_plan()
    window._refresh_counts()
    assert window.errors_banner.count == 1
    window.errors_banner.review_button.click()
    qtbot.waitUntil(lambda: not window.is_busy and window.errors_banner.count == 0, timeout=10000)
    assert "Dune.2021.mkv" not in {i.source.name for i in window.session.items}
