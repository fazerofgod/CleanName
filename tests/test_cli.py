from __future__ import annotations

import json
from pathlib import Path

import pytest

from cleanname.cli import main
from helpers import REALISTIC_TREE, make_tree, snapshot_tree

MS = "The.Matrix.1999.1080p.BluRay.x264-GROUP"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    make_tree(tmp_path, REALISTIC_TREE)
    return tmp_path


def _args(root: Path, *extra: str) -> list[str]:
    return ["plan", str(root / "downloads"), "--movies-root", str(root / "library/Movies"),
            "--tv-root", str(root / "library/TV Shows"), *extra]


def test_plan_json_organize(root: Path, capsys: pytest.CaptureFixture[str],
                            _isolated_home: Path) -> None:
    before = snapshot_tree(root)
    assert main(_args(root, "--mode", "organize", "--json")) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["mode"] == "organize"
    targets = {Path(o["source"]).name: o["target"] for o in data["plan"]["operations"]}
    assert targets[f"{MS}.mkv"] == str(root / "library/Movies/The Matrix (1999)/The Matrix (1999).mkv")
    assert data["summary"]["total"] == 9
    assert any(i["status"] == "error" for i in data["items"])
    assert snapshot_tree(root) == before
    # No settings or logs written: only the parse cache (a pure cache, never media) may appear.
    written = [p.name for p in _isolated_home.rglob("*") if p.is_file()] if _isolated_home.exists() else []
    assert all(n.startswith("parse_cache.sqlite") for n in written), written


def test_plan_text_clean(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(_args(root, "--mode", "clean", "--depth", "1")) == 0
    out = capsys.readouterr().out
    assert "[x]" in out and "->" in out and "Summary:" in out
    assert "Frieren" in out and "[ ]" in out  # ambiguous item unchecked


def test_plan_rename_with_rules_file(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rules = root / "rules.json"
    rules.write_text(json.dumps([{"kind": "replace", "find": "notes", "replace": "memo"}]))
    assert main(_args(root, "--mode", "rename", "--rules", str(rules), "--json")) == 0
    data = json.loads(capsys.readouterr().out)
    (op,) = [o for o in data["plan"]["operations"] if o["source"].endswith("notes.txt")]
    assert op["target"].endswith("memo.txt")
    assert not (root / "downloads/memo.txt").exists()
