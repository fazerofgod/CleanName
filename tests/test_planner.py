from __future__ import annotations

import os
from pathlib import Path

import pytest

from cleanname.core.models import (
    ConflictKind,
    ItemStatus,
    Mode,
    Operation,
    OperationPlan,
    OpState,
    OpType,
)
from cleanname.core.planner import (
    build_plan,
    revalidate,
    set_op_target,
    suggest_suffix_target,
    suggest_version_target,
)
from cleanname.core.rename_rules import ReplaceRule
from helpers import REALISTIC_TREE, make_tree, realistic_settings, rel_ops, run_pipeline, snapshot_tree

M = "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP"
MS = M.split("/")[1]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    make_tree(tmp_path, REALISTIC_TREE)
    return tmp_path


def _kinds(op: Operation) -> set[ConflictKind]:
    return {c.kind for c in op.conflicts}


def test_organize_plan(root: Path) -> None:
    _, items, _, plan = run_pipeline(root, Mode.ORGANIZE)
    ops = rel_ops(plan, root)
    movies = "library/Movies/The Matrix (1999)"
    assert ops[f"{M}/{MS}.mkv"] == f"{movies}/The Matrix (1999).mkv"
    assert ops[f"{M}/{MS}.nfo"] == f"{movies}/The Matrix (1999).nfo"
    assert ops[f"{M}/Subs/English.srt"] == f"{movies}/The Matrix (1999).en.srt"
    assert ops[f"{M}/Featurettes/Visual.Effects.mkv"] == f"{movies}/Featurettes/Visual Effects.mkv"
    tv = "library/TV Shows/Breaking Bad (2008)/Breaking Bad - Saison 2/Breaking Bad (2008) - S02"
    bb = "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02"
    assert ops[f"{bb}E03.1080p.BluRay.x264-GROUP.mkv"] == f"{tv}E03.mkv"
    assert ops[f"{bb}E03.1080p.BluRay.x264-GROUP.fr.srt"] == f"{tv}E03.fr.srt"
    assert ops[f"{bb}E03.1080p.BluRay.x264-GROUP.en.srt"] == f"{tv}E03.en.srt"
    assert ops[f"{bb}E04.1080p.BluRay.x264-GROUP.mkv"] == f"{tv}E04.mkv"
    assert ops["downloads/House.of.the.Dragon.S01E01.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv"] == (
        "library/TV Shows/House of the Dragon/House of the Dragon - Saison 1/House of the Dragon - S01E01.mkv")
    assert len(ops) == 9  # no sample, no Frieren, no notes.txt, no folders
    assert not any("sample" in k or "Frieren" in k or "notes" in k for k in ops)
    assert plan.blocking_ops() == []
    lib = root / "library"
    assert plan.dirs_to_create == [
        lib / "Movies/The Matrix (1999)",
        lib / "TV Shows/House of the Dragon",
        lib / "Movies/The Matrix (1999)/Featurettes",
        lib / "TV Shows/Breaking Bad (2008)/Breaking Bad - Saison 2",
        lib / "TV Shows/House of the Dragon/House of the Dragon - Saison 1",
    ]


def test_sidecar_dependencies_and_order(root: Path) -> None:
    _, _, _, plan = run_pipeline(root, Mode.ORGANIZE)
    by_id = {o.id: o for o in plan.operations}
    sidecars = [o for o in plan.operations if o.depends_on]
    assert len(sidecars) == 4
    for sop in sidecars:
        parent = by_id[sop.depends_on]
        assert sop.id in parent.associated_op_ids and parent.source.suffix == ".mkv"
        assert plan.operations.index(sop) > plan.operations.index(parent)
    movie = next(o for o in plan.operations if o.source.name == f"{MS}.mkv")
    idx = plan.operations.index(movie)
    assert {o.id for o in plan.operations[idx + 1: idx + 3]} == set(movie.associated_op_ids)
    assert all(o.op_type is OpType.MOVE for o in plan.operations)
    assert movie.reason == "Organize: movie → Movies/The Matrix (1999)"
    assert movie.dirs_to_create == [root / "library/Movies/The Matrix (1999)"]


