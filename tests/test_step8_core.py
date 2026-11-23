"""Step 8 (core): renamable bookmark folders, bookmark follow-up, scan tracking."""

from __future__ import annotations

from pathlib import Path

from cleanname.core.config import Settings, load_settings
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode
from cleanname.core.scanner import scan
from cleanname.core.session import Session

MOVIE = "The.Matrix.1999.1080p.BluRay.x264-GROUP"


def _touch(path: Path, size: int = 10) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def _session(tmp_path: Path, *bookmarks: Path) -> Session:
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks(bookmarks)
    return session


def test_release_bookmark_folder_is_renamed_and_follows_apply_and_undo(tmp_path: Path) -> None:
    folder = tmp_path / "lib" / MOVIE
    _touch(folder / f"{MOVIE}.mkv", 100)
    session = _session(tmp_path, folder)
    result = session.verify()
    assert result.added and not result.missing
    history = HistoryStore(tmp_path / "history")
    session.apply(history)
    renamed = tmp_path / "lib" / "The Matrix (1999)"
    assert renamed.is_dir() and not folder.exists()
    assert session.bookmarks == [str(renamed)]
    assert load_settings(tmp_path / "settings.json").bookmarks == [str(renamed)]
    assert session.undo_last(history) is not None
    assert folder.is_dir() and session.bookmarks == [str(folder)]


def test_bookmark_follows_a_renamed_ancestor(tmp_path: Path) -> None:
    show = tmp_path / "lib" / "Some.Show.2019.COMPLETE.1080p-GRP"
    _touch(show / "Season 1" / "Some.Show.S01E01.1080p-GRP.mkv", 50)
    session = _session(tmp_path, show / "Season 1")
    session.verify(bookmarks=[show])
    session.apply(HistoryStore(tmp_path / "history"))
    assert session.bookmarks == [str(tmp_path / "lib" / "Some Show (2019)" / "Some Show - Saison 1")]


def test_container_is_never_renamed(tmp_path: Path) -> None:
    downloads = tmp_path / "Downloads"
    _touch(downloads / MOVIE / f"{MOVIE}.mkv", 100)
    session = _session(tmp_path, downloads)
    session.verify()
    assert session.settings.bookmarks == [str(downloads)]
    session.apply(HistoryStore(tmp_path / "history"))
    assert downloads.is_dir() and (downloads / "The Matrix (1999)").is_dir()
    assert session.bookmarks == [str(downloads)]
    assert downloads in session.refresh_plan().protected_dirs


def test_missing_bookmark_is_reported(tmp_path: Path) -> None:
    session = _session(tmp_path, tmp_path / "gone")
    result = session.verify()
    assert result.missing == [str(tmp_path / "gone")] and result.added == []


def test_scan_tracking_callbacks(tmp_path: Path) -> None:
    folder = tmp_path / "lib" / MOVIE
    _touch(folder / f"{MOVIE}.mkv", 100)
    _touch(folder / "Subs" / "English.srt", 5)
    seen: list[tuple[str, bool]] = []
    scan([folder], Settings(), Mode.PLEX, on_path=lambda p, d: seen.append((p.name, d)))
    assert (MOVIE, True) in seen and (f"{MOVIE}.mkv", False) in seen and ("Subs", True) in seen

    session = _session(tmp_path, folder)
    paths: list[Path] = []
    items: list[str] = []
    result = session.verify(on_path=lambda p, d: paths.append(p), on_item=lambda i: items.append(i.source.name))
    assert result.files_scanned == 2 and result.folders_scanned == 2
    assert len(paths) == 4 and f"{MOVIE}.mkv" in items
    added: list[Path] = []
    session.add_paths([folder], on_path=lambda p, d: added.append(p))
    assert folder in added
