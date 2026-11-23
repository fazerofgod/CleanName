from __future__ import annotations

from datetime import date
from pathlib import Path

from cleanname.core.config import LibraryRoots, Settings
from cleanname.core.library import LibraryIndex
from cleanname.core.models import (
    ExtraCategory, ExtraInfo, ExtraScope, FileRole, MediaItem, MediaType, ReleaseInfo,
    SidecarInfo,
)
from cleanname.core.plex import (
    build_episode_target, build_extra_target, build_movie_target, build_sidecar_target,
    merge_context, refine_extra_scope,
)

ROOTS = LibraryRoots(movies="/lib/Movies", tv="/lib/TV Shows")
S = Settings()
EMPTY = LibraryIndex.from_folder_names([], [])


def movie(**kw) -> ReleaseInfo:
    kw.setdefault("title", "The Matrix")
    kw.setdefault("year", 1999)
    return ReleaseInfo(media_type=MediaType.MOVIE, **kw)


def ep(**kw) -> ReleaseInfo:
    kw.setdefault("title", "Breaking Bad")
    return ReleaseInfo(media_type=MediaType.EPISODE, **kw)


def mv(rel: ReleaseInfo, lib: LibraryIndex = EMPTY, **kw):
    return build_movie_target(rel, ".mkv", roots=ROOTS, library=lib, settings=S, **kw)


def tv(rel: ReleaseInfo, lib: LibraryIndex = EMPTY):
    return build_episode_target(rel, ".mkv", roots=ROOTS, library=lib, settings=S)


# ---- movies ----
def test_movie_basic() -> None:
    t = mv(movie())
    assert t.path == Path("/lib/Movies/The Matrix (1999)/The Matrix (1999).mkv")
    assert t.folder_paths == [Path("/lib/Movies/The Matrix (1999)")]
    assert not t.warnings and t.confidence_delta == 0


def test_movie_no_year() -> None:
    t = mv(movie(year=None))
    assert t.path == Path("/lib/Movies/The Matrix/The Matrix.mkv")
    assert t.warnings and t.confidence_delta == -0.1


def test_movie_edition_in_file_only() -> None:
    t = mv(movie(edition="Director's Cut"))
    assert t.folders == ["The Matrix (1999)"]
    assert t.filename == "The Matrix (1999) {edition-Director's Cut}.mkv"
    s = Settings()
    s.clean.keep_edition_tags = False
    t = build_movie_target(movie(edition="Director's Cut"), ".mkv", roots=ROOTS, library=EMPTY,
                           settings=s)
    assert t.filename == "The Matrix (1999).mkv"


def test_movie_ids_in_folder() -> None:
    t = mv(movie(provider_ids={"imdb": "tt0133093"}))
    assert t.folders == ["The Matrix (1999) {imdb-tt0133093}"]
    assert t.filename == "The Matrix (1999).mkv"


def test_movie_part_and_version() -> None:
    assert mv(movie(part="1")).filename == "The Matrix (1999) - pt1.mkv"
    assert mv(movie(), version="1080p").filename == "The Matrix (1999) - 1080p.mkv"
    assert mv(movie(edition="Extended", part="2"), version="4K").filename == (
        "The Matrix (1999) {edition-Extended} - pt2 - 4K.mkv")


def test_movie_reuses_library_folder() -> None:
    lib = LibraryIndex.from_folder_names(["Batman Begins (2005) {imdb-tt0372784}"], [])
    t = mv(movie(title="batman begins", year=2005), lib)
    assert t.folders == ["Batman Begins (2005) {imdb-tt0372784}"]
    assert t.filename == "Batman Begins (2005).mkv"
    assert any(tr.rule == "library-match" for tr in t.traces)
    t = mv(movie(title="Batman Begins", year=None), lib)
    assert t.folders == ["Batman Begins (2005) {imdb-tt0372784}"] and t.confidence_delta == 0


def test_movie_ambiguous() -> None:
    lib = LibraryIndex.from_folder_names(["Dune (1984)", "Dune (2021)"], [])
    t = mv(movie(title="Dune", year=None), lib)
    assert t.needs_review and "Dune (1984)" in t.warnings[0] and "Dune (2021)" in t.warnings[0]
    assert t.folders == ["Dune"]


def test_movie_errors() -> None:
    t = build_movie_target(movie(), ".mkv", roots=LibraryRoots(), library=EMPTY, settings=S)
    assert t.error and t.path is None
    assert mv(movie(title=None)).error