def test_user_name_propagates_to_sidecar_ops(root: Path) -> None:
    from cleanname.core.analysis import analyze_items, make_context
    from cleanname.core.scanner import scan

    s = realistic_settings(root)
    items = scan([root / "downloads"], s, Mode.ORGANIZE).items
    analyze_items(items, make_context(s, Mode.ORGANIZE))
    next(i for i in items if i.source.name == f"{MS}.mkv").user_name = "The Matrix (1999) {edition-X}.mkv"
    plan = build_plan(items, Mode.ORGANIZE, s)
    ops = rel_ops(plan, root)
    movies = "library/Movies/The Matrix (1999)"
    assert ops[f"{M}/{MS}.mkv"] == f"{movies}/The Matrix (1999) {{edition-X}}.mkv"
    assert ops[f"{M}/Subs/English.srt"] == f"{movies}/The Matrix (1999) {{edition-X}}.en.srt"


def test_clean_plan_in_place_folders_last(root: Path) -> None:
    _, _, _, plan = run_pipeline(root, Mode.CLEAN)
    ops = rel_ops(plan, root)
    assert ops[f"{M}/{MS}.mkv"] == f"{M}/The Matrix (1999).mkv"
    assert f"{M}/Subs/English.srt" not in ops  # sidecar in another folder stays intact (R2)
    assert ops[f"{M}/{MS}.nfo"] == f"{M}/The Matrix (1999).nfo"
    assert ops[M] == "downloads/The Matrix (1999)"
    assert all(o.op_type is OpType.RENAME for o in plan.operations)
    kinds = [o.source.is_dir() for o in plan.operations]
    assert kinds == sorted(kinds)  # files first, then folders
    assert plan.dirs_to_create == []
    frieren = next(o for o in plan.operations if "Frieren" in o.source.name)
    assert not frieren.selected  # low confidence, ambiguous_behavior=ask
    assert next(o for o in plan.operations if o.source.name == f"{MS}.mkv").selected


def test_rename_plan_with_rules(root: Path) -> None:
    rules = [ReplaceRule(find="Matrix", replace="Neo")]
    _, _, _, plan = run_pipeline(root, Mode.RENAME, rules=rules)
    ops = rel_ops(plan, root)
    assert ops[f"{M}/{MS}.mkv"] == f"{M}/The.Neo.1999.1080p.BluRay.x264-GROUP.mkv"
    assert ops[M] == "downloads/The.Neo.1999.1080p.BluRay.x264-GROUP"
    assert f"{M}/Subs/English.srt" not in ops  # sidecar in another folder stays intact (R2)
    assert f"{M}/Featurettes/Visual.Effects.mkv" not in ops  # unchanged name: no operation


def test_review_items_are_in_plan_but_unchecked(tmp_path: Path) -> None:
    make_tree(tmp_path, ["downloads/Some.Movie.2000.Trailer.mkv", "library/Movies/", "library/TV Shows/"])
    _, items, _, plan = run_pipeline(tmp_path, Mode.ORGANIZE)
    (op,) = plan.operations
    assert items[0].status is ItemStatus.REVIEW and op.selected is False


def test_two_versions_duplicate_target_and_version_suggestion(tmp_path: Path) -> None:
    make_tree(tmp_path, [
        "downloads/The.Matrix.1999.1080p.BluRay.x264-A.mkv",
        "downloads/The.Matrix.1999.2160p.UHD.BluRay.x265-B.mkv",
        "library/Movies/", "library/TV Shows/",
    ])
    s, items, _, plan = run_pipeline(tmp_path, Mode.ORGANIZE)
    assert len(plan.operations) == 2
    assert all(ConflictKind.DUPLICATE_TARGET in _kinds(o) for o in plan.operations)
    a, b = plan.operations
    assert {c.other_op_id for c in a.conflicts} == {b.id}
    by_item = {i.id: i for i in items}
    names = []
    for op in plan.operations:
        new = suggest_version_target(op, by_item[op.item_id])
        names.append(new.name)
        set_op_target(plan, op.id, new, s)
    assert names == ["The Matrix (1999) - 1080p.mkv", "The Matrix (1999) - 2160p.mkv"]
    assert plan.blocking_ops() == []


def test_suggest_version_target_not_applicable(root: Path) -> None:
    _, items, _, plan = run_pipeline(root, Mode.ORGANIZE)
    ep = next(o for o in plan.operations if o.media_type.value == "episode")
    item = next(i for i in items if i.id == ep.item_id)
    assert suggest_version_target(ep, item) is None


