from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from helpers import snapshot_tree

from cleanname.core import executor, fsops, watch
from cleanname.core.cleanup import detect, empty_quarantine, list_quarantine
from cleanname.core.config import Settings, load_settings, settings_path
from cleanname.core.history import KIND_UNDO, HistoryStore

MOVIE = "The.Matrix.1999.1080p.BluRay.x264-GRP"
DONE_MOVIE = "The Matrix (1999)/The Matrix (1999).mkv"


class Bench:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.folder = root / "watched"
        self.folder.mkdir()
        self.now = 1000.0
        self.settings = Settings()
        self.history = HistoryStore()
        self.watcher: watch.Watcher | None = None
        self.watch("film")

    def watch(self, kind: str, **options: object) -> None:
        self.settings.watch.folders = [{"path": str(self.folder), "type": kind, **options}]

    def make(self, *names: str, data: bytes = b"x" * 64) -> None:
        for name in names:
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def start(self) -> watch.Watcher:
        if self.watcher is None:
            self.watcher = watch.Watcher(self.settings, self.history, clock=lambda: self.now)
        return self.watcher

    def tick(self, advance: float = 1000.0) -> None:
        self.now += advance
        self.start().tick()

    def settle(self) -> None:
        for _ in range(3):
            self.tick()

    def restart(self) -> None:
        if self.watcher:
            self.watcher.close()
        self.watcher = None

    def files(self, root: Path | None = None) -> list[str]:
        root = root or self.folder
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())

    def row(self, name: str) -> dict:
        return next(r for r in watch.entries() if r["path"] == str(self.folder / name))

    def batches(self) -> int:
        return len(self.history.list_batches())

    def undo(self, batch_id: str) -> None:
        plan = self.history.build_undo_plan(batch_id, self.settings)
        report = executor.execute(plan, self.settings, history=self.history, kind=KIND_UNDO, undo_of=batch_id)
        assert not report.summary()["failed"] and not report.summary()["skipped"]


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(watch, "open_for_write", lambda files: False)
    b = Bench(tmp_path.resolve())
    yield b
    b.restart()


# -- stability --------------------------------------------------------------------------------

def test_growing_file_waits_then_is_organised_once(bench: Bench) -> None:
    bench.make(f"{MOVIE}.mkv")
    bench.tick()
    for size in (100, 200):
        bench.make(f"{MOVIE}.mkv", data=b"x" * size)
        bench.tick()
    assert bench.files() == [f"{MOVIE}.mkv"]
    bench.tick()
    assert bench.files() == [DONE_MOVIE]
    bench.settle()
    assert bench.batches() == 1


def test_needs_the_grace_delay_and_two_looks(bench: Bench) -> None:
    bench.make(f"{MOVIE}.mkv")
    bench.tick()
    bench.tick(advance=1)
    assert bench.files() == [f"{MOVIE}.mkv"]


@pytest.mark.parametrize("extra", [f"{MOVIE}/x.mkv.part", f"{MOVIE}/sub/x.!qB", f"{MOVIE}.part",
                                   f"{MOVIE}/x.crdownload", f"{MOVIE}/x.mkv.!ut", f"{MOVIE}/x.mkv.bc!"])
def test_partial_names_block_the_entry(bench: Bench, extra: str) -> None:
    bench.make(f"{MOVIE}/{MOVIE}.mkv", extra)
    before = snapshot_tree(bench.folder)
    bench.settle()
    assert snapshot_tree(bench.folder) == before


def test_partial_sibling_blocks_a_loose_file(bench: Bench) -> None:
    bench.make(f"{MOVIE}.mkv", f"{MOVIE}.mkv.part")
    bench.settle()
    assert bench.batches() == 0 and "partial" in bench.row(f"{MOVIE}.mkv")["message"]


def test_empty_video_waits(bench: Bench) -> None:
    bench.make(f"{MOVIE}.mkv", data=b"")
    bench.settle()
    assert bench.batches() == 0


