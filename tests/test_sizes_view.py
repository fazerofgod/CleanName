"""Sizes view: sunburst chart, side list, states, and its integration in the main window (offscreen)."""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QPixmap
from PySide6.QtWidgets import QApplication

from cleanname.core.config import Settings
from cleanname.core.library_index import LibraryIndex, SizeNode
from cleanname.core.sunburst_layout import OTHER_NAME
from cleanname.ui import style
from cleanname.ui.main_window import SIZES_DISABLED_TIP, VIEWS, MainWindow
from cleanname.ui.sizes_view import SizesView, indexed_text
from cleanname.ui.sunburst import SunburstChart, arc_color, hue_for
from helpers import wait_worker


def f(name: str, size: int) -> SizeNode:
    return SizeNode(name, "/s/" + name, size, False)


def d(name: str, *children: SizeNode) -> SizeNode:
    return SizeNode(name, "/s/" + name, sum(c.size for c in children), True, list(children))


def sample_root() -> SizeNode:
    movies = d("Movies", d("Dune", f("dune.mkv", 400), f("dune.srt", 10)), f("matrix.mkv", 300))
    shows = d("Shows", f("bb.mkv", 200), f("got.mkv", 90))
    return d("Lib", movies, shows)


def pos_of(chart: SunburstChart, arc) -> QPoint:
    cx, cy, c, thick, _o = chart._geometry()
    radius = c + (arc.depth - 0.5) * thick
    theta = math.radians(arc.mid_deg)
    return QPoint(round(cx + radius * math.sin(theta)), round(cy - radius * math.cos(theta)))


def hover(widget, pos: QPoint) -> None:
    """A mouse move delivered synchronously (QTest's goes through the platform queue)."""
    event = QMouseEvent(QEvent.Type.MouseMove, QPointF(pos), QPointF(widget.mapToGlobal(pos)),
                        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


@pytest.fixture
def chart(qtbot) -> SunburstChart:
    widget = SunburstChart()
    widget.animated = False
    qtbot.addWidget(widget)
    widget.resize(500, 500)
    widget.show()
    widget.set_root(sample_root())
    return widget


def arc_named(chart: SunburstChart, name: str):
    return next(a for a in chart.arcs if a.name == name)


# -- chart ---------------------------------------------------------------------------------------

def test_chart_has_four_rings_and_a_centre(chart: SunburstChart) -> None:
    assert {a.depth for a in chart.arcs} == {1, 2, 3}
    deep = d("r", d("a", d("b", d("c", d("d", d("e", f("f", 1)))))))
    chart.set_root(deep)
    assert max(a.depth for a in chart.arcs) == 4
    kind, arc = chart.hit(QPoint(250, 250))
    assert kind == "center" and arc is None
    assert chart.hit(QPoint(2, 2)) == (None, None)


def test_click_zooms_into_a_folder_then_centre_goes_back(chart: SunburstChart, qtbot) -> None:
    zooms = []
    chart.zoom_changed.connect(lambda: zooms.append(chart.current.name))
    movies = arc_named(chart, "Movies")
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=pos_of(chart, movies))
    assert chart.current.name == "Movies" and chart.can_go_up()
    assert {a.depth for a in chart.arcs} == {1, 2} and zooms == ["Movies"]
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=pos_of(chart, arc_named(chart, "matrix.mkv")))
    assert chart.current.name == "Movies"  # a file does not zoom
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=pos_of(chart, arc_named(chart, "Dune")))
    assert [n.name for n in chart.stack] == ["Lib", "Movies", "Dune"]
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=QPoint(250, 250))
    assert chart.current.name == "Movies"
    chart.go_up()
    chart.go_up()  # already at the root: nothing happens
    assert chart.current.name == "Lib" and not chart.can_go_up()
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=QPoint(250, 250))
    assert chart.current.name == "Lib"


