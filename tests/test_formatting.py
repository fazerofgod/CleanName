from __future__ import annotations

from datetime import date

import pytest

from cleanname.core import formatting as f
from cleanname.core.models import SidecarInfo


@pytest.mark.parametrize(("kwargs", "expected"), [
    ({"title": "The Matrix", "year": 1999}, "The Matrix (1999)"),
    ({"title": "Movie"}, "Movie"),
    ({"title": "Blade Runner", "year": 1982, "edition": "Director's Cut"}, "Blade Runner (1982) {edition-Director's Cut}"),
    ({"title": "Film", "year": 2000, "part": "1"}, "Film (2000) - pt1"),
    ({"title": "Film", "year": 2000, "version": "1080p"}, "Film (2000) - 1080p"),
    ({"title": "Film", "year": 2000, "edition": "IMAX", "part": "2", "version": "4K"}, "Film (2000) {edition-IMAX} - pt2 - 4K"),
])
def test_format_movie_stem(kwargs: dict, expected: str) -> None:
    assert f.format_movie_stem(**kwargs) == expected


def test_edition_tag_truncation() -> None:
    tag, cut = f.format_edition_tag("{Short}")
    assert (tag, cut) == ("{edition-Short}", False)
    tag, cut = f.format_edition_tag("x" * 40)
    assert cut and tag == "{edition-" + "x" * 32 + "}"


def test_provider_ids_order() -> None:
    assert f.format_provider_ids({"tmdb": "272", "imdb": "tt0372784"}) == " {imdb-tt0372784} {tmdb-272}"
    assert f.format_provider_ids({}) == ""


@pytest.mark.parametrize(("call", "expected"), [
    (lambda: f.format_movie_folder("Batman Begins", 2005, {"imdb": "tt1"}), "Batman Begins (2005) {imdb-tt1}"),
    (lambda: f.format_show_folder("Breaking Bad", 2008, {"tvdb": "81189"}), "Breaking Bad (2008) {tvdb-81189}"),
    (lambda: f.format_show_folder("Show"), "Show"),
    (lambda: f.format_season_folder(2), "Season 02"), (lambda: f.format_season_folder(0), "Season 00"),
    (lambda: f.format_episode_code(2, [3]), "S02E03"), (lambda: f.format_episode_code(1, [1, 2]), "S01E01-E02"),
    (lambda: f.format_episode_code(1, [100]), "S01E100"),
    (lambda: f.format_episode_stem("Show", 2010, 2, [3], episode_title="Title"), "Show (2010) - S02E03 - Title"),
    (lambda: f.format_episode_stem("Show", None, None, [], air_date=date(2011, 11, 15)), "Show - 2011-11-15"),
    (lambda: f.format_episode_stem("Show", None, None, [1]), "Show - 01"),
    (lambda: f.format_season_pack_stem("Show", 2024, 1), "Show (2024) - Season 01"),
    (lambda: f.format_sidecar_name("stem", SidecarInfo("fr", ["forced"]), "srt"), "stem.fr.forced.srt"),
    (lambda: f.format_sidecar_name("stem", SidecarInfo(), ".srt"), "stem.srt"),
])
def test_format_misc(call, expected: str) -> None:
    assert call() == expected
