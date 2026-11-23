"""PLEX mode: readable grouping of the folders of one series (merge, year, stray episodes)."""

from __future__ import annotations

from pathlib import Path

from cleanname.core.config import Settings
from cleanname.core.models import ConflictKind, Mode, OperationPlan
from cleanname.core.session import Session


def plan_of(tmp_path: Path, tree: dict[str, int]) -> tuple[Path, OperationPlan]:
    dl = tmp_path / "dl"
    for rel, size in tree.items():
        path = dl / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([dl])
    session.verify()
    return dl, session.build_plan()


def targets(dl: Path, plan: OperationPlan) -> dict[str, str]:
    return {op.source.relative_to(dl).as_posix(): op.target.relative_to(dl).as_posix()
            for op in plan.operations}


def test_three_folders_of_one_series_share_one_show_folder(tmp_path: Path) -> None:
    dl, plan = plan_of(tmp_path, {
        "Breaking.Bad.S01.1080p-GRP/Breaking.Bad.S01E01.1080p-GRP.mkv": 1,
        "Breaking.Bad.S02.1080p-GRP/Breaking.Bad.S02E01.1080p-GRP.mkv": 2,
        "Breaking Bad/Breaking Bad - Saison 3/Breaking Bad - S03E01.mkv": 3,
    })
    moved = targets(dl, plan)
    assert moved["Breaking.Bad.S01.1080p-GRP"] == "Breaking Bad/Breaking Bad - Saison 1"
    assert moved["Breaking.Bad.S02.1080p-GRP"] == "Breaking Bad/Breaking Bad - Saison 2"
    assert not any(op.is_blocked for op in plan.operations)


def test_new_show_folder_created_once_with_shared_year(tmp_path: Path) -> None:
    dl, plan = plan_of(tmp_path, {
        "Breaking.Bad.2008.S01.1080p-GRP/Breaking.Bad.S01E01.1080p-GRP.mkv": 1,
        "Breaking.Bad.S02.1080p-GRP/Breaking.Bad.S02E01.1080p-GRP.mkv": 2,
    })
    moved = targets(dl, plan)
    assert moved["Breaking.Bad.2008.S01.1080p-GRP"] == "Breaking Bad (2008)/Breaking Bad - Saison 1"
    assert moved["Breaking.Bad.S02.1080p-GRP"] == "Breaking Bad (2008)/Breaking Bad - Saison 2"
    assert [p.relative_to(dl).as_posix() for p in plan.dirs_to_create] == ["Breaking Bad (2008)"]


def test_show_folders_merge_into_the_one_with_the_year(tmp_path: Path) -> None:
    dl, plan = plan_of(tmp_path, {
        "Breaking Bad/Breaking Bad - Saison 3/Breaking Bad - S03E01.mkv": 3,
        "Breaking Bad (2008)/Breaking Bad - Saison 1/Breaking Bad (2008) - S01E01.mkv": 1,
    })
    moved = targets(dl, plan)
    assert moved == {"Breaking Bad/Breaking Bad - Saison 3/Breaking Bad - S03E01.mkv":
                     "Breaking Bad (2008)/Breaking Bad - Saison 3/Breaking Bad (2008) - S03E01.mkv"}


def test_stray_episode_in_a_movie_folder_joins_its_series(tmp_path: Path) -> None:
    dl, plan = plan_of(tmp_path, {
        "Some Movie (2010)/Some Movie (2010).mkv": 9,
        "Some Movie (2010)/Breaking.Bad.S01E05.720p-GRP.mkv": 5,
        "Breaking Bad (2008)/Breaking Bad - Saison 1/Breaking Bad (2008) - S01E01.mkv": 1,
    })
    assert targets(dl, plan) == {
        "Some Movie (2010)/Breaking.Bad.S01E05.720p-GRP.mkv":
            "Breaking Bad (2008)/Breaking Bad - Saison 1/Breaking Bad (2008) - S01E05.mkv"}


def test_file_conflict_stays_blocking(tmp_path: Path) -> None:
    dl, plan = plan_of(tmp_path, {
        "Breaking.Bad.S01.1080p-GRP/Breaking.Bad.S01E01.1080p-GRP.mkv": 1,
        "Breaking Bad (2008)/Breaking Bad - Saison 1/Breaking Bad (2008) - S01E01.mkv": 3,
    })
    (op,) = plan.operations
    assert op.is_blocked
    assert any(c.kind is ConflictKind.TARGET_EXISTS for c in op.conflicts)
    assert (dl / "Breaking.Bad.S01.1080p-GRP/Breaking.Bad.S01E01.1080p-GRP.mkv").exists()
