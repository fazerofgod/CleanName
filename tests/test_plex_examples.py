"""Stability: every example documented by Plex, already in a compliant tree, stays UNCHANGED.

Idempotence = the plan holds no operation. Names CleanName normalises on purpose (lower-case
``s01e01`` to ``S01E01``...) are listed apart in ``NORMALISED``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.config import Settings
from cleanname.core.models import ItemStatus
from cleanname.core.session import Session

#: relative paths copied from support.plex.tv (one tree each, analysed in place)
STABLE: dict[str, list[str]] = {
    "movie": ["Movies/Avatar (2009)/Avatar (2009).mkv"],
    "movie_id": ["Movies/Batman Begins (2005) {imdb-tt0372784}/Batman Begins (2005).mkv"],
    "edition": ["Movies/Blade Runner (1982)/Blade Runner (1982) {edition-Director's Cut}.mp4"],
    "parts": ["Movies/The Dark Knight (2008)/The Dark Knight (2008) - pt1.mp4",
              "Movies/The Dark Knight (2008)/The Dark Knight (2008) - pt2.mp4"],
    "versions": ["Movies/Pulp Fiction (1994)/Pulp Fiction (1994) - 1080p.mkv",
                 "Movies/Pulp Fiction (1994)/Pulp Fiction (1994) - SD.m4v"],
    "multi_episode": ["TV Shows/Grey's Anatomy (2005)/Season 02/Grey's Anatomy (2005) - S02E01-E03.avi"],
    "episode_parts": ["TV Shows/Grey's Anatomy (2005)/Season 01/Grey's Anatomy (2005) - S01E01 - pt1.avi",
                      "TV Shows/Grey's Anatomy (2005)/Season 01/Grey's Anatomy (2005) - S01E01 - pt2.avi"],
    "specials": ["TV Shows/Grey's Anatomy (2005)/Season 00/Grey's Anatomy (2005) - S00E01.avi",
                 "TV Shows/Grey's Anatomy (2005)/Season 01/Grey's Anatomy (2005) - S01E01.avi"],
    "date_episode": ["TV Shows/The Colbert Report (2005)/Season 08/"
                     "The Colbert Report (2005) - 2011-11-15 - Elijah Wood.avi"],
    "inline_extra": [
        "TV Shows/Game of Thrones (2011)/Season 01/Game of Thrones (2011) - S01E01 - Winter is Coming.mkv",
        "TV Shows/Game of Thrones (2011)/Season 01/"
        "Game of Thrones (2011) - S01E01 - Winter is Coming-deleted.mkv"],
    "movie_inline_trailer": ["Movies/Avatar (2009)/Avatar (2009).mkv",
                             "Movies/Avatar (2009)/Theatrical Trailer #1-trailer.mp4"],
    "subtitle": ["Movies/Avatar (2009)/Avatar (2009).mkv", "Movies/Avatar (2009)/Avatar (2009).en.forced.ass"],
    "season_extra": [
        "TV Shows/Show (2010)/Season 01/Show (2010) - S01E01.mkv",
        "TV Shows/Show (2010)/Season 01/Behind The Scenes/A look at season 1.mkv"],
    "season_trailer": [
        "TV Shows/Show (2010)/Season 01/Show (2010) - S01E01.mkv",
        "TV Shows/Show (2010)/Season 01/Trailers/Season Trailer.mkv"],
}

#: documented example whose lower-case form CleanName rewrites on purpose (S/E upper case)
NORMALISED: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # CleanName always puts a movie extra next to the movie with its Plex suffix (inline form)
    "movie_extras_folder": (
        "Movies/Avatar (2009)/Trailers/Theatrical Trailer #1.mp4",
        "Movies/Avatar (2009)/Theatrical Trailer #1-trailer.mp4",
        ("Movies/Avatar (2009)/Avatar (2009).mkv",)),
    "lowercase_sxxeyy": (
        "TV Shows/Grey's Anatomy (2005)/Season 02/Grey's Anatomy (2005) - s02e01-e03.avi",
        "TV Shows/Grey's Anatomy (2005)/Season 02/Grey's Anatomy (2005) - S02E01-E03.avi", ()),
    "lowercase_special": (
        "TV Shows/Grey's Anatomy (2005)/Season 00/Grey's Anatomy (2005) - s00e01.avi",
        "TV Shows/Grey's Anatomy (2005)/Season 00/Grey's Anatomy (2005) - S00E01.avi", ()),
}


def _build(root: Path, rels: list[str]) -> None:
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * (len(rel) + 10))


def _plan(root: Path):
    """Analyse the library folder (``Movies`` or ``TV Shows``) like a shortcut: deep enough scan."""
    settings = Settings()
    settings.naming.season_folder = "Season {season:00}"  # the form printed in the Plex docs
    settings.scan.max_depth = 8
    session = Session(settings)
    session.add_paths([root])
    assert session.analyze()
    return session, session.refresh_plan()


@pytest.mark.parametrize("name", sorted(STABLE))
def test_documented_plex_examples_are_unchanged(tmp_path: Path, name: str) -> None:
    _build(tmp_path, STABLE[name])
    session, plan = _plan(tmp_path / STABLE[name][0].split("/")[0])
    videos = [i for i in session.items if not i.is_dir and i.role.value == "video"]
    assert len(videos) == sum(r.endswith((".mkv", ".mp4", ".avi", ".m4v")) for r in STABLE[name])
    assert plan.operations == [], [(o.source.name, o.target.name) for o in plan.operations]
    assert all(i.status in (ItemStatus.UNCHANGED, ItemStatus.EXCLUDED) for i in session.items)


@pytest.mark.parametrize("name", sorted(NORMALISED))
def test_deliberate_normalisations_are_documented(tmp_path: Path, name: str) -> None:
    before, after, companions = NORMALISED[name]
    _build(tmp_path, [before, *companions])
    root = tmp_path
    _session, plan = _plan(tmp_path / before.split("/")[0])
    assert [(o.source.relative_to(root).as_posix(), o.target.relative_to(root).as_posix())
            for o in plan.operations] == [(before, after)]


def test_default_season_folder_replaces_the_documented_form(tmp_path: Path) -> None:
    """With the default format, ``Season 02`` becomes ``Show - Saison 2`` (and is then stable)."""
    rel = "TV Shows/Grey's Anatomy (2005)/Season 02/Grey's Anatomy (2005) - S02E01-E03.avi"
    _build(tmp_path, [rel])
    session = Session(Settings())
    session.settings.scan.max_depth = 8
    session.add_paths([tmp_path / "TV Shows"])
    assert session.analyze()
    plan = session.refresh_plan()
    assert [o.target.relative_to(tmp_path).as_posix() for o in plan.operations] == [
        "TV Shows/Grey's Anatomy (2005)/Grey's Anatomy - Saison 2"]