def test_colours_follow_the_first_ring_theme_and_depth(chart: SunburstChart) -> None:
    t = style.current_theme()
    movies, shows = arc_named(chart, "Movies"), arc_named(chart, "Shows")
    assert chart.color_of(movies).hue() != chart.color_of(shows).hue()
    dune_dir, dune_file = arc_named(chart, "Dune"), arc_named(chart, "matrix.mkv")
    assert chart.color_of(dune_dir).hue() == chart.color_of(movies).hue() == chart.color_of(dune_file).hue()
    assert chart.color_of(dune_file).saturation() < chart.color_of(dune_dir).saturation()
    for dark in (True, False):
        theme = style._THEMES[dark]
        c1 = arc_color(theme, 1, hue=120, is_dir=True, is_other=False)
        c4 = arc_color(theme, 4, hue=120, is_dir=True, is_other=False)
        assert c4.lightnessF() > c1.lightnessF() and c4.saturationF() < c1.saturationF()
        assert arc_color(theme, 2, hue=None, is_dir=False, is_other=True).saturation() == 0
    assert len({round(hue_for(i, 5)) for i in range(5)}) == 5 and len({round(hue_for(i, 40)) for i in range(40)}) > 30
    assert t is not None


def test_hover_highlights_and_gives_a_tooltip(chart: SunburstChart, qtbot) -> None:
    movies = arc_named(chart, "Movies")
    dune = arc_named(chart, "dune.mkv")
    hover(chart, pos_of(chart, dune))
    assert chart.highlighted_arc() == dune
    assert chart.last_tooltip == f"dune.mkv — 400 B — {round(100 * 400 / 410)}% of Dune"
    hover(chart, pos_of(chart, movies))
    assert chart.highlighted_arc() == movies and chart.last_tooltip == "Movies — 710 B — 71% of Lib"
    hover(chart, QPoint(2, 2))
    assert chart.highlighted_arc() is None and chart.last_tooltip == ""
    pix = QPixmap(chart.size())
    chart.render(pix)  # painting with a highlight does not raise
    assert not pix.isNull()


def test_smaller_items_are_grey_and_do_not_zoom(chart: SunburstChart, qtbot) -> None:
    root = d("r", f("big", 10000), *[f(f"s{i}", 1) for i in range(20)])
    chart.set_root(root)
    other = arc_named(chart, OTHER_NAME)
    assert chart.color_of(other).saturation() == 0
    qtbot.mouseClick(chart, Qt.MouseButton.LeftButton, pos=pos_of(chart, other))
    assert chart.current.name == "r"
    assert chart.tooltip_for(other).startswith("Smaller items — 20 B")


def test_empty_root_paints_without_arcs(chart: SunburstChart) -> None:
    chart.set_root(SizeNode("Empty", "/e", 0, True))
    assert chart.arcs == []
    pix = QPixmap(chart.size())
    chart.render(pix)
    chart.set_root(None)
    chart.render(pix)


def test_resize_rebuilds_the_paths_only_then(chart: SunburstChart) -> None:
    chart.render(QPixmap(chart.size()))
    first = chart._paths
    chart.render(QPixmap(chart.size()))
    assert chart._paths is first  # nothing recomputed without a resize or a new layout
    chart.resize(420, 420)
    chart.render(QPixmap(chart.size()))
    assert chart._paths is not first and len(chart._paths) == len(chart.arcs)


# -- view with the index -------------------------------------------------------------------------

def make_files(root: Path, files: dict[str, int]) -> None:
    for rel, size in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)


@pytest.fixture
def lib(tmp_path: Path) -> tuple[LibraryIndex, Path, Path]:
    a, b = tmp_path / "films", tmp_path / "series"
    make_files(a, {"Dune (2021)/Dune (2021).mkv": 4000, "Dune (2021)/Dune (2021).srt": 100,
                   "The Matrix (1999)/The Matrix (1999).mkv": 3000})
    make_files(b, {"Show/S01/e1.mkv": 2000, "Show/S01/e2.mkv": 2000, "Other/o.mkv": 500})
    index = LibraryIndex(tmp_path / "idx.sqlite")
    index.index_shortcut(a)
    index.index_shortcut(b)
    yield index, a, b
    index.close()