@pytest.mark.skipif(shutil.which("lsof") is None and not os.path.exists("/usr/sbin/lsof"), reason="no lsof")
def test_file_open_for_writing_elsewhere(tmp_path: Path) -> None:
    bench = Bench(tmp_path.resolve())
    bench.make(f"{MOVIE}.mkv")
    target = bench.folder / f"{MOVIE}.mkv"
    code = "import sys,time; f=open(sys.argv[1], sys.argv[2]); print('open', flush=True); time.sleep(60)"

    def holder(mode: str) -> subprocess.Popen:
        proc = subprocess.Popen([sys.executable, "-c", code, str(target), mode], stdout=subprocess.PIPE)
        assert proc.stdout.readline().strip() == b"open"
        return proc

    writer = holder("ab")
    try:
        bench.settle()
        assert bench.files() == [f"{MOVIE}.mkv"] and "written" in bench.row(f"{MOVIE}.mkv")["message"]
    finally:
        writer.kill()
        writer.wait()
    reader = holder("rb")  # a player or a seeding torrent does not block
    try:
        bench.settle()
        assert bench.files() == [DONE_MOVIE]
    finally:
        reader.kill()
        reader.wait()
        bench.restart()


def test_lsof_absent_or_timing_out_relies_on_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    files = [("/x", 1, 1)]
    monkeypatch.setattr(watch.shutil, "which", lambda _: None)
    monkeypatch.setattr(watch.os.path, "exists", lambda _: False)
    assert watch.open_for_write(files) is False
    monkeypatch.setattr(watch.shutil, "which", lambda _: "/usr/sbin/lsof")

    def slow(*args, **kwargs):
        assert kwargs["timeout"] == 10 and not kwargs.get("shell")
        raise subprocess.TimeoutExpired(args[0], 10)

    monkeypatch.setattr(watch.subprocess, "run", slow)
    assert watch.open_for_write(files) is False


