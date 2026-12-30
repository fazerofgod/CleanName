"""Lots B and C: instant launch from the cache, stale caches, no modal sheet, queued and isolated drops."""

from __future__ import annotations

import dataclasses
import importlib.util
from pathlib import Path

from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtWidgets import QApplication

from cleanname.core.config import Settings
from cleanname.core.models import FileRole, MediaItem
from cleanname.core.session import Session
from cleanname.ui.main_window import VIEW_FILES, VIEW_FOLDERS, MainWindow
from helpers import wait_worker
import pytest

pytestmark = pytest.mark.usefixtures("tick_all")

DUNE = "Dune.2021.2160p.BluRay-GRP"
HEAT = "Heat.1995.1080p.BluRay-GRP"


def _lib(root: Path, name: str = "lib") -> Path:
    folder = root / name / DUNE
    folder.mkdir(parents=True)
    (folder / f"{DUNE}.mkv").write_bytes(b"x")
    return root / name


def _drop_file(root: Path) -> Path:
    path = root / "dropped" / f"{HEAT}.mkv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def _window(qtbot, tmp_path: Path, shortcuts: list[Path], name: str = "ui", **settings) -> MainWindow:
    win = MainWindow(Settings(bookmarks=[str(p) for p in shortcuts], **settings),
                     state_path=tmp_path / f"{name}.json", shortcut_state_file=tmp_path / f"{name}_sc.json")
    qtbot.addWidget(win)
    return win


def _idle(win: MainWindow, qtbot) -> None:
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    qtbot.waitUntil(lambda: not win._plan_stale and not win._queued_drops, timeout=30000)


def _verified_once(qtbot, tmp_path: Path, lib: Path, name: str = "ui") -> None:
    """A first launch that verifies ``lib`` (cache saved) and selects it (state saved), then quits."""
    first = _window(qtbot, tmp_path, [lib], name)
    with wait_worker(qtbot, first.worker.verify_finished):
        first.shortcuts.select_path(str(lib))
    _idle(first, qtbot)
    first.close()


def _modal_open() -> bool:
    return QApplication.activeModalWidget() is not None


# -- B1 / B2 ---------------------------------------------------------------------------------------

def test_launch_restores_the_source_and_lists_its_cache_before_any_plan_check(
        qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path)
    _verified_once(qtbot, tmp_path, lib)
    plan_checks: list[int] = []
    loads: list[int] = []
    real_load = Session.load_cached
    monkeypatch.setattr(MainWindow, "_request_plan_check", lambda self: plan_checks.append(self.model.node_count))
    monkeypatch.setattr(Session, "load_cached",
                        lambda self, *a, **k: loads.append(1) or real_load(self, *a, **k))
    win = _window(qtbot, tmp_path, [lib])
    assert win._source == ("shortcut", str(lib))  # restored from ui_state
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    assert win.model.node_count > 0 and str(lib) in win.session.loaded_origins  # rows are in the model...
    assert not plan_checks or plan_checks[0] > 0  # ...before (or without) any plan check
    assert loads == [1] and not win._queued_verify and not win._loading  # one load, no verify behind it


# -- B3 --------------------------------------------------------------------------------------------

