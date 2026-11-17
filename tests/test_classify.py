from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.classify import classify_item, detect_extra, file_role, is_sample
from cleanname.core.config import Settings
from cleanname.core.models import (
    ExtraCategory, ExtraScope, FileRole, ItemStatus, MediaItem, MediaType, ReleaseInfo,
)
from cleanname.core.parsing import get_parser

S = Settings()


@pytest.mark.parametrize(("name", "is_dir", "role"), [
    ("a.mkv", False, FileRole.VIDEO), ("a.MKV", False, FileRole.VIDEO), ("a.srt", False, FileRole.SUBTITLE),
    ("a.nfo", False, FileRole.METADATA), ("a.JPG", False, FileRole.IMAGE), ("a.txt", False, FileRole.OTHER),
    ("a.mkv", True, FileRole.FOLDER),
])
def test_file_role(name: str, is_dir: bool, role: FileRole) -> None:
    assert file_role(Path(name), is_dir, S) is role


@pytest.mark.parametrize(("path", "expected"), [
    ("Some.Movie.2020.1080p.BluRay.x264-GROUP-sample.mkv", True), ("a/some.movie.sample.mkv", True),
    ("sample.mkv", True), ("Sample/x.mkv", True), ("m/Samples/x.mkv", True),
    ("Sampler.2020.mkv", False), ("The.Matrix.mkv", False),
])
def test_is_sample(path: str, expected: bool) -> None:
    assert is_sample(Path(path)) is expected


def _release(title: str | None = None, season: int | None = None, eps: list[int] | None = None) -> ReleaseInfo:
    return ReleaseInfo(title=title, season=season, episodes=eps or [])


@pytest.mark.parametrize(("path", "release", "cat", "scope", "conf", "review"), [
    ("Theatrical Trailer #1-trailer.mp4", _release("1"), ExtraCategory.TRAILER, ExtraScope.MOVIE, 0.95, False),
    ("Game of Thrones - S01E01 - Winter is Coming-deleted.mkv", _release("Game of Thrones", 1, [1]),
     ExtraCategory.DELETED, ExtraScope.EPISODE, 0.95, False),
    ("Behind The Scenes/Making of.mkv", _release("Making of"), ExtraCategory.BEHINDTHESCENES, ExtraScope.MOVIE, 0.9, False),
    ("Featurettes/Visual Effects.mkv", _release("Visual Effects"), ExtraCategory.FEATURETTE, ExtraScope.MOVIE, 0.9, False),
    ("Extras/Gag Reel.mkv", _release("Gag Reel"), ExtraCategory.OTHER, ExtraScope.MOVIE, 0.8, False),
    ("making of/x.mkv", _release("x"), ExtraCategory.BEHINDTHESCENES, ExtraScope.MOVIE, 0.8, False),
    ("The.Matrix.1999.Trailer.1080p.mkv", _release("The Matrix"), ExtraCategory.TRAILER, ExtraScope.MOVIE, 0.5, True),
    ("Show/Season 1/Bloopers.mkv", _release("Show", 1), ExtraCategory.OTHER, ExtraScope.SEASON, 0.5, True),
])
def test_detect_extra(path, release, cat, scope, conf, review) -> None:
    extra = detect_extra(Path(path), release, S)
    assert extra is not None
    assert (extra.category, extra.scope, extra.confidence, extra.needs_review) == (cat, scope, conf, review)


def test_interview_in_title_is_not_extra() -> None:
    p = Path("Interview.with.the.Vampire.1994.1080p.BluRay.x264-GROUP.mkv")
    assert detect_extra(p, _release("Interview with the Vampire"), S) is None


def test_extras_disabled() -> None:
    s = Settings()
    s.extras.enabled = False
    assert detect_extra(Path("a-trailer.mkv"), None, s) is None


def test_classify_movie_ready() -> None:
    item = MediaItem(source=Path("/d/The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv"))
    classify_item(item, S, get_parser())
    assert item.role is FileRole.VIDEO and item.media_type is MediaType.MOVIE
    assert item.status is ItemStatus.READY and item.release and item.release.title == "The Matrix"


def test_classify_absolute_numbering_review() -> None:
    item = MediaItem(source=Path("/d/[SubsPlease] Frieren - 01 (1080p) [ABCD1234].mkv"))
    classify_item(item, S)
    assert item.media_type is MediaType.EPISODE and item.status is ItemStatus.REVIEW and item.warnings


@pytest.mark.parametrize("path", [
    "/d/Some.Movie.2020.1080p.BluRay.x264-GROUP-sample.mkv", "/d/Sample/some.movie.2020.sample.mkv",
])
def test_classify_sample(path: str) -> None:
    item = MediaItem(source=Path(path))
    classify_item(item, S)
    assert item.media_type is MediaType.SAMPLE and not item.included and item.status is ItemStatus.EXCLUDED


def test_classify_extra_and_keyword_review() -> None:
    inline = MediaItem(source=Path("/d/Theatrical Trailer #1-trailer.mp4"))
    classify_item(inline, S)
    assert inline.media_type is MediaType.EXTRA and inline.extra and inline.confidence == 0.95
    kw = MediaItem(source=Path("/d/The.Matrix.1999.Trailer.1080p.mkv"))
    classify_item(kw, S)
    assert kw.extra and kw.extra.needs_review and kw.status is ItemStatus.REVIEW


def test_classify_subtitle_folder_and_others() -> None:
    sub = MediaItem(source=Path("/d/Breaking.Bad.S02E03.720p.BluRay.x264-GROUP.en.forced.srt"))
    classify_item(sub, S)
    assert sub.sidecar and (sub.sidecar.lang, sub.sidecar.flags) == ("en", ["forced"])
    assert sub.release and sub.release.title == "Breaking Bad"
    folder = MediaItem(source=Path("/d/Some.Show.2024.S01.COMPLETE.1080p.WEB-DL-GROUP"), is_dir=True)
    classify_item(folder, S)
    assert folder.role is FileRole.FOLDER and folder.media_type is MediaType.SEASON_PACK
    nfo = MediaItem(source=Path("/d/movie.nfo"))
    classify_item(nfo, S)
    assert nfo.release is None and nfo.status is ItemStatus.READY
