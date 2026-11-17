from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from cleanname.core.models import (
    Conflict, ConflictKind, ExtraCategory, MediaItem, MediaType, Mode, Operation,
    OperationPlan, OpType, ReleaseInfo, to_jsonable,
)


def _op(**kw: object) -> Operation:
    return Operation(source=Path("/a/x"), target=Path("/a/y"), op_type=OpType.RENAME, **kw)  # type: ignore[arg-type]


def test_final_name_priority() -> None:
    item = MediaItem(source=Path("/d/orig.mkv"))
    assert item.final_name == "orig.mkv"
    item.proposed_name = "proposed.mkv"
    assert item.final_name == "proposed.mkv"
    item.user_name = "user.mkv"
    assert item.final_name == "user.mkv"


def test_item_ids_unique() -> None:
    assert MediaItem(source=Path("a")).id != MediaItem(source=Path("a")).id


def test_operation_is_blocked() -> None:
    assert not _op().is_blocked
    assert _op(errors=["boom"]).is_blocked
    assert _op(conflicts=[Conflict(ConflictKind.TARGET_EXISTS, "x")]).is_blocked
    assert not _op(conflicts=[Conflict(ConflictKind.SYMLINK, "x", blocking=False)]).is_blocked


def test_plan_blocking_and_summary() -> None:
    ok = _op(warnings=["w"])
    blocked = _op(conflicts=[Conflict(ConflictKind.TARGET_EXISTS, "x")])
    unselected_blocked = _op(errors=["e"], selected=False)
    move = Operation(source=Path("/a"), target=Path("/b"), op_type=OpType.MOVE)
    plan = OperationPlan(mode=Mode.ORGANIZE, operations=[ok, blocked, unselected_blocked, move],
                         dirs_to_create=[Path("/b")])
    assert plan.created_at.tzinfo is not None
    assert plan.blocking_ops() == [blocked]
    assert plan.summary() == {
        "total": 4, "selected": 3, "renames": 2, "moves": 1,
        "dirs_to_create": 1, "conflicts": 1, "warnings": 1, "blocked": 1,
    }


def test_extra_category_mapping() -> None:
    folders = ["Behind The Scenes", "Deleted Scenes", "Featurettes", "Interviews",
               "Scenes", "Shorts", "Trailers", "Other"]
    suffixes = ["-behindthescenes", "-deleted", "-featurette", "-interview",
                "-scene", "-short", "-trailer", "-other"]
    cats = list(ExtraCategory)
    assert [c.folder_name for c in cats] == folders
    assert [c.suffix for c in cats] == suffixes


def test_to_jsonable() -> None:
    info = ReleaseInfo(title="X", air_date=date(2020, 1, 2), media_type=MediaType.MOVIE,
                       provider_ids={"tmdb": "1"})
    item = MediaItem(source=Path("/d/f.mkv"), release=info, target_path=Path("/t"))
    out = to_jsonable({"item": item, "when": datetime(2020, 1, 1, tzinfo=timezone.utc)})
    json.dumps(out)
    assert out["item"]["source"] == "/d/f.mkv"
    assert out["item"]["release"]["media_type"] == "movie"
    assert out["item"]["release"]["air_date"] == "2020-01-02"
    assert out["item"]["status"] == "pending"
    assert out["when"].startswith("2020-01-01T00:00:00")