# ---- episodes ----
def test_episode_with_library_year() -> None:
    lib = LibraryIndex.from_folder_names([], ["Breaking Bad (2008)"])
    t = tv(ep(season=2, episodes=[3]), lib)
    assert t.path == Path(
        "/lib/TV Shows/Breaking Bad (2008)/Breaking Bad - Saison 2/Breaking Bad (2008) - S02E03.mkv")
    assert t.folder_paths == [Path("/lib/TV Shows/Breaking Bad (2008)"),
                              Path("/lib/TV Shows/Breaking Bad (2008)/Breaking Bad - Saison 2")]


def test_episode_title_multi_special() -> None:
    t = tv(ep(year=2008, season=2, episodes=[3], episode_title="Bit by a Dead Bee"))
    assert t.filename == "Breaking Bad (2008) - S02E03 - Bit by a Dead Bee.mkv"
    assert tv(ep(year=2008, season=1, episodes=[1, 2])).filename == (
        "Breaking Bad (2008) - S01E01-E02.mkv")
    t = tv(ep(year=2008, season=0, episodes=[5]))
    assert t.folders[1] == "Breaking Bad - Saison 0" and t.filename.endswith("S00E05.mkv")


def test_episode_date_based() -> None:
    t = tv(ep(air_date=date(2011, 11, 15)))
    assert t.folders == ["Breaking Bad"] and t.needs_review
    assert t.filename == "Breaking Bad - 2011-11-15.mkv"
    assert "season unknown, placed at show root" in t.warnings[0]
    t = tv(ep(air_date=date(2011, 11, 15), season=8))
    assert t.folders[1] == "Breaking Bad - Saison 8" and not t.needs_review


def test_episode_errors() -> None:
    t = tv(ep(episodes=[12]))
    assert t.error and "season unknown" in t.error and t.needs_review and t.path is None
    assert tv(ep(season=1)).error == "episode number unknown"
    assert build_episode_target(ep(season=1, episodes=[1]), ".mkv",
                                roots=LibraryRoots(movies="/m"), library=EMPTY, settings=S).error


def test_episode_ambiguous_show() -> None:
    lib = LibraryIndex.from_folder_names([], ["Doctor Who (1963)", "Doctor Who (2005)"])
    t = tv(ep(title="Doctor Who", season=1, episodes=[1]), lib)
    assert t.needs_review and t.folders[0] == "Doctor Who"
    assert "Doctor Who (1963)" in t.warnings[0]


# ---- extras ----
def extra(cat: ExtraCategory, scope: ExtraScope, review: bool = False) -> ExtraInfo:
    return ExtraInfo(cat, scope, 0.9, "test", review)


def ex(stem: str, info: ExtraInfo, ctx: ReleaseInfo, **kw):
    return build_extra_target(ReleaseInfo(title=stem), info, ".mkv", stem, context=ctx,
                              roots=ROOTS, library=EMPTY, settings=S, **kw)


def test_extra_movie_featurette() -> None:
    t = ex("Visual Effects", extra(ExtraCategory.FEATURETTE, ExtraScope.MOVIE), movie())
    assert t.path == Path("/lib/Movies/The Matrix (1999)/Featurettes/Visual Effects.mkv")
    t = ex("The.Matrix.1999.Visual.Effects.1080p-featurette2",
           extra(ExtraCategory.FEATURETTE, ExtraScope.MOVIE), movie())
    assert t.filename == "Visual Effects.mkv"


def test_extra_default_name() -> None:
    t = ex("The Matrix (1999)-trailer", extra(ExtraCategory.TRAILER, ExtraScope.MOVIE), movie())
    assert t.path == Path("/lib/Movies/The Matrix (1999)/Trailers/Trailer.mkv")


def test_extra_season_trailer() -> None:
    # documented Plex form: <season folder>/Trailers/ (no more "Trailers/Season 02 - Trailer")
    ctx = ep(year=2008, season=2)
    t = ex("Trailer", extra(ExtraCategory.TRAILER, ExtraScope.SEASON), ctx)
    assert t.path == Path("/lib/TV Shows/Breaking Bad (2008)/Breaking Bad - Saison 2/Trailers/Trailer.mkv")


