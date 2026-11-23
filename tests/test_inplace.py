"""PLEX mode: in-place Plex organisation (analysis, planner, session, apply and undo)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from cleanname.core.config import Settings, load_settings
from cleanname.core.history import HistoryStore
from cleanname.core.models import ConflictKind, ItemStatus, MediaItem, Mode, OpState, OpType
from cleanname.core.session import Session, file_rows, walk_rows

MATRIX = "The.Matrix.1999.1080p.BluRay.x264-GROUP"
BB = "Breaking.Bad.S02.1080p.BluRay.x264-GROUP"
DUNE = "Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX.HEVC.TrueHD.7.1-GROUP.mkv"
HOUSE = "House.of.the.Dragon.S01E01.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv"

TREE: dict[str, int] = {
    f"dl/{MATRIX}/{MATRIX}.mkv": 5000,
    f"dl/{MATRIX}/{MATRIX}.nfo": 30,
    f"dl/{MATRIX}/Subs/English.srt": 41,
    f"dl/{MATRIX}/Sample/the.matrix.1999.sample.mkv": 77,
    f"dl/{MATRIX}/Featurettes/Visual.Effects.mkv": 1200,
    f"dl/{MATRIX}/Bloopers.mkv": 333,
    f"dl/{BB}/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv": 901,
    f"dl/{BB}/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.fr.srt": 52,
    f"dl/{BB}/Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv": 902,
    "dl/Breaking Bad (2008)/Season 01/Breaking Bad (2008) - S01E01.mkv": 903,
    f"dl/{HOUSE}": 904,
    f"dl/{DUNE}": 4000,
    "dl/notes.txt": 12,
}


def build(root: Path, tree: dict[str, int] = TREE) -> Path:
    for rel, size in tree.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((rel.encode() * (size // len(rel) + 1))[:size])
    return root / "dl"


def content_tree(root: Path) -> dict[str, bytes | None]:
    out: dict[str, bytes | None] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames:
            p = Path(dirpath) / name
            out[str(p.relative_to(root))] = None
        for name in filenames:
            p = Path(dirpath) / name
            out[str(p.relative_to(root))] = p.read_bytes()
    return out


def files_only(root: Path) -> dict[str, bytes]:
    return {k: v for k, v in content_tree(root).items() if v is not None}


def make_session(tmp_path: Path, dl: Path) -> Session:
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([dl])
    return session


def verified(tmp_path: Path, dl: Path) -> Session:
    session = make_session(tmp_path, dl)
    result = session.verify()
    assert result.added
    return session


def item_of(session: Session, path: Path) -> MediaItem:
    return next(i for i in session.items if i.source == path)


def test_apply_and_undo_full_scenario(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    before = content_tree(tmp_path / "root")
    session = verified(tmp_path, dl)
    history = HistoryStore(tmp_path / "history")
    report = session.apply(history)
    assert report.summary()["failed"] == 0

    expected = {
        "The Matrix (1999)/The Matrix (1999).mkv": 5000,
        "The Matrix (1999)/The Matrix (1999).nfo": 30,
        "The Matrix (1999)/The Matrix (1999).en.srt": 41,
        "The Matrix (1999)/Visual Effects-featurette.mkv": 1200,
        "The Matrix (1999)/Bloopers-other.mkv": 333,
        "The Matrix (1999)/Sample/the.matrix.1999.sample.mkv": 77,
        "Breaking Bad (2008)/Breaking Bad - Saison 1/Breaking Bad (2008) - S01E01.mkv": 903,
        "Breaking Bad (2008)/Breaking Bad - Saison 2/Breaking Bad (2008) - S02E03.mkv": 901,
        "Breaking Bad (2008)/Breaking Bad - Saison 2/Breaking Bad (2008) - S02E03.fr.srt": 52,
        "Breaking Bad (2008)/Breaking Bad - Saison 2/Breaking Bad (2008) - S02E04.mkv": 902,
        "House of the Dragon/House of the Dragon - Saison 1/House of the Dragon - S01E01.mkv": 904,
        "Dune Part Two (2024)/Dune Part Two (2024).mkv": 4000,
        "notes.txt": 12,
    }
    after = files_only(tmp_path / "root")
    assert {k.removeprefix("dl/"): len(v) for k, v in after.items()} == expected
    assert not (dl / "The Matrix (1999)" / "Subs").exists()
    assert not (dl / "The Matrix (1999)" / "Featurettes").exists()
    assert not (dl / MATRIX).exists()
    # contents travel with their files
    old = files_only(tmp_path / "root")
    assert old["dl/The Matrix (1999)/The Matrix (1999).mkv"].startswith(f"dl/{MATRIX}/{MATRIX}.mkv".encode())
    # session follows the disk: everything is now conform
    assert session.pending_count == 0
    assert all(not i.is_dir or i.status is ItemStatus.UNCHANGED for i in session.items)

    undo = session.undo_last(history)
    assert undo is not None and undo.summary()["failed"] == 0
    assert content_tree(tmp_path / "root") == before
    assert session.undo_last(history) is None


def test_plan_is_read_only_and_confined(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    snapshot = content_tree(tmp_path / "root")
    session = verified(tmp_path, dl)
    plan = session.refresh_plan()
    assert content_tree(tmp_path / "root") == snapshot
    assert plan.operations and plan.mode is Mode.PLEX
    scope = os.path.realpath(dl)
    for op in plan.operations:
        assert Path(os.path.realpath(op.target)).is_relative_to(scope)
        assert not any(c.kind is ConflictKind.OUTSIDE_ROOT for c in op.conflicts)
    for item in session.items:
        if item.target_path is not None:
            assert item.target_path.is_relative_to(dl)
    # planned folder operations: renamed release, moved pack
    dir_ops = {op.source.name: op for op in plan.operations if op.source.is_dir()}
    assert dir_ops[MATRIX].op_type is OpType.RENAME
    assert dir_ops[MATRIX].target == dl / "The Matrix (1999)"
    assert dir_ops[BB].op_type is OpType.MOVE
    assert dir_ops[BB].target == dl / "Breaking Bad (2008)" / "Breaking Bad - Saison 2"
    assert dl / "Dune Part Two (2024)" in plan.dirs_to_create
    assert dl / "House of the Dragon" / "House of the Dragon - Saison 1" in plan.dirs_to_create
    assert {p.name for p in plan.cleanup_dirs} == {"Subs", "Featurettes"}
    assert all(p.parent.name == "The Matrix (1999)" for p in plan.cleanup_dirs)


def test_outside_root_conflict(tmp_path: Path) -> None:
    from cleanname.core.planner import revalidate

    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    plan = session.refresh_plan()
    op = plan.operations[0]
    op.target = tmp_path / "elsewhere" / op.target.name
    op.scope_root = dl
    revalidate(plan, session.settings)
    assert any(c.kind is ConflictKind.OUTSIDE_ROOT for c in op.conflicts)


def test_verify_compliant_then_new_folder(tmp_path: Path) -> None:
    dl = build(tmp_path / "root", {
        "dl/The Matrix (1999)/The Matrix (1999).mkv": 500,
        "dl/The Matrix (1999)/Visual Effects-featurette.mkv": 90,
        "dl/The Matrix (1999)/Sample/sample.mkv": 9,
        "dl/Breaking Bad (2008)/Breaking Bad - Saison 1/Breaking Bad (2008) - S01E01.mkv": 80,
        "dl/notes.txt": 3,
    })
    session = make_session(tmp_path, dl)
    result = session.verify()
    assert result.compliant == 2 and result.to_rename == {}
    assert {i.origin for i in result.added} == {str(dl)}  # compliant groups are kept too
    assert not any(i.status is ItemStatus.READY for i in result.added)
    (dl / "Dune.2021.2160p.BluRay-GRP").mkdir()
    (dl / "Dune.2021.2160p.BluRay-GRP" / "Dune.2021.2160p.BluRay-GRP.mkv").write_bytes(b"d" * 70)
    again = session.verify()
    assert again.compliant == 2
    assert {i.source.name for i in again.added if i.is_dir} == {"Dune.2021.2160p.BluRay-GRP"}
    assert session.verify().added == []  # de-duplicated against the list
    session.refresh_plan()
    assert session.pending_count == 2  # folder rename + file rename


def test_set_content_type(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    bloopers = item_of(session, dl / MATRIX / "Bloopers.mkv")
    assert bloopers.target_path is not None and bloopers.target_path.name == "Bloopers-other.mkv"
    assert bloopers.status is ItemStatus.REVIEW
    changed = session.set_content_type(bloopers.id, "behindthescenes")
    assert bloopers in changed
    assert bloopers.target_path == dl / MATRIX / "Bloopers-behindthescenes.mkv"
    with pytest.raises(ValueError):
        session.set_content_type(bloopers.id, "bogus")
    session.set_content_type(bloopers.id, "ignore")
    assert bloopers.target_path is None and bloopers.status is ItemStatus.EXCLUDED
    session.set_content_type(bloopers.id, None)
    assert bloopers.target_path is not None


def test_set_content_type_movie_swaps_roles(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    old_main = item_of(session, dl / MATRIX / f"{MATRIX}.mkv")
    fx = item_of(session, dl / MATRIX / "Featurettes" / "Visual.Effects.mkv")
    session.set_content_type(fx.id, "movie")
    assert fx.target_path == dl / MATRIX / "The Matrix (1999).mkv"
    assert old_main.target_path is not None
    assert old_main.target_path.name.endswith("-other.mkv")
    assert old_main.status is ItemStatus.REVIEW
    assert old_main.target_path != fx.target_path


def test_merge_into_existing_plex_folder(tmp_path: Path) -> None:
    tree = {k: v for k, v in TREE.items() if MATRIX in k}
    tree["dl/The Matrix (1999)/Trailer-trailer.mkv"] = 20
    dl = build(tmp_path / "root", tree)
    session = verified(tmp_path, dl)
    plan = session.refresh_plan()
    assert not any(op.source.is_dir() for op in plan.operations)  # no folder renamed
    session.apply(HistoryStore(tmp_path / "history"))
    names = {p.relative_to(dl).as_posix() for p in dl.rglob("*") if p.is_file()}
    assert "The Matrix (1999)/The Matrix (1999).mkv" in names
    assert "The Matrix (1999)/Trailer-trailer.mkv" in names
    assert "The Matrix (1999)/Visual Effects-featurette.mkv" in names
    assert not (dl / MATRIX / "Subs").exists() and not (dl / MATRIX / "Featurettes").exists()
    assert (dl / MATRIX / "Sample" / "the.matrix.1999.sample.mkv").exists()  # intact, F kept


def test_merge_conflict_is_skipped_others_pass(tmp_path: Path) -> None:
    tree = {k: v for k, v in TREE.items() if MATRIX in k}
    tree["dl/The Matrix (1999)/Bloopers-other.mkv"] = 5
    dl = build(tmp_path / "root", tree)
    session = verified(tmp_path, dl)
    plan = session.refresh_plan()
    blocked = [op for op in plan.operations if op.is_blocked]
    assert [op.source.name for op in blocked] == ["Bloopers.mkv"]
    assert session.pending_count == len(plan.operations) - 1
    bloopers = item_of(session, dl / MATRIX / "Bloopers.mkv")
    assert bloopers.status is ItemStatus.CONFLICT and bloopers.errors
    report = session.apply(HistoryStore(tmp_path / "history"))
    assert report.summary()["failed"] == 0
    assert (dl / MATRIX / "Bloopers.mkv").read_bytes()  # left untouched
    assert (dl / "The Matrix (1999)" / "Bloopers-other.mkv").stat().st_size == 5  # existing one kept
    assert (dl / "The Matrix (1999)" / "The Matrix (1999).mkv").exists()


def test_tree_and_folder_rows(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    # rows follow the current folders: a folder row per directory, files inside it
    folders = {n.item.source.name: n for n in walk_rows(session.tree()) if n.group is not None}
    matrix = folders[MATRIX]
    names = {c.item.source.name: c for c in matrix.children if c.group is None}
    assert f"{MATRIX}.mkv" in names
    kids = {c.item.source.name for c in names[f"{MATRIX}.mkv"].children}
    assert kids == {f"{MATRIX}.nfo", "Bloopers.mkv"}  # linked files of the SAME folder nest under it
    sub_folders = {c.item.source.name for c in matrix.children if c.group is not None}
    assert {"Subs", "Featurettes", "Sample"} <= sub_folders  # sub-items stay in their sub-folder
    assert [c.item.source.name for c in folders["Subs"].children] == ["English.srt"]
    assert [c.item.source.name for c in folders["Featurettes"].children] == ["Visual.Effects.mkv"]
    assert [c.item.source.name for c in folders["Sample"].children] == ["the.matrix.1999.sample.mkv"]
    assert "notes.txt" not in {r.item.source.name for r in file_rows(session.tree())}  # no group
    season = folders[BB]
    bb = [n for n in season.children if n.item.source.name.startswith("Breaking.Bad.S02E03")]
    assert [c.item.source.suffix for c in bb[0].children] == [".srt"]
    session.refresh_plan()  # folder_rows never builds the plan on the caller's thread
    rows = session.folder_rows()
    real = {r.path.name: r for r in rows if not r.virtual}
    assert real[MATRIX].target == dl / "The Matrix (1999)"
    assert real[BB].target == dl / "Breaking Bad (2008)" / "Breaking Bad - Saison 2"
    virtual = {r.path for r in rows if r.virtual}
    assert dl / "Dune Part Two (2024)" in virtual


def test_dropped_folder_is_renamed_container_is_not(tmp_path: Path) -> None:
    dl = build(tmp_path / "root", {k: v for k, v in TREE.items() if MATRIX in k})
    session = Session(Settings(), settings_file=tmp_path / "s.json")
    session.add_paths([dl / MATRIX])
    assert session.analyze()
    folder = item_of(session, dl / MATRIX)
    assert folder.scope_root == dl and folder.target_path == dl / "The Matrix (1999)"
    # container: not renamed, content processed
    container = Session(Settings(), settings_file=tmp_path / "s2.json")
    container.add_paths([dl])
    assert container.analyze()
    assert item_of(container, dl).target_path is None
    assert item_of(container, dl).status is ItemStatus.UNCHANGED
    assert item_of(container, dl / MATRIX).target_path == dl / "The Matrix (1999)"
    assert all(i.scope_root == dl.parent for i in container.items)


def test_dropped_single_file_and_confinement(tmp_path: Path) -> None:
    dl = build(tmp_path / "root", {f"dl/{DUNE}": 40, "dl/notes.txt": 3})
    session = Session(Settings(), settings_file=tmp_path / "s.json")
    session.add_paths([dl / DUNE])
    assert session.analyze()
    (item,) = session.items
    assert item.scope_root == dl
    assert item.target_path == dl / "Dune Part Two (2024)" / "Dune Part Two (2024).mkv"
    plan = session.refresh_plan()
    assert plan.dirs_to_create == [dl / "Dune Part Two (2024)"]
    assert dl in plan.protected_dirs


def test_unknown_season_is_an_error(tmp_path: Path) -> None:
    dl = build(tmp_path / "root", {"dl/Some.Show.E05.720p.HDTV-GRP.mkv": 40})
    session = Session(Settings(), settings_file=tmp_path / "s.json")
    session.add_paths([dl / "Some.Show.E05.720p.HDTV-GRP.mkv"])
    session.analyze()
    (item,) = session.items
    assert item.status is ItemStatus.ERROR and item.target_path is None and not item.included
    assert session.refresh_plan().operations == []


def test_bookmarks_persist_in_settings(tmp_path: Path) -> None:
    session = Session(Settings(), settings_file=tmp_path / "settings.json")
    session.add_bookmark(tmp_path / "a")
    session.add_bookmark(tmp_path / "a")
    session.add_bookmark(tmp_path / "b")
    assert load_settings(tmp_path / "settings.json").bookmarks == [str(tmp_path / "a"), str(tmp_path / "b")]
    session.remove_bookmark(tmp_path / "a")
    assert session.bookmarks == [str(tmp_path / "b")]
    result = session.verify()
    assert result.added == [] and result.missing == [str(tmp_path / "b")]


def test_scanner_records_size(tmp_path: Path) -> None:
    from cleanname.core.scanner import scan

    dl = build(tmp_path / "root", {"dl/a.mkv": 123})
    result = scan([dl], Settings(), Mode.PLEX, folder_behavior="contents")
    assert [i.size for i in result.items] == [123]


def test_clean_and_organize_untouched_by_plex_mode() -> None:
    assert Mode("plex") is Mode.PLEX and {m.value for m in Mode} >= {"clean", "rename", "organize"}
    assert OpState.DONE.value == "done"


def test_show_root_with_season_folders_and_root_episodes(tmp_path: Path) -> None:
    root = tmp_path / "root"
    dl = build(root, {
        "dl/Some.Show.2019.COMPLETE.1080p-GRP/Season 1/Some.Show.S01E01.1080p-GRP.mkv": 300,
        "dl/Some.Show.2019.COMPLETE.1080p-GRP/Season 1/Some.Show.S01E02.1080p-GRP.mkv": 310,
        "dl/Some.Show.2019.COMPLETE.1080p-GRP/Some.Show.S02E01.1080p-GRP.mkv": 320,
        "dl/Some.Show.2019.COMPLETE.1080p-GRP/Featurettes/Making.Of.mkv": 50,
    })
    before = content_tree(root)
    session = verified(tmp_path, dl)
    history = HistoryStore(tmp_path / "history")
    session.apply(history)
    names = {p.relative_to(dl).as_posix() for p in dl.rglob("*") if p.is_file()}
    assert names == {
        "Some Show (2019)/Some Show - Saison 1/Some Show (2019) - S01E01.mkv",
        "Some Show (2019)/Some Show - Saison 1/Some Show (2019) - S01E02.mkv",
        "Some Show (2019)/Some Show - Saison 2/Some Show (2019) - S02E01.mkv",
        "Some Show (2019)/Featurettes/Making Of.mkv",
    }
    assert session.undo_last(history) is not None
    assert content_tree(root) == before


def test_multi_part_movie_has_two_mains(tmp_path: Path) -> None:
    dl = build(tmp_path / "root", {
        "dl/Big.Movie.2001.720p-GRP/Big.Movie.2001.720p-GRP.cd1.mkv": 500,
        "dl/Big.Movie.2001.720p-GRP/Big.Movie.2001.720p-GRP.cd2.mkv": 400,
    })
    session = verified(tmp_path, dl)
    targets = {i.target_path.name for i in session.items if not i.is_dir and i.target_path}
    assert len(targets) == 2 and all(t.startswith("Big Movie (2001)") for t in targets)


def test_manual_names_survive_reanalysis_and_drive_the_plan(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    main = item_of(session, dl / MATRIX / f"{MATRIX}.mkv")
    session.set_user_name(main.id, "Neo Cut.mkv")
    assert main.target_path == dl / MATRIX / "Neo Cut.mkv"
    sub = item_of(session, dl / MATRIX / "Subs" / "English.srt")
    assert sub.target_path is not None and sub.target_path.name == "Neo Cut.en.srt"
    assert session.analyze()
    assert main.target_path == dl / MATRIX / "Neo Cut.mkv"
    session.set_user_name(main.id, None)
    assert main.target_path.name == "The Matrix (1999).mkv"
    folder = item_of(session, dl / BB)
    session.set_user_name(folder.id, "Breaking Bad (2008)/Season 02")
    assert folder.target_path == dl / "Breaking Bad (2008)" / "Season 02"
    session.refresh_plan()
    assert session.pending_count > 0


def test_verify_counts_groups_per_bookmark(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = make_session(tmp_path, dl)
    result = session.verify()
    assert result.folders == 1 and result.to_rename[str(dl)] == sum(result.to_rename.values()) > 0


def test_remove_prunes_folders_of_vanished_groups(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    main = item_of(session, dl / MATRIX / f"{MATRIX}.mkv")
    ids = [n.item.id for n in session.tree() if n.item.group_id == main.group_id]
    session.remove(ids)
    ids2 = [i.id for i in session.items if i.group_id == main.group_id]
    session.remove(ids2)
    assert not any(i.group_id == main.group_id for i in session.items)
    session.refresh_plan()
    assert all(MATRIX not in str(op.source) for op in session.plan.operations)
