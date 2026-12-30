"""Content-type edit: no freeze on a large list (worker, cheap planner, delegate, watchdog, golden plans)."""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QComboBox, QStyleOptionViewItem

from cleanname.core.config import Settings
from cleanname.core.models import MediaItem, Mode, Operation
from cleanname.core.planner import build_plan
from cleanname.core import session as session_module
from cleanname.core.session import Session
from cleanname.diagnostics import UiWatchdog
from cleanname.ui.main_window import MainWindow
from cleanname.ui.table_model import COL_CONTENT
from helpers import build_plex_tree, wait_worker

pytestmark = pytest.mark.usefixtures("tick_all")

GOLDEN = Path(__file__).parent / "data" / "planner_golden.json"
MIXED = "Mixed.Movie.2012.1080p.BluRay.x264-GRP"


def build_big_tree(root: Path, films: int = 600, shows: int = 25, episodes: int = 24) -> Path:
    """~3 000 entries: film folders (.mkv .srt .nfo), series folders, and one mixed film folder."""
    base = root / "lib"
    for n in range(films):
        folder = base / f"Movie.{n:04d}.{1950 + n % 70}.1080p.BluRay.x264-GRP"
        folder.mkdir(parents=True)
        stem = folder.name
        (folder / f"{stem}.mkv").write_bytes(b"v")
        (folder / f"{stem}.en.srt").write_bytes(b"s")
        (folder / f"{stem}.nfo").write_bytes(b"n")
    for s in range(shows):
        folder = base / f"Show.{s:02d}.S01.1080p.WEB-DL-GRP"
        folder.mkdir(parents=True)
        for e in range(1, episodes + 1):
            (folder / f"Show.{s:02d}.S01E{e:02d}.1080p.WEB-DL-GRP.mkv").write_bytes(b"e")
    mixed = base / MIXED
    (mixed / "Subs").mkdir(parents=True)
    (mixed / f"{MIXED}.mkv").write_bytes(b"m")
    (mixed / "Gag Reel.mkv").write_bytes(b"g")
    (mixed / "Trailer.mkv").write_bytes(b"t")
    (mixed / "Subs" / "English.srt").write_bytes(b"s")
    return base


def _index(window: MainWindow, name: str, column: int = 0):
    def walk(parent):
        for row in range(window.proxy.rowCount(parent)):
            index = window.proxy.index(row, 0, parent)
            yield index
            yield from walk(index)

    found = next(i for i in walk(window.proxy.index(-1, -1))
                 if (window.model.node_item(window.proxy.mapToSource(i)) is not None  # virtual group rows
                     and window.model.node_item(window.proxy.mapToSource(i)).source.name == name))
    return found.sibling(found.row(), column)


@pytest.fixture(scope="module")
def analyzed(tmp_path_factory) -> tuple[Path, list[MediaItem]]:
    """The big tree scanned and analysed once (guessit costs ~13 ms per name): tests work on copies."""
    from cleanname.core import parsing

    base = build_big_tree(tmp_path_factory.mktemp("big"))
    settings = Settings()
    settings.scan.max_items = 100_000
    session = Session(settings)
    session.add_paths([base])
    parsing._make_second_opinion = lambda: None
    assert session.analyze()
    return base, session.items


@pytest.fixture
def big_window(analyzed, qtbot) -> MainWindow:
    base, items = analyzed
    settings = Settings()
    settings.scan.max_items = 100_000
    win = MainWindow(settings)
    qtbot.addWidget(win)
    win.session.items = copy.deepcopy(items)
    win.session.input_paths = [base]
    win.session.check_all(True)
    win.session.refresh_plan()
    win.model.reset()
    win._on_model_changed()
    return win


def _open_editor(win: MainWindow, name: str) -> tuple[QComboBox, object]:
    """Open the combo of ``name`` through the view (so the delegate signals reach the model)."""
    col = win.model.column_of(COL_CONTENT)
    index = _index(win, name, col)
    win.tree.edit(index)
    assert win.tree.is_editing()
    editor = win.tree.viewport().findChild(QComboBox)
    assert editor is not None
    return editor, win.tree.itemDelegateForColumn(col)


