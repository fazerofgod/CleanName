"""Setting ``naming.movie_folders`` ("One folder per movie"): off = loose movies renamed in place."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from cleanname.core.analysis_cache import config_fingerprint
from cleanname.core.config import Settings, load_settings, save_settings
from cleanname.core.models import Mode
from cleanname.core.session import Session

DUNE = "Dune.2021.2160p.BluRay.x264-GRP"
M1917 = "1917.2019.1080p.BluRay.x264-GRP"
MATRIX = "The.Matrix.1999.1080p.BluRay.x264-GRP"


def plan_for(tmp_path: Path, tree: dict[str, int], *, folders: bool = False):
    root = tmp_path / "root"
    for rel, size in tree.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((rel.encode() * (size // len(rel) + 1))[:size])
    settings = Settings()
    settings.naming.movie_folders = folders
    session = Session(settings, Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([root / "dl"])
    assert session.verify().added
    plan = session.refresh_plan()
    ops = {str(o.source.relative_to(root)): str(o.target.relative_to(root)) for o in plan.operations}
    return ops, plan, root


def test_loose_movies_renamed_in_place(tmp_path: Path) -> None:
    ops, plan, _ = plan_for(tmp_path, {f"dl/{DUNE}.mkv": 40, f"dl/{M1917}.mkv": 50})
    assert ops == {f"dl/{DUNE}.mkv": "dl/Dune (2021).mkv", f"dl/{M1917}.mkv": "dl/1917 (2019).mkv"}
    assert not plan.dirs_to_create


def test_setting_on_creates_folders(tmp_path: Path) -> None:
    ops, plan, _ = plan_for(tmp_path, {f"dl/{M1917}.mkv": 50}, folders=True)
    assert ops == {f"dl/{M1917}.mkv": "dl/1917 (2019)/1917 (2019).mkv"}
    assert plan.dirs_to_create


def test_movie_alone_in_its_folder_unchanged(tmp_path: Path) -> None:
    on, _, _ = plan_for(tmp_path / "a", {f"dl/{MATRIX}/{MATRIX}.mkv": 40}, folders=True)
    off, plan, _ = plan_for(tmp_path / "b", {f"dl/{MATRIX}/{MATRIX}.mkv": 40})
    assert off == on
    assert off[f"dl/{MATRIX}"] == "dl/The Matrix (1999)"
    assert off[f"dl/{MATRIX}/{MATRIX}.mkv"] == f"dl/{MATRIX}/The Matrix (1999).mkv"


def test_pack_folder_renamed_in_place(tmp_path: Path) -> None:
    ops, plan, _ = plan_for(tmp_path, {f"dl/Pack/{DUNE}.mkv": 40, f"dl/Pack/{M1917}.mkv": 50})
    assert ops == {f"dl/Pack/{DUNE}.mkv": "dl/Pack/Dune (2021).mkv",
                   f"dl/Pack/{M1917}.mkv": "dl/Pack/1917 (2019).mkv"}
    assert not plan.dirs_to_create


def test_loose_movie_sidecars_follow(tmp_path: Path) -> None:
    ops, _, _ = plan_for(tmp_path, {
        f"dl/{M1917}.mkv": 50, f"dl/{M1917}.fr.srt": 10, f"dl/{M1917}.nfo": 5})
    assert ops == {f"dl/{M1917}.mkv": "dl/1917 (2019).mkv",
                   f"dl/{M1917}.fr.srt": "dl/1917 (2019).fr.srt",
                   f"dl/{M1917}.nfo": "dl/1917 (2019).nfo"}


def test_loose_versions_side_by_side(tmp_path: Path) -> None:
    ops, plan, _ = plan_for(tmp_path, {
        "dl/1917.2019.1080p.BluRay-GRP.mkv": 80, "dl/1917.2019.720p.WEB-GRP.mkv": 30})
    assert sorted(ops.values()) == ["dl/1917 (2019) - 1080p.mkv", "dl/1917 (2019) - 720p.mkv"]
    assert not plan.dirs_to_create


def test_existing_library_folder_not_used(tmp_path: Path) -> None:
    ops, plan, _ = plan_for(tmp_path, {f"dl/{M1917}.mkv": 50, "dl/1917 (2019)/1917 (2019).mkv": 60})
    assert ops[f"dl/{M1917}.mkv"] == "dl/1917 (2019).mkv"
    assert not plan.dirs_to_create


def test_series_unchanged(tmp_path: Path) -> None:
    tree = {"dl/Breaking.Bad.S02.1080p.BluRay.x264-GRP/Breaking.Bad.S02E03.1080p.BluRay.x264-GRP.mkv": 9}
    off, _, _ = plan_for(tmp_path / "a", tree)
    on, _, _ = plan_for(tmp_path / "b", tree, folders=True)
    assert off == on


def test_setting_persists_and_changes_fingerprint(tmp_path: Path) -> None:
    settings = Settings()
    assert settings.naming.movie_folders is True
    before = config_fingerprint(settings)
    settings.naming = dataclasses.replace(settings.naming, movie_folders=False)
    assert config_fingerprint(settings) != before
    path = tmp_path / "settings.json"
    save_settings(settings, path)
    assert '"movie_folders": false' in path.read_text().replace('":false', '": false')
    assert load_settings(path).naming.movie_folders is False


def test_dialog_checkbox_round_trips(qtbot) -> None:
    from cleanname.core.config import NamingSettings
    from cleanname.ui.naming_dialog import NamingDialog

    dialog = NamingDialog(NamingSettings(movie_folders=False), "space")
    qtbot.addWidget(dialog)
    assert not dialog.folders_check.isChecked()
    assert not dialog.edits["movie_folder"].isEnabled()
    assert dialog.naming().movie_folders is False
    dialog.folders_check.setChecked(True)
    assert dialog.edits["movie_folder"].isEnabled()
    assert dialog.naming().movie_folders is True