def test_suggest_suffix_target(tmp_path: Path) -> None:
    make_tree(tmp_path, ["a/x.mkv", "a/y.mkv", "a/z.en.srt", "t/x (2).mkv", "t/z.en.srt"])
    plan = OperationPlan(Mode.CLEAN)
    plan.operations = [
        Operation(tmp_path / "a/x.mkv", tmp_path / "t/x.mkv", OpType.MOVE),
        Operation(tmp_path / "a/y.mkv", tmp_path / "t/x (3).mkv", OpType.MOVE),
        Operation(tmp_path / "a/z.en.srt", tmp_path / "t/z.en.srt", OpType.MOVE),
    ]
    assert suggest_suffix_target(plan, plan.operations[0]) == tmp_path / "t/x (4).mkv"
    assert suggest_suffix_target(plan, plan.operations[2]) == tmp_path / "t/z (2).en.srt"
    assert plan.operations[0].target == tmp_path / "t/x.mkv"  # not applied


def _clean_plan(*ops: Operation) -> OperationPlan:
    plan = OperationPlan(Mode.CLEAN)
    plan.operations = list(ops)
    return plan


def test_conflict_source_missing_and_target_exists(tmp_path: Path) -> None:
    make_tree(tmp_path, ["a.mkv", "b.mkv"])
    s = realistic_settings(tmp_path)
    missing = Operation(tmp_path / "gone.mkv", tmp_path / "g2.mkv", OpType.RENAME)
    exists = Operation(tmp_path / "a.mkv", tmp_path / "b.mkv", OpType.RENAME)
    plan = _clean_plan(missing, exists)
    revalidate(plan, s)
    assert ConflictKind.SOURCE_MISSING in _kinds(missing)
    assert ConflictKind.TARGET_EXISTS in _kinds(exists)
    assert exists.state is OpState.BLOCKED


def test_target_is_source_of_another_op(tmp_path: Path) -> None:
    make_tree(tmp_path, ["a.mkv"])
    s = realistic_settings(tmp_path)
    first = Operation(tmp_path / "a.mkv", tmp_path / "b.mkv", OpType.RENAME)
    second = Operation(tmp_path / "c.mkv", tmp_path / "a.mkv", OpType.RENAME)
    revalidate(_clean_plan(first, second), s)
    assert ConflictKind.TARGET_EXISTS in _kinds(second)  # exists on disk anyway
    (tmp_path / "a.mkv").unlink()
    make_tree(tmp_path, ["c.mkv"])
    third = Operation(tmp_path / "c.mkv", tmp_path / "a.mkv", OpType.RENAME)
    fourth = Operation(tmp_path / "a.mkv", tmp_path / "b.mkv", OpType.RENAME)
    revalidate(_clean_plan(third, fourth), s)
    assert ConflictKind.TARGET_EXISTS in _kinds(third)


def test_case_only_rename_is_not_a_conflict(tmp_path: Path) -> None:
    make_tree(tmp_path, ["movie.mkv"])
    s = realistic_settings(tmp_path)
    op = Operation(tmp_path / "movie.mkv", tmp_path / "Movie.mkv", OpType.RENAME)
    revalidate(_clean_plan(op), s)
    if os.path.lexists(op.target):  # case-insensitive filesystem (macOS default)
        assert op.warnings == ["case-only rename"]
    assert ConflictKind.TARGET_EXISTS not in _kinds(op)
    revalidate(_clean_plan(op), s)
    assert op.warnings.count("case-only rename") <= 1


def test_duplicate_target_case_and_nfc_insensitive(tmp_path: Path) -> None:
    make_tree(tmp_path, ["a.mkv", "b.mkv"])
    s = realistic_settings(tmp_path)
    o1 = Operation(tmp_path / "a.mkv", tmp_path / "Café.mkv", OpType.RENAME)
    o2 = Operation(tmp_path / "b.mkv", tmp_path / "CAFÉ.mkv", OpType.RENAME)
    revalidate(_clean_plan(o1, o2), s)
    assert [c.other_op_id for c in o1.conflicts if c.kind is ConflictKind.DUPLICATE_TARGET] == [o2.id]
    assert [c.other_op_id for c in o2.conflicts if c.kind is ConflictKind.DUPLICATE_TARGET] == [o1.id]


