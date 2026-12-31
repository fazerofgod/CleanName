from __future__ import annotations

from datetime import date

import pytest

from cleanname.core.config import Settings
from cleanname.core.models import MediaType, ReleaseInfo
from cleanname.core.parsing import CompositeParser, GuessitParser, RulesParser, get_parser


class _NoneParser:
    name = "none"

    def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo | None:
        return None


@pytest.mark.parametrize(("stem", "title"), [
    ("Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX.HEVC.TrueHD.7.1-GROUP", "Dune Part Two"),
    ("Mission.Impossible.Dead.Reckoning.Part.One.2023.1080p.WEB-DL.DDP5.1.H.264-GROUP", "Mission Impossible Dead Reckoning Part One"),
    ("Guardians.of.the.Galaxy.Vol.2.2017.1080p.BluRay.x264-GROUP", "Guardians of the Galaxy Vol 2"),
    ("Star.Wars.Episode.IV.A.New.Hope.1977.1080p.BluRay.x264-GROUP", "Star Wars Episode IV A New Hope"),
    ("The.Office.US.S01E01.720p.WEB-DL.x264-GROUP", "The Office (US)"),
    ("1917.2019.2160p.UHD.BluRay.x265-GROUP", "1917"),
    ("Blade.Runner.2049.2017.1080p.WEB-DL.DD5.1.H264-GROUP", "Blade Runner 2049"),
])
def test_title_zone_reconciliation(stem: str, title: str) -> None:
    info = GuessitParser().parse(stem)
    assert info is not None and info.title == title
    assert any(t.rule == "title-zone" for t in info.traces)


def test_reconciliation_lowers_confidence() -> None:
    plain = GuessitParser().parse("The.Matrix.1999.1080p.BluRay.x264-GROUP")
    dune = GuessitParser().parse("Dune.Part.Two.2024.1080p.BluRay.x264-GROUP")
    assert plain and dune and dune.confidence == pytest.approx(plain.confidence - 0.05)
    assert dune.part is None


def test_star_wars_is_movie_with_warning() -> None:
    info = GuessitParser().parse("Star.Wars.Episode.IV.A.New.Hope.1977.1080p.BluRay.x264-GROUP")
    assert info and info.media_type is MediaType.MOVIE and info.warnings


def test_movie_fields() -> None:
    info = GuessitParser().parse("Blade.Runner.1982.Directors.Cut.1080p.BluRay.x264-GROUP")
    assert info and info.year == 1982 and info.edition == "Director's Cut"
    assert info.resolution == "1080p" and info.release_group == "GROUP" and info.confidence == 0.9


def test_limited_edition_is_not_an_edition() -> None:
    info = GuessitParser().parse("Some.Movie.2010.LIMITED.1080p.BluRay.x264-GROUP")
    assert info and info.edition is None


def test_movie_without_year() -> None:
    info = GuessitParser().parse("Movie.Without.Year.1080p.WEB-DL.x264-GROUP")
    assert info and info.confidence == 0.7 and any("year" in w for w in info.warnings)


def test_numeric_title_penalty() -> None:
    info = GuessitParser().parse("1917.2019.2160p.UHD.BluRay.x265-GROUP")
    assert info and info.confidence == pytest.approx(0.8) and "numeric title" in info.warnings


def test_episode_and_date_and_multi() -> None:
    ep = GuessitParser().parse("Show.Name.S01E01-E02.1080p.WEB-DL-GROUP")
    assert ep and (ep.season, ep.episodes, ep.media_type) == (1, [1, 2], MediaType.EPISODE)
    dt = GuessitParser().parse("The.Daily.Show.2011.11.15.720p.WEB.h264-GROUP")
    assert dt and dt.air_date == date(2011, 11, 15) and dt.season is None and dt.media_type is MediaType.EPISODE
    et = GuessitParser().parse("Breaking.Bad.S02E03.Bit.by.a.Dead.Bee.720p.BluRay.x264-GROUP")
    assert et and et.episode_title == "Bit by a Dead Bee"


def test_absolute_numbering_has_no_invented_season() -> None:
    info = GuessitParser().parse("[SubsPlease] Frieren - 01 (1080p) [ABCD1234]")
    assert info and info.season is None and info.episodes == [1] and info.confidence == 0.5
    assert any("absolute numbering" in w for w in info.warnings)


def test_season_pack_dir_vs_file() -> None:
    d = GuessitParser().parse("Some.Show.2024.S01.COMPLETE.1080p.WEB-DL-GROUP", is_dir=True)
    assert d and d.media_type is MediaType.SEASON_PACK and d.is_complete and d.season == 1
    f = GuessitParser().parse("Some.Show.2024.S01.COMPLETE.1080p.WEB-DL-GROUP", is_dir=False)
    assert f and f.media_type is MediaType.EPISODE and f.warnings