class FsMeter:
    """Counts the filesystem calls made by the main thread and slows every call down by 0.2 ms."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.main_calls = 0
        self.active = False
        self._main = threading.main_thread()
        for name in ("lstat", "stat", "access", "scandir"):
            monkeypatch.setattr(os, name, self._wrap(getattr(os, name)))

    def _wrap(self, real):
        def call(*args, **kwargs):
            if self.active:
                if threading.current_thread() is self._main:
                    self.main_calls += 1
                time.sleep(0.0002)
            return real(*args, **kwargs)

        return call


def _count_plans(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = Session.refresh_plan

    def counting(self, *args, **kwargs):
        calls.append(1)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Session, "refresh_plan", counting)
    return calls


def test_content_type_choice_shows_the_new_name_at_once(big_window: MainWindow, qtbot, monkeypatch) -> None:
    from guessit import guessit  # the app warms the parser at launch (_warm_up_parser): not part of the repaint
    guessit("Warm.Up.2020.1080p.BluRay-GRP", {"name_only": True})
    win = big_window
    assert len(win.session.items) > 2900
    meter = FsMeter(monkeypatch)
    plans = _count_plans(monkeypatch)
    resets: list[int] = []
    win.model.modelReset.connect(lambda: resets.append(1))
    editor, _delegate = _open_editor(win, "Gag Reel.mkv")
    editor.setCurrentIndex(editor.findData("trailer"))
    item = win.model.node_item(win.proxy.mapToSource(_index(win, "Gag Reel.mkv")))
    shown = lambda: _index(win, "Gag Reel.mkv", 1).data() == "Gag Reel-trailer.mkv"  # noqa: E731

    meter.active = True
    started = time.perf_counter()
    editor.activated.emit(editor.currentIndex())
    while not shown() and time.perf_counter() - started < 5:
        QApplication.processEvents()
    seconds = time.perf_counter() - started
    meter.active = False
    assert shown() and item.final_name == "Gag Reel-trailer.mkv"
    assert seconds < 0.050, seconds  # the row is repainted well before any plan check
    assert meter.main_calls == 0  # no disk access on the UI thread
    assert not win.is_busy and win.apply_button.text() == "Checking…"
    assert win.apply_button.isEnabled() and not plans  # Apply stays available (count unknown); no plan rebuilt yet
    assert item.id in win.session.pending_check
    assert _index(win, "Gag Reel.mkv", win.model.column_of("status")).data() == "Checking…"

    qtbot.waitUntil(lambda: win.apply_button.text() != "Checking…", timeout=60000)
    assert len(plans) == 1 and not win.session.pending_check
    assert len(resets) <= 1
    pending = win.session.pending_count
    win.session.refresh_plan()
    assert win.session.pending_count == pending
    assert win.apply_button.text() == f"Apply {pending} changes"


def test_rapid_changes_cost_one_plan_check(big_window: MainWindow, qtbot, monkeypatch) -> None:
    win = big_window
    plans = _count_plans(monkeypatch)
    names = ["Gag Reel.mkv", "Trailer.mkv"]
    kinds = ["trailer", "featurette", "scene", "short", "interview"]
    items = [win.model.node_item(win.proxy.mapToSource(_index(win, n))) for n in names]
    started = time.perf_counter()
    for n, kind in enumerate(kinds):  # five clicks, no pause: none is refused
        win.model.set_content_type(items[n % 2], kind)
        QApplication.processEvents()
    assert time.perf_counter() - started < 1
    assert not win.is_busy and win.apply_button.text() == "Checking…"
    qtbot.waitUntil(lambda: win.apply_button.text() != "Checking…", timeout=60000)
    assert len(plans) == 1
    assert items[0].content_override == "interview" and items[1].content_override == "short"
    assert items[0].final_name == "Gag Reel-interview.mkv" and items[1].final_name == "Trailer-short.mkv"
    assert not win.session.pending_check


def test_a_new_change_abandons_the_running_plan_check(big_window: MainWindow, qtbot, monkeypatch) -> None:
    win = big_window
    win.PLAN_DEBOUNCE_MS = 10
    gate = threading.Event()
    started = threading.Event()
    real = session_module.build_group_plans  # the disk-probing pass of Session.refresh_plan (Lot 2)
    seen: list[bool] = []

    def slow(*args, cancel=None, **kwargs):
        if cancel is not None and not started.is_set():
            started.set()
            gate.wait(5)
            seen.append(cancel())  # obsolete by now: the next change was announced
        return real(*args, cancel=cancel, **kwargs)

    monkeypatch.setattr(session_module, "build_group_plans", slow)
    reel = win.model.node_item(win.proxy.mapToSource(_index(win, "Gag Reel.mkv")))
    win.model.set_content_type(reel, "trailer")
    qtbot.waitUntil(started.is_set, timeout=10000)  # the first check runs (blocked in the worker)
    win.model.set_content_type(reel, "scene")  # a new change must not wait for it
    gate.set()
    qtbot.waitUntil(lambda: win.apply_button.text() != "Checking…", timeout=60000)
    assert seen == [True]
    assert reel.final_name == "Gag Reel-scene.mkv"


def test_type_change_is_never_refused_during_a_light_edit(big_window: MainWindow, qtbot) -> None:
    win = big_window
    col = win.model.column_of(COL_CONTENT)
    delegate = win.tree.itemDelegateForColumn(col)
    reel = _index(win, "Gag Reel.mkv", col)
    win._begin_edit_task("Resetting names…")  # a short task: types are still accepted (queued)
    option = QStyleOptionViewItem()
    option.widget = win.tree
    release = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(5, 5), QPointF(5, 5),
                          Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                          Qt.KeyboardModifier.NoModifier)
    assert delegate.editorEvent(release, win.proxy, option, reel)
    qtbot.waitUntil(win.tree.is_editing, timeout=3000)
    assert "Please wait" not in win.statusBar().currentMessage()
    win.tree.closePersistentEditor(reel)
    win.tree.setState(win.tree.State.NoState)
    win._set_busy(False)
    win.model.set_pending(False)


def test_selection_survives_a_structural_edit(big_window: MainWindow, qtbot) -> None:
    win = big_window
    keep = _index(win, f"{MIXED}.mkv")
    win.tree.setCurrentIndex(keep)
    win.tree.selectionModel().select(
        keep, win.tree.selectionModel().SelectionFlag.ClearAndSelect | win.tree.selectionModel().SelectionFlag.Rows)
    victim = win.model.node_item(win.proxy.mapToSource(_index(win, "Trailer.mkv")))
    with wait_worker(qtbot, win.worker.type_applied, timeout=60000):
        win.model.set_content_type(victim, "movie")  # a trailer becomes a movie: the tree is rebuilt
    qtbot.waitUntil(lambda: win.apply_button.text() != "Checking…", timeout=60000)
    qtbot.wait(50)
    selected = win.selected_items()
    assert [i.source.name for i in selected] == [f"{MIXED}.mkv"]


# -- delegate race -----------------------------------------------------------------------------------

def test_popup_closed_after_activated_still_commits(big_window: MainWindow, qtbot) -> None:
    win = big_window
    editor, delegate = _open_editor(win, "Gag Reel.mkv")
    commits: list[QComboBox] = []
    delegate.commitData.connect(lambda e: commits.append(e))
    editor.setCurrentIndex(editor.findData("trailer"))
    editor.popup_closed.emit()  # scheduled first: it used to win the race
    editor.activated.emit(editor.currentIndex())
    qtbot.waitUntil(lambda: bool(commits), timeout=3000)
    qtbot.waitUntil(lambda: win.apply_button.text() != "Checking…", timeout=60000)
    assert commits == [editor]


def test_popup_closed_alone_closes_without_commit(big_window: MainWindow, qtbot) -> None:
    win = big_window
    editor, delegate = _open_editor(win, "Gag Reel.mkv")
    commits: list[int] = []
    closed: list[int] = []
    delegate.commitData.connect(lambda _e: commits.append(1))
    delegate.closeEditor.connect(lambda *_: closed.append(1))
    editor.popup_closed.emit()
    qtbot.waitUntil(lambda: bool(closed), timeout=3000)
    assert not commits and not win.is_busy


# -- planner -----------------------------------------------------------------------------------------

def _synthetic_items(n: int) -> list[MediaItem]:
    items: list[MediaItem] = []
    base = Path("/nonexistent-cleanname/lib")
    for i in range(n // 2):
        video = MediaItem(source=base / f"f{i}" / f"v{i}.mkv", target_path=base / f"f{i}" / f"V {i}.mkv",
                          proposed_name=f"V {i}.mkv", scope_root=base)
        sub = MediaItem(source=base / f"f{i}" / f"v{i}.srt", target_path=base / f"f{i}" / f"V {i}.srt",
                        proposed_name=f"V {i}.srt", parent_id=video.id, scope_root=base)
        from cleanname.core.models import FileRole
        sub.role = FileRole.SUBTITLE
        video.linked_ids = [sub.id]
        items += [video, sub]
    return items


def _eq_calls(n: int, monkeypatch: pytest.MonkeyPatch) -> int:
    items = _synthetic_items(n)
    count = 0
    originals = {cls: cls.__eq__ for cls in (MediaItem, Operation)}

    def counting(cls):
        def eq(self, other):
            nonlocal count
            count += 1
            return originals[cls](self, other)
        return eq

    for cls in originals:
        monkeypatch.setattr(cls, "__eq__", counting(cls))
    try:
        build_plan(items, Mode.PLEX, Settings())
    finally:
        monkeypatch.undo()
    return count


def test_build_plan_equality_checks_are_linear(monkeypatch) -> None:
    small = _eq_calls(1000, monkeypatch)
    large = _eq_calls(4000, monkeypatch)
    assert large / max(small, 1) < 6


def _serialize(plan, root: Path) -> dict:
    def rel(text: str) -> str:
        return text.replace(str(root), "<root>")

    return {
        "mode": plan.mode.value,
        "dirs_to_create": [rel(str(p)) for p in plan.dirs_to_create],
        "cleanup_dirs": [rel(str(p)) for p in plan.cleanup_dirs],
        "ops": [{
            "source": rel(str(o.source)), "target": rel(str(o.target)), "type": o.op_type.value,
            "state": o.state.value, "selected": o.selected, "warnings": o.warnings, "errors": o.errors,
            "conflicts": sorted([c.kind.value, rel(c.message), c.blocking] for c in o.conflicts),
            "dirs": [rel(str(p)) for p in o.dirs_to_create], "depends_on": bool(o.depends_on),
        } for o in plan.operations],
    }


def _scenario_plans(tmp_path: Path) -> dict:
    out: dict = {}
    root = build_plex_tree(tmp_path / "a").parent
    session = Session(Settings())
    session.add_paths([root / "dl"])
    assert session.analyze()
    out["plex_tree"] = _serialize(session.refresh_plan(), root)

    root2 = build_plex_tree(tmp_path / "b").parent
    (root2 / "dl" / "Dune (2021).mkv").write_bytes(b"in the way")  # an existing target
    link_target = root2 / "dl" / "Linked.mkv"
    (root2 / "dl" / "Elsewhere").mkdir()
    link_target.symlink_to(root2 / "dl" / "Elsewhere")
    session = Session(Settings())
    session.add_paths([root2 / "dl"])
    assert session.analyze()
    episodes = [i for i in session.items if i.source.name.startswith("Breaking.Bad.S02E0") and i.source.suffix == ".mkv"]
    session.set_user_name(episodes[0].id, "Same.mkv")
    session.set_user_name(episodes[1].id, "Same.mkv")  # duplicate target
    out["plex_conflicts"] = _serialize(session.refresh_plan(), root2)
    ids = [i.id for i in session.items if i.source.name == "Gag Reel.mkv"]
    session.set_content_types(ids, "trailer")
    out["plex_content_type"] = _serialize(session.refresh_plan(), root2)
    for mode in (Mode.CLEAN, Mode.ORGANIZE):
        root3 = build_plex_tree(tmp_path / f"c{mode.value}").parent
        s = Session(Settings(), mode=mode)
        s.settings.roots.movies = str(root3 / "Movies")
        s.settings.roots.tv = str(root3 / "TV")
        s.add_paths([root3 / "dl"])
        assert s.analyze()
        out[f"mode_{mode.value}"] = _serialize(s.refresh_plan(), root3)
    return out


def test_plans_match_the_pre_optimisation_golden_file(tmp_path: Path) -> None:
    plans = json.loads(json.dumps(_scenario_plans(tmp_path)))
    if os.environ.get("UPDATE_PLANNER_GOLDEN"):
        GOLDEN.write_text(json.dumps(plans, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert plans == golden
    assert any(p["ops"] for p in plans.values())


# -- watchdog ----------------------------------------------------------------------------------------

def test_watchdog_dumps_the_stacks_when_the_ui_thread_sleeps(qapp, tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "cleanname.log"
    dog = UiWatchdog(log_file=log_file, threshold=0.3, heartbeat_ms=50)
    dog.start()
    try:
        QApplication.processEvents()
        time.sleep(0.9)  # a frozen UI thread: the heartbeat timer cannot fire
        deadline = time.monotonic() + 3
        while dog.dumps == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert dog.dumps == 1  # one dump for one freeze
        text = log_file.read_text(encoding="utf-8")
        assert "UI thread blocked" in text and "Current thread" in text or "Thread 0x" in text
        assert "test_watchdog_dumps_the_stacks" in text
        # re-armed by the next heartbeat
        QTimer.singleShot(0, lambda: None)
        end = time.monotonic() + 0.3
        while time.monotonic() < end:
            QApplication.processEvents()
            time.sleep(0.01)
        assert dog.dumps == 1
    finally:
        dog.stop()


# -- source click: no disk access and no quadratic pass on the UI thread -------------------------

def _count_path_calls(monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...]) -> list[int]:
    counter = [0]
    for name in names:
        original = getattr(Path, name)

        def counting(self, *args, _o=original, **kwargs):
            counter[0] += 1
            return _o(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, counting)
    return counter


def _structural_plan(n: int):
    """``n`` media, each moved into a folder to create (the shape that made the banner quadratic)."""
    from cleanname.core.models import MediaType, OperationPlan, OpType

    base = Path("/nonexistent-cleanname/lib")
    ops, created = [], []
    for i in range(n):
        folder = base / f"Movie {i} (2000)"
        source = base / f"m{i}" / f"m{i}.mkv"
        ops.append(Operation(op_type=OpType.MOVE, source=source, target=folder / f"Movie {i} (2000).mkv",
                             media_type=MediaType.MOVIE, item_id=f"id{i}"))
        created.append(folder)
    plan = OperationPlan(Mode.PLEX)
    plan.operations, plan.dirs_to_create = ops, created
    return plan


def _structural_calls(n: int, monkeypatch: pytest.MonkeyPatch) -> tuple[int, int]:
    from cleanname.core.structural import structural_changes

    plan = _structural_plan(n)
    counter = _count_path_calls(monkeypatch, ("is_relative_to",))
    try:
        out = structural_changes(plan)
    finally:
        monkeypatch.undo()
    return counter[0], len(out)


def test_structural_changes_are_linear(monkeypatch) -> None:
    small, n_small = _structural_calls(1000, monkeypatch)
    large, n_large = _structural_calls(4000, monkeypatch)
    assert (n_small, n_large) == (1000, 4000)
    assert large / max(small, 1) < 6


def _register_calls(n: int, monkeypatch: pytest.MonkeyPatch) -> int:
    from cleanname.core.inplace import _Group, _register, _Run
    items = _synthetic_items(n)
    run = _Run(items, Settings(), None)  # type: ignore[arg-type]  # _register never parses
    base = Path("/nonexistent-cleanname/lib")
    groups = [_Group(f"g{i}", base / f"f{i}", False, base, base, [items[2 * i]]) for i in range(n // 2)]
    counter = _count_path_calls(monkeypatch, ("is_relative_to",))
    try:
        for g in groups:
            _register(run, g)
    finally:
        monkeypatch.undo()
    assert all(i.group_id is not None for i in items)
    return counter[0]


def test_register_is_linear(monkeypatch) -> None:
    small = _register_calls(1000, monkeypatch)
    large = _register_calls(4000, monkeypatch)
    assert large / max(small, 1) < 6


def _items_over_shortcuts(shortcuts: list[str], total: int) -> list[MediaItem]:
    from cleanname.core.models import FileRole

    items: list[MediaItem] = []
    per = total // len(shortcuts) // 2
    for origin in shortcuts:
        base = Path(origin)
        for i in range(per):
            video = MediaItem(source=base / f"f{i}" / f"v{i}.mkv", target_path=base / f"f{i}" / f"V {i}.mkv",
                              proposed_name=f"V {i}.mkv", scope_root=base, origin=origin)
            sub = MediaItem(source=base / f"f{i}" / f"v{i}.srt", target_path=base / f"f{i}" / f"V {i}.srt",
                            proposed_name=f"V {i}.srt", parent_id=video.id, scope_root=base, origin=origin)
            sub.role = FileRole.SUBTITLE
            video.linked_ids = [sub.id]
            items += [video, sub]
    return items


def test_source_click_is_instant_and_touches_no_disk_on_the_ui_thread(qtbot, monkeypatch) -> None:
    from cleanname.ui.workers import VolumeMonitor

    monkeypatch.setattr(VolumeMonitor, "synchronous", False)  # real thread: the check leaves the UI thread
    shortcuts = [f"/nonexistent-cleanname/shortcut{n}" for n in range(4)]
    settings = Settings()
    settings.scan.max_items = 100_000
    settings.bookmarks = list(shortcuts)
    win = MainWindow(settings)
    qtbot.addWidget(win)
    win.shortcuts.select_source(("drops", None))  # the window opens on All shortcuts: start from the drops
    win.session.items = _items_over_shortcuts(shortcuts, 5000)
    win.session.refresh_plan()
    win.model.reset()
    win._on_model_changed()
    qtbot.wait(100)  # the first availability answers arrive from the volume thread

    main = threading.current_thread()
    calls: list[str] = []

    def spy(module, name: str):
        original = getattr(module, name)

        def wrapper(*args, **kwargs):
            if threading.current_thread() is main:
                calls.append(f"{name}{args[:1]}")
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, wrapper)

    for name in ("stat", "lstat", "scandir", "listdir"):
        spy(os, name)
    for name in ("exists", "isdir", "isfile", "lexists", "islink", "realpath"):
        spy(os.path, name)

    started = time.perf_counter()
    win._on_source_selected(("shortcut", shortcuts[1]))
    qtbot.waitUntil(lambda: not win._source_task_pending, timeout=2000)
    elapsed = time.perf_counter() - started
    monkeypatch.undo()
    assert calls == []
    assert elapsed < 0.25, f"clicking a shortcut took {elapsed * 1000:.0f} ms"
    assert win.model.counts(win._source)["total"] == 1250


# -- episode name edit: never plans on the UI thread ----------------------------------------------------

EPISODE = "Show.03.S01E02.1080p.WEB-DL-GRP.mkv"


def test_episode_name_edit_is_instant_and_planned_by_the_worker(big_window: MainWindow, qtbot, monkeypatch) -> None:
    win = big_window
    meter = FsMeter(monkeypatch)
    plans: list[str] = []
    real = Session.refresh_plan

    def spy(self, *args, **kwargs):
        plans.append(threading.current_thread().name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Session, "refresh_plan", spy)
    index = _index(win, EPISODE, win.model.column_of("transformed"))
    item = win.model.node_item(win.proxy.mapToSource(index))
    source_index = win.proxy.mapToSource(index)

    meter.active = True
    started = time.perf_counter()
    assert win.model.setData(source_index, "New name.mkv", Qt.ItemDataRole.EditRole)
    seconds = time.perf_counter() - started
    meter.active = False
    assert seconds < 0.150, seconds
    assert meter.main_calls == 0
    assert plans == []  # nothing planned synchronously
    assert win.model.data(source_index, Qt.ItemDataRole.DisplayRole) == "New name.mkv"
    assert item.final_name == "New name.mkv"

    qtbot.waitUntil(lambda: win.apply_button.text() != "Checking…", timeout=60000)
    assert plans and threading.main_thread().name not in plans
    assert win.session.plan is not None
    assert any(op.target.name == "New name.mkv" for op in win.session.plan.operations)


def test_concurrent_refresh_plan_calls_are_serialised(big_window: MainWindow, monkeypatch) -> None:
    session = big_window.session
    real = session_module.build_group_plans
    state = {"active": 0, "max": 0}
    guard = threading.Lock()

    def instrumented(*args, **kwargs):
        with guard:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        try:
            time.sleep(0.05)
            return real(*args, **kwargs)
        finally:
            with guard:
                state["active"] -= 1

    monkeypatch.setattr(session_module, "build_group_plans", instrumented)
    worker = threading.Thread(target=session.refresh_plan)
    worker.start()
    session.refresh_plan()  # "UI thread" call at the same time
    worker.join(60)
    assert state["max"] == 1