def test_stale_cache_is_listed_then_verified_in_the_background(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    _verified_once(qtbot, tmp_path, lib)
    other = Settings().review_threshold - 0.1  # another configuration: the cache fingerprint changes
    win_settings = Settings(bookmarks=[str(lib)], review_threshold=other)
    win = MainWindow(win_settings, state_path=tmp_path / "ui.json", shortcut_state_file=tmp_path / "ui_sc.json")
    qtbot.addWidget(win)
    seen: dict[str, object] = {}

    def on_loaded(_loaded) -> None:  # worker thread: the cache must not have been rewritten yet
        seen["valid_then"] = win.session.has_cache(str(lib))
        seen["stale_then"] = set(win.session.stale_origins)

    win.worker.cache_loaded.connect(on_loaded)
    modal: list[bool] = []
    win.worker.progress.connect(lambda *_: modal.append(win.isModal()))
    assert not win.session.has_cache(str(lib)) and win.session.has_cache(str(lib), allow_stale=True)
    with wait_worker(qtbot, win.worker.verify_finished):
        pass  # the verification starts by itself once the cache is listed
    _idle(win, qtbot)
    assert seen == {"valid_then": False, "stale_then": {str(lib)}}
    assert win.session.has_cache(str(lib)) and not win.session.stale_origins and not win._stale_pending
    assert not any(modal) and not _modal_open()
    assert any(i.origin == str(lib) for i in win.session.items)


def test_offline_stale_shortcut_stays_listed_and_is_not_verified(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path)
    _verified_once(qtbot, tmp_path, lib)
    monkeypatch.setattr(MainWindow, "_is_available", lambda self, path: False)
    win = _window(qtbot, tmp_path, [lib], review_threshold=Settings().review_threshold - 0.1)
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    qtbot.wait(100)
    assert not win.is_busy and not win._loading
    assert str(lib) in win.session.loaded_origins and win.session.stale_origins == {str(lib)}
    assert win._stale_pending == {str(lib)} and win.model.node_count > 0
    assert not win.session.has_cache(str(lib))  # never re-saved before its verify


def test_stale_cache_is_never_saved_by_a_reanalysis(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    _verified_once(qtbot, tmp_path, lib)
    session = Session(Settings(bookmarks=[str(lib)], review_threshold=0.2))
    assert session.load_cached([str(lib)]) == []  # not asked for
    assert session.load_cached([str(lib)], allow_stale=True) == [str(lib)]
    assert session.stale_origins == {str(lib)}
    session.save_analysis_cache(session.loaded_origins)
    assert not session.has_cache(str(lib))


# -- B4 --------------------------------------------------------------------------------------------

def test_analyze_again_after_a_settings_change_keeps_the_cache_valid(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, [lib])
    with wait_worker(qtbot, win.worker.verify_finished):
        win.shortcuts.select_path(str(lib))
    _idle(win, qtbot)
    assert win.session.has_cache(str(lib))
    win.apply_preferences(dataclasses.replace(win.settings, review_threshold=0.3))  # preferences accepted
    assert not win.session.has_cache(str(lib))  # the fingerprint changed: re-saved by the re-analysis
    _idle(win, qtbot)
    assert win.session.has_cache(str(lib))
    win.settings.review_threshold = 0.4
    with wait_worker(qtbot, win.worker.finished):
        win.reanalyze()  # Analyze again
    _idle(win, qtbot)
    assert win.session.has_cache(str(lib))


def test_naming_dialog_accepted_re_saves_the_cache(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, [lib])
    with wait_worker(qtbot, win.worker.verify_finished):
        win.shortcuts.select_path(str(lib))
    _idle(win, qtbot)
    naming = dataclasses.replace(win.settings.naming, movie_file="{Movie Title} ({Release Year}) x")

    class Dialog:
        last_emitted = (naming, win.settings.clean.word_separator)

        def result_values(self):
            return naming, win.settings.clean.word_separator

        def deleteLater(self) -> None:  # noqa: N802
            pass

    win._naming_done(Dialog(), (dataclasses.replace(win.settings.naming), win.settings.clean.word_separator), True)
    qtbot.waitUntil(lambda: win.session.has_cache(str(lib)), timeout=30000)


# -- B5 --------------------------------------------------------------------------------------------

def test_the_scan_dialog_is_gone() -> None:
    assert importlib.util.find_spec("cleanname.ui.scan_dialog") is None


def test_add_paths_and_verify_use_the_footer_not_a_modal_sheet(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, [lib])
    shown: list[tuple[bool, bool]] = []
    win.worker.progress.connect(lambda *_: shown.append((win.cancel_button.isVisibleTo(win), _modal_open())))
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([_drop_file(tmp_path)])
    _idle(win, qtbot)
    with wait_worker(qtbot, win.worker.verify_finished):
        win.verify()
    _idle(win, qtbot)
    assert shown and all(cancel and not modal for cancel, modal in shown)
    assert win.statusBar().currentMessage().startswith("Refreshed 1 shortcut")


def test_first_verify_progress_has_a_preview_phase_and_never_goes_back(
        qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path)
    monkeypatch.setattr("cleanname.core.session.PROGRESSIVE_MIN_ITEMS", 1)  # stream even this small scan
    footer: list[tuple[str, int, int]] = []  # (label, bar value, bar maximum) after each update
    original = MainWindow._on_progress

    def recording(self, done: int, total: int, phase: str) -> None:
        original(self, done, total, phase)
        footer.append((self.progress_label.text(), self.progress_bar.value(), self.progress_bar.maximum()))

    monkeypatch.setattr(MainWindow, "_on_progress", recording)
    win = _window(qtbot, tmp_path, [lib])
    with wait_worker(qtbot, win.worker.verify_finished):
        win.shortcuts.select_path(str(lib))
    _idle(win, qtbot)
    labels = [label for label, _v, _m in footer]
    preview = [i for i, label in enumerate(labels) if label.startswith("Previewing")]
    main = [i for i, label in enumerate(labels) if label.startswith("Analyzing")]
    assert preview and main and max(preview) < min(main)  # the preview is a phase of its own, then the main pass
    last: dict[int, int] = {}
    for label, value, maximum in footer:
        if maximum > 0:
            assert value >= last.get(maximum, 0), label  # per phase (told by its total), never backwards
            last[maximum] = value


# -- B6 --------------------------------------------------------------------------------------------

def test_a_drop_during_a_task_is_queued_and_processed_after_it(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, [lib])
    order: list[str] = []
    win.worker.verify_finished.connect(lambda _r: order.append("verify"))
    win.worker.scan_finished.connect(lambda _r: order.append("add"))
    win.verify()
    assert win.is_busy
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(_drop_file(tmp_path)))])
    assert win._can_drop(mime)  # accepted while busy
    win.add_paths([_drop_file(tmp_path)])
    assert len(win._queued_drops) == 1
    qtbot.waitUntil(lambda: any(i.origin is None for i in win.session.items), timeout=30000)
    _idle(win, qtbot)
    # the drop cancels the user verify and goes first; the verify then restarts (see test_verify_fast.py)
    qtbot.waitUntil(lambda: order.count("verify") >= 2 or order == ["verify", "add"], timeout=30000)
    _idle(win, qtbot)
    assert order[:2] == ["verify", "add"] and not win._queued_drops
    assert win._source == ("drops", None)


