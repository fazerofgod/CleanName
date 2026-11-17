from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest

from cleanname.core.classify import classify_item
from cleanname.core.cleaner import clean_item, clean_name
from cleanname.core.config import Settings
from cleanname.core.models import ItemStatus, MediaItem, MediaType
from cleanname.core.parsing import CompositeParser, RulesParser

FILES = [
    ("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", "The Matrix (1999).mkv"),
    ("Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX.HEVC.TrueHD.7.1-GROUP.mkv", "Dune Part Two (2024).mkv"),
    ("2001.A.Space.Odyssey.1968.1080p.BluRay.x264-GROUP.mkv", "2001 A Space Odyssey (1968).mkv"),
    ("1917.2019.2160p.UHD.BluRay.x265-GROUP.mkv", "1917 (2019).mkv"),
    ("Blade.Runner.2049.2017.1080p.WEB-DL.DD5.1.H264-GROUP.mkv", "Blade Runner 2049 (2017).mkv"),
    ("Blade.Runner.1982.Directors.Cut.1080p.BluRay.x264-GROUP.mkv", "Blade Runner (1982) {edition-Director's Cut}.mkv"),
    ("Avatar.2009.Extended.1080p.BluRay.x264-GROUP.mkv", "Avatar (2009) {edition-Extended Edition}.mkv"),
    ("Le.Fabuleux.Destin.d'Amélie.Poulain.2001.MULTi.1080p.BluRay.x264-GROUP.mkv",
     "Le Fabuleux Destin d'Amélie Poulain (2001).mkv"),
    ("the.dark.knight.2008.720p.bluray.x264-group.mkv", "The Dark Knight (2008).mkv"),
    ("INCEPTION.2010.1080p.BLURAY.X264-GROUP.mkv", "Inception (2010).mkv"),
    ("Interview.with.the.Vampire.1994.1080p.BluRay.x264-GROUP.mkv", "Interview with the Vampire (1994).mkv"),
    ("Mission.Impossible.Dead.Reckoning.Part.One.2023.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv",
     "Mission Impossible Dead Reckoning Part One (2023).mkv"),
    ("Star.Wars.Episode.IV.A.New.Hope.1977.1080p.BluRay.x264-GROUP.mkv", "Star Wars Episode IV A New Hope (1977).mkv"),
    ("Spider-Man.No.Way.Home.2021.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv", "Spider-Man No Way Home (2021).mkv"),
    ("Guardians.of.the.Galaxy.Vol.2.2017.1080p.BluRay.x264-GROUP.mkv", "Guardians of the Galaxy Vol 2 (2017).mkv"),
    ("The.Dark.Knight.2008.CD1.avi", "The Dark Knight (2008) - pt1.avi"),
    ("Movie.Without.Year.1080p.WEB-DL.x264-GROUP.mkv", "Movie Without Year.mkv"),
    ("The.Matrix.1999.1080p.BluRay.x264-GROUP.MKV", "The Matrix (1999).MKV"),
    ("Breaking.Bad.S02E03.720p.BluRay.x264-GROUP.mkv", "Breaking Bad - S02E03.mkv"),
    ("breaking.bad.s02e03.720p.bluray.x264-group.mkv", "Breaking Bad - S02E03.mkv"),
    ("Breaking.Bad.2x03.720p.HDTV.x264-GROUP.mkv", "Breaking Bad - S02E03.mkv"),
    ("House.of.the.Dragon.S01E01.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv", "House of the Dragon - S01E01.mkv"),
    ("Breaking.Bad.S02E03.Bit.by.a.Dead.Bee.720p.BluRay.x264-GROUP.mkv", "Breaking Bad - S02E03 - Bit by a Dead Bee.mkv"),
    ("The.Office.US.S01E01.720p.WEB-DL.x264-GROUP.mkv", "The Office (US) - S01E01.mkv"),
    ("Doctor.Who.2005.S01E01.720p.BluRay.x264-GROUP.mkv", "Doctor Who (2005) - S01E01.mkv"),
    ("Show.Name.S01E01-E02.1080p.WEB-DL-GROUP.mkv", "Show Name - S01E01-E02.mkv"),
    ("Show.Name.S01E01E02.1080p.WEB-DL-GROUP.mkv", "Show Name - S01E01-E02.mkv"),
    ("Show.Name.S00E05.1080p.WEB-DL-GROUP.mkv", "Show Name - S00E05.mkv"),
    ("The.Daily.Show.2011.11.15.720p.WEB.h264-GROUP.mkv", "The Daily Show - 2011-11-15.mkv"),
    ("Marvels.Agents.of.S.H.I.E.L.D.S01E01.720p.HDTV.x264-GROUP.mkv", "Marvels Agents of S.H.I.E.L.D. - S01E01.mkv"),
    ("9-1-1.S01E01.720p.HDTV.x264-GROUP.mkv", "9-1-1 - S01E01.mkv"),
    ("The.4400.S01E01.DVDRip.XviD-GROUP.avi", "The 4400 - S01E01.avi"),
    ("24.S01E01.DVDRip.XviD-GROUP.avi", "24 - S01E01.avi"),
    ("Les.Revenants.S01E01.FRENCH.720p.HDTV.x264-GROUP.mkv", "Les Revenants - S01E01.mkv"),
    ("[SubsPlease] Frieren - 01 (1080p) [ABCD1234].mkv", "Frieren - 01.mkv"),
    ("Film.Title.2023.1080p.BluRay.x265-GROUP.fr.srt", "Film Title (2023).fr.srt"),
    ("Breaking.Bad.S02E03.720p.BluRay.x264-GROUP.en.forced.srt", "Breaking Bad - S02E03.en.forced.srt"),
    ("Movie.Name.2010.1080p.BluRay.x264-GROUP.eng.sdh.srt", "Movie Name (2010).eng.sdh.srt"),
    ("Movie.Name.2010.1080p.BluRay.x264-GROUP.pt-BR.srt", "Movie Name (2010).pt-BR.srt"),
    ("Movie.Name.2010.1080p.BluRay.x264-GROUP.srt", "Movie Name (2010).srt"),
]


