from __future__ import annotations

import threading
from pathlib import Path

import pytest

from cleanname.core.analysis import analyze_items, make_context, refresh_item_proposal
from cleanname.core.models import ItemStatus, MediaItem, MediaType, Mode
from cleanname.core.rename_rules import ReplaceRule, SequenceRule
from helpers import REALISTIC_TREE, make_tree, realistic_settings, run_pipeline, snapshot_tree

M = "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP"
BB = "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    make_tree(tmp_path, REALISTIC_TREE)
    return tmp_path


def _by_name(items: list[MediaItem]) -> dict[str, MediaItem]:
    return {i.source.name: i for i in items}


def test_organize_targets(root: Path) -> None:
    _, items, _, _ = run_pipeline(root, Mode.ORGANIZE)
    by = _by_name(items)
    lib = root / "library"
    assert by[f"{M.split('/')[1]}.mkv"].target_path == lib / "Movies/The Matrix (1999)/The Matrix (1999).mkv"
    assert by["Visual.Effects.mkv"].target_path == lib / "Movies/The Matrix (1999)/Featurettes/Visual Effects.mkv"
    bb3 = by["Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv"]
    assert bb3.target_path == lib / "TV Shows/Breaking Bad (2008)/Breaking Bad - Saison 2/Breaking Bad (2008) - S02E03.mkv"
    hod = by["House.of.the.Dragon.S01E01.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv"]
    assert hod.target_path == lib / "TV Shows/House of the Dragon/House of the Dragon - Saison 1/House of the Dragon - S01E01.mkv"


def test_organize_exclusions_and_errors(root: Path) -> None:
    _, items, _, _ = run_pipeline(root, Mode.ORGANIZE)
    by = _by_name(items)
    sample = by["the.matrix.1999.sample.mkv"]
    assert sample.media_type is MediaType.SAMPLE and not sample.included and sample.target_path is None
    frieren = by["[SubsPlease] Frieren - 01 (1080p) [ABCD1234].mkv"]
    assert frieren.status is ItemStatus.ERROR and not frieren.included and frieren.errors
    notes = by["notes.txt"]
    assert not notes.included and notes.status is ItemStatus.UNCHANGED and "left in place" in notes.warnings
    folder = by[M.split("/")[1]]
    assert folder.is_dir and not folder.included and folder.status is ItemStatus.UNCHANGED


def test_organize_sidecars_follow_video(root: Path) -> None:
    _, items, _, _ = run_pipeline(root, Mode.ORGANIZE)
    by = _by_name(items)
    movies = root / "library/Movies/The Matrix (1999)"
    assert by["English.srt"].target_path == movies / "The Matrix (1999).en.srt"
    assert by[f"{M.split('/')[1]}.nfo"].target_path == movies / "The Matrix (1999).nfo"
    tv = root / "library/TV Shows/Breaking Bad (2008)/Breaking Bad - Saison 2"
    stem = "Breaking Bad (2008) - S02E03"
    assert by["Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.fr.srt"].target_path == tv / f"{stem}.fr.srt"
    assert by["Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.en.srt"].target_path == tv / f"{stem}.en.srt"


def test_unlinked_subtitle_left_in_place(tmp_path: Path) -> None:
    make_tree(tmp_path, ["downloads/orphan.fr.srt", "library/Movies/", "library/TV Shows/"])
    _, items, _, plan = run_pipeline(tmp_path, Mode.ORGANIZE)
    (sub,) = items
    assert sub.status is ItemStatus.REVIEW and not sub.included
    assert "not linked to a video — left in place" in sub.warnings
    assert plan.operations == []


def test_extra_of_episode_uses_episode_stem_and_index(tmp_path: Path) -> None:
    make_tree(tmp_path, [
        "downloads/Show.S01E02.1080p-GRP.mkv",
        "downloads/Show.S01E02.Interview-interview.mkv",
        "downloads/Show.S01E02.Interview-interview2.mkv",
        "downloads/Show.S01E02.Gag-featurette.mkv",
        "library/Movies/", "library/TV Shows/",
    ])
    _, items, _, _ = run_pipeline(tmp_path, Mode.ORGANIZE)
    targets = sorted(str(i.target_path.relative_to(tmp_path / "library")) for i in items if i.target_path)
    base = "TV Shows/Show/Show - Saison 1/Show - S01E02"
    assert f"{base}.mkv" in targets
    assert f"{base}-featurette.mkv" in targets
    assert f"{base}-interview1.mkv" in targets and f"{base}-interview2.mkv" in targets