# -- C ---------------------------------------------------------------------------------------------

def test_dropping_one_file_analyses_only_the_drop_and_never_resets_the_model(
        qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, [lib])
    session = win.session
    items = []
    for n in range(2000):  # a big loaded shortcut (no disk: only the session's state matters)
        source = lib / f"Movie {n:04d} (2000)" / f"Movie {n:04d} (2000).mkv"
        items.append(MediaItem(source=source, role=FileRole.VIDEO, origin=str(lib), included=False))
    session.add_items(items, [], apply_edits=False)
    session.loaded_origins.add(str(lib))
    win.shortcuts.select_path(None)
    win.model.reset()
    base_nodes = win.model.node_count
    assert base_nodes >= 2000

    sizes: list[int] = []
    real = __import__("cleanname.core.session", fromlist=["analyze_plex"]).analyze_plex

    def recording(items, *args, **kwargs):
        sizes.append(len(items))
        return real(items, *args, **kwargs)

    monkeypatch.setattr("cleanname.core.session.analyze_plex", recording)
    resets: list[int] = []
    real_reset = win.model.reset
    monkeypatch.setattr(win.model, "reset", lambda rows=None: resets.append(1) or real_reset(rows))

    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([_drop_file(tmp_path)])
    _idle(win, qtbot)
    assert sizes and max(sizes) == 1  # only the dropped file was analysed (preview and final pass)
    assert resets == []  # existing rows and expansion are kept
    assert win.model.node_count >= base_nodes + 1
    dropped = [i for i in session.items if i.origin is None]
    assert len(dropped) == 1 and dropped[0].target_path is not None
    assert "Heat (1995)" in str(dropped[0].target_path)  # its proposed name is listed
    assert win.model.index_of_id(dropped[0].id).isValid()


def test_a_drop_is_analysed_with_the_earlier_drops_of_its_folder_only(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, [lib])
    with wait_worker(qtbot, win.worker.verify_finished):
        win.shortcuts.select_path(str(lib))
    _idle(win, qtbot)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([_drop_file(tmp_path)])
    _idle(win, qtbot)
    second = tmp_path / "dropped" / "Alien.1979.1080p.BluRay-GRP.mkv"  # same folder: they can group
    second.write_bytes(b"x")
    sizes: list[int] = []
    real = __import__("cleanname.core.session", fromlist=["analyze_plex"]).analyze_plex
    monkeypatch.setattr("cleanname.core.session.analyze_plex",
                        lambda items, *a, **k: sizes.append(len(items)) or real(items, *a, **k))
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([second])
    _idle(win, qtbot)
    assert max(sizes) == 2  # the two drops; the shortcut's item is left alone


def test_a_drop_elsewhere_is_not_analysed_with_earlier_drops(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, [lib])
    with wait_worker(qtbot, win.worker.verify_finished):
        win.shortcuts.select_path(str(lib))
    _idle(win, qtbot)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([_drop_file(tmp_path)])
    _idle(win, qtbot)
    second = tmp_path / "dropped2" / "Alien.1979.1080p.BluRay-GRP.mkv"
    second.parent.mkdir()
    second.write_bytes(b"x")
    sizes: list[int] = []
    real = __import__("cleanname.core.session", fromlist=["analyze_plex"]).analyze_plex
    monkeypatch.setattr("cleanname.core.session.analyze_plex",
                        lambda items, *a, **k: sizes.append(len(items)) or real(items, *a, **k))
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([second])
    _idle(win, qtbot)
    assert max(sizes) == 1  # a different folder: the earlier drop is not analysed again


# -- a drop always shows something -----------------------------------------------------------------