@pytest.fixture
def view(qtbot, lib):
    index, a, b = lib
    widget = SizesView(lambda: index, lambda: [str(a), str(b)])
    widget.chart.animated = False
    qtbot.addWidget(widget)
    widget.resize(1000, 640)
    widget.show()
    yield widget
    widget.shutdown()


def loaded(qtbot, view: SizesView, state: str = "content") -> None:
    qtbot.waitUntil(lambda: view.state == state, timeout=10000)


def test_all_shortcuts_are_first_ring_parts(qtbot, view: SizesView, lib) -> None:
    _index, a, b = lib
    view.set_active(True)
    loaded(qtbot, view)
    assert view.chart.current.name == "All"
    assert [arc.name for arc in view.chart.top_arcs()] == ["films", "series"]
    assert [row.name for row in view.list.rows] == ["films", "series"]
    assert view.info_label.text().startswith("Indexed ") and "· 11 items ·" in view.info_label.text()
    assert view.info_label.text().endswith("11.3 KiB")
    assert view.breadcrumb.names() == ["All"]
    assert view.list.rows[0].fraction == 1.0 and 0 < view.list.rows[1].fraction < 1
    assert view.list.rows[0].percent == "61%"


def test_selected_shortcut_recentres_the_chart(qtbot, view: SizesView, lib) -> None:
    _index, a, b = lib
    view.set_active(True)
    loaded(qtbot, view)
    view.set_target(str(a))
    qtbot.waitUntil(lambda: view.chart.current is not None and view.chart.current.name == "films", timeout=10000)
    assert [r.name for r in view.list.rows] == ["Dune (2021)", "The Matrix (1999)"]
    assert view.breadcrumb.names() == ["films"]
    view.set_target(None)
    qtbot.waitUntil(lambda: view.chart.current is not None and view.chart.current.name == "All", timeout=10000)


def test_list_click_zooms_and_breadcrumb_goes_back(qtbot, view: SizesView, lib) -> None:
    _index, a, _b = lib
    view.set_target(str(a))
    view.set_active(True)
    qtbot.waitUntil(lambda: view.state == "content", timeout=10000)
    view.list.row_clicked.emit(0)
    assert view.breadcrumb.names() == ["films", "Dune (2021)"]
    assert [r.name for r in view.list.rows] == ["Dune (2021).mkv", "Dune (2021).srt"]
    assert view.list.rows[0].path == str(a / "Dune (2021)" / "Dune (2021).mkv")
    view.list.row_clicked.emit(0)  # a file does not zoom
    assert view.breadcrumb.names() == ["films", "Dune (2021)"]
    qtbot.mouseClick(view.breadcrumb.buttons[0], Qt.MouseButton.LeftButton)
    assert view.breadcrumb.names() == ["films"] and view.chart.current.name == "films"


def test_hover_is_synchronised_between_chart_and_list(qtbot, view: SizesView, lib) -> None:
    view.set_active(True)
    loaded(qtbot, view)
    chart, rows = view.chart, view.list
    hover(chart, pos_of(chart, chart.top_arcs()[1]))
    assert rows.highlighted_row == 1
    hover(chart, QPoint(2, 2))
    assert rows.highlighted_row == -1
    # a deeper arc lights its first-ring ancestor
    deeper = next(a for a in chart.arcs if a.depth == 2 and a.node_path[0] == 0)
    hover(chart, pos_of(chart, deeper))
    assert rows.highlighted_row == 0
    hover(chart, QPoint(2, 2))
    rows.mouseMoveEvent(_move_event(rows, rows.visualItemRect(rows.item(1)).center()))
    assert chart.highlighted_arc() == chart.top_arcs()[1]
    rows.leaveEvent(None)
    assert chart.highlighted_arc() is None


