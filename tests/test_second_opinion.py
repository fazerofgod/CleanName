"""Second-opinion logic (fake secondary parser) and the optional neurelease adapter."""

from __future__ import annotations

import sys
from datetime import date

import pytest

from cleanname.core.config import Settings
from cleanname.core.models import MediaType, ReleaseInfo
from cleanname.core.parsing import CompositeParser, GuessitParser, NeureleaseParser, RulesParser, get_parser

NAME = "Breaking.Bad.S02E03.720p.BluRay.x264-GROUP"
MOVIE = "The.Matrix.1999.1080p.BluRay.x264-GROUP"


class FakeParser:
    """Secondary parser returning a canned reading (or None / raising)."""

    name = "fake"

    def __init__(self, info: ReleaseInfo | None = None, error: bool = False) -> None:
        self.info = info
        self.error = error
        self.calls = 0

    def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo | None:
        self.calls += 1
        if self.error:
            raise RuntimeError("boom")
        return self.info


def _composite(fake: FakeParser, enabled: bool = True) -> CompositeParser:
    return CompositeParser(GuessitParser(), RulesParser(), fake, second_opinion_enabled=enabled)


def _reading(title: str, year: int | None = None, season: int | None = None,
             episodes: list[int] | None = None) -> ReleaseInfo:
    return ReleaseInfo(title=title, year=year, season=season, episodes=episodes or [],
                       media_type=MediaType.EPISODE if episodes else MediaType.MOVIE)


def test_agreement_raises_confidence() -> None:
    base = GuessitParser().parse(MOVIE)
    info = _composite(FakeParser(_reading("The Matrix", 1999))).parse(MOVIE)
    assert base and info.confidence == pytest.approx(base.confidence + 0.05)
    assert not any("second opinion" in w for w in info.warnings)


def test_agreement_is_loose_on_title_punctuation() -> None:
    info = _composite(FakeParser(_reading("the matrix!", 1999))).parse(MOVIE)
    assert not any("second opinion" in w for w in info.warnings)


class _HighConfidence:
    name = "high"

    def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo | None:
        return ReleaseInfo(title="The Matrix", year=1999, confidence=0.97, parser="high")


def test_agreement_confidence_capped() -> None:
    composite = CompositeParser(_HighConfidence(), RulesParser(), FakeParser(_reading("The Matrix", 1999)))
    assert composite.parse(MOVIE).confidence == 0.99


@pytest.mark.parametrize(("other", "expected"), [
    (_reading("The Matrix Reloaded", 1999), "The Matrix Reloaded (1999)"),
    (_reading("The Matrix", 2003), "The Matrix (2003)"),
    (_reading("The Matrix", 1999, 1, [2]), "The Matrix (1999) S01E02"),
])
def test_disagreement_warns_and_caps(other: ReleaseInfo, expected: str) -> None:
    info = _composite(FakeParser(other)).parse(MOVIE)
    assert f"second opinion (fake) reads: {expected}" in info.warnings
    assert info.confidence == 0.59 and info.parser == "guessit" and info.title == "The Matrix"


def test_disagreement_on_season_and_episodes() -> None:
    for other, text in [(_reading("Breaking Bad", None, 3, [3]), "Breaking Bad S03E03"),
                        (_reading("Breaking Bad", None, 2, [4]), "Breaking Bad S02E04")]:
        info = _composite(FakeParser(other)).parse(NAME)
        assert info.warnings[-1] == f"second opinion (fake) reads: {text}" and info.confidence == 0.59


def test_date_reading_summary() -> None:
    other = _reading("The Daily Show With Someone")
    other.air_date = date(2011, 11, 15)
    info = _composite(FakeParser(other)).parse("The.Daily.Show.2011.11.15.720p.WEB.h264-GROUP")
    assert info.warnings[-1] == "second opinion (fake) reads: The Daily Show With Someone 2011-11-15"


def test_disabled_or_failing_or_empty_secondary_changes_nothing() -> None:
    base = GuessitParser().parse(MOVIE)
    assert base
    off = FakeParser(_reading("Other"))
    assert _composite(off, enabled=False).parse(MOVIE).confidence == base.confidence and off.calls == 0
    for fake in (FakeParser(error=True), FakeParser(None), FakeParser(ReleaseInfo(title=None))):
        info = _composite(fake).parse(MOVIE)
        assert info.confidence == base.confidence and info.warnings == base.warnings