def test_clean_mode_in_place(root: Path) -> None:
    _, items, _, _ = run_pipeline(root, Mode.CLEAN)
    by = _by_name(items)
    assert by[f"{M.split('/')[1]}.mkv"].proposed_name == "The Matrix (1999).mkv"
    assert by[M.split("/")[1]].proposed_name == "The Matrix (1999)"
    assert by["English.srt"].proposed_name == "English.srt"  # other folder: intact (R2)
    assert by["English.srt"].target_path is None
    assert by["notes.txt"].status is ItemStatus.UNCHANGED
    assert by["Visual.Effects.mkv"].status is ItemStatus.UNCHANGED  # extras untouched in clean


def test_rename_mode_rules_and_sequence(root: Path) -> None:
    rules = [ReplaceRule(find=".", replace=" "), SequenceRule(start=1, padding=2, position="start")]
    _, items, _, plan = run_pipeline(root, Mode.RENAME, rules=rules)
    mains = [i for i in items if not i.parent_id and i.media_type is not MediaType.SAMPLE]
    names = [i.proposed_name for i in mains]
    assert names[0].startswith("01 - ") and names[1].startswith("02 - ")
    assert all(n.startswith(f"{k:02d} - ") for k, n in enumerate(names, start=1))
    assert plan.operations


def test_default_selection_by_ambiguous_behavior(tmp_path: Path) -> None:
    make_tree(tmp_path, ["downloads/Some.Movie.2000.Trailer.mkv", "library/Movies/", "library/TV Shows/"])
    expected = {"ask": (False, ItemStatus.REVIEW), "skip": (False, ItemStatus.EXCLUDED),
                "include": (True, ItemStatus.REVIEW)}
    for behavior, (included, status) in expected.items():
        s = realistic_settings(tmp_path, ambiguous_behavior=behavior)
        _, items, _, _ = run_pipeline(tmp_path, Mode.ORGANIZE, settings=s)
        (item,) = items
        assert item.media_type is MediaType.EXTRA, behavior
        assert (item.included, item.status) == (included, status), behavior


def test_progress_and_cancel(root: Path) -> None:
    from cleanname.core.scanner import scan

    s = realistic_settings(root)
    items = scan([root / "downloads"], s, Mode.CLEAN).items
    ctx = make_context(s, Mode.CLEAN)
    calls: list[tuple[int, int]] = []
    assert analyze_items(items, ctx, progress=lambda i, n: calls.append((i, n)))
    assert calls[-1] == (len(items), len(items)) and len(calls) == len(items)
    ev = threading.Event()
    ev.set()
    assert analyze_items(items, ctx, cancel=ev) is False


def test_library_only_loaded_in_organize(root: Path) -> None:
    s = realistic_settings(root)
    assert make_context(s, Mode.CLEAN).library is None
    lib = make_context(s, Mode.ORGANIZE).library
    assert lib is not None and [e.folder_name for e in lib.shows] == ["Breaking Bad (2008)"]


def test_refresh_propagates_user_name_to_sidecars(root: Path) -> None:
    _, items, ctx, _ = run_pipeline(root, Mode.ORGANIZE)
    by = _by_name(items)
    movie = by[f"{M.split('/')[1]}.mkv"]
    movie.user_name = "The Matrix (1999) - Remaster.mkv"
    refresh_item_proposal(movie, items, ctx)
    assert by["English.srt"].target_path.name == "The Matrix (1999) - Remaster.en.srt"
    assert by["English.srt"].target_path.parent == movie.target_path.parent


def test_analysis_never_writes(root: Path) -> None:
    def media_tree() -> dict[str, tuple[bool, int, int]]:  # the app's own cache folder is not media
        return {k: v for k, v in snapshot_tree(root).items() if not k.startswith("cleanname_home")}

    before = media_tree()
    for mode in Mode:
        run_pipeline(root, mode)
    assert media_tree() == before
