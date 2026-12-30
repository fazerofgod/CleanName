"""Nothing is checked until the user does it; folder rows are told apart by a line, not by a blue wash."""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import make_tree, wait_idle, wait_worker
from PySide6.QtCore import QModelIndex, Qt

from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.session import Session
from cleanname.ui import style
from cleanname.ui.main_window import MainWindow
from cleanname.ui.widgets import FolderRowRole

CHECK = Qt.ItemDataRole.CheckStateRole
NAMES = ["Dune.2021.1080p/Dune.2021.1080p.mkv", "Dune.2021.1080p/Dune.2021.1080p.en.srt",
         "Heat.1995.1080p/Heat.1995.1080p.mkv"]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    make_tree(tmp_path.resolve() / "dl", NAMES)
    return tmp_path.resolve() / "dl"


def _item(session: Session, name: str):
    return next(i for i in session.items if i.source.name == name)


def test_only_what_is_checked_is_renamed_then_forgotten(tmp_path: Path, root: Path) -> None:
    session = Session(Settings(bookmarks=[str(root)]))
    session.verify()
    session.refresh_plan()
    assert session.accepted_ids() == set() and session.pending_count > 0
    dune, folder = _item(session, "Dune.2021.1080p.mkv"), _item(session, "Dune.2021.1080p")
    session.set_checked([dune], True)
    assert session.is_checked(folder)  # the folder follows its file
    session.verify()  # Refresh keeps what the user checked
    dune = _item(session, "Dune.2021.1080p.mkv")
    accepted = session.accepted_ids()
    assert dune.id in accepted and _item(session, "Heat.1995.1080p.mkv").id not in accepted
    history = HistoryStore()
    session.apply(history, item_filter=lambda i: i.id in accepted)
    assert (root / NAMES[2]).exists() and not (root / NAMES[0]).exists()
    assert not session.is_checked(dune)
    session.undo_last(history)
    assert (root / NAMES[0]).exists() and session.accepted_ids() == set()


def test_a_folder_the_user_unchecked_stays_out(root: Path) -> None:
    session = Session(Settings(bookmarks=[str(root)]))
    session.verify()
    session.refresh_plan()
    dune, folder = _item(session, "Dune.2021.1080p.mkv"), _item(session, "Dune.2021.1080p")
    session.set_checked([dune], True)
    session.set_checked([folder], False)
    assert session.is_checked(dune) and not session.is_checked(folder)
    session.check_all(False)
    session.set_checked([dune], True)
    assert session.is_checked(folder)  # Uncheck All is the default again
    session.check_all(True)
    assert len(session.accepted_ids()) == len([i for i in session.items if session.is_checkable(i)])


def test_window_opens_unchecked_with_thin_lines(qtbot, tmp_path: Path, root: Path) -> None:
    window = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(window)
    window.resize(1200, 700)
    window.show()
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([root])
    wait_idle(qtbot, window)
    tree, proxy = window.tree, window.proxy
    folders: list[QModelIndex] = []

    def walk(parent: QModelIndex) -> None:
        for row in range(proxy.rowCount(parent)):
            index = proxy.index(row, 0, parent)
            assert index.data(CHECK) in (None, Qt.CheckState.Unchecked)
            assert index.data(Qt.ItemDataRole.BackgroundRole) is None
            if index.data(FolderRowRole):
                folders.append(index)
            walk(index)

    walk(QModelIndex())
    assert window.apply_button.text() == "Nothing selected" and not window.apply_button.isEnabled()
    second = next(i for i in folders if i.row() > 0)
    tree.setCurrentIndex(QModelIndex())  # no selection nor keyboard focus frame
    rect = tree.visualRect(second)
    image = tree.viewport().grab().toImage()
    ratio = image.devicePixelRatio()

    def pixel(y: int) -> tuple[int, int, int]:
        return image.pixelColor(int((rect.right() - 6) * ratio), int(y * ratio)).getRgb()[:3]

    background = style.current_theme().window.getRgb()[:3]
    assert pixel(rect.top()) != background  # the line above the second folder
    first = second.siblingAtRow(0)
    assert pixel(tree.visualRect(first).center().y()) == background  # no wash behind a folder
    assert pixel(tree.visualRect(proxy.index(0, 0, first)).top()) == background  # nor a line above its files
    window.act_check_all.trigger()
    assert window.apply_button.isEnabled()