def _move_event(widget, pos: QPoint):
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent

    return QMouseEvent(QEvent.Type.MouseMove, QPointF(pos), QPointF(widget.viewport().mapToGlobal(pos)),
                       Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)


def test_menu_reveal_and_clean(qtbot, view: SizesView, lib) -> None:
    _index, a, _b = lib
    view.set_target(str(a))
    view.set_active(True)
    loaded(qtbot, view)
    row = view.list.rows[0]
    menu = view.build_menu(row.node)
    assert [x.text() for x in menu.actions()] == ["Reveal in Finder", "Clean This Folder…"]
    got: list = []
    view.reveal_requested.connect(lambda p: got.append(("reveal", p)))
    view.clean_requested.connect(lambda p: got.append(("clean", p)))
    menu.actions()[0].trigger()
    menu.actions()[1].trigger()
    assert got == [("reveal", str(a / "Dune (2021)")), ("clean", str(a / "Dune (2021)"))]
    view.list.row_clicked.emit(0)
    file_menu = view.build_menu(view.list.rows[0].node)
    assert not file_menu.actions()[1].isEnabled()
    view.set_clean_enabled(False)
    assert not view.build_menu(row.node).actions()[1].isEnabled()
    assert view.build_menu(SizeNode("All", "", 1, True)) is None


def test_not_indexed_missing_error_and_empty_states(qtbot, view: SizesView, lib, tmp_path: Path) -> None:
    index, a, _b = lib
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    view.set_target(str(fresh))
    view.set_active(True)
    loaded(qtbot, view, "not_indexed")
    assert view.message_title.text() == "Not indexed yet" and not view.scan_button.isHidden()
    asked: list = []
    view.rescan_requested.connect(asked.append)
    view.scan_button.click()
    assert asked == [[str(fresh)]]
    view.set_target(str(tmp_path / "unplugged"))
    loaded(qtbot, view, "missing")
    assert view.message_title.text() == "Volume not available" and view.scan_button.isHidden()
    index.close()  # reopened lazily: still fine
    view.set_target(str(a))
    loaded(qtbot, view)


def test_error_state_is_readable(qtbot, tmp_path: Path) -> None:
    class Broken:
        def summary(self, _path):
            import sqlite3

            raise sqlite3.OperationalError("disk I/O error")

    folder = tmp_path / "x"
    folder.mkdir()
    widget = SizesView(lambda: Broken(), lambda: [str(folder)])
    qtbot.addWidget(widget)
    widget.set_active(True)
    loaded(qtbot, widget, "error")
    assert widget.message_title.text() == "Could not read the sizes" and "disk I/O error" in widget.message_detail.text()
    widget.shutdown()


def test_no_shortcuts_state(qtbot) -> None:
    widget = SizesView(lambda: LibraryIndex(), lambda: [])
    qtbot.addWidget(widget)
    widget.set_active(True)
    assert widget.state == "no_shortcuts" and not widget.rescan_button.isEnabled()


def test_indexing_indicator_and_cached_display(qtbot, view: SizesView, lib) -> None:
    view.set_active(True)
    loaded(qtbot, view)
    view.set_indexing(True)
    assert view.indexing_label.isVisibleTo(view) and not view.rescan_button.isEnabled()
    view.set_indexing(False)
    assert not view.indexing_label.isVisibleTo(view) and view.rescan_button.isEnabled()
    view.set_target(None)
    view.refresh()
    assert view.state == "content"  # cached: shown at once, before the worker answers


def test_refresh_keeps_the_zoom_and_follows_new_scans(qtbot, view: SizesView, lib) -> None:
    index, a, _b = lib
    view.set_target(str(a))
    view.set_active(True)
    loaded(qtbot, view)
    view.list.row_clicked.emit(0)
    make_files(a, {"Dune (2021)/extra.mkv": 9000})
    index.index_shortcut(a)
    view.refresh()
    qtbot.waitUntil(lambda: any(r.name == "extra.mkv" for r in view.list.rows), timeout=10000)
    assert view.breadcrumb.names() == ["films", "Dune (2021)"]


