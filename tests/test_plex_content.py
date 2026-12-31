"""Step 7: richer Plex content types and detection (versions, personal, specials, scopes, warnings)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core import cleanup_rules as rules
from cleanname.core.associations import ARTWORK_SUFFIX_RE
from cleanname.core.classify import is_disc_structure, is_sample
from cleanname.core.config import Settings
from cleanname.core.formatting import season_dir_number
from cleanname.core.inplace import is_valid_override, split_override
from cleanname.core.models import ExtraScope, ItemStatus, MediaItem
from cleanname.core.session import Session


def analyse(root: Path, tree: dict[str, int], scan: str = "dl") -> tuple[Session, dict[str, MediaItem]]:
    for rel, size in tree.items():
        path = root / rel
        if rel.endswith("/"):
            path.mkdir(parents=True, exist_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
    settings = Settings()
    settings.scan.max_depth = 8
    session = Session(settings)
    session.add_paths([root / scan])
    assert session.analyze()
    session.refresh_plan()
    return session, {i.source.name: i for i in session.items}


def targets(session: Session, root: Path) -> dict[str, str]:
    return {i.source.name: i.target_path.relative_to(root).as_posix()
            for i in session.items if i.target_path is not None and i.target_path != i.source}


# -- 1a. movie versions ------------------------------------------------------------------------

def test_versions_with_distinct_resolutions_all_take_a_suffix(tmp_path: Path) -> None:
    s, _ = analyse(tmp_path, {"dl/Pulp.Fiction.1994.1080p.BluRay.x264-GRP.mkv": 900,
                              "dl/Pulp.Fiction.1994.720p.BluRay.x264-GRP.mp4": 500})
    assert targets(s, tmp_path) == {
        "Pulp.Fiction.1994.1080p.BluRay.x264-GRP.mkv": "dl/Pulp Fiction (1994)/Pulp Fiction (1994) - 1080p.mkv",
        "Pulp.Fiction.1994.720p.BluRay.x264-GRP.mp4": "dl/Pulp Fiction (1994)/Pulp Fiction (1994) - 720p.mp4"}


def test_versions_without_resolution_biggest_keeps_bare_name(tmp_path: Path) -> None:
    s, _ = analyse(tmp_path, {"dl/Pulp.Fiction.1994.mkv": 900, "dl/Pulp Fiction (1994).avi": 100,
                              "dl/Pulp_Fiction_1994.mp4": 50})
    t = targets(s, tmp_path)
    assert t["Pulp.Fiction.1994.mkv"] == "dl/Pulp Fiction (1994)/Pulp Fiction (1994).mkv"
    assert t["Pulp Fiction (1994).avi"] == "dl/Pulp Fiction (1994)/Pulp Fiction (1994) - Version 2.avi"
    assert t["Pulp_Fiction_1994.mp4"] == "dl/Pulp Fiction (1994)/Pulp Fiction (1994) - Version 3.mp4"


def test_version_duplicates_are_not_other_extras(tmp_path: Path) -> None:
    s, by = analyse(tmp_path, {"dl/Dune.2021.2160p.mkv": 900, "dl/Dune.2021.mkv": 100})
    assert all(i.media_type.value == "movie" for i in by.values() if not i.is_dir)
    assert not any("other" in w for i in s.items for w in i.warnings)
    assert all(i.status is not ItemStatus.REVIEW for i in s.items if not i.is_dir)


def test_user_movie_version_in_release_folder(tmp_path: Path) -> None:
    rel = "Heat.1995.1080p.BluRay-GRP"
    s, by = analyse(tmp_path, {f"dl/{rel}/{rel}.mkv": 900, f"dl/{rel}/Heat.cut.mkv": 300,
                               f"dl/{rel}/Trailers/Heat.trailer.mkv": 20})
    other = by["Heat.cut.mkv"]
    assert s.set_content_types([other.id], "movie_version")
    s.refresh_plan()
    t = targets(s, tmp_path)
    # targets are in the CURRENT tree: the release folder itself is renamed by its own operation
    assert t["Heat.cut.mkv"].endswith(f"{rel}/Heat (1995) - Version 2.mkv")
    assert t[f"{rel}.mkv"].endswith(f"{rel}/Heat (1995).mkv")
    assert t[rel] == "dl/Heat (1995)"
    assert any("extras in sub-folders" in w for w in by[f"{rel}.mkv"].warnings)  # warning only, no move
    assert t["Heat.trailer.mkv"].endswith("-trailer.mkv")


# -- 1b. personal ------------------------------------------------------------------------------

def test_personal_keeps_name_without_folder_or_year(tmp_path: Path) -> None:
    s, by = analyse(tmp_path, {"dl/Picnic.in.the.Park.1080p.x264.m4v": 10,
                               "dl/Christmas - s2012e01 - Getting Ready.m4v": 10})
    ids = [by["Picnic.in.the.Park.1080p.x264.m4v"].id, by["Christmas - s2012e01 - Getting Ready.m4v"].id]
    s.set_content_types(ids, "personal")
    s.refresh_plan()
    assert targets(s, tmp_path) == {"Picnic.in.the.Park.1080p.x264.m4v": "dl/Picnic in the Park.m4v"}
    assert by["Christmas - s2012e01 - Getting Ready.m4v"].status is ItemStatus.UNCHANGED
    assert not by["Picnic.in.the.Park.1080p.x264.m4v"].errors


def test_personal_subtitle_follows(tmp_path: Path) -> None:
    s, by = analyse(tmp_path, {"dl/Beach.Day.mp4": 10, "dl/Beach.Day.en.srt": 5})
    s.set_content_types([by["Beach.Day.mp4"].id], "personal")
    assert targets(s, tmp_path) == {"Beach.Day.mp4": "dl/Beach Day.mp4", "Beach.Day.en.srt": "dl/Beach Day.en.srt"}


# -- 1c. specials ------------------------------------------------------------------------------

def test_special_override_moves_to_season_00(tmp_path: Path) -> None:
    show = "Breaking Bad (2008)"
    s, by = analyse(tmp_path, {f"dl/{show}/Season 01/{show} - S01E05.mkv": 10})
    s.set_content_types([by[f"{show} - S01E05.mkv"].id], "special")
    s.refresh_plan()
    assert targets(s, tmp_path)[f"{show} - S01E05.mkv"] == (
        f"dl/{show}/Breaking Bad - Saison 0/{show} - S00E05.mkv")


def test_special_without_episode_number_is_an_error(tmp_path: Path) -> None:
    show = "Breaking Bad (2008)"
    s, by = analyse(tmp_path, {f"dl/{show}/Season 01/{show} - S01E01.mkv": 10,
                               f"dl/{show}/Season 01/Behind the Tape.mkv": 10})
    item = by["Behind the Tape.mkv"]
    s.set_content_types([item.id], "special")
    assert item.status is ItemStatus.ERROR
    assert item.errors == ["special needs an episode number (Plex advises making it a show extra instead)"]


def test_specials_folder_is_season_zero(tmp_path: Path) -> None:
    assert season_dir_number("Specials") == 0
    show = "Lost (2004)"
    s, _ = analyse(tmp_path, {f"dl/{show}/Specials/Lost.S00E01.mkv": 10,
                              f"dl/{show}/Season 01/{show} - S01E01.mkv": 10})
    t = targets(s, tmp_path)
    assert t["Specials"] == f"dl/{show}/Lost - Saison 0"
    assert t["Lost.S00E01.mkv"].endswith("Specials/Lost (2004) - S00E01.mkv")  # the folder op renames it


def test_detected_special_goes_to_season_00(tmp_path: Path) -> None:
    show = "Lost (2004)"
    s, _ = analyse(tmp_path, {f"dl/{show}/Lost.S00E01.Special.mkv": 10,
                              f"dl/{show}/Season 01/{show} - S01E01.mkv": 10})
    assert any("Lost - Saison 0" in v for v in targets(s, tmp_path).values())


# -- 2. extras scope ---------------------------------------------------------------------------

def test_override_parsing_and_compatibility() -> None:
    assert split_override("trailer@season") == ("trailer", ExtraScope.SEASON)
    assert split_override("trailer") == ("trailer", None)
    assert is_valid_override("trailer") and is_valid_override("short@episode")
    assert not is_valid_override("movie@season") and not is_valid_override("trailer@year")


def test_scope_of_a_series_extra_is_choosable(tmp_path: Path) -> None:
    show = "Breaking Bad (2008)"
    s, by = analyse(tmp_path, {f"dl/{show}/Season 02/{show} - S02E01.mkv": 10,
                               f"dl/{show}/Season 02/Official Trailer.mkv": 10})
    trailer = by["Official Trailer.mkv"]
    s.set_content_types([trailer.id], "trailer")  # old form: no scope
    assert trailer.content_override == "trailer"
    s.set_content_types([trailer.id], "@season")
    assert trailer.content_override == "trailer@season"
    assert targets(s, tmp_path)["Official Trailer.mkv"] == f"dl/{show}/Season 02/Trailers/Official Trailer.mkv"
    s.set_content_types([trailer.id], "@show")
    assert targets(s, tmp_path)["Official Trailer.mkv"] == f"dl/{show}/Trailers/Official Trailer.mkv"
    with pytest.raises(ValueError):
        s.set_content_types([trailer.id], "@year")
    with pytest.raises(ValueError):
        s.set_content_types([trailer.id], "movie@season")


# -- 3. several films in one folder ------------------------------------------------------------

def test_pack_folder_with_two_films_is_split(tmp_path: Path) -> None:
    s, _ = analyse(tmp_path, {"dl/Best.Films.Pack/Avatar.2009.1080p.mkv": 10,
                              "dl/Best.Films.Pack/Batman.Begins.2005.1080p.mp4": 10,
                              "dl/Best.Films.Pack/Sample/avatar.sample.mkv": 1})
    t = targets(s, tmp_path)
    assert t["Avatar.2009.1080p.mkv"] == "dl/Best.Films.Pack/Avatar (2009)/Avatar (2009).mkv"
    assert t["Batman.Begins.2005.1080p.mp4"] == "dl/Best.Films.Pack/Batman Begins (2005)/Batman Begins (2005).mp4"
    assert "Best.Films.Pack" not in t  # the common folder is not renamed after one film


def test_two_isolated_films_each_get_their_folder(tmp_path: Path) -> None:
    s, _ = analyse(tmp_path, {"dl/Avatar (2009).mkv": 10, "dl/Batman Begins (2005).mp4": 10})
    assert targets(s, tmp_path) == {
        "Avatar (2009).mkv": "dl/Avatar (2009)/Avatar (2009).mkv",
        "Batman Begins (2005).mp4": "dl/Batman Begins (2005)/Batman Begins (2005).mp4"}


# -- 4. localised seasons ----------------------------------------------------------------------

@pytest.mark.parametrize("name,number", [
    ("Saison 1", 1), ("Staffel 01", 1), ("Temporada 3", 3), ("stagione 2", 2), ("SEIZOEN 10", 10),
    ("Säsong 4", 4), ("Season 02", 2), ("Specials", 0)])
def test_localised_season_names(name: str, number: int) -> None:
    assert season_dir_number(name) == number


def test_localised_season_folder_is_renamed(tmp_path: Path) -> None:
    show = "Dark (2017)"
    s, _ = analyse(tmp_path, {f"dl/{show}/Staffel 1/Dark.S01E01.mkv": 10, f"dl/{show}/Saison 2/Dark.S02E01.mkv": 10})
    t = targets(s, tmp_path)
    assert t["Staffel 1"] == f"dl/{show}/Dark - Saison 1" and t["Saison 2"] == f"dl/{show}/Dark - Saison 2"


# -- 5. episode parts --------------------------------------------------------------------------

def test_episode_parts_do_not_collide(tmp_path: Path) -> None:
    show = "Grey's Anatomy (2005)"
    s, by = analyse(tmp_path, {f"dl/{show}/Season 01/Grey's.Anatomy.S01E01.pt1.avi": 10,
                               f"dl/{show}/Season 01/Grey's.Anatomy.S01E01.pt2.avi": 10})
    t = targets(s, tmp_path)
    assert t["Grey's.Anatomy.S01E01.pt1.avi"].endswith("Grey's Anatomy (2005) - S01E01 - pt1.avi")
    assert t["Grey's.Anatomy.S01E01.pt2.avi"].endswith("Grey's Anatomy (2005) - S01E01 - pt2.avi")


def test_more_than_eight_parts_warn(tmp_path: Path) -> None:
    _, by = analyse(tmp_path, {"dl/Long.Movie.2001.pt9.mkv": 10})
    assert any("at most 8 parts" in w for w in by["Long.Movie.2001.pt9.mkv"].warnings)


@pytest.mark.parametrize("stem", ["Movie.2010.disc2", "Movie.2010.cd2", "Movie.2010.part2", "Movie.2010.dvd2",
                                  "Movie.2010.disk2", "Movie.2010.pt2"])
def test_part_variants(stem: str) -> None:
    from cleanname.core.parsing import get_parser
    assert get_parser(False).parse(stem).part == "2"


# -- 6. Ignored by Plex ------------------------------------------------------------------------

def test_sample_threshold() -> None:
    p = Path("/x/Movie.2010.sample.mkv")
    assert is_sample(p) and is_sample(p, 10 * 1024 * 1024)
    assert not is_sample(p, 400 * 1024 * 1024)
    assert is_sample(Path("/x/Sample/anything.mkv"), 400 * 1024 * 1024)


def test_small_sample_warns_plex_ignores_it(tmp_path: Path) -> None:
    _, by = analyse(tmp_path, {"dl/Movie.2010.1080p/Movie.2010.1080p.mkv": 100, "dl/Movie.2010.1080p/movie.sample.mkv": 5})
    assert any("Ignored by Plex" in w for w in by["movie.sample.mkv"].warnings)
    assert by["movie.sample.mkv"].status is ItemStatus.EXCLUDED


def test_extra_in_plex_ignored_folder_warns(tmp_path: Path) -> None:
    rel = "Movie.2010.1080p"
    _, by = analyse(tmp_path, {f"dl/{rel}/{rel}.mkv": 100, f"dl/{rel}/Bonus/Making.of.mkv": 5})
    assert any(w.startswith("Plex ignores this folder") for w in by["Making.of.mkv"].warnings)


def test_disc_structures_warn(tmp_path: Path) -> None:
    assert is_disc_structure(Path("/x/disc.iso")) and is_disc_structure(Path("/x/VIDEO_TS/VTS_01.VOB"))
    assert is_disc_structure(Path("/x/BDMV/STREAM/0001.m2ts")) and not is_disc_structure(Path("/x/a.mkv"))
    _, by = analyse(tmp_path, {"dl/Movie (2010)/Movie (2010).iso": 10, "dl/Movie (2010)/Movie (2010).mkv": 10})
    assert "Plex does not play disc images/structures" in by["Movie (2010).iso"].warnings


def test_plexignore_warns(tmp_path: Path) -> None:
    _, by = analyse(tmp_path, {"dl/Movie (2010)/Movie (2010).mkv": 10, "dl/Movie (2010)/.plexignore": 1})
    assert ".plexignore present: Plex may skip this folder" in by["Movie (2010).mkv"].warnings


# -- 7. artworks -------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["default", "movie", "show", "art", "square", "squareart", "backgroundsquare",
                                  "theme", "poster-2", "fanart-1", "Season01", "Season01a", "Season01-bannera",
                                  "season-specials-poster", "season-specials-poster-2"])
def test_protected_artwork_names(name: str) -> None:
    from cleanname.core.cleanup import _is_plex_artwork

    class Ctx:
        video_stems: frozenset[str] = frozenset()

    assert _is_plex_artwork(name, "jpg", Ctx())  # type: ignore[arg-type]


def test_smi_is_protected_subtitle() -> None:
    assert "smi" in rules.PROTECTED_SUBTITLE


def test_stem_artwork_follows_the_video(tmp_path: Path) -> None:
    s, _ = analyse(tmp_path, {"dl/Avatar.2009.1080p.mkv": 10, "dl/Avatar.2009.1080p-fanart.jpg": 3,
                              "dl/Avatar.2009.1080p-poster-2.png": 3})
    t = targets(s, tmp_path)
    assert t["Avatar.2009.1080p-fanart.jpg"] == "dl/Avatar (2009)/Avatar (2009)-fanart.jpg"
    assert t["Avatar.2009.1080p-poster-2.png"] == "dl/Avatar (2009)/Avatar (2009)-poster-2.png"
    assert ARTWORK_SUFFIX_RE.match("x-fanart-1.jpg"[:-4])


# -- 8. subtitles ------------------------------------------------------------------------------

def test_subtitle_without_language_warns(tmp_path: Path) -> None:
    _, by = analyse(tmp_path, {"dl/Avatar.2009.mkv": 10, "dl/Avatar.2009.srt": 3, "dl/Avatar.2009.fr.srt": 3})
    assert "subtitle language unknown (Plex shows Unknown)" in by["Avatar.2009.srt"].warnings
    assert not by["Avatar.2009.fr.srt"].warnings


# -- UI helpers (pure) -------------------------------------------------------------------------

def test_content_key_ignores_the_scope_and_labels_cover_new_types() -> None:
    from cleanname.core.models import FileRole
    from cleanname.ui.table_model import CONTENT_LABELS, SCOPE_LABELS, content_key

    item = MediaItem(source=Path("/x/a.mkv"), role=FileRole.VIDEO, content_override="trailer@season")
    assert content_key(item) == "trailer"
    assert {"movie_version", "personal", "special"} <= set(CONTENT_LABELS)
    assert list(SCOPE_LABELS.values()) == ["Scope: Show", "Scope: Season", "Scope: Episode"]


# -- 3b. deliberate grouping: main film + extras (Avengers case) ---------------------------------

AVENGERS = "dl/Avengers.Endgame.2019.VOSTFR/"
AVENGERS_TREE = {AVENGERS + "Avengers.Endgame.encore.2019.mkv": 3400, AVENGERS + "Bêtisier.mkv": 34,
                 AVENGERS + "Documentaires.mkv": 1460, AVENGERS + "Scènes coupées.mkv": 92}


def test_avengers_grouping_is_one_movie_with_three_extras(tmp_path: Path) -> None:
    s, _ = analyse(tmp_path, AVENGERS_TREE)
    final = "dl/Avengers.Endgame.2019.VOSTFR/"  # files are moved before their folder is renamed
    assert targets(s, tmp_path) == {
        "Avengers.Endgame.2019.VOSTFR": "dl/Avengers Endgame (2019)",
        "Avengers.Endgame.encore.2019.mkv": final + "Avengers Endgame (2019).mkv",
        "Bêtisier.mkv": final + "Bêtisier-other.mkv",
        "Scènes coupées.mkv": final + "Scènes coupées-deleted.mkv",
        "Documentaires.mkv": final + "Documentaires-featurette.mkv"}
    rows = s.tree()
    assert len(rows) == 1 and rows[0].group is not None  # the folder row of the release folder
    assert rows[0].item.source.name == "Avengers.Endgame.2019.VOSTFR"
    (main,) = rows[0].children
    assert main.item.source.name == "Avengers.Endgame.encore.2019.mkv"
    assert sorted(c.item.source.name for c in main.children) == [
        "Bêtisier.mkv", "Documentaires.mkv", "Scènes coupées.mkv"]


def test_yearless_small_video_is_an_extra_other_to_review(tmp_path: Path) -> None:
    s, items = analyse(tmp_path, {"dl/Avatar.2009.1080p/Avatar.2009.1080p.mkv": 1000,
                                  "dl/Avatar.2009.1080p/Random clip.mkv": 20})
    assert targets(s, tmp_path)["Random clip.mkv"] == "dl/Avatar.2009.1080p/Random clip-other.mkv"
    assert items["Random clip.mkv"].status is ItemStatus.REVIEW


def test_keyword_inside_the_film_title_is_not_an_extra(tmp_path: Path) -> None:
    s, items = analyse(tmp_path, {"dl/Interview.with.the.Vampire.1994/"
                                  "Interview.with.the.Vampire.1994.mkv": 10})
    assert items["Interview.with.the.Vampire.1994.mkv"].extra is None


@pytest.mark.parametrize("name,category", [
    ("Bêtisier", "other"), ("Betisier", "other"), ("Bloopers", "other"), ("Gag Reel", "other"),
    ("Outtakes", "other"), ("Pannes", "other"), ("Ratés", "other"),
    ("Scènes coupées", "deleted"), ("Scenes coupees", "deleted"), ("Scène coupée", "deleted"),
    ("Deleted", "deleted"), ("Escenas eliminadas", "deleted"), ("Geschnittene Szenen", "deleted"),
    ("Scene tagliate", "deleted"),
    ("Documentaire", "featurette"), ("Documentaires", "featurette"),
    ("Documentary", "featurette"), ("Featurette", "featurette"), ("Reportage", "featurette"),
    ("Making of", "behindthescenes"), ("Making-of", "behindthescenes"),
    ("Coulisses", "behindthescenes"), ("Dans les coulisses", "behindthescenes"),
    ("Tournage", "behindthescenes"), ("Behind the Scenes", "behindthescenes"),
    ("Bande-annonce", "trailer"), ("Bande annonce", "trailer"), ("Bandes-annonces", "trailer"),
    ("Teaser", "trailer"), ("Trailer", "trailer"),
    ("Interview", "interview"), ("Interviews", "interview"), ("Entretien", "interview"),
    ("Entretiens", "interview"), ("Entrevue", "interview"),
    ("Court-métrage", "short"), ("Court metrage", "short"), ("Short", "short"),
    ("Scène", "scene"), ("Scene", "scene")])
def test_multilingual_extra_keywords(tmp_path: Path, name: str, category: str) -> None:
    _, items = analyse(tmp_path, {"dl/Foo.Bar.2001/Foo.Bar.2001.mkv": 1000,
                                  f"dl/Foo.Bar.2001/{name}.mkv": 10})
    extra = items[f"{name}.mkv"].extra
    assert extra is not None and extra.category.value == category


def test_extra_keyword_in_parent_folder_name(tmp_path: Path) -> None:
    _, items = analyse(tmp_path, {"dl/Foo.Bar.2001/Foo.Bar.2001.mkv": 1000,
                                  "dl/Foo.Bar.2001/Bêtisier/clip1.mkv": 10})
    extra = items["clip1.mkv"].extra
    assert extra is not None and extra.category.value == "other"


def test_films_of_another_year_are_not_bonuses(tmp_path: Path) -> None:
    s, _ = analyse(tmp_path, {
        "dl/300/300 (2006).mkv": 900, "dl/300/300 - La Naissance d'un Empire (2014).mkv": 100,
        "dl/Accident Man/Accident Man (2018).avi": 900, "dl/Accident Man/Accident Man Hitmans Holiday (2022).mkv": 100,
        "dl/Heat (1995)/Heat (1995).mkv": 900, "dl/Heat (1995)/Heat 2 (2027).mkv": 950,
        "dl/Heat (1995)/Interview.mkv": 10})
    s.settings.collections.mode = "off"
    assert s.analyze()
    s.refresh_plan()
    t = targets(s, tmp_path)
    empire, holiday = "300 - La Naissance d'un Empire (2014)", "Accident Man Hitmans Holiday (2022)"
    assert t[f"{empire}.mkv"] == f"dl/300/{empire}/{empire}.mkv"
    assert t[f"{holiday}.mkv"] == f"dl/Accident Man/{holiday}/{holiday}.mkv"
    assert t["Heat 2 (2027).mkv"] == "dl/Heat 2 (2027)/Heat 2 (2027).mkv"
    assert t["Interview.mkv"].startswith("dl/Heat (1995)/Interview") and "Heat (1995).mkv" not in t


@pytest.mark.parametrize("plain, second", [(900, 100), (100, 900)])
def test_a_written_version_label_is_kept(tmp_path: Path, plain: int, second: int) -> None:
    s, _ = analyse(tmp_path, {"dl/Heat (1995)/Heat (1995).mkv": plain,
                              "dl/Heat (1995)/Heat (1995) - version 2.mkv": second,
                              "dl/Heat (1995)/Heat.1995.mp4": 50})
    assert targets(s, tmp_path) == {"Heat.1995.mp4": "dl/Heat (1995)/Heat (1995) - Version 3.mp4"}