def test_provider_ids_extracted() -> None:
    info = GuessitParser().parse("Batman Begins (2005) {imdb-tt0372784} {tmdb-272}")
    assert info and info.provider_ids == {"imdb": "tt0372784", "tmdb": "272"} and info.title == "Batman Begins"


def test_guessit_returns_none_without_title() -> None:
    assert GuessitParser().parse("1080p.x264-GROUP") is None


@pytest.mark.parametrize(("stem", "title", "year", "season"), [
    ("The.Matrix.1999.1080p.BluRay.x264-GROUP", "The Matrix", 1999, None),
    ("1917.2019.2160p.UHD.BluRay.x265-GROUP", "1917", 2019, None),
    ("Blade.Runner.2049.2017.1080p.WEB-DL.DD5.1.H264-GROUP", "Blade Runner 2049", 2017, None),
    ("Breaking.Bad.2x03.720p.HDTV.x264-GROUP", "Breaking Bad", None, 2),
    ("Doctor.Who.2005.S01E01.720p.BluRay.x264-GROUP", "Doctor Who", 2005, 1),
    ("Marvels.Agents.of.S.H.I.E.L.D.S01E01.720p.HDTV.x264-GROUP", "Marvels Agents of S.H.I.E.L.D.", None, 1),
    ("Movie.Without.Year.1080p.WEB-DL.x264-GROUP", "Movie Without Year", None, None),
])
def test_rules_parser_fallback(stem: str, title: str, year: int | None, season: int | None) -> None:
    info = RulesParser().parse(stem)
    assert info is not None
    assert (info.title, info.year, info.season) == (title, year, season)
    assert info.parser == "rules" and info.confidence <= 0.5
    assert "parsed by fallback rules" in info.warnings


def test_rules_parser_details() -> None:
    d = RulesParser().parse("The.Daily.Show.2011.11.15.720p.WEB.h264-GROUP")
    assert d and d.air_date == date(2011, 11, 15) and d.title == "The Daily Show"
    e = RulesParser().parse("Show.Name.S01E01E02.1080p.WEB-DL-GROUP")
    assert e and e.episodes == [1, 2] and e.release_group == "GROUP"
    assert RulesParser().parse("1080p.x264-GROUP") is None


def test_composite_uses_fallback_when_primary_fails() -> None:
    info = CompositeParser(_NoneParser(), RulesParser()).parse("The.Matrix.1999.1080p.BluRay.x264-GROUP")
    assert info.title == "The Matrix" and info.parser == "rules"


def test_composite_never_returns_none() -> None:
    info = CompositeParser(_NoneParser(), _NoneParser()).parse("whatever")
    assert info.title is None and info.confidence == 0.0 and info.warnings == ["unrecognized name"]


@pytest.mark.parametrize("name, title", [
    ("Spider-Man.No.Way.Home.2021", "Spider-Man No Way Home"),
    ("Ant-Man.2015.1080p", "Ant-Man"),
    ("Catch-22.1970", "Catch-22"),
    ("Mission.Impossible.-.Fallout.2018.1080p.x264-G", "Mission Impossible - Fallout"),
    ("Batman - The Dark Knight (2008)", "Batman - The Dark Knight"),
    ("Star Wars - The Clone Wars S01E01", "Star Wars - The Clone Wars"),
])
def test_no_word_of_the_title_is_lost(name: str, title: str) -> None:
    info = get_parser().parse(name)
    assert info.title == title and info.confidence >= 0.8


def test_a_doubtful_first_word_needs_review() -> None:
    for name in ("WALL-E.2008", "sparks-inception.2010.1080p"):
        info = get_parser().parse(name)
        assert info.confidence < Settings().review_threshold and "release group" in " ".join(info.warnings)


def test_get_parser_is_singleton() -> None:
    assert get_parser() is get_parser()


@pytest.mark.parametrize("name, season, episodes", [
    ("HE, OUA-OUA S01-06", 1, [6]),
    ("Show.S01-06.720p", 1, [6]),
    ("Show S2-10 Title", 2, [10]),
    ("Show.S01E01-E03", 1, [1, 2, 3]),
    ("Show.S01E01-03", 1, [1, 2, 3]),
])
def test_season_dash_episode(name, season, episodes):
    from cleanname.core.parsing import GuessitParser
    info = GuessitParser().parse(name)
    assert info is not None and (info.season, info.episodes) == (season, episodes)
    assert info.title in ("HE, OUA-OUA", "Show")


def test_season_range_is_not_an_episode():
    from cleanname.core.parsing.base import normalize_season_dash_episode as norm
    assert norm("Show.S01-S03.1080p") == "Show.S01-S03.1080p"
    assert norm("Show S01-06-07") == "Show S01-06-07"
    assert norm("Show.S01-06.720p") == "Show.S01E06.720p"
    assert norm("Show.S01-1080p") == "Show.S01-1080p"
