"""« Reveal in Finder »: argv, virtual group rows, missing-path fallback."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QProcess

from cleanname.core.config import Settings
from cleanname.core.models import Mode
from cleanname.core.session import Session
from cleanname.ui import finder
from cleanname.ui.finder import resolve_reveal_path, reveal_in_finder


@pytest.fixture
def calls(monkeypatch):
    out = []
    monkeypatch.setattr(QProcess, "startDetached",
                        staticmethod(lambda program, args=(), *a: out.append((program, list(args))) or True))
    return out


def test_argv_is_exact_with_spaces_and_unicode(tmp_path: Path, calls) -> None:
    f = tmp_path / "path with spaces" / "é.mkv"
    f.parent.mkdir()
    f.write_bytes(b"x")
    assert reveal_in_finder(f)
    assert calls == [("open", ["-R", str(f)])]


def test_tuple_result_and_failure_are_handled(tmp_path: Path, monkeypatch, caplog) -> None:
    monkeypatch.setattr(QProcess, "startDetached", staticmethod(lambda *a: (False, 0)))
    with caplog.at_level("WARNING"):
        assert not reveal_in_finder(tmp_path)
    assert "could not start" in caplog.text


def test_missing_path_falls_back_on_nearest_parent(tmp_path: Path, calls) -> None:
    assert resolve_reveal_path(tmp_path / "a" / "b" / "c.mkv") == tmp_path
    assert reveal_in_finder(tmp_path / "a" / "b" / "c.mkv")
    assert calls[0][1] == ["-R", str(tmp_path)]


def test_fallback_candidates_come_first(tmp_path: Path) -> None:
    child = tmp_path / "ep.mkv"
    child.write_bytes(b"x")
    assert resolve_reveal_path(tmp_path / "Show (2000)", [child]) == child


def test_nothing_exists_logs_and_reports(calls, caplog) -> None:
    with caplog.at_level("WARNING"):
        assert not reveal_in_finder("/nonexistent-root-xyz/a/b")
    assert calls == []
    assert "does not exist" in caplog.text


def test_folder_row_reveals_its_real_folder(tmp_path: Path, qapp, calls) -> None:
    dl = tmp_path / "dl"
    (dl / "Alpha.Show.S01").mkdir(parents=True)
    for n in ("Alpha.Show.S01E01.mkv", "Alpha.Show.S01E02.mkv"):
        (dl / "Alpha.Show.S01" / n).write_bytes(b"x")
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([dl])
    session.verify()
    session.refresh_plan()
    group = next(n for n in session.tree() if n.group is not None)
    assert group.item.source == dl / "Alpha.Show.S01" and group.item.source.exists()  # a real folder
    from cleanname.ui.main_window import _descendants
    kids = [n.item.source for n in _descendants(group)]
    assert kids
    assert reveal_in_finder(group.item.source, fallbacks=kids)
    assert calls[-1][1][1] == str(group.item.source)