@pytest.mark.parametrize(("name", "expected"), FILES)
def test_clean_name_files(name: str, expected: str) -> None:
    result = clean_name(name)
    assert result.new_name == expected
    assert result.changed


@pytest.mark.parametrize(("name", "expected"), [
    ("Some.Show.2024.S01.COMPLETE.1080p.WEB-DL-GROUP", "Some Show (2024) - Season 01"),
    ("Breaking.Bad.Season.2.Complete.720p.BluRay.x264-GROUP", "Breaking Bad - Season 02"),
    ("The.Matrix.1999.1080p.BluRay.x264-GROUP", "The Matrix (1999)"),
])
def test_clean_name_folders(name: str, expected: str) -> None:
    assert clean_name(name, is_dir=True).new_name == expected


@pytest.mark.parametrize("name", [
    "The Matrix (1999).mkv", "Breaking Bad - S02E03.mkv", "Batman Begins (2005) {imdb-tt0372784}.mkv",
    "README.txt", "movie.nfo", "1080p.x264-GROUP.mkv",
])
def test_unchanged(name: str) -> None:
    result = clean_name(name)
    assert result.new_name == name and not result.changed


def test_provider_id_kept_in_release() -> None:
    result = clean_name("Batman Begins (2005) {imdb-tt0372784}.mkv")
    assert result.release and result.release.provider_ids == {"imdb": "tt0372784"}


def test_nothing_recognised_warns_and_keeps_name() -> None:
    result = clean_name("1080p.x264-GROUP.mkv")
    assert result.warnings and result.new_name


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_accents_output_nfc(form: str) -> None:
    name = unicodedata.normalize(form, "Amélie.2001.FRENCH.1080p.BluRay.x264-GROUP.mkv")
    result = clean_name(name)
    assert result.new_name == "Amélie (2001).mkv"
    assert unicodedata.is_normalized("NFC", result.new_name)