def test_indexed_text() -> None:
    from cleanname.core.library_index import IndexSummary

    text = indexed_text([IndexSummary("/a", "2020-03-04T10:30:00+00:00", 1200, 2048, 0, True)])
    assert text == "Indexed Mar 4, 2020, 10:30 · 1,200 items · 2.0 KiB"


# -- main window ---------------------------------------------------------------------------------

@pytest.fixture
def win(qtbot, tmp_path: Path, lib) -> MainWindow:
    index, a, b = lib
    window = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(window)
    window.session._library_index = index
    window._index_worker.index_store = index  # the index worker was built with the default one
    window.sizes.chart.animated = False
    window.add_shortcuts([a, b])
    window.shortcuts.select_path(None)  # All shortcuts: the app opens on Drop, where Sizes is disabled
    return window


def test_sizes_segment_shortcut_and_menu(win: MainWindow) -> None:
    assert VIEWS[2] == "sizes" and win.segmented.buttons[2].text() == "Sizes"
    assert win.view_actions["sizes"].shortcut().toString() == "Ctrl+3"
    assert win.view_actions["sizes"] in win.view_menu.actions()
    assert "Ctrl+3" in win.segmented.buttons[2].toolTip()
    win.segmented.buttons[2].click()
    assert win._view == "sizes" and win.central.currentWidget() is win.sizes and win.segmented.current() == 2
    win.view_actions["files"].trigger()
    assert win.central.currentWidget() is not win.sizes and win.segmented.current() == 0
    win.view_actions["sizes"].trigger()
    assert win.central.currentWidget() is win.sizes


def test_sizes_view_is_persisted(qtbot, win: MainWindow, tmp_path: Path) -> None:
    win.set_view("sizes")
    win.close()
    again = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(again)
    assert again._view == "files" and again._preferred_view == "sizes"  # the app always opens on Drop
    assert not again.segmented.buttons[2].isEnabled()
    again.add_shortcuts([tmp_path])
    again.shortcuts.select_path(None)
    assert again._view == "sizes" and again.segmented.current() == 2 and again.central.currentWidget() is again.sizes
    again.close()


def test_no_dropzone_in_sizes_even_with_an_empty_list(win: MainWindow) -> None:
    assert not win.session.items
    win.set_view("sizes")
    win._on_model_changed()
    assert win.central.currentWidget() is win.sizes
    win.set_view("files")
    assert win.central.currentWidget() is win.notice  # All shortcuts, none loaded yet
    win.shortcuts.select_source(("drops", None))
    assert win.central.currentWidget() is win.empty_state
    assert not win.segmented.buttons[2].isEnabled() and win.segmented.buttons[2].toolTip() == SIZES_DISABLED_TIP
    win.set_view("sizes")  # refused on Drop
    assert win._view == "files"


def test_list_actions_are_disabled_without_exception(win: MainWindow) -> None:
    win.set_view("sizes")
    assert win.active_view is None and win.selected_items() == []
    for action in (win.act_edit, win.act_reset, win.act_remove, win.act_reanalyze_selected,
                   win.act_copy_original, win.act_copy_new, win.act_copy_source, win.act_copy_dest,
                   win.act_reveal):
        assert not action.isEnabled()
    for method in (win.edit_name, win.reset_names, win.remove_selected, win.reveal_in_finder,
                   win.reanalyze_selected, win.undo_last, win._update_actions, win._refresh_details):
        method()
    win._copy(0)
    assert win._current_item() is None
    win.set_view("files")
    assert win.active_view is win.tree


def test_filters_are_disabled_in_sizes(win: MainWindow) -> None:
    win.set_view("sizes")
    assert not any(w.isEnabled() for w in (win.type_combo, win.status_combo, win.search))
    assert not win.act_find.isEnabled() and not win._filter_menu.isEnabled()
    win.set_view("folders")
    assert all(w.isEnabled() for w in (win.type_combo, win.status_combo, win.search))
    assert win.act_find.isEnabled() and win._filter_menu.isEnabled()


