"""Sources of the lists: Drop Files or Folders, All shortcuts and one shortcut; header icon buttons."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent

from cleanname.core.config import Settings
from cleanname.ui.main_window import MainWindow
from cleanname.ui.table_model import origin_matches
from helpers import wait_worker

pytestmark = pytest.mark.usefixtures("tick_all")

MATRIX = "The Matrix (1999)"
DUNE = "Dune.2021.2160p.BluRay-GRP"
HEAT = "Heat.1995.1080p.BluRay-GRP"


def _write(root: Path, rels: list[str]) -> None:
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    """A shortcut with one compliant movie and one release to rename (with a subtitle)."""
    root = tmp_path / "lib"
    _write(root, [f"{MATRIX}/{MATRIX}.mkv", f"{DUNE}/{DUNE}.mkv", f"{DUNE}/{DUNE}.en.srt"])
    return root


@pytest.fixture
def dropped(tmp_path: Path) -> Path:
    root = tmp_path / "dropped"
    _write(root, [f"{HEAT}/{HEAT}.mkv", f"{HEAT}/{HEAT}.en.srt"])
    return root / HEAT


def _window(qtbot, tmp_path: Path, shortcuts: list[Path], name: str = "ui") -> MainWindow:
    win = MainWindow(Settings(bookmarks=[str(p) for p in shortcuts]), state_path=tmp_path / f"{name}.json",
                     shortcut_state_file=tmp_path / f"{name}_sc.json")
    qtbot.addWidget(win)
    return win


def _idle(win: MainWindow, qtbot) -> None:
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    qtbot.waitUntil(lambda: not win._plan_stale, timeout=30000)  # the plan is checked after the rows


def _select(win: MainWindow, qtbot, path: Path | None) -> None:
    """Select a shortcut and wait for its automatic verification when it has one to do."""
    if path is not None and str(path) not in win.session.loaded_origins:
        with wait_worker(qtbot, win.worker.verify_finished):
            win.shortcuts.select_path(str(path))
    else:
        win.shortcuts.select_path(None if path is None else str(path))
    _idle(win, qtbot)


def _drop_in(win: MainWindow, qtbot, path: Path) -> None:
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([path])
    _idle(win, qtbot)


def _names(win: MainWindow) -> set[str]:
    names: set[str] = set()

    def walk(parent) -> None:
        for row in range(win.proxy.rowCount(parent)):
            index = win.proxy.index(row, 0, parent)
            item = win.model.node_item(win.proxy.mapToSource(index))
            if item is not None:  # folder rows are not files
                names.add(item.source.name)
            walk(index)

    walk(win.proxy.index(-1, -1))
    return names


def test_origin_matches() -> None:
    assert origin_matches(None, None, "/a") and origin_matches("drops", None, None)
    assert not origin_matches("drops", None, "/a") and origin_matches("all", None, "/a")
    assert not origin_matches("all", None, None)
    assert origin_matches("shortcut", "/a", "/a") and not origin_matches("shortcut", "/a", "/b")


def test_opens_on_all_shortcuts_without_a_saved_shortcut(qtbot, tmp_path: Path, lib: Path) -> None:
    (tmp_path / "ui.json").write_text(json.dumps({"selected_shortcut": str(lib), "view": "sizes"}))
    win = _window(qtbot, tmp_path, [lib])
    assert win.shortcuts.selected_source() == ("all", None) and win._source == ("all", None)
    assert not win.shortcuts.drop_list.selectedItems()
    assert not win.is_busy and not win.session.items  # nothing is verified behind the user's back


def test_opens_on_drop_without_shortcuts(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, [])
    assert win.shortcuts.selected_source() == ("drops", None) and win._source == ("drops", None)
    assert win.shortcuts.drop_list.currentItem().isSelected() and not win.shortcuts.list.selectedItems()
    assert win.central.currentWidget() is win.empty_state
    assert not win.segmented.buttons[2].isEnabled()


def test_opens_on_the_saved_shortcut_with_its_cached_rows(qtbot, tmp_path: Path, lib: Path) -> None:
    first = _window(qtbot, tmp_path, [lib], "first")
    _select(first, qtbot, lib)
    first.close()  # saves ui_state: the selected shortcut
    saved = json.loads((tmp_path / "first.json").read_text())
    assert saved["selected_source"] == ["shortcut", str(lib)]

    second = _window(qtbot, tmp_path, [lib], "first")  # same state file, same cache
    assert second.shortcuts.selected_source() == ("shortcut", str(lib)) and second._source == ("shortcut", str(lib))
    qtbot.waitUntil(lambda: not second.is_busy, timeout=30000)
    assert second._cached_at_launch == {str(lib)} and second.session.loaded_origins == {str(lib)}
    assert {f"{MATRIX}.mkv", f"{DUNE}.mkv"} <= _names(second)  # its rows, from the cache alone
    assert second._queued_verify == [] and not second._loading  # no verify, no second cache load


def test_saved_shortcut_is_found_in_nfc_whatever_the_bookmark_form(qtbot, tmp_path: Path) -> None:
    nfd = "/tmp/cleanname-caf" + "e\u0301"
    nfc = "/tmp/cleanname-caf\u00e9"
    (tmp_path / "ui.json").write_text(json.dumps({"selected_source": ["shortcut", nfc]}))
    win = MainWindow(Settings(bookmarks=[nfd]), state_path=tmp_path / "ui.json",
                     shortcut_state_file=tmp_path / "ui_sc.json")
    qtbot.addWidget(win)
    assert win.shortcuts.selected_source() == ("shortcut", nfd)  # the bookmark's own spelling


def test_navigate_drop_shortcut_all_drop(qtbot, tmp_path: Path, lib: Path, dropped: Path) -> None:
    win = _window(qtbot, tmp_path, [lib])
    _select(win, qtbot, lib)  # first selection: automatic verification
    assert win.session.loaded_origins == {str(lib)} and win.central.currentWidget() is win.views
    names = _names(win)
    assert {f"{MATRIX}.mkv", f"{DUNE}.mkv", f"{DUNE}.en.srt"} <= names  # compliant ones included
    assert win.sizes.target == str(lib)
    _drop_in(win, qtbot, dropped)
    assert win.shortcuts.selected_source() == ("drops", None)  # a drop switches to the drops
    assert _names(win) >= {f"{HEAT}.mkv"} and f"{MATRIX}.mkv" not in _names(win)
    assert win.central.currentWidget() is win.views
    _select(win, qtbot, lib)  # already loaded: instant, no new task
    assert not win.is_busy and f"{HEAT}.mkv" not in _names(win) and f"{MATRIX}.mkv" in _names(win)
    win.shortcuts.select_path(None)
    assert f"{HEAT}.mkv" not in _names(win) and f"{DUNE}.mkv" in _names(win)
    win.shortcuts.select_source(("drops", None))
    assert _names(win) >= {f"{HEAT}.mkv"} and f"{DUNE}.mkv" not in _names(win)


def test_drop_event_on_the_window_switches_to_drops(qtbot, tmp_path: Path, lib: Path, dropped: Path) -> None:
    win = _window(qtbot, tmp_path, [lib])
    _select(win, qtbot, lib)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(dropped))])
    event = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    with wait_worker(qtbot, win.worker.finished):
        win.dropEvent(event)
    _idle(win, qtbot)
    assert win.shortcuts.selected_source() == ("drops", None)
    assert all(i.origin is None for i in win.session.items if dropped in i.source.parents)


def test_load_all_button_and_empty_states(qtbot, tmp_path: Path, lib: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    gone = tmp_path / "gone"
    win = _window(qtbot, tmp_path, [lib, empty])
    win.session.add_bookmark(gone)  # a volume that is not there
    win._refresh_shortcuts()
    win.shortcuts.select_path(None)
    qtbot.waitUntil(lambda: win.load_bar.isVisibleTo(win))  # the source change is refreshed once per turn
    assert win.load_all_button.isEnabled() and not win.is_busy
    assert win.central.currentWidget() is win.notice  # All never loads by itself
    with wait_worker(qtbot, win.worker.verify_finished):
        win.load_all_button.click()
    _idle(win, qtbot)
    assert win.session.loaded_origins == {str(lib), str(empty)}
    assert not win.load_bar.isVisibleTo(win) and win.central.currentWidget() is win.views
    win.shortcuts.select_path(str(empty))
    qtbot.waitUntil(lambda: win.notice.title_label.text() == "This folder has no media")
    assert win.central.currentWidget() is win.notice
    win.shortcuts.select_path(str(gone))
    qtbot.waitUntil(lambda: win.notice.title_label.text() == "Volume not available")
    assert not win.is_busy


def test_to_rename_filter(qtbot, tmp_path: Path, lib: Path) -> None:
    win = _window(qtbot, tmp_path, [lib])
    _select(win, qtbot, lib)
    assert win.status_combo.itemText(1) == "To rename"
    win.status_combo.setCurrentIndex(1)
    names = _names(win)
    assert f"{DUNE}.mkv" in names and f"{MATRIX}.mkv" not in names
    win.status_combo.setCurrentIndex(0)
    assert f"{MATRIX}.mkv" in _names(win)


def test_apply_only_touches_the_source_on_screen(qtbot, tmp_path: Path, lib: Path, dropped: Path) -> None:
    win = _window(qtbot, tmp_path, [lib])
    _select(win, qtbot, lib)
    _drop_in(win, qtbot, dropped)
    by_origin = dict(win.session.pending_by_origin)
    assert by_origin.get(None, 0) >= 2 and by_origin.get(str(lib), 0) >= 2  # video + subtitle each
    drops = by_origin[None]
    assert win.apply_button.text() == f"Apply {drops} changes" and win.apply_button.isEnabled()
    with wait_worker(qtbot, win.worker.apply_finished):
        win.apply_button.click()
    _idle(win, qtbot)
    heat = dropped.parent / "Heat (1995)"
    assert (heat / "Heat (1995).mkv").is_file() and (heat / "Heat (1995).en.srt").is_file()  # sidecar included
    assert (lib / DUNE / f"{DUNE}.mkv").is_file() and (lib / DUNE / f"{DUNE}.en.srt").is_file()  # untouched
    assert win.apply_button.text() == "Nothing to apply" and not win.apply_button.isEnabled()
    win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: win.apply_button.text() == f"Apply {by_origin[str(lib)]} changes")
    with wait_worker(qtbot, win.worker.apply_finished):
        win.apply_button.click()
    _idle(win, qtbot)
    assert (lib / "Dune (2021)" / "Dune (2021).mkv").is_file() and (lib / "Dune (2021)" / "Dune (2021).en.srt").is_file()
    assert (heat / "Heat (1995).mkv").is_file()  # still there


def test_apply_singular_label(qtbot, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    _write(root, [f"{DUNE}.mkv"])
    win = _window(qtbot, tmp_path, [root])
    assert win.apply_button.text() == "Nothing to apply"
    _select(win, qtbot, root)
    assert win.apply_button.text() == "Apply 1 change"


def test_sizes_disabled_on_drops(qtbot, tmp_path: Path, lib: Path) -> None:
    win = _window(qtbot, tmp_path, [lib])
    button = win.segmented.buttons[2]
    win.shortcuts.select_source(("drops", None))
    assert not button.isEnabled() and button.toolTip() == "Select a shortcut to see sizes"
    win.shortcuts.select_path(None)
    assert button.isEnabled()


def test_clean_button_follows_the_source(qtbot, tmp_path: Path, lib: Path, dropped: Path, monkeypatch) -> None:
    win = _window(qtbot, tmp_path, [lib])
    opened: list = []
    monkeypatch.setattr(MainWindow, "clean_directory", lambda self, roots=None: opened.append(roots))
    assert not win.clean_button.isEnabled()  # Drop without any dropped folder
    _select(win, qtbot, lib)
    assert win.clean_button.isEnabled()
    win.clean_button.click()
    assert opened == [[lib]]
    win.shortcuts.select_path(None)
    win.clean_button.click()
    assert opened[-1] is None  # every root
    _drop_in(win, qtbot, dropped)
    assert win.clean_button.isEnabled()
    win.clean_button.click()
    assert opened[-1] == [dropped]
    assert win.act_clean.shortcut().toString() == "Ctrl+Shift+K"


def test_verify_all_button(qtbot, tmp_path: Path, lib: Path) -> None:
    win = _window(qtbot, tmp_path, [lib])
    assert win.verify_button.isEnabled() and "⌘R" in win.verify_button.toolTip()
    with wait_worker(qtbot, win.worker.verify_finished):
        win.verify_button.click()
    _idle(win, qtbot)
    assert win.session.loaded_origins == {str(lib)}
    assert win.shortcuts.selected_source() == ("all", None)  # from Drop, the result is shown
    assert not _window(qtbot, tmp_path, [], "none").verify_button.isEnabled()


def test_removing_a_shortcut_removes_its_items(qtbot, tmp_path: Path, lib: Path, dropped: Path) -> None:
    win = _window(qtbot, tmp_path, [lib])
    _select(win, qtbot, lib)
    _drop_in(win, qtbot, dropped)
    win.remove_shortcuts([str(lib)])
    assert all(i.origin is None for i in win.session.items) and win.session.items
    assert str(lib) not in win.session.loaded_origins
