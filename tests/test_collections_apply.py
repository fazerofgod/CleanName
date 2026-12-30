"""Collections on disk: plan writes nothing, apply, second pass is empty, undo restores all."""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import dir_names, file_contents, snapshot_tree

from cleanname.core import session as session_module
from cleanname.core.config import Settings
from cleanname.core.executor import execute
from cleanname.core.history import HistoryStore
from cleanname.core.models import ItemStatus, Mode
from cleanname.core.pipeline import make_plan
from cleanname.core.session import Session


def cfg(mode: str = "sequels", sort: str = "name") -> Settings:
    s = Settings()
    s.collections.mode, s.collections.sort = mode, sort
    return s


def write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text or rel)


def nfo(collection: str = "", studio: str = "", day: str = "") -> str:
    return (f"<movie><set><name>{collection}</name></set><studio>{studio}</studio>"
            f"<premiered>{day}</premiered></movie>")


def run(tmp_path: Path, files: dict[str, str], settings: Settings, expected: set[str],
        mode: Mode = Mode.PLEX) -> list:
    """Full cycle; returns the items of the first analysis. ``expected``: files after apply."""
    root = tmp_path / "root"
    dl = root / "dl"
    write(root, files)
    if mode is Mode.ORGANIZE:
        (root / "lib").mkdir(exist_ok=True)
        settings.roots.movies = str(root / "lib")
    before_dirs, before_files = dir_names(root), file_contents(root)
    tree = snapshot_tree(root)
    result = make_plan([dl], settings, mode)
    assert snapshot_tree(root) == tree
    assert not result.plan.blocking_ops(), [op.conflicts for op in result.plan.blocking_ops()]
    store = HistoryStore()
    batch = None
    if result.plan.selected_ops():
        report = execute(result.plan, settings, history=store)
        assert report.summary()["failed"] == report.summary()["skipped"] == 0
        batch = report.batch_id
    assert set(file_contents(root)) == expected
    again = make_plan([dl if mode is Mode.PLEX else root / "lib"], settings, mode)
    assert [(str(o.source), str(o.target)) for o in again.plan.operations] == []
    if batch:
        execute(store.build_undo_plan(batch, settings), settings, history=store, kind="undo", undo_of=batch)
    assert (dir_names(root), file_contents(root)) == (before_dirs, before_files)
    return result.scan.items


HP = ["Harry Potter and the Chamber of Secrets (2002)", "Harry Potter and the Goblet of Fire (2005)"]


def test_saga_by_names_with_sidecars_and_extras(tmp_path: Path) -> None:
    a, b = HP
    files = {f"dl/{a}/{a}.mkv": "", f"dl/{a}/{a}.fr.srt": "", f"dl/{a}/Trailers/Teaser.mkv": "",
             f"dl/{b}.mkv": ""}
    c = "dl/Harry Potter Collection"
    run(tmp_path, files, cfg(), {f"{c}/{a}/{a}.mkv", f"{c}/{a}/{a}.fr.srt",
                                 f"{c}/{a}/Teaser-trailer.mkv", f"{c}/{b}/{b}.mkv"})


def test_existing_collection_folder_other_case(tmp_path: Path) -> None:
    a, b = HP
    c = "dl/harry potter collection"
    run(tmp_path, {f"{c}/{a}/{a}.mkv": "", f"dl/{b}/{b}.mkv": ""}, cfg(),
        {f"{c}/{a}/{a}.mkv", f"{c}/{b}/{b}.mkv"})


def test_date_sort_and_rename_back(tmp_path: Path) -> None:
    a, b = "Raiders of the Lost Ark (1981)", "Indiana Jones and the Temple of Doom (1984)"
    files = {f"dl/{a}/{a}.mkv": "", f"dl/{a}/{a}.nfo": nfo("Indiana Jones Collection"),
             f"dl/{b}/{b}.mkv": ""}
    c = "dl/Indiana Jones Collection"
    done = {f"{c}/1981 - {a}/{a}.mkv", f"{c}/1981 - {a}/{a}.nfo", f"{c}/1984 - {b}/{b}.mkv"}
    run(tmp_path, files, cfg(sort="date"), done)
    # date -> name renames inside the collection; mode off leaves everything as it is
    other = tmp_path / "other"
    dated = {k.replace("dl/", "dl/", 1): "" for k in done if k.endswith(".mkv")}
    run(other, dated, cfg(sort="name"), {f"{c}/{a}/{a}.mkv", f"{c}/{b}/{b}.mkv"})
    run(tmp_path / "off", dated, cfg("off"), set(dated))