def test_nfd_unchanged_name_flagged_nfc_equal() -> None:
    nfd = unicodedata.normalize("NFD", "Amélie (2001).mkv")
    result = clean_name(nfd)
    assert result.new_name == "Amélie (2001).mkv" and not result.changed


def test_missing_year_warning() -> None:
    result = clean_name("Movie.Without.Year.1080p.WEB-DL.x264-GROUP.mkv")
    assert any("year" in w for w in result.warnings) and result.confidence == 0.7


def test_traces_list_removed_tokens() -> None:
    result = clean_name("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv")
    details = " ".join(t.detail for t in result.traces)
    assert "removed technical tokens: 1080p, BluRay, x264, GROUP" in details


def test_star_wars_is_movie() -> None:
    result = clean_name("Star.Wars.Episode.IV.A.New.Hope.1977.1080p.BluRay.x264-GROUP.mkv")
    assert result.release and result.release.media_type is MediaType.MOVIE


def test_frieren_absolute_numbering() -> None:
    result = clean_name("[SubsPlease] Frieren - 01 (1080p) [ABCD1234].mkv")
    assert result.release and result.release.season is None
    assert any("absolute numbering" in w for w in result.warnings)
    item = MediaItem(source=Path("/d/[SubsPlease] Frieren - 01 (1080p) [ABCD1234].mkv"))
    classify_item(item, Settings())
    assert item.status is ItemStatus.REVIEW


def test_settings_quality_and_edition() -> None:
    s = Settings()
    s.clean.keep_quality_suffix = True
    assert clean_name("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", settings=s).new_name == "The Matrix (1999) - 1080p.mkv"
    s2 = Settings()
    s2.clean.keep_edition_tags = False
    assert clean_name("Avatar.2009.Extended.1080p.BluRay.x264-GROUP.mkv", settings=s2).new_name == "Avatar (2009).mkv"


def test_title_case_preserve() -> None:
    s = Settings()
    s.clean.title_case = "preserve"
    assert clean_name("the.dark.knight.2008.720p.bluray.x264-group.mkv", settings=s).new_name == "the dark knight (2008).mkv"


def test_clean_unknown_files() -> None:
    s = Settings()
    s.clean.clean_unknown_files = True
    assert clean_name("some_notes.file.txt", settings=s).new_name == "some notes file.txt"


def test_long_name_truncated() -> None:
    result = clean_name("A" * 300 + ".2020.1080p.BluRay.x264-GROUP.mkv")
    assert len(result.new_name.encode()) <= 255 and result.new_name.endswith(".mkv")
    assert any("truncated" in w for w in result.warnings)


def test_colon_in_title_sanitised() -> None:
    result = clean_name("Star Trek: Voyager (1995).mkv")
    assert ":" not in result.new_name


def test_fallback_parser_through_clean_name() -> None:
    class Failing:
        name = "failing"

        def parse(self, stem: str, *, is_dir: bool = False):
            return None

    parser = CompositeParser(Failing(), RulesParser())
    result = clean_name("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", parser=parser)
    assert result.new_name == "The Matrix (1999).mkv" and result.confidence <= 0.5


def test_clean_item_uses_classification_and_skips_extras() -> None:
    s = Settings()
    item = MediaItem(source=Path("/d/Breaking.Bad.S02E03.720p.BluRay.x264-GROUP.en.forced.srt"))
    classify_item(item, s)
    assert clean_item(item, s).new_name == "Breaking Bad - S02E03.en.forced.srt"
    extra = MediaItem(source=Path("/d/The.Matrix.1999.Trailer.1080p.mkv"))
    classify_item(extra, s)
    res = clean_item(extra, s)
    assert res.new_name == "The.Matrix.1999.Trailer.1080p.mkv" and not res.changed
