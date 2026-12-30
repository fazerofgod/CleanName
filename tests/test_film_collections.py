"""Pure rules of ``core/film_collections`` and the ``.nfo`` reader."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from cleanname.core.analysis_cache import config_fingerprint
from cleanname.core.config import Settings, load_settings, save_settings
from cleanname.core.film_collections import Film, assign, folder_name
from cleanname.core.film_info import FilmInfo, read_nfo


def cfg(mode: str = "sequels", sort: str = "name", **kw) -> Settings:
    s = Settings()
    s.collections.mode, s.collections.sort = mode, sort
    for k, v in kw.items():
        setattr(s.collections, k, v)
    return s


def folders(titles, settings=None, existing=()):
    films = [Film(str(n), *(t if isinstance(t, tuple) else (t, 2000 + n))) for n, t in enumerate(titles)]
    out = assign(films, existing, settings or cfg())
    return [out[f.key].folder for f in films]


@pytest.mark.parametrize("titles,expected", [
    (["Harry Potter and the Chamber of Secrets", "Harry Potter and the Goblet of Fire"], "Harry Potter Collection"),
    (["Indiana Jones and the Temple of Doom", "Indiana Jones and the Last Crusade"], "Indiana Jones Collection"),
    (["Harry Potter and the Deathly Hallows Part 1", "Harry Potter and the Deathly Hallows Part 2",
      "Harry Potter and the Half-Blood Prince"], "Harry Potter Collection"),
    (["Shrek", "Shrek 2", "Shrek III"], "Shrek Collection"),
    (["Dune", "Dune Part Two"], "Dune Collection"),
    (["Astérix et la surprise de César", "Kill Bill Vol. 1", "Kill Bill Vol. 2"], None),
])
def test_names(titles, expected) -> None:
    got = folders(titles)
    if expected is None:
        assert got == [None, "Kill Bill Collection", "Kill Bill Collection"]
    else:
        assert got == [expected] * len(titles)


@pytest.mark.parametrize("titles", [
    ["Apollo 13", "Apollo 11"], ["Ocean's Eleven", "Ocean's Twelve"], ["Blade Runner 2049"],
    ["The Lord of War", "The Last Samurai"], ["Romeo and Juliet", "Romeo and Michele"], ["Toy Story 3"],
])
def test_names_stay_conservative(titles) -> None:
    assert folders(titles) == [None] * len(titles)


def test_remake_and_homonyms_in_a_saga() -> None:
    films = [Film("a", "Dune", 1984), Film("b", "Dune", 2021), Film("c", "Dune Part Two", 2024)]
    out = assign(films, [], cfg())
    assert [out[k].review for k in "ab"] == ["remake or same title"] * 2
    assert out["c"].folder == "Dune Collection" and out["a"].folder is None
    assert folders([("Dune", 2021), ("Dune", 2021)]) == [None, None]  # versions: one film


def test_priority_override_metadata_names_and_existing() -> None:
    meta = FilmInfo(collection="Indiana Jones Saga")
    one = [Film("a", "Raiders of the Lost Ark", 1981, meta)]
    assert assign(one, [], cfg())["a"].review.startswith("only film of")
    assert assign(one, ["indiana jones collection"], cfg())["a"].folder == "indiana jones collection"
    over = cfg(overrides={"Raiders of the Lost Ark (1981)": "Indiana Jones"})
    assert assign(one, [], over)["a"].folder == "Indiana Jones Collection"
    two = [*one, Film("b", "Indiana Jones and the Temple of Doom", 1984)]
    assert {d.folder for d in assign(two, [], cfg()).values()} == {"Indiana Jones Collection"}
    assert folders(["Alien"], existing=["Alien Collection"]) == ["Alien Collection"]


def test_distributor() -> None:
    def one(*studios, settings=None):
        return assign([Film("a", "X", 2000, FilmInfo(studios=list(studios)))], [],
                      settings or cfg("distributor"))["a"]

    assert one("Walt Disney Pictures", "Pixar Animation Studios").folder == "Pixar Collection"
    assert one("Walt Disney Pictures", "Marvel Studios").folder == "Marvel Studios Collection"
    assert one("Walt Disney Pictures").folder == "Disney Collection"
    assert one("Warner Bros.").folder == "Warner Bros Collection"
    assert one("Tiny House").folder == "Tiny House Collection"
    assert one("Tiny House", "Other House").review and one().review
    mine = cfg("distributor", studios={"Tiny House": "Indies"})
    assert one("Tiny House", "Other House", settings=mine).folder == "Indies Collection"


def test_date_prefix() -> None:
    def info(day):
        return FilmInfo(release_date=day, collection="S")

    films = [Film("a", "A", 1981, info(date(1981, 6, 12))), Film("b", "B", 1981, info(date(1981, 9, 1))),
             Film("c", "C", 1984), Film("d", "D", None, FilmInfo(collection="S"))]
    films[2].info = FilmInfo(collection="S")
    out = assign(films, [], cfg(sort="date"))
    assert [out[k].prefix for k in "abc"] == ["1981-06-12", "1981-09-01", "1984"]
    assert out["d"].folder is None and out["d"].review == "release year unknown"


@pytest.mark.parametrize("name", ["../../x", "/abs", "a" * 600])
def test_folder_name_is_one_safe_component(name) -> None:
    got = folder_name(name, Settings())
    assert got and "/" not in got and not got.startswith(".") and len(got.encode()) <= 255


def test_folder_name_suffixes_and_refusals() -> None:
    for name in ("X", "X Collection", "X - Saga", "X (Collection)", "X - Collection", "X Filmreihe"):
        assert folder_name(name, Settings()) == "X Collection"
    assert folder_name(".", Settings()) is None and folder_name("  ", Settings()) is None


def test_off_mode_and_config(tmp_path: Path) -> None:
    assert folders(["Shrek", "Shrek 2"], cfg("off")) == [None, None]
    assert folders(["Shrek", "Shrek 2"], cfg("nonsense")) == [None, None]
    assert Settings().collections.mode == "sequels"  # grouping is on by default
    base = config_fingerprint(cfg("off"))
    assert config_fingerprint(cfg("off", "date")) == base != config_fingerprint(cfg())
    save_settings(cfg("distributor", "date", overrides={"A": "B"}), tmp_path / "s.json")
    assert load_settings(tmp_path / "s.json").collections == cfg("distributor", "date", overrides={"A": "B"}).collections


def test_read_nfo(tmp_path: Path) -> None:
    path = tmp_path / "a.nfo"
    body = ("<movie><title>Amélie</title><set><name>S</name></set><studio>One</studio>"
            "<studio>Two</studio><premiered>2001-04-25</premiered><year>2001</year></movie>")
    for data in (body.encode("utf-8-sig"), body.encode("latin-1") + b"\nhttps://example.org/x\n",
                 ('<?xml version="1.0" encoding="UTF-8"?>\n' + body).encode("utf-16")):
        path.write_bytes(data)
        info = read_nfo(path)
        assert info and (info.title, info.collection, info.studios, info.year) == (
            "Amélie", "S", ["One", "Two"], 2001) and info.release_date == date(2001, 4, 25)
    path.write_text("<movie><set>Plain</set></movie>")
    assert read_nfo(path).collection == "Plain"
    for bad in ('<!DOCTYPE movie [<!ENTITY a "b">]><movie><set>&a;</set></movie>', "<movie><set>cut",
                "<movie><set>x</set></movie>" + " " * 1_100_000, "just a release note"):
        path.write_text(bad)
        assert read_nfo(path) is None
    path.write_text(body)
    link = tmp_path / "link.nfo"
    link.symlink_to(path)
    assert read_nfo(link) is None and read_nfo(tmp_path / "none.nfo") is None


def test_unsure_online_match_keeps_the_name_rules() -> None:
    from cleanname.core.film_info import FilmInfo

    unsure = FilmInfo(source="tmdb", ambiguous=True)
    settings = Settings()
    settings.collections.mode = "sequels"
    out = assign([Film("a", "Toy Story", 1995, unsure), Film("b", "Toy Story 2", 1999, unsure),
                  Film("c", "Alone", 2001, unsure)], [], settings)
    assert out["a"].folder == out["b"].folder == "Toy Story Collection"
    assert out["a"].review is None
    assert out["c"].folder is None and out["c"].review == "several online matches"


def test_same_start_but_years_far_apart_is_reviewed() -> None:
    settings = cfg()
    out = assign([Film("a", "Snow White and the Seven Dwarfs", 1937),
                  Film("b", "Snow White and the Huntsman", 2012)], [], settings)
    assert all(d.folder is None and "far apart" in d.review for d in out.values())
    out = assign([Film("a", "Indiana Jones and the Last Crusade", 1989),
                  Film("b", "Indiana Jones and the Kingdom of the Crystal Skull", 2008)], [], settings)
    assert {d.folder for d in out.values()} == {"Indiana Jones Collection"}