def test_same_year_uses_full_dates(tmp_path: Path) -> None:
    files, done = {}, set()
    for title, day in (("Alpha", "2001-02-03"), ("Beta", "2001-11-30")):
        n = f"{title} (2001)"
        files |= {f"dl/{n}/{n}.mkv": "", f"dl/{n}/movie.nfo": nfo("Greek", day=day)}
        done |= {f"dl/Greek Collection/{day} - {n}/{n}.mkv", f"dl/Greek Collection/{day} - {n}/movie.nfo"}
    run(tmp_path, files, cfg(sort="date"), done)


def test_studios(tmp_path: Path) -> None:
    files, done = {}, set()
    for n, studio, label in (("Up (2009)", "Pixar Animation Studios", "Pixar"),
                             ("Frozen (2013)", "Walt Disney Pictures", "Disney")):
        files |= {f"dl/{n}/{n}.mkv": "", f"dl/{n}/{n}.nfo": nfo(studio=studio)}
        done |= {f"dl/{label} Collection/{n}/{n}{e}" for e in (".mkv", ".nfo")}
    run(tmp_path, files, cfg("distributor"), done)


def test_review_films_do_not_move(tmp_path: Path) -> None:
    lone = "Raiders of the Lost Ark (1981)"
    files = {"dl/Dune (1984)/Dune (1984).mkv": "", "dl/Dune (2021)/Dune (2021).mkv": "",
             f"dl/{lone}/{lone}.mkv": "", f"dl/{lone}/{lone}.nfo": nfo("Indiana Jones"),
             "dl/Evil (2000)/Evil (2000).mkv": "", "dl/Evil (2000)/Evil (2000).nfo": nfo("../../x")}
    items = run(tmp_path, files, cfg(), set(files))
    videos = [i for i in items if i.source.suffix == ".mkv"]
    assert all(i.status is ItemStatus.UNCHANGED and i.warnings for i in videos), [i.warnings for i in videos]


def test_pack_goes_beside_the_pack(tmp_path: Path) -> None:
    pack = "dl/Indiana.Jones.1-2.1080p.BluRay"
    names = ["Indiana Jones and the Temple of Doom", "Indiana Jones and the Last Crusade"]
    files = {f"{pack}/{names[0].replace(' ', '.')}.1984.1080p.mkv": "",
             f"{pack}/{names[1].replace(' ', '.')}.1989.1080p.mkv": ""}
    c = "dl/Indiana Jones Collection"
    run(tmp_path, files, cfg(), {f"{c}/{names[0]} (1984)/{names[0]} (1984).mkv",
                                 f"{c}/{names[1]} (1989)/{names[1]} (1989).mkv"})


def test_without_movie_folders(tmp_path: Path) -> None:
    s = cfg()
    s.naming.movie_folders = False
    run(tmp_path, {"dl/Shrek (2001).mkv": "", "dl/Shrek 2 (2004).mkv": ""}, s,
        {"dl/Shrek Collection/Shrek (2001).mkv", "dl/Shrek Collection/Shrek 2 (2004).mkv"})


@pytest.mark.parametrize("sort", ["name", "date"])
def test_organize(tmp_path: Path, sort: str) -> None:
    a, b = HP
    files = {f"dl/{a}.mkv": "", f"dl/{a}.fr.srt": "", f"dl/{a}-trailer.mkv": "", f"dl/{b}.mkv": ""}
    c = "lib/Harry Potter Collection"
    pa, pb = ("2002 - ", "2005 - ") if sort == "date" else ("", "")
    result = {f"{c}/{pa}{a}/{a}.mkv", f"{c}/{pa}{a}/{a}.fr.srt",
              # a lone file gets no folder of its own in organize, unless its date prefix needs one
              f"{c}/{pb}{b}/{b}.mkv" if sort == "date" else f"{c}/{b}.mkv",
              f"{c}/{pa}{a}/Trailers/Trailer.mkv"}
    run(tmp_path, files, cfg(sort=sort), result, Mode.ORGANIZE)


