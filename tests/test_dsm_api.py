"""The service's actions on real temporary shares, through the same line protocol as the CGI."""

from __future__ import annotations

import gzip
import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from random import Random

import pytest
from helpers import make_tree, snapshot_tree

from cleanname.core import executor, history, watch
from cleanname.core.config import Settings, save_settings
from cleanname.core.executor import execute
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode, Operation, OperationPlan, OpType
from cleanname.core.session import VerifyResult
from cleanname.dsm import api, cgi, service
from cleanname.dsm.views import build_view

LOOSE = "Dune.2021.2160p.BluRay.x264-GRP.mkv"
MATRIX = "The.Matrix.1999.1080p.BluRay.x264-GRP"


_DEFAULTS = {"folder": False, "is_dir": False, "count": 0, "origin": "", "folder_path": "", "new_name": "", "type": "",
             "type_label": "", "types": [], "can_type": False, "can_rename": False, "checkable": False,
             "checked": False, "ignored": False, "added": None, "size": None, "message": "", "problems": []}


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path.resolve() / "root"
    make_tree(root, [f"volume1/Films/{MATRIX}/{MATRIX}.mkv", f"volume1/Films/{MATRIX}/{MATRIX}.fr.srt",
                     f"volume1/Films/{LOOSE}", "volume1/Films/@eaDir/x/", "volume1/Films/#recycle/y/",
                     "volume1/Films/.hidden/", "volume1/@appdata/app/", "volume2/Disk/"])
    for path in root.rglob("*"):
        if path.is_file():
            path.write_bytes(path.name.encode())
    monkeypatch.setattr(api, "VOLUMES_ROOT", root)
    return root


