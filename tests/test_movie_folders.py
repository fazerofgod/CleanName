"""Organize mode: a movie gets a folder of its own only when other files come with it."""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import make_tree, realistic_settings, rel_ops, run_pipeline

from cleanname.core.models import Mode

DUNE = "Dune.2021.2160p.BluRay-GRP"
HEAT = "Heat.1995.1080p.BluRay.x264-GRP"
MATRIX = "The.Matrix.1999.1080p.BluRay.x264-GROUP"


def _organize(tmp_path: Path, tree: list[str]) -> dict[str, str]:
    make_tree(tmp_path, tree + ["library/Movies/", "library/TV Shows/"])
    _settings, _items, _ctx, plan = run_pipeline(tmp_path, Mode.ORGANIZE, realistic_settings(tmp_path))
    return rel_ops(plan, tmp_path)


def test_a_lone_movie_goes_straight_into_the_movies_root(tmp_path: Path) -> None:
    ops = _organize(tmp_path, [f"downloads/{DUNE}.mkv"])
    assert ops == {f"downloads/{DUNE}.mkv": "library/Movies/Dune (2021).mkv"}


@pytest.mark.parametrize("sidecar", [".en.srt", ".nfo", "-poster.jpg"])
def test_a_movie_with_a_sidecar_gets_a_folder(tmp_path: Path, sidecar: str) -> None:
    ops = _organize(tmp_path, [f"downloads/{DUNE}.mkv", f"downloads/{DUNE}{sidecar}"])
    assert len(ops) == 2
    assert {Path(t).parent.as_posix() for t in ops.values()} == {"library/Movies/Dune (2021)"}
    assert ops[f"downloads/{DUNE}.mkv"] == "library/Movies/Dune (2021)/Dune (2021).mkv"


def test_a_movie_with_extras_gets_a_folder_and_so_do_they(tmp_path: Path) -> None:
    ops = _organize(tmp_path, [f"downloads/{MATRIX}/{MATRIX}.mkv", f"downloads/{MATRIX}/Featurettes/Visual.Effects.mkv"])
    movie = ops[f"downloads/{MATRIX}/{MATRIX}.mkv"]
    extra = ops[f"downloads/{MATRIX}/Featurettes/Visual.Effects.mkv"]
    assert movie == "library/Movies/The Matrix (1999)/The Matrix (1999).mkv"
    assert extra.startswith("library/Movies/The Matrix (1999)/")


def test_a_sample_counts_as_an_associated_file(tmp_path: Path) -> None:
    ops = _organize(tmp_path, [f"downloads/{MATRIX}/{MATRIX}.mkv", f"downloads/{MATRIX}/Sample/the.matrix.1999.sample.mkv"])
    assert ops[f"downloads/{MATRIX}/{MATRIX}.mkv"] == "library/Movies/The Matrix (1999)/The Matrix (1999).mkv"


def test_each_movie_decides_for_itself(tmp_path: Path) -> None:
    ops = _organize(tmp_path, [f"downloads/{DUNE}.mkv", f"downloads/{HEAT}.mkv", f"downloads/{HEAT}.fr.srt"])
    assert ops[f"downloads/{DUNE}.mkv"] == "library/Movies/Dune (2021).mkv"  # alone: no folder
    assert ops[f"downloads/{HEAT}.mkv"] == "library/Movies/Heat (1995)/Heat (1995).mkv"  # its subtitle: a folder
    assert ops[f"downloads/{HEAT}.fr.srt"].startswith("library/Movies/Heat (1995)/")


def test_a_sidecar_of_another_movie_does_not_give_a_folder(tmp_path: Path) -> None:
    ops = _organize(tmp_path, [f"downloads/{DUNE}.mkv", f"downloads/{HEAT}.mkv", f"downloads/{HEAT}.nfo"])
    assert ops[f"downloads/{DUNE}.mkv"] == "library/Movies/Dune (2021).mkv"


def test_a_folder_the_library_already_holds_is_reused(tmp_path: Path) -> None:
    ops = _organize(tmp_path, [f"downloads/{DUNE}.mkv", "library/Movies/Dune (2021)/"])
    assert ops == {f"downloads/{DUNE}.mkv": "library/Movies/Dune (2021)/Dune (2021).mkv"}