def _settle(win: MainWindow, qtbot) -> None:
    """Let the verification started by a first selection end, and close its sheet."""
    qtbot.waitUntil(lambda: not win.is_busy, timeout=30000)
    if win._scan_dialog is not None:
        win._scan_dialog.accept()


def test_sidebar_selection_recentres_the_chart(qtbot, win: MainWindow, lib) -> None:
    _index, a, b = lib
    win.set_view("sizes")
    qtbot.waitUntil(lambda: win.sizes.state == "content", timeout=10000)
    assert win.sizes.chart.current.name == "All"
    win.shortcuts.select_path(str(b))  # also loads that shortcut (scan sheet)
    qtbot.waitUntil(lambda: win.sizes.chart.current.name == "series", timeout=10000)
    _settle(win, qtbot)
    assert win.sizes.target == str(b)
    win.shortcuts.select_path(None)
    qtbot.waitUntil(lambda: win.sizes.chart.current.name == "All", timeout=10000)


def test_rescan_calls_reindex_and_the_view_refreshes(qtbot, win: MainWindow, lib) -> None:
    _index, a, b = lib
    win.set_view("sizes")
    qtbot.waitUntil(lambda: win.sizes.state == "content", timeout=10000)
    calls: list = []
    win.reindex_shortcuts = lambda paths=None: calls.append(paths)  # type: ignore[method-assign]
    win.sizes.rescan_button.click()
    assert calls == [[str(b), str(a)]] or calls == [[str(a), str(b)]]
    del win.reindex_shortcuts  # the real one again
    make_files(a, {"new/big.bin": 50000})
    assert not win.is_busy
    with wait_worker(qtbot, win.reindex_finished):
        win.sizes.rescan_button.click()
        assert win.sizes.indexing_label.isVisibleTo(win.sizes)
    qtbot.waitUntil(lambda: any(r.name == "films" and r.size > 50000 for r in win.sizes.list.rows), timeout=10000)
    assert not win.sizes.indexing_label.isVisibleTo(win.sizes) and not win.is_busy


def test_context_actions_reuse_the_window_actions(qtbot, win: MainWindow, lib, monkeypatch) -> None:
    _index, a, _b = lib
    ran: list = []
    monkeypatch.setattr("cleanname.ui.finder.QProcess.startDetached",
                        staticmethod(lambda prog, args=(), *a: ran.append([prog, *args]) or True))
    cleaned: list = []
    win.clean_directory = lambda paths=None: cleaned.append(paths)  # type: ignore[method-assign]
    win.set_view("sizes")
    win.shortcuts.select_path(str(a))
    _settle(win, qtbot)
    qtbot.waitUntil(lambda: win.sizes.state == "content" and win.sizes.chart.current.name == "films", timeout=10000)
    win.sizes.reveal_requested.emit(str(a))
    win.sizes.clean_requested.emit(str(a))
    assert ran == [["open", "-R", str(a)]] and cleaned == [[a]]



def test_scale_changes_outer_radius_and_hit_testing(chart: SunburstChart) -> None:
    full = chart._geometry()[4]
    chart.scale = 0.5
    assert chart._geometry()[4] == pytest.approx(full * 0.5, rel=0.01)
    arc = chart.top_arcs()[0]
    assert chart.hit(pos_of(chart, arc))[1] is not None
    far = QPoint(round(chart.width() / 2 + full * 0.9), chart.height() // 2)
    assert chart.hit(far)[1] is None  # outside the shrunken rings
    chart.scale = 5
    assert chart.scale == 1.0


def test_size_slider_drives_chart_and_is_restored(qtbot, tmp_path: Path) -> None:
    window = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(window)
    window.sizes.size_slider.setValue(60)
    assert window.sizes.chart.scale == pytest.approx(0.6)
    window._save_state()
    again = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(again)
    assert again.sizes.size_slider.value() == 60 and again.sizes.chart.scale == pytest.approx(0.6)