@pytest.fixture
def dsm(root: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[api.Api]:
    state = api.Api()
    for name, handler in state.handlers().items():
        monkeypatch.setitem(service.HANDLERS, name, handler)
    yield state
    state.close(20)


def _ask(action: str, /, **params: object) -> dict:
    line = json.dumps({"action": action, "params": params, "user": "admin"}).encode()
    return json.loads(json.dumps(service.handle_line(line)))


def _data(action: str, /, **params: object) -> dict:
    answer = _ask(action, **params)
    assert answer["success"], answer
    data = answer["data"]
    if action == "items":  # what the window does: the service leaves the defaults out
        for row in (*data["rows"], *data["folders"]):
            for key, value in _DEFAULTS.items():
                row.setdefault(key, value)
    return data


def _code(action: str, /, **params: object) -> str:
    return _ask(action, **params)["error"]["code"]


def _until(condition: Callable[[], object], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def _job(action: str, /, **params: object) -> dict:
    """Start a job, wait for it and return its outcome."""
    ident = _data(action, **params)["job"]
    _until(lambda: _data("status")["job"] is None)
    last = _data("status")["last"]
    assert last["id"] == ident
    return last


def _row(name: str) -> dict:
    return next(r for r in _data("items")["rows"] if r["name"] == name)


def _add(path: Path, magic: bool = False) -> dict:
    return _job("shortcut_add", path=str(path), magic=magic)


def _check(*names: str) -> dict:
    """Check these rows (none: every row), as nothing is checked by default."""
    rows = _data("items")["rows"]
    return _data("check", ids=[r["id"] for r in rows if r["checkable"] and (not names or r["name"] in names)],
                 value=True)


def _apply() -> dict:
    status = _data("status")
    return _job("apply", revision=status["revision"], pending=status["pending"])


def test_add_edit_check_apply_undo(dsm: api.Api, root: Path) -> None:
    films = root / "volume1/Films"
    start = set(snapshot_tree(root))
    assert _add(films)["ok"]
    listing = _data("items")
    names = {r["name"] for r in listing["rows"]}
    assert "Films" not in names and MATRIX in names and not names & {"@eaDir", "#recycle", ".hidden"}
    assert not any(r["checked"] for r in listing["rows"]) and listing["pending"] == {"files": 0, "folders": 0}
    shortcut = _data("status")["shortcuts"][0]
    assert shortcut["path"] == str(films) and shortcut["scanned"] and shortcut["available"]
    assert shortcut["count"] == 2 and shortcut["verified_at"] and not shortcut["magic"]
    assert listing["counts"]["total"] == 3 and listing["counts"]["ready"] == 3
    srt = _row(f"{MATRIX}.fr.srt")
    assert "movies" in srt["types"] and "linked" in srt["types"] and srt["size"] and srt["origin"] == str(films)
    assert "linked" in _row(MATRIX)["types"] and _row(MATRIX)["count"] == 2

    assert _job("ignore", ids=[_row(LOOSE)["id"]], value=True)["ok"]
    assert _row(LOOSE)["ignored"] and _data("items")["counts"]["ignored"] == 1
    assert _job("ignore", ids=[_row(LOOSE)["id"]], value=False)["ok"] and not _row(LOOSE)["ignored"]

    assert _job("edit", ids=[_row(LOOSE)["id"]], name="Dune Part One (2021).mkv")["ok"]
    assert _row(LOOSE)["new_name"].endswith("Dune Part One (2021).mkv")
    assert _job("edit", ids=[_row(LOOSE)["id"]], type="personal")["ok"]
    assert _row(LOOSE)["type"] == "personal"
    assert _job("edit", ids=[_row(LOOSE)["id"]], type=None, name="Dune Part One (2021).mkv")["ok"]
    assert _code("edit", ids=["nope"], type="movie") == "not_found"

    folder_row = next(f for f in _data("items")["folders"] if f["name"] == MATRIX)
    only_folder = _data("check", ids=[folder_row["id"]], value=True)
    assert only_folder["pending"] == {"files": 0, "folders": 1}
    before = _data("items")
    checked = _check()
    assert checked["revision"] == before["revision"] + 1
    assert next(f for f in _data("items")["folders"] if f["id"] == folder_row["id"])["checked"]
    assert _code("apply", revision=before["revision"], pending=before["pending"]) == "stale"
    assert _code("check", ids=["nope"], value=True) == "not_found"

    last = _apply()
    assert last["ok"] and last["message"].startswith("Renamed "), last
    assert (films / "The Matrix (1999)/The Matrix (1999).mkv").is_file()
    assert any(p.name == "Dune Part One (2021).mkv" for p in films.rglob("*.mkv"))

    batch = _data("history")["batches"][0]
    assert batch["undoable"] and batch["done"] and _data("history_detail", id=batch["id"])["ops"]
    last = _job("undo", id=batch["id"])
    assert last["ok"] and last["message"].startswith("Restored "), last
    assert set(snapshot_tree(root)) == start
    assert _row(LOOSE) and _code("undo", id=batch["id"]) == "invalid"


@pytest.mark.parametrize("share", ["Dune.2021.1080p.BluRay.x264-GROUP", "Films"])
def test_a_share_is_never_renamed(dsm: api.Api, root: Path, share: str) -> None:
    folder = root / "volume3" / share
    make_tree(folder, ["Dune.2021.1080p.BluRay.x264-GROUP.mkv", "Dune.2021.1080p.BluRay.x264-GROUP.nfo"])
    assert _add(folder)["ok"]
    _check()
    listing = _data("items")
    assert listing["pending"]["files"]
    assert str(folder) not in {f"{r['folder_path']}/{r['name']}" for r in (*listing["rows"], *listing["folders"])}
    assert _apply()["ok"]
    assert folder.is_dir() and _data("status")["shortcuts"][0]["path"] == str(folder)
    assert any(folder.rglob("Dune (2021).mkv"))


def test_two_shortcuts_follow_renames_and_survive_a_restart(dsm: api.Api, root: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    release = root / "volume1/Films" / MATRIX
    make_tree(root, ["volume2/Disk/Heat.1995.1080p-G.mkv"])
    _add(root / "volume2/Disk")
    _add(release)
    _add(root / "volume1/Films")  # around the previous one: no duplicate rows
    rows = [r["name"] for r in _data("items")["rows"]]
    assert rows.count(f"{MATRIX}.mkv") == 1 and "Heat.1995.1080p-G.mkv" in rows
    dsm.settings.watch.folders = [{"path": str(release), "type": "film", "enabled": False}]
    _check(MATRIX)
    assert _apply()["ok"]
    renamed = str(root / "volume1/Films/The Matrix (1999)")
    assert renamed in dsm.settings.bookmarks and dsm.settings.watch.folders[0]["path"] == renamed
    assert renamed in [s["path"] for s in _data("status")["shortcuts"]]

    before = _data("items")["rows"]
    again = api.Api()
    monkeypatch.setattr(again.session, "verify", lambda *a, **k: pytest.fail("the cache is enough"))
    try:
        again.start()
        _until(lambda: again.job is None)
        assert again.last["ok"], again.last
        assert [r["name"] for r in again.view.rows] == [r["name"] for r in before]
        assert [s["count"] for s in again.view.shortcuts] == [s["count"] for s in _data("status")["shortcuts"]]
    finally:
        again.close(10)
    assert _data("shortcut_remove", path=renamed) == {}
    assert renamed not in [s["path"] for s in _data("status")["shortcuts"]]
    assert (root / "volume1/Films/The Matrix (1999)").is_dir()
    assert _code("shortcut_remove", path=renamed) == "not_found"
    assert _code("refresh", paths=["/etc"]) == "not_found"
    assert _job("refresh", paths=[])["ok"]


def test_progress_busy_and_cancel(dsm: api.Api, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict] = []
    progress = api.Api._progress

    def spy(self: api.Api, phase: str, **fields: object) -> None:
        progress(self, phase, **fields)
        seen.append(dict(self.job))

    monkeypatch.setattr(api.Api, "_progress", spy)
    films = str(root / "volume1/Films")
    _add(root / "volume1/Films")
    scanning = [j for j in seen if j["phase"] == "scanning" and j["current"]]
    assert scanning[-1]["files"] >= 3 and scanning[-1]["folders"] >= 1 and scanning[-1]["found"] >= 2
    assert scanning[-1]["shortcut"] == films and scanning[-1]["shortcut_index"] == 1
    assert scanning[-1]["shortcut_count"] == 1 and scanning[-1]["started_at"]
    assert any(j["phase"] == "analyzing" and j["total"] and j["done"] for j in seen)

    def slow(*_: object, cancel: threading.Event, **__: object) -> object:
        cancel.wait(30)
        return VerifyResult()

    rows = _data("items")["rows"]
    monkeypatch.setattr(dsm.session, "verify", slow)
    _data("refresh", paths=[])
    status = _data("status")
    assert status["job"]["cancelling"] is False and _data("items")["rows"] == rows
    for action, params in (("refresh", {"paths": []}), ("check", {"ids": [], "value": True}), ("apply", {}),
                           ("settings_save", {"values": {}}), ("shortcut_remove", {"path": films})):
        assert _code(action, **params) == "busy", action
    _data("cancel")
    _until(lambda: _data("status")["job"] is None)
    assert _data("status")["last"]["cancelled"]


def test_fix_a_move_and_an_error(dsm: api.Api, root: Path) -> None:
    other = root / "volume2/Disk"
    make_tree(other, ["Heat.1995.1080p-G.mkv", "Alien.1979.1080p-A.mkv", "Alien.1979.1080p-B.mkv"])
    _add(other)
    first = _row("Alien.1979.1080p-A.mkv")["new_name"]
    _job("edit", ids=[_row("Alien.1979.1080p-B.mkv")["id"]], name=Path(first).name)  # two files, one name
    answer = _data("actions")
    tabs = {tab["key"]: tab for tab in answer["tabs"]}
    assert "collections" in tabs and tabs["alerts"]["actions"] and tabs["folders"]["explanation"]
    assert _code("fix", revision=answer["revision"] - 1, ids=[]) == "stale"
    assert _code("fix", revision=answer["revision"], ids=["nope"]) == "not_found"
    errors = [a["id"] for a in tabs["alerts"]["actions"] if a["fixable"]]
    last = _job("fix", revision=answer["revision"], ids=errors)
    assert last["ok"] and len(list(other.iterdir())) == 3, last  # in the list only

    answer = _data("actions")
    assert "alerts" not in {tab["key"] for tab in answer["tabs"]}
    move = next(a for tab in answer["tabs"] if tab["key"] == "folders" for a in tab["actions"]
                if a["media"].startswith("Heat"))
    assert _job("fix", revision=answer["revision"], ids=[move["id"]])["ok"]
    assert (other / "Heat (1995)/Heat (1995).mkv").is_file() and (other / "Alien.1979.1080p-A.mkv").is_file()


def test_sizes(dsm: api.Api, root: Path) -> None:
    films = root / "volume1/Films"
    (films / "@eaDir/x/thumb.jpg").write_bytes(b"x" * 1000)
    _add(films)
    empty = _data("sizes", path="")
    assert empty["root"] is None and empty["missing"] == [str(films)]
    assert _job("size_scan", paths=[])["ok"]
    whole = _data("sizes", path="")
    expected = sum(p.stat().st_size for p in (films / MATRIX).iterdir()) + (films / LOOSE).stat().st_size
    assert whole["root"]["size"] == expected and whole["measured_at"] and not whole["missing"]
    zoom = _data("sizes", path=str(films / MATRIX))["root"]
    assert zoom["path"] == str(films / MATRIX) and len(zoom["children"]) == 2
    assert _code("sizes", path=str(root / "volume2/Disk")) == "not_found"


def test_clean_quarantine_undo_delete(dsm: api.Api, root: Path) -> None:
    films = root / "volume1/Films"
    make_tree(films, [f"{MATRIX}/RARBG.url", f"{MATRIX}/.DS_Store"])
    junk = films / MATRIX / "RARBG.url"
    (films / "keep.url").write_text("not selected")
    dsm.settings.cleanup.recent_seconds = 0
    _add(films)

    def scan() -> tuple[dict, list[str]]:
        assert _job("cleanup_scan", paths=[])["ok"]
        found = _data("cleanup")
        entries = [e for g in found["groups"] for c in g["categories"] for e in c["entries"]]
        return found, [e["id"] for e in entries if e["name"] == "RARBG.url"]

    found, ids = scan()
    assert ids and found["default_action"] == "quarantine"
    assert _code("cleanup_run", id=found["id"] - 1, entries=ids, action="quarantine") == "stale"
    assert _code("cleanup_run", id=found["id"], entries=["nope"], action="quarantine") == "not_found"
    assert _code("cleanup_run", id=found["id"], entries=ids, action="delete") == "invalid"
    assert _code("cleanup_run", id=found["id"], entries=ids, action="delete", confirm="delete") == "invalid"
    assert junk.is_file()
    assert _job("cleanup_run", id=found["id"], entries=ids, action="quarantine")["ok"]
    assert not junk.exists() and _data("cleanup") is None

    held = _data("quarantine")["roots"]
    assert [r["root"] for r in held] == [str(films)] and held[0]["files"] == 1
    batch = _data("history")["batches"][0]
    assert batch["kind"] == "cleanup" and batch["undoable"]
    assert _job("undo", id=batch["id"])["ok"] and junk.is_file()

    found, ids = scan()
    assert _job("cleanup_run", id=found["id"], entries=ids, action="quarantine")["ok"]
    assert _code("quarantine_empty", roots=[str(films)]) == "invalid"
    assert _code("quarantine_empty", roots=[str(root / "volume2/Disk")], confirm="DELETE") == "not_found"
    assert _data("quarantine")["roots"]
    assert _job("quarantine_empty", roots=[str(films)], confirm="DELETE")["ok"]
    assert not _data("quarantine")["roots"]

    make_tree(films, [f"{MATRIX}/RARBG.url"])
    found, ids = scan()
    assert _job("cleanup_run", id=found["id"], entries=ids, action="delete", confirm="DELETE")["ok"]
    assert not junk.exists() and (films / "keep.url").is_file()
    deleted = _data("history")["batches"][0]
    assert not deleted["undoable"] and _code("undo", id=deleted["id"]) == "invalid"

    found, _ = scan()
    _check()
    _apply()
    assert _data("cleanup") is None
    assert _code("cleanup_run", id=found["id"], entries=[], action="quarantine") == "stale"


def test_magic_folder_and_watcher_refresh(dsm: api.Api, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    films = root / "volume1/Films"
    assert _add(films, magic=True)["ok"]
    assert _data("status")["shortcuts"][0]["magic"] and _data("watch")["folders"][0]["type"] == "auto"
    monkeypatch.setattr(api, "MOVED_DELAY", 0.05)
    make_tree(films, ["Heat.1995.1080p-G.mkv"])
    dsm._moved(str(films / "Heat.1995.1080p-G.mkv"))  # what the watcher reports after a move
    _until(lambda: any(r["name"] == "Heat.1995.1080p-G.mkv" for r in _data("items")["rows"]))
    _until(lambda: _data("status")["job"] is None)
    _data("shortcut_remove", path=str(films))
    assert _data("watch")["folders"] == [] and not _data("items")["rows"]


def _junk_scan(root: Path, dsm: api.Api, names: list[str]) -> tuple[Path, dict, list[str]]:
    """A release with these junk files, detected; the ids of their entries."""
    release = root / "volume1/Films" / MATRIX
    for name in names:
        (release / name).write_text(name)
    dsm.settings.cleanup.recent_seconds = 0
    _add(root / "volume1/Films")
    assert _job("cleanup_scan", paths=[])["ok"]
    found = _data("cleanup")
    entries = [e for g in found["groups"] for c in g["categories"] for e in c["entries"]]
    ids = [next(e["id"] for e in entries if e["name"] == name) for name in names]
    return release, found, ids


@pytest.mark.parametrize("action", ["quarantine", "delete"])
def test_a_file_replaced_after_the_detection_is_never_cleaned(dsm: api.Api, root: Path, action: str) -> None:
    release, found, ids = _junk_scan(root, dsm, ["a.url", "b.url"])
    (release / "a.url").write_text("a whole film now")
    assert _job("cleanup_run", id=found["id"], entries=ids, action=action, confirm="DELETE")
    last = _data("status")["last"]
    assert (release / "a.url").read_text() == "a whole film now" and not (release / "b.url").exists()
    assert last["ok"] and any("a.url: changed since it was found" in d for d in last["details"]), last


def test_a_file_replaced_while_the_batch_runs_is_kept(dsm: api.Api, root: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    release, found, ids = _junk_scan(root, dsm, ["a.url", "b.url", "c.url"])
    delete = executor._delete_file

    def replace_the_others(path: Path) -> str:
        for other in release.glob("*.url"):
            if other != path:
                other.write_text("replaced while the batch runs")
        return delete(path)

    monkeypatch.setattr(executor, "_delete_file", replace_the_others)
    last = _job("cleanup_run", id=found["id"], entries=ids, action="delete", confirm="DELETE")
    assert len(list(release.glob("*.url"))) == 2 and len(last["details"]) == 2, last


def test_a_file_replaced_during_the_last_checks_is_kept(dsm: api.Api, root: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    release, found, ids = _junk_scan(root, dsm, ["a.url"])
    checks = executor.preflight

    def replaced_meanwhile(*args: object, **kwargs: object) -> object:
        result = checks(*args, **kwargs)
        (release / "a.url").write_text("a whole film now")
        return result

    monkeypatch.setattr(executor, "preflight", replaced_meanwhile)
    _job("cleanup_run", id=found["id"], entries=ids, action="delete", confirm="DELETE")
    assert (release / "a.url").read_text() == "a whole film now"


def test_a_folder_swapped_for_a_link_is_left_alone(dsm: api.Api, root: Path) -> None:
    release, found, ids = _junk_scan(root, dsm, ["a.url"])
    elsewhere = root / "volume2/Disk/copy"
    release.rename(elsewhere)
    release.symlink_to(elsewhere)
    last = _job("cleanup_run", id=found["id"], entries=ids, action="delete", confirm="DELETE")
    assert (elsewhere / "a.url").is_file() and "replaced by a link" in last["details"][0], last


def test_a_root_swapped_for_a_link_is_refused(dsm: api.Api, root: Path) -> None:
    _, found, ids = _junk_scan(root, dsm, ["a.url"])
    films, moved = root / "volume1/Films", root / "volume2/Moved"
    films.rename(moved)
    films.symlink_to(moved)
    assert _code("cleanup_run", id=found["id"], entries=ids, action="delete", confirm="DELETE") == "forbidden_path"
    assert _code("quarantine_empty", roots=[str(films)], confirm="DELETE") in ("forbidden_path", "not_found")
    assert (moved / MATRIX / "a.url").is_file()


def test_quarantine_of_a_subfolder_and_emptied_batches(dsm: api.Api, root: Path) -> None:
    release = root / "volume1/Films" / MATRIX
    (release / "a.url").write_text("a")
    dsm.settings.cleanup.recent_seconds = 0
    _add(root / "volume1/Films")
    assert _job("cleanup_scan", paths=[str(release)])["ok"]
    found = _data("cleanup")
    ids = [e["id"] for g in found["groups"] for c in g["categories"] for e in c["entries"]]
    assert _job("cleanup_run", id=found["id"], entries=ids, action="quarantine")["ok"]
    assert [r["root"] for r in _data("quarantine")["roots"]] == [str(release)]
    batch = _data("history")["batches"][0]
    assert batch["undoable"]
    assert _job("quarantine_empty", roots=[str(release)], confirm="DELETE")["ok"]
    after = next(b for b in _data("history")["batches"] if b["id"] == batch["id"])
    assert not after["undoable"] and _code("undo", id=batch["id"]) == "invalid"


def test_a_cancelled_first_reading_is_not_scanned(dsm: api.Api, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    progress = api.Api._progress

    def cancel_at_once(self: api.Api, phase: str, **fields: object) -> None:
        progress(self, phase, **fields)
        if phase == "scanning" and fields.get("files"):
            self.cancel_event.set()

    monkeypatch.setattr(api.Api, "_progress", cancel_at_once)
    assert _add(root / "volume1/Films")["cancelled"]
    assert _data("status")["shortcuts"][0]["scanned"] is False and not _data("items")["rows"]
    again = api.Api()
    again.start()
    _until(lambda: again.job is None)
    try:
        assert again.view.shortcuts[0]["scanned"] is False
    finally:
        again.close(10)


def test_check_answers_what_changed_and_keeps_the_actions(dsm: api.Api, root: Path) -> None:
    make_tree(root, ["volume2/Other2/Heat.1995.1080p-G.mkv", "volume2/Other2/Alien.1979.1080p-G.mkv"])
    _add(root / "volume2/Other2")
    heat = _row("Heat.1995.1080p-G.mkv")["id"]
    tabs, published = _data("actions")["tabs"], dsm.view
    before = json.dumps(published.rows)
    answer = _data("check", ids=[heat], value=True)
    assert answer["checked"] == {heat: True} and answer["pending"]["files"] == 1
    assert _data("check", ids=[heat], value=True)["checked"] == {heat: True}  # asked: answered, changed or not
    assert json.dumps(published.rows) == before  # a published list is never modified
    fresh = build_view(dsm.session, dsm.state)
    assert (fresh.rows, fresh.folders, fresh.pending) == (dsm.view.rows, dsm.view.folders, dsm.view.pending)
    after = _data("actions")
    assert after["tabs"] == tabs and after["revision"] == answer["revision"] + 1
    move = next(a for tab in tabs if tab["key"] == "moves" for a in tab["actions"] if a["media"].startswith("Alien"))
    assert _job("fix", revision=after["revision"], ids=[move["id"]])["ok"]
    assert (root / "volume2/Other2/Alien (1979)/Alien (1979).mkv").is_file()


def test_rows_leave_defaults_out_and_long_answers_are_gzipped(dsm: api.Api, root: Path,
                                                             monkeypatch: pytest.MonkeyPatch,
                                                             capsysbinary: pytest.CaptureFixture[bytes]) -> None:
    _add(root / "volume1/Films")
    row = next(r for r in _ask("items")["data"]["rows"] if r["name"] == LOOSE)
    assert not {"checked", "ignored", "message", "folder", "count"} & set(row) and {"id", "depth", "status"} <= set(row)
    answer = json.dumps({"success": True, "data": "x" * cgi.COMPRESS_OVER}).encode()
    monkeypatch.setattr(cgi, "_handle", lambda: answer)
    for accept, compressed in (("gzip, br", True), ("identity", False)):
        monkeypatch.setenv("HTTP_ACCEPT_ENCODING", accept)
        cgi.main()
        head, _, body = capsysbinary.readouterr().out.partition(b"\r\n\r\n")
        assert (b"Content-Encoding: gzip" in head) is compressed and b"Vary: Accept-Encoding" in head
        assert (gzip.decompress(body) if compressed else body) == answer


def test_reserved_names_and_busy_watch(dsm: api.Api, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _add(root / "volume1/Films")
    for name in ("#recycle/x.mkv", "@appdata/x.mkv", "../x.mkv", "a/#snapshot", "@eaDir"):
        assert _code("edit", ids=[_row(LOOSE)["id"]], name=name) == "invalid", name
    release = threading.Event()

    def waiting(*_: object, **__: object) -> bool:
        return release.wait(30)

    monkeypatch.setattr(dsm.session, "analyze", waiting)
    _data("settings_save", values={"word_separator": "dot"})
    assert _code("watch_save", folders=[]) == "busy"
    _data("cancel")  # ignored: the setting is saved, the list must follow it
    assert not dsm.cancel_event.is_set()
    release.set()
    _until(lambda: _data("status")["job"] is None)
    assert _data("status")["last"]["ok"]


def _old_remap(path: Path, dir_renames: list[tuple[Path, Path]]) -> Path:
    """``history._remap`` before it was made linear: the reference."""
    for src, dst in dir_renames:
        if path == src or path.is_relative_to(src):
            path = dst / path.relative_to(src)
    return path


def test_following_folder_renames_gives_the_same_paths_as_applying_them_all() -> None:
    random = Random(0)
    for _ in range(3000):
        def path() -> Path:  # few names: nested, repeated and chained renames all happen
            return Path("/", *random.choices("abc", k=random.randint(1, 4)))

        renames = [(path(), path()) for _ in range(random.randint(0, 8))]
        by_source: dict[Path, list[int]] = {}
        for position, (source, _target) in enumerate(renames):
            by_source.setdefault(source, []).append(position)
        start, probe = random.randint(0, len(renames)), path()
        assert history._follow(probe, renames, by_source, start) == _old_remap(probe, renames[start:])


def test_forbidden_paths_and_browse(dsm: api.Api, root: Path) -> None:
    (root / "volume1/Films/escape").symlink_to(root.parent)
    for path in ("/etc", str(root), str(root / "volume1"), str(root / "volume1/Films/../.."),
                 str(root / "volume1/Films/escape"), str(root / "volume1/@appdata"),
                 str(root / "volume1/@appdata/app"), str(root / "volume1/Films/#recycle"),
                 str(root / "volume1/Films/missing"), "Films", "/a\0b"):
        assert _code("shortcut_add", path=path, magic=False) == "forbidden_path", path
    assert [f["name"] for f in _data("browse", path="")["folders"]] == ["Films", "Disk"]
    assert [f["name"] for f in _data("browse", path=str(root / "volume1/Films"))["folders"]] == [MATRIX]
    (root / "volume1/Films/Locked").mkdir(mode=0o555)
    (root / "volume1/Private").mkdir(mode=0o555)
    assert [f["name"] for f in _data("browse", path="")["folders"]] == ["Films", "Disk"]
    assert [f["name"] for f in _data("browse", path=str(root / "volume1/Films"))["folders"]] == [MATRIX]


def test_settings(dsm: api.Api, root: Path) -> None:
    _add(root / "volume1/Films")
    assert _data("settings")["values"]["preset"] == "Default"
    for values in ({"title_case": "nope"}, {"language": "french"}, {"movie_folders": 1},
                   {"colon_replacement": "/"}, {"max_items": 1}):
        assert _code("settings_save", values=values) == "invalid", values
    assert _job("settings_save", values={"preset": "Plex with dots"})["ok"]
    assert _data("settings")["values"]["preset"] == "Plex with dots"
    assert _row(MATRIX)["new_name"].startswith("The.Matrix")
    secret = "secret.token-123"
    _job("settings_save", values={}, token=secret)
    answers = [_ask(a) for a in ("settings", "status", "items", "history", "watch")]
    assert answers[0]["data"]["token_set"] and secret not in json.dumps(answers)
    _job("settings_save", values={}, token="")
    assert not _data("settings")["token_set"]


def test_watch(dsm: api.Api, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch, "MIN_GRACE", 0.1)
    monkeypatch.setattr(watch, "MIN_INTERVAL", 0.1)
    dsm.settings.watch.grace_seconds = dsm.settings.watch.interval_seconds = 0
    save_settings(dsm.settings)
    share = str(root / "volume1/Films")
    for folder in ({"path": "/etc", "type": "film"}, {"path": share, "type": "nope"},
                   {"path": share, "type": "film", "destination": str(root / "volume1")}):
        assert _code("watch_save", folders=[folder]) == "invalid", folder
    assert _data("watch")["folders"] == []

    answer = _data("watch_save", folders=[{"path": share, "type": "film", "extra": 1}])
    assert answer["folders"][0]["path"] == share and not answer["errors"]
    assert _data("status")["watch_active"]
    organised = root / "volume1/Films/The Matrix (1999)/The Matrix (1999).mkv"
    _until(lambda: organised.is_file()
           and any(e["state"] == watch.DONE for e in _data("watch")["entries"]))
    assert _data("watch")["events"] and _data("history")["batches"][0]["undoable"]
    _data("watch_pause", value=True)
    assert _data("watch")["paused"]
    assert _code("watch_retry", id="nope") == "invalid"


def test_the_list_shows_where_files_really_go(dsm: api.Api, root: Path) -> None:
    show = "volume1/Series/The.Office.US.COMPLETE"
    make_tree(root, [f"{show}/The.Office.US.S01.1080p/The.Office.US.S01E01.1080p.mkv",
                     "volume1/Series/Dark (2017)/Season 1/Dark.S01E01.1080p.mkv"])
    _add(root / "volume1/Series")
    _check()
    # leaves its folder: the path says so; stays in a folder that is itself renamed: the bare name
    assert _row("The.Office.US.S01E01.1080p.mkv")["new_name"].startswith("../")
    assert "/" not in _row("Dark.S01E01.1080p.mkv")["new_name"]
    shown = root / show / "The.Office.US.S01.1080p" / _row("The.Office.US.S01E01.1080p.mkv")["new_name"]
    new_show = root / "volume1/Series" / _row("The.Office.US.COMPLETE")["new_name"]
    expected = new_show / os.path.relpath(shown, root / show)
    assert _apply()["ok"]
    assert expected.is_file()


def test_apply_refuses_checks_changed_in_another_window(dsm: api.Api, root: Path) -> None:
    make_tree(root, ["volume2/Disk/Heat.1995.1080p-G.mkv", "volume2/Disk/Alien.1979.1080p-G.mkv"])
    _add(root / "volume2/Disk")
    _check()
    heat, alien = (_row(n)["id"] for n in ("Heat.1995.1080p-G.mkv", "Alien.1979.1080p-G.mkv"))
    mine = _data("check", ids=[heat], value=False)
    _data("check", ids=[heat], value=True)
    other = _data("check", ids=[alien], value=False)
    assert other["pending"] == mine["pending"]
    assert _code("apply", revision=mine["revision"], pending=mine["pending"]) == "stale"


def test_revision_never_restarts(dsm: api.Api) -> None:
    before = _data("status")["revision"]
    time.sleep(0.002)
    assert api.Api().view.revision > before


def test_a_running_batch_cannot_be_undone(dsm: api.Api, root: Path) -> None:
    other = root / "volume2/Disk"
    make_tree(other, ["a.mkv", "b.mkv"])
    plan = OperationPlan(mode=Mode.PLEX, operations=[
        Operation(other / f"{n}.mkv", other / f"{n}2.mkv", OpType.RENAME) for n in "ab"])
    seen: list[str] = []

    def during(*_: object) -> None:
        seen.append(_code("undo", id=HistoryStore().list_batches()[0].id))

    batch = execute(plan, Settings(), history=HistoryStore(), progress=during).batch_id
    assert seen and set(seen) == {"busy"}
    assert _job("undo", id=batch)["ok"] and {p.name for p in other.iterdir()} == {"a.mkv", "b.mkv"}
