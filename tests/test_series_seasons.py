"""A loose "integrale" of a series with the "Season folders" preset: plan, apply, rescan, undo."""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import dir_names, file_contents, snapshot_tree

from cleanname.core import naming_format as nf
from cleanname.core.config import Settings
from cleanname.core.executor import execute
from cleanname.core.history import HistoryStore
from cleanname.core.models import MediaType, Mode
from cleanname.core.pipeline import make_plan

R1 = "Friends.S01.1080p.BluRay-GRP"
S1 = "Friends/Saison 01"


def preset() -> Settings:
    s = Settings()
    nf.apply_preset(s, "seasons")
    return s


def write(root: Path, rels: list[str]) -> None:
    for rel in rels:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(rel)


FILES = [
    f"dl/Friends/{R1}/Friends.S01E01.1080p.BluRay-GRP.mkv",
    f"dl/Friends/{R1}/Friends.S01E01.1080p.BluRay-GRP.fr.srt",
    f"dl/Friends/{R1}/Friends.S01E02.1080p.BluRay-GRP.mkv",
    f"dl/Friends/{R1}/Subs/Friends.S01E02.1080p.BluRay-GRP.en.ass",
    f"dl/Friends/{R1}/Featurettes/Making Of.mkv",
    f"dl/Friends/{R1}/Sample/friends.sample.mkv",
    "dl/Friends/Season 2/Friends.S02E03.mkv",
    "dl/Friends/Season 2/Friends.S02E12E13.mkv",
    "dl/Friends/Friends - Saison 3/Friends - 3x02 - Celui qui cherche.avi",
    "dl/Friends/Friends - 1x03 - Le lancer de poids.avi",
    "dl/Friends/Friends - 1x03 - Le lancer de poids.fr.ass",
]


def cycle(root: Path, settings: Settings, mode: Mode, again_at: str) -> set[str]:
    """plan (no write), apply, empty second pass, undo; returns the files after apply."""
    before = dir_names(root), file_contents(root)
    tree = snapshot_tree(root)
    result = make_plan([root / "dl" / "Friends"], settings, mode)
    assert snapshot_tree(root) == tree
    assert not result.plan.blocking_ops(), [(str(o.source), o.conflicts) for o in result.plan.blocking_ops()]
    store = HistoryStore()
    report = execute(result.plan, settings, history=store)
    assert report.summary()["failed"] == report.summary()["skipped"] == 0
    after = set(file_contents(root))
    again = make_plan([root / again_at], settings, mode)
    assert [(str(o.source), str(o.target)) for o in again.plan.operations] == []
    execute(store.build_undo_plan(report.batch_id, settings), settings, history=store, kind="undo",
            undo_of=report.batch_id)
    assert (dir_names(root), file_contents(root)) == before
    return after


@pytest.mark.parametrize("mode", [Mode.PLEX, Mode.ORGANIZE])
def test_full_series(tmp_path: Path, mode: Mode) -> None:
    root = tmp_path / "root"
    write(root, FILES)
    settings = preset()
    if mode is Mode.ORGANIZE:
        (root / "tv").mkdir()
        settings.roots.tv = str(root / "tv")
    after = cycle(root, settings, mode, "dl/Friends" if mode is Mode.PLEX else "tv/Friends")
    print(mode, sorted(after))
    base = "dl" if mode is Mode.PLEX else "tv"
    assert {f"{base}/{S1}/01 - 01.mkv", f"{base}/{S1}/01 - 01.fr.srt",
            f"{base}/{S1}/01 - 03 - Le lancer de poids.avi", f"{base}/{S1}/01 - 02.en.ass",
            f"{base}/Friends/Saison 02/02 - 03.mkv", f"{base}/Friends/Saison 02/02 - 12-E13.mkv",
            f"{base}/Friends/Saison 03/03 - 02 - Celui qui cherche.avi"} <= after


@pytest.mark.parametrize("separator", ["space", "dot"])
def test_reading_back(tmp_path: Path, separator: str) -> None:
    sep = "." if separator == "dot" else " - "
    folder = tmp_path / "dl" / "Friends" / "Saison 01"
    names = [sep.join(["01", "01", "The Interview".replace(" ", "." if separator == "dot" else " ")]),
             sep.join(["01", "02"]), sep.join(["01", "03-E04", "Trailer"])]
    write(folder, [n + ".mkv" for n in names] + [names[0] + ".fr.srt"])
    settings = preset()
    settings.clean.word_separator = separator
    result = make_plan([tmp_path / "dl" / "Friends"], settings, Mode.PLEX)
    assert result.plan.operations == []
    videos = sorted((i for i in result.scan.items if i.source.suffix == ".mkv"), key=lambda i: i.source)
    assert [(v.media_type, v.release.season, v.release.episodes, v.release.episode_title) for v in videos] == [
        (MediaType.EPISODE, 1, [1], "The Interview"), (MediaType.EPISODE, 1, [2], None),
        (MediaType.EPISODE, 1, [3, 4], "Trailer")]


def test_film_named_with_numbers_is_untouched(tmp_path: Path) -> None:
    write(tmp_path, ["dl/2001 - A Space Odyssey (1968).mkv", "dl/Saison 02/01 - 01.mkv"])
    result = make_plan([tmp_path / "dl"], preset(), Mode.PLEX)
    assert {i.media_type for i in result.scan.items if not i.is_dir} == {MediaType.MOVIE}


def test_collision_is_reported(tmp_path: Path) -> None:
    write(tmp_path, ["dl/Friends/Friends.S01E01.720p.mkv", "dl/Friends/Friends.S01E01.1080p.mkv"])
    result = make_plan([tmp_path / "dl" / "Friends"], preset(), Mode.PLEX)
    assert result.plan.blocking_ops()
    execute(result.plan, preset(), history=HistoryStore())
    assert sorted(p.read_text() for p in tmp_path.rglob("*.mkv")) == [
        "dl/Friends/Friends.S01E01.1080p.mkv", "dl/Friends/Friends.S01E01.720p.mkv"]


def test_cli_preset(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from cleanname.cli import main

    write(tmp_path, ["dl/Friends/Friends.S01E01.mkv"])
    assert main(["plan", str(tmp_path / "dl" / "Friends"), "--mode", "plex", "--preset", "seasons",
                 "--offline"]) == 0
    assert "Saison 01/01 - 01.mkv" in capsys.readouterr().out


def test_single_season_show_folder_gets_a_season_folder(tmp_path: Path) -> None:
    write(tmp_path, ["dl/Friends (1994)/Friends.S01E01.mkv", "dl/Friends (1994)/Friends.S01E02.mkv"])
    result = make_plan([tmp_path / "dl" / "Friends (1994)"], preset(), Mode.PLEX)
    assert execute(result.plan, preset(), history=HistoryStore()).summary()["failed"] == 0
    assert sorted(p.name for p in (tmp_path / "dl/Friends (1994)/Saison 01").iterdir()) == [
        "01 - 01.mkv", "01 - 02.mkv"]