def test_second_opinion_skipped_when_primary_fails() -> None:
    class NoneParser:
        name = "none"

        def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo | None:
            return None

    fake = FakeParser(_reading("Other"))
    info = CompositeParser(NoneParser(), RulesParser(), fake).parse(MOVIE)
    assert info.parser == "rules" and fake.calls == 0


def test_setting_default_and_get_parser_flag() -> None:
    assert Settings().parsing.second_opinion is True
    assert get_parser(False).second_opinion_enabled is False
    assert get_parser().second_opinion_enabled is True


# -- optional dependency ---------------------------------------------------------------------


def test_app_works_without_neurelease(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate a missing package: the adapter is unavailable and the pipeline still parses."""
    monkeypatch.setitem(sys.modules, "neurelease", None)  # makes `import neurelease` raise ImportError
    assert NeureleaseParser.is_available() is False
    parser = NeureleaseParser()
    assert parser.parse(MOVIE) is None
    info = CompositeParser(GuessitParser(), RulesParser(), parser).parse(MOVIE)
    assert info.title == "The Matrix" and info.year == 1999
    assert not any("second opinion" in w for w in info.warnings)


def test_make_second_opinion_none_when_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    import cleanname.core.parsing as parsing

    monkeypatch.undo()  # drop the conftest stub to exercise the real factory
    monkeypatch.setitem(sys.modules, "neurelease", None)
    assert parsing._make_second_opinion() is None


@pytest.fixture(scope="module")
def parser() -> NeureleaseParser:
    pytest.importorskip("neurelease")
    return NeureleaseParser()


class TestNeureleaseAdapter:
    def test_available(self, parser: NeureleaseParser) -> None:
        assert NeureleaseParser.is_available() and parser.name == "neurelease"

    def test_movie(self, parser: NeureleaseParser) -> None:
        info = parser.parse("Blade.Runner.1982.Directors.Cut.1080p.BluRay.x264-GROUP")
        assert info and (info.title, info.year, info.media_type) == ("Blade Runner", 1982, MediaType.MOVIE)
        assert info.edition == "Director's Cut" and info.release_group == "GROUP" and info.parser == "neurelease"
        assert 0.5 < info.confidence <= 0.95

    def test_episodes_list_and_pack(self, parser: NeureleaseParser) -> None:
        multi = parser.parse("Show.Name.S01E01-E03.1080p.WEB-DL-GROUP")
        assert multi and (multi.season, multi.episodes, multi.media_type) == (1, [1, 2, 3], MediaType.EPISODE)
        pack = parser.parse("Friends.S05.1080p.BluRay.x264-GRP", is_dir=True)
        assert pack and pack.media_type is MediaType.SEASON_PACK and pack.season == 5

    def test_absolute_and_date(self, parser: NeureleaseParser) -> None:
        anime = parser.parse("[SubsPlease] Frieren - 01 (1080p) [ABCD1234]")
        assert anime and anime.season is None and anime.episodes == [1]
        daily = parser.parse("The.Daily.Show.2011.11.15.720p.WEB.h264-GROUP")
        assert daily and daily.air_date == date(2011, 11, 15) and daily.year is None
        assert daily.media_type is MediaType.EPISODE

    def test_provider_ids_kept(self, parser: NeureleaseParser) -> None:
        info = parser.parse("Batman Begins (2005) {imdb-tt0372784} {tmdb-272}")
        assert info and info.provider_ids == {"imdb": "tt0372784", "tmdb": "272"} and info.title == "Batman Begins"

    def test_nothing_recognised(self, parser: NeureleaseParser) -> None:
        assert parser.parse("") is None

    def test_real_second_opinion_in_composite(self, parser: NeureleaseParser) -> None:
        composite = CompositeParser(GuessitParser(), RulesParser(), parser)
        agree = composite.parse(MOVIE)
        assert agree.confidence == pytest.approx(0.95)
        differ = composite.parse("Kill.Bill.Vol.1.2003.1080p.BluRay.x264-GRP")
        assert differ.confidence == 0.59 and any("second opinion (neurelease)" in w for w in differ.warnings)