def test_organize_reuses_film_in_collection(tmp_path: Path) -> None:
    a = HP[0]
    c = "lib/Harry Potter Collection"
    files = {f"{c}/{a}/{a}.mkv": "", f"dl/{a}.fr.srt": "", f"dl/{a}.mkv": "new"}
    write(tmp_path / "root", files)
    s = cfg()
    s.roots.movies = str(tmp_path / "root/lib")
    result = make_plan([tmp_path / "root/dl"], s, Mode.ORGANIZE)
    assert {op.target.parent for op in result.plan.operations} == {tmp_path / "root" / c / a}


def test_cached_shortcut_is_listed_as_it_was_and_refresh_reads_a_new_nfo(tmp_path: Path, monkeypatch) -> None:
    a, b = HP
    dl = tmp_path / "root/dl"
    write(tmp_path / "root", {f"dl/{a}/{a}.mkv": "", f"dl/{b}/{b}.mkv": ""})

    def session() -> Session:
        s = Session(cfg(), Mode.PLEX, settings_file=tmp_path / "settings.json")
        s.set_bookmarks([dl])
        return s

    session().verify()
    loaded = session()
    assert loaded.load_cached([str(dl)])  # nothing analysed: a big library opens at once
    video = next(i for i in loaded.items if i.source.name == f"{b}.mkv")
    assert "Harry Potter Collection" in video.target_path.parts
    calls: list[int] = []
    real = session_module.analyze_plex
    monkeypatch.setattr(session_module, "analyze_plex", lambda items, *a, **k: calls.append(len(items)) or real(items, *a, **k))
    loaded.set_user_name(video.id, "Other.mkv")  # the collection of the cache is kept: only this film is analysed
    assert calls and max(calls) < len(loaded.items)
    assert "Harry Potter Collection" in video.target_path.parts
    loaded.set_user_name(video.id, None)
    write(tmp_path / "root", {f"dl/{b}/{b}.nfo": nfo("Wizards")})
    loaded.verify()
    video = next(i for i in loaded.items if i.source.name == f"{b}.mkv")
    assert any("only film of" in w for w in video.warnings), video.warnings  # the new .nfo was read


def test_override_no_info_and_missing_year(tmp_path: Path) -> None:
    n = "Raiders of the Lost Ark (1981)"
    run(tmp_path / "none", {f"dl/{n}/{n}.mkv": ""}, cfg(), {f"dl/{n}/{n}.mkv"})
    s = cfg()
    s.collections.overrides = {"Raiders of the Lost Ark": "Indiana Jones"}
    run(tmp_path / "over", {f"dl/{n}/{n}.mkv": ""}, s, {f"dl/Indiana Jones Collection/{n}/{n}.mkv"})
    files = {"dl/Shrek.mkv": "", "dl/Shrek 2.mkv": ""}
    # held for review: exactly what happens without collections
    run(tmp_path / "noyear", files, cfg(sort="date"), {"dl/Shrek/Shrek.mkv", "dl/Shrek 2/Shrek 2.mkv"})


def test_organize_extras_wait_with_their_held_film(tmp_path: Path) -> None:
    from cleanname.core.pipeline import hold_review

    source, library = tmp_path / "dl", tmp_path / "lib"
    library.mkdir()
    write(source, {"Heat.1995.1080p/Heat.1995.1080p.mkv": "film", "Heat.1995.1080p/Heat.1995.1080p.en.srt": "s",
                   "Heat.1995.1080p/Extras/Making.of.mkv": "bonus", "Alien.1979.1080p/Alien.1979.1080p.mkv": "a",
                   "Alien.1979.1080p/Alien.1979.1080p.nfo": nfo(studio="A24")})
    settings = cfg("distributor")
    settings.roots.movies = str(library)
    result = make_plan([source], settings, Mode.ORGANIZE)
    hold_review(result)
    moved = {o.source.name for o in result.plan.selected_ops()}
    assert "Alien.1979.1080p.mkv" in moved
    assert not moved & {"Heat.1995.1080p.mkv", "Heat.1995.1080p.en.srt", "Making.of.mkv"}


@pytest.mark.parametrize("mode", ["off", "sequels"])
def test_title_starting_with_a_year_is_not_a_date_prefix(tmp_path: Path, mode: str) -> None:
    name = "2001 - A Space Odyssey (1968)"
    write(tmp_path / "dl", {f"Kubrick Collection/{name}/{name}.mkv": "x"})
    plan = make_plan([tmp_path / "dl"], cfg(mode), Mode.PLEX).plan
    assert not any(o.target.name.startswith("2001 - 2001") for o in plan.operations)