def test_change_between_stability_and_execution(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    bench.make(f"{MOVIE}.mkv")
    real = watch.make_plan

    def plan_then_grow(*args, **kwargs):
        result = real(*args, **kwargs)
        bench.make(f"{MOVIE}.mkv", data=b"y" * 500)
        return result

    monkeypatch.setattr(watch, "make_plan", plan_then_grow)
    bench.tick()
    bench.tick()
    assert bench.files() == [f"{MOVIE}.mkv"] and bench.batches() == 0
    assert bench.row(f"{MOVIE}.mkv")["state"] == "settling"


# -- organising -------------------------------------------------------------------------------

def test_film_to_destination_keeps_the_watched_folder(bench: Bench) -> None:
    dest = bench.root / "library"
    dest.mkdir()
    bench.watch("film", destination=str(dest))
    bench.make(f"{MOVIE}/{MOVIE}.mkv")
    bench.settle()
    assert bench.files(dest) == ["The Matrix (1999).mkv"]  # a lone film gets no folder, as in the app
    assert bench.folder.is_dir() and bench.files() == []


def test_auto_folder_takes_films_and_series_and_can_be_undone(bench: Bench) -> None:
    bench.watch("auto")
    show = "Dark.S01E02.1080p.WEB-GRP"
    bench.make(f"{MOVIE}.mkv", f"{show}.mkv", "holiday clip.mkv")
    before = snapshot_tree(bench.folder)
    bench.settle()
    files = bench.files()
    assert DONE_MOVIE in files and any(f.startswith("Dark/") and f.endswith("S01E02.mkv") for f in files)
    assert "holiday clip.mkv" in files and bench.row("holiday clip.mkv")["state"] == watch.HELD
    count = bench.batches()
    bench.settle()
    assert bench.batches() == count
    for batch in bench.history.list_batches():
        bench.undo(batch.id)
    assert snapshot_tree(bench.folder) == before
    bench.watch("auto", destination=str(bench.root))
    assert "remove the destination" in watch.parse_folders(bench.settings)[1][0]


def test_offline_destination_is_never_created(bench: Bench) -> None:
    dest = bench.root / "nas"
    bench.watch("film", destination=str(dest))
    bench.make(f"{MOVIE}.mkv")
    bench.settle()
    assert not dest.exists() and bench.files() == [f"{MOVIE}.mkv"]
    row = bench.row(f"{MOVIE}.mkv")
    assert (row["state"], row["attempts"], row["message"]) == ("queued", 0, "destination offline")
    dest.mkdir()
    bench.tick()
    assert bench.files(dest) == ["The Matrix (1999).mkv"]


def test_series_episodes_one_after_the_other(bench: Bench) -> None:
    bench.watch("serie")
    bench.make("Friends.S01E01.720p.mkv", "Friends.S01E01.720p.srt")
    bench.settle()
    assert bench.files() == ["Friends/Saison 01/01 - 01.mkv", "Friends/Saison 01/01 - 01.srt"]
    bench.make("Friends.S01E02.720p.mkv")
    bench.settle()
    assert "Friends/Saison 01/01 - 02.mkv" in bench.files() and len(bench.files()) == 3
    count = bench.batches()
    bench.settle()
    assert bench.batches() == count


def test_user_undo_is_not_redone_then_retry(bench: Bench) -> None:
    bench.make(f"{MOVIE}.mkv")
    bench.settle()
    bench.undo(bench.row(f"{MOVIE}.mkv")["batch_id"])
    bench.settle()
    bench.settle()
    assert bench.files() == [f"{MOVIE}.mkv"] and bench.batches() == 2
    watch.retry(bench.row(f"{MOVIE}.mkv")["id"])
    bench.settle()
    assert bench.files() == [DONE_MOVIE]


def test_undo_with_leftovers_and_a_rounded_mtime_is_not_redone(bench: Bench) -> None:
    dest = bench.root / "library"
    dest.mkdir()
    bench.watch("film", destination=str(dest))
    bench.make(f"{MOVIE}/{MOVIE}.mkv", f"{MOVIE}/readme.txt")
    bench.settle()
    batch = bench.row(MOVIE)["batch_id"]
    assert bench.files() == [f"{MOVIE}/readme.txt"]
    bench.undo(batch)
    bench.settle()
    assert bench.batches() == 2
    os.utime(bench.folder / MOVIE / f"{MOVIE}.mkv", ns=(10**18, 10**18))  # e.g. SMB rounding
    bench.settle()
    assert bench.batches() == 2 and bench.row(MOVIE)["state"] == "held"


@pytest.mark.parametrize(("kind", "name"), [("film", "Friends.S01E01.mkv"), ("serie", f"{MOVIE}.mkv"),
                                            ("film", "zzqx.mkv")])
def test_ambiguous_or_wrong_type_is_left_intact(bench: Bench, kind: str, name: str) -> None:
    bench.watch(kind)
    bench.make(name)
    before = snapshot_tree(bench.folder)
    bench.settle()
    assert snapshot_tree(bench.folder) == before and bench.row(name)["state"] == "held"


def test_conflict_is_never_overwritten_even_with_accept(bench: Bench) -> None:
    bench.make(DONE_MOVIE, data=b"old" * 10)
    bench.make(f"{MOVIE}.mkv", data=b"new" * 20)
    bench.settle()
    watch_row = bench.row(f"{MOVIE}.mkv")
    assert watch_row["state"] == "held"
    watch.accept(watch_row["id"])
    bench.settle()
    assert (bench.folder / DONE_MOVIE).read_bytes() == b"old" * 10
    assert (bench.folder / f"{MOVIE}.mkv").read_bytes() == b"new" * 20


def test_accept_processes_a_review(bench: Bench) -> None:
    bench.settings.review_threshold = 1.01  # everything needs review
    bench.make(f"{MOVIE}.mkv")
    bench.settle()
    assert bench.row(f"{MOVIE}.mkv")["state"] == "held"
    watch.accept(bench.row(f"{MOVIE}.mkv")["id"])
    bench.settle()
    assert bench.files() == [DONE_MOVIE]


def _nfo(bench: Bench, stem: str) -> None:
    bench.make(f"{stem}.nfo", data=b"<movie><set><name>Alien Collection</name></set></movie>")


def test_saga_of_one_film_waits_for_the_second(bench: Bench) -> None:
    bench.watch("film", collections="sequels")
    bench.make("Alien.1979.1080p.mkv")
    _nfo(bench, "Alien.1979.1080p")
    bench.settle()
    row = bench.row("Alien.1979.1080p.mkv")
    assert (row["state"], row["reason"]) == ("held", "collection") and bench.batches() == 0
    bench.make("Aliens.1986.1080p.mkv")
    _nfo(bench, "Aliens.1986.1080p")
    bench.settle()
    videos = [f for f in bench.files() if f.endswith(".mkv")]
    assert len(videos) == 2 and all(f.startswith("Alien Collection/") for f in videos), bench.files()
    assert bench.batches() == 1


# -- failures ---------------------------------------------------------------------------------

def _fail_second_move(monkeypatch: pytest.MonkeyPatch, marker: str = ".srt") -> None:
    real = fsops.move_path

    def move(src, dst, **kwargs):
        if Path(src).suffix == marker and ".cleanname-failed" not in f"{src}{dst}" and Path(src).name.startswith(MOVIE):
            raise OSError("boom")
        return real(src, dst, **kwargs)

    monkeypatch.setattr(fsops, "move_path", move)


def test_failure_rolls_back_then_quarantines_and_undo_restores(
        bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    bench.make(f"{MOVIE}.mkv", f"{MOVIE}.srt")
    original = snapshot_tree(bench.folder)
    _fail_second_move(monkeypatch)
    for _ in range(2):
        bench.tick()
    assert snapshot_tree(bench.folder) == original
    assert bench.row(f"{MOVIE}.mkv")["attempts"] == 1
    for _ in range(12):
        bench.tick(100_000)
    row = bench.row(f"{MOVIE}.mkv")
    assert row["state"] == "quarantined", row
    assert all(f.startswith(".cleanname-failed/") for f in bench.files()) and len(bench.files()) == 2

    # the cleanup tools never touch this quarantine
    before = snapshot_tree(bench.folder)
    assert not list_quarantine(bench.folder, bench.settings).files
    empty_quarantine(bench.folder, bench.settings, bench.history)
    bench.settings.scan.include_hidden = True
    assert not any(".cleanname-failed" in str(c.path)
                   for c in detect([bench.folder], bench.settings).candidates)
    bench.settings.scan.include_hidden = False
    assert snapshot_tree(bench.folder) == before

    bench.undo(row["batch_id"])
    batches = bench.batches()
    bench.settle()
    assert snapshot_tree(bench.folder) == original and bench.batches() == batches


def test_incomplete_rollback_stops_there(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    bench.make(f"{MOVIE}.mkv", f"{MOVIE}.srt")
    real = fsops.move_path
    calls: list = []

    def move(src, dst, **kwargs):
        calls.append(src)
        if len(calls) > 1:
            raise OSError("boom")
        return real(src, dst, **kwargs)

    monkeypatch.setattr(fsops, "move_path", move)
    bench.settle()
    row = bench.row(f"{MOVIE}.mkv") if (bench.folder / f"{MOVIE}.mkv").exists() else next(
        r for r in watch.entries() if r["state"] == "failed")
    assert row["state"] == "failed" and "rollback incomplete" in row["message"]
    count = len(calls)
    bench.settle()
    assert len(calls) == count and not (bench.folder / ".cleanname-failed").exists()


def test_apply_lock_busy_is_not_an_attempt(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    def busy(*args, **kwargs):
        raise OSError(executor.LOCK_BUSY)

    monkeypatch.setattr(watch.executor, "execute", busy)
    bench.make(f"{MOVIE}.mkv")
    bench.settle()
    row = bench.row(f"{MOVIE}.mkv")
    assert (row["state"], row["attempts"]) == ("queued", 0)


def test_restart_after_a_crash_never_resumes(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    bench.make(f"{MOVIE}.mkv", f"{MOVIE}.srt")
    real = fsops.move_path
    calls: list = []

    class Crash(BaseException):
        pass

    def move(src, dst, **kwargs):
        calls.append(src)
        if len(calls) > 1:
            raise Crash
        return real(src, dst, **kwargs)

    monkeypatch.setattr(fsops, "move_path", move)
    with pytest.raises(Crash):
        bench.settle()
    monkeypatch.setattr(fsops, "move_path", real)
    half = snapshot_tree(bench.folder)
    bench.restart()
    bench.settle()
    bench.settle()
    assert snapshot_tree(bench.folder) == half
    held = [r for r in watch.entries() if r["state"] == "held"]
    assert held and all("interrupted, check batch" in r["message"] for r in held)


# -- queue, pause, lock, dry run --------------------------------------------------------------

def test_full_queue_and_pause(bench: Bench) -> None:
    dest = bench.root / "nas"
    bench.watch("film", destination=str(dest))
    bench.settings.watch.max_queue = 1
    bench.make(f"{MOVIE}.mkv", "Heat.1995.mkv")
    bench.settle()
    assert sorted(r["state"] for r in watch.entries()) == ["queued", "settling"]
    assert sum("queue full" in e["message"] for e in watch.events()) == 1
    dest.mkdir()
    watch.set_paused(True)
    assert watch.is_paused()
    bench.settle()
    assert bench.files(dest) == []
    watch.set_paused(False)
    bench.settle()
    assert len(bench.files(dest)) == 2


def test_two_workers(bench: Bench) -> None:
    bench.start().open()
    other = watch.Watcher(bench.settings, bench.history)
    with pytest.raises(watch.WatcherBusy):
        other.run(threading.Event())


def test_dry_run_writes_nothing(bench: Bench) -> None:
    bench.make(f"{MOVIE}.mkv")
    before = snapshot_tree(bench.folder)
    seen: list = []
    watcher = watch.Watcher(bench.settings, bench.history, clock=lambda: bench.now, dry_run=True,
                            on_event=lambda *e: seen.append(e))
    for _ in range(3):
        bench.now += 1000
        watcher.tick()
    watcher.close()
    assert snapshot_tree(bench.folder) == before and not watch.db_path().exists() and bench.batches() == 0
    assert any("would move" in message for _, _, message in seen)


# -- configuration ----------------------------------------------------------------------------

def test_folder_validation(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    for name in ("a/b", "c", "d"):
        (root / name).mkdir(parents=True)
    (root / "link").symlink_to(root / "c")

    def errors(*folders: object) -> tuple[list, list]:
        s = Settings()
        s.watch.folders = list(folders)
        valid, problems = watch.parse_folders(s)
        assert len(s.watch.folders) == len(folders)
        return valid, problems

    def film(path: object, **kw: object) -> dict:
        return {"path": str(path), "type": "film", **kw}

    for bad in (film("relative"), film(root / "link"), film(Path.home()), film("/"), film("/System"),
                film(root / "c", destination=str(root / "c")), film(root / "c", destination=str(root / "c/x")),
                film(root / "a/b", destination=str(root / "a")), {"path": str(root), "type": "x"}, "junk"):
        valid, problems = errors(bad)
        assert not valid and problems, bad
    for pair in ((film(root / "a"), film(root / "a/b")), (film(root / "c"), film(str(root / "C")))):
        assert not errors(*pair)[0], pair
    assert [f.path.name for f in errors(film(root / "c", destination=str(root / "d")), film(root / "d"))[0]] == ["d"]
    valid, problems = errors(film(root / "offline"))
    assert valid and not problems


@pytest.mark.parametrize("kind", ["musique", "application"])
def test_unsupported_types_are_untouched(bench: Bench, kind: str) -> None:
    bench.watch(kind)
    bench.make(f"{MOVIE}.mkv")
    before = snapshot_tree(bench.folder)
    bench.settle()
    assert snapshot_tree(bench.folder) == before and watch.entries() == []


def test_symlink_entry_is_ignored(bench: Bench) -> None:
    outside = bench.root / f"{MOVIE}.mkv"
    outside.write_bytes(b"x")
    (bench.folder / f"{MOVIE}.mkv").symlink_to(outside)
    bench.settle()
    assert watch.entries() == [] and outside.exists()


def test_config_without_watch_section() -> None:
    settings_path().parent.mkdir(parents=True, exist_ok=True)
    settings_path().write_text(json.dumps({"version": 4, "default_mode": "clean"}))
    assert load_settings().watch.folders == [] and load_settings().watch.grace_seconds == 60


def test_retry_does_not_skip_the_grace_delay(bench: Bench) -> None:
    bench.make(f"{MOVIE}.mkv")
    bench.tick()
    watch.retry(bench.row(f"{MOVIE}.mkv")["id"])
    bench.tick(advance=1)
    bench.tick(advance=1)
    assert bench.files() == [f"{MOVIE}.mkv"]


@pytest.mark.parametrize("elsewhere", [False, True])
def test_films_of_one_saga_dropped_together_are_grouped(bench: Bench, elsewhere: bool) -> None:
    """Recognised by their names only; another saga, a lone film and an unclear one do not interfere."""
    library = bench.root / "library"
    library.mkdir()
    bench.watch("film", collections="sequels", destination=str(library) if elsewhere else "")
    bench.make("Harry.Potter.and.the.Goblet.of.Fire.2005.mkv", "Toy.Story.1995.mkv", "Unclear.mkv",
               "Harry.Potter.and.the.Half-Blood.Prince.2009.mkv", "Toy.Story.2.1999.mkv", "Alien.1979.mkv")
    before = snapshot_tree(bench.folder)
    bench.settle()
    out = bench.files(library if elsewhere else None)
    assert sum(p.startswith("Harry Potter Collection/") for p in out) == 2, out
    assert sum(p.startswith("Toy Story Collection/") for p in out) == 2, out
    assert any("Alien (1979)" in p and "Collection" not in p for p in out), out
    assert "Unclear.mkv" in bench.files() and bench.row("Unclear.mkv")["state"] == "held"
    batches = bench.batches()
    assert batches == 3
    bench.settle()
    assert bench.batches() == batches  # nothing left to do
    for batch in bench.history.list_batches():
        bench.undo(batch.id)
    assert snapshot_tree(bench.folder) == before