def test_extra_season_bts_and_show() -> None:
    ctx = ep(year=2008, season=1)
    t = ex("Making Of", extra(ExtraCategory.BEHINDTHESCENES, ExtraScope.SEASON), ctx)
    assert t.folders == ["Breaking Bad (2008)", "Breaking Bad - Saison 1", "Behind The Scenes"]
    t = ex("Cast", extra(ExtraCategory.INTERVIEW, ExtraScope.SHOW), ctx)
    assert t.folders == ["Breaking Bad (2008)", "Interviews"]


def test_extra_episode_inline() -> None:
    ctx = ep(title="Game of Thrones", year=2011, season=1, episodes=[1])
    t = ex("x", extra(ExtraCategory.DELETED, ExtraScope.EPISODE), ctx,
           episode_stem="Game of Thrones (2011) - S01E01 - Winter is Coming", index=2)
    assert t.path == Path("/lib/TV Shows/Game of Thrones (2011)/Game of Thrones - Saison 1/"
                          "Game of Thrones (2011) - S01E01 - Winter is Coming-deleted2.mkv")
    t = ex("x", extra(ExtraCategory.DELETED, ExtraScope.EPISODE), ctx)
    assert t.filename == "Game of Thrones (2011) - S01E01-deleted.mkv"


def test_extra_errors_and_review() -> None:
    t = ex("x", extra(ExtraCategory.OTHER, ExtraScope.MOVIE), ReleaseInfo())
    assert t.error and t.needs_review
    t = ex("Foo", extra(ExtraCategory.OTHER, ExtraScope.MOVIE, review=True), movie())
    assert t.needs_review and not t.error


# ---- sidecars ----
def side(name: str, role: FileRole, sc: SidecarInfo | None = None) -> MediaItem:
    return MediaItem(source=Path("/dl") / name, role=role, sidecar=sc)


def test_sidecars() -> None:
    v = Path("/lib/Movies/The Matrix (1999)/The Matrix (1999).mkv")
    d = v.parent
    sub = FileRole.SUBTITLE
    assert build_sidecar_target(v, side("x.fr.srt", sub, SidecarInfo("fr"))) == d / "The Matrix (1999).fr.srt"
    assert build_sidecar_target(v, side("x.srt", sub, SidecarInfo("en", ["forced"]))) == d / "The Matrix (1999).en.forced.srt"
    assert build_sidecar_target(v, side("x.srt", sub, SidecarInfo("eng", ["sdh"]))) == d / "The Matrix (1999).eng.sdh.srt"
    assert build_sidecar_target(v, side("x.nfo", FileRole.METADATA)) == d / "The Matrix (1999).nfo"
    assert build_sidecar_target(v, side("x.jpg", FileRole.IMAGE)) == d / "The Matrix (1999).jpg"
    idx = build_sidecar_target(v, side("x.idx", sub, SidecarInfo()))
    sb = build_sidecar_target(v, side("x.sub", sub, SidecarInfo()))
    assert (idx.name, sb.name) == ("The Matrix (1999).idx", "The Matrix (1999).sub")


# ---- merge_context / scope ----
def test_merge_inherits() -> None:
    child = ReleaseInfo(confidence=0.8)
    out = merge_context(child, ep(year=2008, season=2))
    assert (out.title, out.year, out.season) == ("Breaking Bad", 2008, 2)
    assert any("inherited" in w for w in out.warnings) and abs(out.confidence - 0.7) < 1e-9
    assert child.title is None and not child.warnings  # original untouched


def test_merge_no_overwrite_and_season_conflict() -> None:
    child = ReleaseInfo(title="Mine", year=2000, season=1, confidence=0.8)
    out = merge_context(child, ep(year=2008, season=2))
    assert (out.title, out.year, out.season) == ("Mine", 2000, 1)
    assert any("differs" in w for w in out.warnings) and out.confidence == 0.8


def test_refine_scope() -> None:
    e = extra(ExtraCategory.OTHER, ExtraScope.MOVIE)
    pack = ReleaseInfo(media_type=MediaType.SEASON_PACK, season=1)
    assert refine_extra_scope(e, ReleaseInfo(), pack) is ExtraScope.SEASON
    assert refine_extra_scope(e, ReleaseInfo(episodes=[2]), pack) is ExtraScope.EPISODE
    assert refine_extra_scope(e, ReleaseInfo(), ep()) is ExtraScope.SHOW
    assert refine_extra_scope(e, ReleaseInfo(), movie()) is ExtraScope.MOVIE
