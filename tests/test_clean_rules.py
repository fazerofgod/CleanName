"""Tests of the corrections R1-R4: plain names, sidecar rules, inherited warnings, public constants."""

from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.classify import FOLDER_CATEGORIES, SAMPLE_FOLDERS
from cleanname.core.cleaner import clean_name, looks_like_release
from cleanname.core.models import ExtraCategory, Mode
from helpers import REALISTIC_TREE, make_tree, realistic_settings, rel_ops, run_pipeline
from cleanname.core.rename_rules import ReplaceRule


@pytest.mark.parametrize("stem", ["downloads", "my holiday video", "Family Trip", "Mr. Robot"])
def test_plain_names_do_not_look_like_releases(stem: str) -> None:
    assert not looks_like_release(stem)


@pytest.mark.parametrize("stem", [
    "the.dark.knight.2008.720p.bluray.x264-group", "my_holiday_video", "Show S01E02",
    "Inception (2010)", "Daily Show 2024-05-06", "Movie 1080p", "Movie H.264", "Movie WEB-DL",
])
def test_release_traits_are_detected(stem: str) -> None:
    assert looks_like_release(stem)


def test_clean_keeps_plain_names_untouched() -> None:
    for name, is_dir in (("downloads", True), ("my holiday video.mp4", False)):
        result = clean_name(name, is_dir=is_dir)
        assert result.new_name == name and not result.changed
    result = clean_name("the.dark.knight.2008.720p.bluray.x264-group.mkv")
    assert result.changed and result.new_name == "The Dark Knight (2008).mkv"


def test_clean_sidecar_rules(tmp_path: Path) -> None:
    make_tree(tmp_path, [
        "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv",
        "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/The.Matrix.1999.1080p.BluRay.x264-GROUP.nfo",
        "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Subs/English.srt",
        "downloads/Inception (2010)/Inception (2010).mkv",
        "downloads/Inception (2010)/inception (2010).nfo",
        "downloads/Inception (2010)/Subs/English.srt",
        "library/Movies/", "library/TV Shows/",
    ])
    _, _, _, plan = run_pipeline(tmp_path, Mode.CLEAN)
    ops = rel_ops(plan, tmp_path)
    matrix = "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP"
    assert ops[f"{matrix}/The.Matrix.1999.1080p.BluRay.x264-GROUP.nfo"] == f"{matrix}/The Matrix (1999).nfo"
    assert f"{matrix}/Subs/English.srt" not in ops  # other folder: intact
    # unchanged video, but its same-folder sidecar differs: still an operation
    assert ops["downloads/Inception (2010)/inception (2010).nfo"] == "downloads/Inception (2010)/Inception (2010).nfo"
    assert "downloads/Inception (2010)/Inception (2010).mkv" not in ops
    assert "downloads/Inception (2010)/Subs/English.srt" not in ops


def test_rename_sidecar_rules(tmp_path: Path) -> None:
    make_tree(tmp_path, REALISTIC_TREE)
    matrix = "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP"
    video = "The.Matrix.1999.1080p.BluRay.x264-GROUP"
    _, _, _, plan = run_pipeline(tmp_path, Mode.RENAME, rules=[ReplaceRule(find="Matrix", replace="Neo")])
    ops = rel_ops(plan, tmp_path)
    assert ops[f"{matrix}/{video}.mkv"].endswith("The.Neo.1999.1080p.BluRay.x264-GROUP.mkv")
    assert ops[f"{matrix}/{video}.nfo"].endswith("The.Neo.1999.1080p.BluRay.x264-GROUP.nfo")  # follows
    assert f"{matrix}/Subs/English.srt" not in ops  # other folder: intact
    # video without operation: its sidecars stay as they are
    _, _, _, none = run_pipeline(tmp_path, Mode.RENAME, rules=[ReplaceRule(find="Nothing", replace="X")])
    assert not any(str(o.source).endswith((".nfo", ".srt")) for o in none.operations)


def test_organize_sidecars_all_follow(tmp_path: Path) -> None:
    make_tree(tmp_path, REALISTIC_TREE)
    _, _, _, plan = run_pipeline(tmp_path, Mode.ORGANIZE)
    ops = rel_ops(plan, tmp_path)
    matrix = "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP"
    assert ops[f"{matrix}/Subs/English.srt"] == "library/Movies/The Matrix (1999)/The Matrix (1999).en.srt"


def test_followed_sidecar_does_not_inherit_name_warnings(tmp_path: Path) -> None:
    make_tree(tmp_path, REALISTIC_TREE)
    _, items, _, plan = run_pipeline(tmp_path, Mode.ORGANIZE)
    op = next(o for o in plan.operations if o.source.name == "English.srt")
    assert op.reason.startswith("Follows ") and op.warnings == []
    item = next(i for i in items if i.source.name == "English.srt")
    assert not any("unrecognized" in w or "no year" in w or "year missing" in w for w in item.warnings)
    assert any(t.rule == "associate" for t in item.traces)  # association trace kept


def test_folder_constants_are_public() -> None:
    assert "samples" in SAMPLE_FOLDERS
    assert FOLDER_CATEGORIES["trailers"] is ExtraCategory.TRAILER
    assert realistic_settings(Path("/x")) is not None