def _row_visible(win: MainWindow, item_id: str) -> bool:
    return win.proxy.mapFromSource(win.model.index_of_id(item_id)).isValid()


def test_a_drop_in_the_folders_view_switches_to_files_and_shows_the_row(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, [])
    win.set_view(VIEW_FOLDERS)
    assert win._source == ("drops", None) and win._view == VIEW_FOLDERS
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([_drop_file(tmp_path)])
    assert win._view == VIEW_FILES and win.view_actions[VIEW_FILES].isChecked()
    dropped = [i for i in win.session.items if i.origin is None]
    assert len(dropped) == 1 and _row_visible(win, dropped[0].id)
    assert win.central.currentWidget() is win.views
    _idle(win, qtbot)


def test_a_file_already_listed_in_a_shortcut_is_shown_in_drops_too(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    _verified_once(qtbot, tmp_path, lib)
    win = _window(qtbot, tmp_path, [lib])  # the cache is loaded at launch
    qtbot.waitUntil(lambda: not win.is_busy and str(lib) in win.session.loaded_origins, timeout=30000)
    _idle(win, qtbot)
    listed = win.session.items[:]
    movie = lib / DUNE / f"{DUNE}.mkv"
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([movie])
    assert win._source == ("drops", None) and win.session.items == listed  # nothing new in the session
    (item,) = [i for i in win.session.items if i.source == movie]
    assert item.origin == str(lib) and item.id in win.session.drop_pins  # still in its shortcut
    assert win._item_filter()(item)  # counted by Drops (Apply, counters)
    assert win.central.currentWidget() is win.views and _row_visible(win, item.id)
    assert "already listed" in win.statusBar().currentMessage()
    _idle(win, qtbot)
    win.shortcuts.select_path(str(lib))
    qtbot.waitUntil(lambda: win._source == ("shortcut", str(lib)), timeout=5000)
    assert win._item_filter()(item) and _row_visible(win, item.id)


def test_a_drop_waiting_for_a_task_is_visible_then_cleared(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, [lib])
    win.verify()
    assert win.is_busy
    win.add_paths([_drop_file(tmp_path)])
    text = win.empty_state.pending_text()
    assert text is not None and "waiting" in text
    assert "waiting" in win.statusBar().currentMessage()
    qtbot.waitUntil(lambda: any(i.origin is None for i in win.session.items), timeout=30000)
    _idle(win, qtbot)
    dropped = [i for i in win.session.items if i.origin is None]
    assert dropped and _row_visible(win, dropped[0].id)
    assert win.empty_state.pending_text() is None


def test_a_drop_that_adds_nothing_leaves_no_drop_timer(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, [])
    path = _drop_file(tmp_path)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([path])
    _idle(win, qtbot)
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([path])  # the same file: a duplicate of a drop, nothing pinned
    _idle(win, qtbot)
    assert win._drop_t0 is None and not win.session.drop_pins


# -- an owed plan check is never lost --------------------------------------------------------------

def test_a_drop_that_adds_nothing_does_not_lose_the_launch_plan_check(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    _verified_once(qtbot, tmp_path, lib)
    win = _window(qtbot, tmp_path, [lib])
    qtbot.waitUntil(lambda: not win.is_busy and win.model.node_count > 0, timeout=30000)
    # the launch plan check is pending / running: a drop that adds nothing abandons it
    win._invalidate_plan(None)
    win.add_paths([tmp_path / "ghost" / "nothing.mkv"])
    _idle(win, qtbot)
    win.shortcuts.select_path(str(lib))  # the drop selected Drops: back to the shortcut with the rename
    _idle(win, qtbot)
    assert win.session.plan is not None
    assert win._apply_count() > 0
    qtbot.waitUntil(win.apply_button.isEnabled, timeout=5000)
    assert "Nothing" not in win.apply_button.text()


def test_header_says_why_when_operations_are_held_back(qtbot, tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    _verified_once(qtbot, tmp_path, lib)
    win = _window(qtbot, tmp_path, [lib])
    qtbot.waitUntil(lambda: not win.is_busy and win.model.node_count > 0, timeout=30000)
    _idle(win, qtbot)
    win.session.stale_origins.add(str(lib))
    win._count_cache = win._accepted_cache = None
    win._update_actions()
    assert win.apply_button.text() == "Waiting for refresh"


def test_a_drop_that_adds_nothing_says_why_in_the_status_bar(qtbot, tmp_path: Path) -> None:
    win = _window(qtbot, tmp_path, [])
    with wait_worker(qtbot, win.worker.finished):
        win.add_paths([tmp_path / "ghost" / "nothing.mkv"])
    _idle(win, qtbot)
    assert win.statusBar().currentMessage().startswith('Skipped "nothing.mkv": ')
