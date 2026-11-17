from __future__ import annotations

import os
from pathlib import Path

import pytest

from cleanname.core.config import LibraryRoots
from cleanname.core.library import LibraryIndex, parse_library_folder_name, title_key


def test_parse_folder_names() -> None:
    e = parse_library_folder_name("Title (2001) {tmdb-1} {imdb-tt2}")
    assert (e.title, e.year, e.provider_ids) == ("Title", 2001, {"tmdb": "1", "imdb": "tt2"})
    assert e.folder_name == "Title (2001) {tmdb-1} {imdb-tt2}"
    e = parse_library_folder_name("Title (1999)")
    assert (e.title, e.year, e.provider_ids) == ("Title", 1999, {})
    e = parse_library_folder_name("Just A Title")
    assert (e.title, e.year) == ("Just A Title", None)


def test_title_key() -> None:
    assert title_key("Grey's Anatomy") == "greys anatomy"
    assert title_key("Grey’s Anatomy") == "greys anatomy"
    assert title_key("S.H.I.E.L.D.") == "shield"
    assert title_key("Tom & Jerry") == "tom and jerry"
    assert title_key("  Spider-Man:  Homecoming ") == "spiderman homecoming"
    assert title_key("Café") == title_key("Café")


def _idx(*names: str) -> LibraryIndex:
    return LibraryIndex.from_folder_names(list(names), list(names))


def test_match_exact() -> None:
    m = _idx("Dune (1984)", "Dune (2021)").match_movie("dune", 2021)
    assert m.kind == "exact" and m.entry is not None and m.entry.folder_name == "Dune (2021)"


def test_match_exact_duplicates_ambiguous() -> None:
    m = _idx("Dune (2021)", "Dune (2021) {tmdb-1}").match_movie("Dune", 2021)
    assert m.kind == "ambiguous" and m.entry is None and len(m.candidates) == 2


def test_match_no_year() -> None:
    assert _idx("Dune (1984)").match_show("Dune", None).kind == "unique"
    assert _idx("Dune (1984)", "Dune (2021)").match_show("Dune", None).kind == "ambiguous"


def test_match_year_vs_folder_without_year() -> None:
    m = _idx("Dune").match_movie("Dune", 2021)
    assert m.kind == "unique" and m.entry is not None and m.entry.folder_name == "Dune"


def test_match_none() -> None:
    idx = _idx("Dune (1984)")
    assert idx.match_movie("Dune", 2021).kind == "none"
    assert idx.match_movie("Other", None).kind == "none"


def test_load_ignores_files_and_hidden(tmp_path: Path) -> None:
    movies, tv = tmp_path / "m", tmp_path / "t"
    for d in ("Alien (1979)", ".hidden", "Heat (1995)"):
        (movies / d).mkdir(parents=True)
    (movies / "file.mkv").write_text("x")
    (movies / "Alien (1979)" / "Sub (2000)").mkdir()
    (tv / "Lost (2004)").mkdir(parents=True)
    idx = LibraryIndex.load(LibraryRoots(movies=str(movies), tv=str(tv)))
    assert [e.folder_name for e in idx.movies] == ["Alien (1979)", "Heat (1995)"]
    assert [e.folder_name for e in idx.shows] == ["Lost (2004)"]
    assert idx.load_warnings == []


def test_load_missing_root(tmp_path: Path) -> None:
    idx = LibraryIndex.load(LibraryRoots(movies=str(tmp_path / "nope")))
    assert idx.movies == [] and len(idx.load_warnings) == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="chmod has no effect as root")
def test_load_unreadable_root(tmp_path: Path) -> None:
    root = tmp_path / "locked"
    root.mkdir()
    root.chmod(0)
    try:
        idx = LibraryIndex.load(LibraryRoots(movies=str(root)))
    finally:
        root.chmod(0o755)
    assert idx.movies == [] and len(idx.load_warnings) == 1
