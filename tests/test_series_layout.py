"""PLEX mode: strict ``Show (Year)/Season NN/`` layout, one season folder per season."""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode
from cleanname.core.session import Session, is_group_item

EPS = ["S01E01", "S01E02", "S02E01"]


def _rel(tmp_path: Path, files: list[str], empty_dirs: tuple[str, ...] = ()) -> tuple[Session, Path]:
    dl = tmp_path / "dl"
    dl.mkdir()
    for d in empty_dirs:
        (dl / d).mkdir(parents=True)
    for rel in files:
        p = dl / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([dl])
    session.verify()
    return session, dl


def _files(dl: Path) -> set[str]:
    return {p.relative_to(dl).as_posix() for p in dl.rglob("*") if p.is_file()}


def _walk(nodes) -> list:
    out = []
    for n in nodes:
        out.append(n)
        out.extend(_walk(n.children))
    return out


def _check_final(dl: Path, shows: set[str], videos: int, subs: int = 0) -> None:
    files = _files(dl)
    vids = {f for f in files if f.endswith(".mkv")}
    assert len(vids) == videos, files
    assert len([f for f in files if f.endswith(".srt")]) == subs, files
    top = {p.name for p in dl.iterdir()}
    assert top == shows, top
    for f in files:
        parts = f.split("/")
        assert len(parts) == 3, f  # Show/Season NN/file
        show = parts[0].split(" (")[0]
        assert parts[1] in (f"{show} - Saison 1", f"{show} - Saison 2"), f
        assert parts[2].startswith(show) and f"S0{parts[1][-1]}E" in parts[2], f
    dirs = {p.relative_to(dl).as_posix() for p in dl.rglob("*") if p.is_dir()}
    assert all(d.count("/") <= 1 for d in dirs), dirs
    # no leftover release folder
    assert all(d.split("/")[0] in shows for d in dirs), dirs


def _dry_run_targets(session: Session, dl: Path) -> set[str]:
    plan = session.build_plan()
    assert not any(op.is_blocked for op in plan.operations)
    moved = {i.source: i.target_path for i in session.items
             if i.is_dir and i.target_path is not None and i.target_path != i.source}
    out = set()
    for i in session.items:
        if not i.is_dir and i.target_path is not None:
            final = i.target_path
            for anc in i.target_path.parents:  # folders renamed above the file carry it along
                if anc in moved:
                    final = moved[anc] / final.relative_to(anc)
            out.add(final.relative_to(dl).as_posix())
    return out


def _check_tree_rows(session: Session, videos: int) -> None:
    """Rows follow the current folders: one row per file, each inside its real directory's row."""
    session.refresh_plan()
    tree = session.tree()
    rows = [n for n in _walk(tree) if n.group is None and n.item.role.value == "video"]
    ids = [n.item.id for n in rows]
    assert len(ids) == len(set(ids)) == videos
    assert not any(is_group_item(i) for i in session.items)

    def check(node, folder) -> None:
        for child in node.children:
            if child.group is not None:
                assert child.item.source.parent == node.item.source
                check(child, child.item.source)
            else:
                assert child.item.source.parent == folder
                check(child, folder)

    for top in tree:
        if top.group is not None:
            check(top, top.item.source)


def _run(tmp_path: Path, files: list[str], videos: int, subs: int = 0, empty_dirs=()) -> None:
    session, dl = _rel(tmp_path, files, tuple(empty_dirs))
    targets = _dry_run_targets(session, dl)
    shows = {t.split("/")[0] for t in targets}
    assert len(shows) == 1, targets
    show = next(iter(shows))
    assert all(t.count("/") == 2 and t.split("/")[1] in (f"{show.split(' (')[0]} - Saison 1",
                                                       f"{show.split(' (')[0]} - Saison 2")
               for t in targets), targets
    _check_tree_rows(session, videos)
    report = session.apply(HistoryStore(tmp_path / "history"))
    assert report is not None
    _check_final(dl, {show}, videos, subs)


def test_flat(tmp_path: Path, qapp) -> None:
    _run(tmp_path, [f"Marsupilami.{e}.mkv" for e in EPS], 3)


def test_release_folder_per_episode(tmp_path: Path, qapp) -> None:
    files = []
    for e in EPS:
        stem = f"Marsupilami.{e}.1080p.WEB-GRP"
        files += [f"{stem}/{stem}.mkv", f"{stem}/{stem}.fr.srt"]
    _run(tmp_path, files, 3, 3)


def test_season_pack_folder(tmp_path: Path, qapp) -> None:
    files = [f"Marsupilami.S01.1080p-GRP/Marsupilami.{e}.1080p-GRP.mkv" for e in EPS[:2]]
    files += [f"Marsupilami.S02.1080p-GRP/Marsupilami.S02E01.1080p-GRP.mkv"]
    _run(tmp_path, files, 3)


def test_season_pack_folder_single(tmp_path: Path, qapp) -> None:
    files = [f"Marsupilami.S01.1080p-GRP/Marsupilami.{e}.1080p-GRP.mkv" for e in EPS[:2]]
    files += ["Marsupilami.S02E01.mkv"]
    _run(tmp_path, files, 3)


def test_mixed_with_existing_show_folder(tmp_path: Path, qapp) -> None:
    files = ["Marsupilami (1993)/Marsupilami - Saison 1/Marsupilami (1993) - S01E01.mkv",
             "Marsupilami.S01E02.mkv"]
    stem = "Marsupilami.S02E01.1080p.WEB-GRP"
    files += [f"{stem}/{stem}.mkv", f"{stem}/{stem}.fr.srt"]
    _run(tmp_path, files, 3, 1)
