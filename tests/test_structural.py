"""Structural changes of a plan (core) and the yellow banners (UI)."""

from __future__ import annotations

from pathlib import Path

from cleanname.core.models import MediaType, Operation, OperationPlan, OpType, Mode
from cleanname.core.structural import StructuralChange, structural_changes
from cleanname.ui.structural_banner import MAX_BANNERS, StructuralBanners, more_text
from test_series_grouping import plan_of

R = Path("/lib")


def op(src: str, dst: str, kind: OpType = OpType.MOVE, **kw) -> Operation:
    kw.setdefault("scope_root", R)
    return Operation(R / src, R / dst, kind, item_id=src, **kw)


def test_plain_renames_are_not_structural() -> None:
    plan = OperationPlan(Mode.PLEX, operations=[
        op("Matrix.1999/a.mkv", "Matrix.1999/The Matrix (1999).mkv", OpType.RENAME),
        op("Matrix.1999", "The Matrix (1999)", OpType.RENAME)])
    assert structural_changes(plan) == []


def test_season_pack_with_created_folder() -> None:
    plan = OperationPlan(Mode.PLEX, operations=[
        op("Breaking.Bad.S02.1080p-GRP", "Breaking Bad (2008)/Season 02")],
        dirs_to_create=[R / "Breaking Bad (2008)"])
    (change,) = structural_changes(plan)
    assert change.media == "Breaking Bad (2008)"
    assert change.actions == ['move season pack "Breaking.Bad.S02.1080p-GRP" into '
                              "Breaking Bad (2008)/Season 02", "create 1 folder"]
    assert change.reveal == R / "Breaking.Bad.S02.1080p-GRP"
    assert change.item_ids == ["Breaking.Bad.S02.1080p-GRP"]


def test_merge_extras_and_subtitles_one_entry_per_media() -> None:
    plan = OperationPlan(Mode.PLEX, operations=[
        op("Dune.mkv", "Dune (2024)/Dune (2024).mkv"),
        op("Dune.en.srt", "Dune (2024)/Dune (2024).en.srt"),
        op("Dune (2024)/Trailers/t.mkv", "Dune (2024)/t-trailer.mkv", media_type=MediaType.EXTRA)])
    (change,) = structural_changes(plan)
    assert change.media == "Dune (2024)"
    assert change.actions == ['move "Dune.mkv" into Dune (2024)', "raise 1 extra from a sub-folder",
                              "move 1 subtitle", 'merge into existing "Dune (2024)"']


def test_unselected_operations_are_ignored() -> None:
    moved = op("a.mkv", "A (2000)/A (2000).mkv")
    moved.selected = False
    assert structural_changes(OperationPlan(Mode.PLEX, operations=[moved])) == []


def test_changes_from_a_real_plan(tmp_path: Path) -> None:
    dl, plan = plan_of(tmp_path, {
        "Breaking.Bad.S02.1080p-GRP/Breaking.Bad.S02E01.1080p-GRP.mkv": 2,
        "The.Matrix.1999.1080p-GRP/The.Matrix.1999.1080p-GRP.mkv": 5})
    changes = {c.media: c for c in structural_changes(plan)}
    assert list(changes) == ["Breaking Bad"]  # the film folder is only renamed
    assert changes["Breaking Bad"].reveal == dl / "Breaking.Bad.S02.1080p-GRP"


def _change(n: int, tag: str = "") -> StructuralChange:
    return StructuralChange(f"Show {n}", [f"create 1 folder{tag}"], Path("/x"), [f"id{n}"])


def test_banners_limit_more_panel_dismiss_and_return(qtbot) -> None:
    banners = StructuralBanners()
    qtbot.addWidget(banners)
    banners.show()
    banners.set_changes([_change(i) for i in range(5)])
    assert banners._rows.count() == MAX_BANNERS
    assert banners.more_button.text() == more_text(2)
    banners.more_button.click()
    assert banners.panel.isVisible() and banners._panel_rows.count() == 5
    banners.dismiss(_change(0))
    assert len(banners.visible_changes) == 4 and banners.more_button.text() == more_text(1)
    banners.set_changes([_change(i) for i in range(5)])  # same plan: stays dismissed
    assert len(banners.visible_changes) == 4
    banners.set_changes([_change(0, " (2)")])  # the plan of that media changed: back
    assert len(banners.visible_changes) == 1
    banners.set_changes([])
    assert not banners.isVisible()


def test_banner_signals(qtbot) -> None:
    banners = StructuralBanners()
    qtbot.addWidget(banners)
    banners.set_changes([_change(1)])
    row = banners._rows.itemAt(0).widget()
    buttons = {b.text(): b for b in row.findChildren(type(banners.more_button))}
    with qtbot.waitSignal(banners.reveal_requested) as reveal:
        buttons["Show in Finder"].click()
    with qtbot.waitSignal(banners.select_requested) as select:
        buttons["Select"].click()
    assert reveal.args == [Path("/x")] and select.args == [["id1"]]


def test_reveal_is_the_file_itself_without_a_season_pack() -> None:
    plan = OperationPlan(Mode.PLEX, operations=[op("Dune.mkv", "Dune (2024)/Dune (2024).mkv")])
    (change,) = structural_changes(plan)
    assert change.reveal == R / "Dune.mkv"