def test_permission_conflict(tmp_path: Path) -> None:
    make_tree(tmp_path, ["ro/a.mkv"])
    s = realistic_settings(tmp_path)
    op = Operation(tmp_path / "ro/a.mkv", tmp_path / "ro/b.mkv", OpType.RENAME)
    (tmp_path / "ro").chmod(0o555)
    try:
        if os.access(tmp_path / "ro", os.W_OK):
            pytest.skip("running with privileges that ignore directory permissions")
        revalidate(_clean_plan(op), s)
        assert ConflictKind.PERMISSION in _kinds(op)
    finally:
        (tmp_path / "ro").chmod(0o755)


def test_outside_root_conflicts(tmp_path: Path) -> None:
    make_tree(tmp_path, ["downloads/a.mkv", "other/", "library/Movies/", "library/TV Shows/"])
    s = realistic_settings(tmp_path)
    clean_op = Operation(tmp_path / "downloads/a.mkv", tmp_path / "other/a.mkv", OpType.MOVE)
    revalidate(_clean_plan(clean_op), s)
    assert ConflictKind.OUTSIDE_ROOT in _kinds(clean_op)
    plan = OperationPlan(Mode.ORGANIZE)
    outside = Operation(tmp_path / "downloads/a.mkv", tmp_path / "other/new/a.mkv", OpType.MOVE)
    inside = Operation(tmp_path / "downloads/a.mkv", tmp_path / "library/Movies/New/a.mkv", OpType.MOVE)
    plan.operations = [outside, inside]
    revalidate(plan, s)
    assert ConflictKind.OUTSIDE_ROOT in _kinds(outside)
    assert ConflictKind.OUTSIDE_ROOT not in _kinds(inside)
    revalidate(plan, s, roots=s.roots.__class__(movies=str(tmp_path / "other")))
    assert ConflictKind.OUTSIDE_ROOT not in _kinds(outside)
    assert ConflictKind.OUTSIDE_ROOT in _kinds(inside)


def test_outside_root_follows_symlinked_ancestor(tmp_path: Path) -> None:
    make_tree(tmp_path, ["downloads/a.mkv", "elsewhere/", "library/TV Shows/"])
    os.symlink(tmp_path / "elsewhere", tmp_path / "library/Movies")
    s = realistic_settings(tmp_path)
    plan = OperationPlan(Mode.ORGANIZE)
    op = Operation(tmp_path / "downloads/a.mkv", tmp_path / "library/Movies/X/a.mkv", OpType.MOVE)
    plan.operations = [op]
    revalidate(plan, s)
    assert ConflictKind.OUTSIDE_ROOT not in _kinds(op)  # root itself resolves to the same place


def test_invalid_and_too_long_names(tmp_path: Path) -> None:
    make_tree(tmp_path, ["a.mkv"])
    s = realistic_settings(tmp_path)
    nul = Operation(tmp_path / "a.mkv", tmp_path / "b\0.mkv", OpType.RENAME)
    dots = Operation(tmp_path / "a.mkv", tmp_path / "..", OpType.RENAME)
    slash = Operation(tmp_path / "a.mkv", tmp_path / "x.mkv", OpType.RENAME, proposed_name="a/b.mkv")
    long = Operation(tmp_path / "a.mkv", tmp_path / (("é" * 130) + ".mkv"), OpType.RENAME)
    revalidate(_clean_plan(nul, dots, slash, long), s)
    assert all(ConflictKind.INVALID_NAME in _kinds(o) for o in (nul, dots, slash))
    assert ConflictKind.NAME_TOO_LONG in _kinds(long)
    assert ConflictKind.INVALID_NAME not in _kinds(long)


def test_set_op_target_revalidates(tmp_path: Path) -> None:
    make_tree(tmp_path, ["a.mkv", "b.mkv"])
    s = realistic_settings(tmp_path)
    op = Operation(tmp_path / "a.mkv", tmp_path / "b.mkv", OpType.RENAME)
    plan = _clean_plan(op)
    revalidate(plan, s)
    assert ConflictKind.TARGET_EXISTS in _kinds(op)
    set_op_target(plan, op.id, tmp_path / "c.mkv", s)
    assert op.conflicts == [] and op.proposed_name == "c.mkv" and op.state is OpState.VALID
    with pytest.raises(KeyError):
        set_op_target(plan, "nope", tmp_path / "d.mkv", s)


def test_planning_never_writes(root: Path) -> None:
    before = snapshot_tree(root)
    for mode in Mode:
        _, _, _, plan = run_pipeline(root, mode)
        revalidate(plan, realistic_settings(root))
    assert snapshot_tree(root) == before
