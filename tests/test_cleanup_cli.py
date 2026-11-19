"""CLI tests of ``clean``, ``restore`` and ``history`` (temporary folders only)."""

from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path

import pytest

from cleanname.cli import main
from cleanname.core.config import Settings, save_settings, settings_path

OLD = time.time() - 86400


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "dl"
    for rel in ("R/Movie.mkv", "R/a.url", "R/b.nfo", "R/c.log"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 50)
        os.utime(p, (OLD, OLD))
    return root


def stdin(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))


def test_dry_run_json_writes_nothing(tree: Path, capsys: pytest.CaptureFixture[str], _isolated_home: Path) -> None:
    before = sorted(str(p) for p in tree.rglob("*"))
    assert main(["clean", str(tree), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["dry_run"] is True and data["mode"] == "dry_run" and data["action"] == "quarantine"
    assert {c["name"] for c in data["candidates"]} == {"a.url", "b.nfo", "c.log"}
    assert data["summary"]["level1"] == 2 and data["summary"]["level2"] == 1
    assert data["protected"][0]["name"] == "Movie.mkv"
    assert sorted(str(p) for p in tree.rglob("*")) == before
    assert not _isolated_home.exists()


def test_report_file(tree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "rep.json"
    assert main(["clean", str(tree), "--report", str(out)]) == 0
    assert json.loads(out.read_text())["summary"]["level1"] == 2
    assert "DRY RUN" in capsys.readouterr().out


def test_confirm_yes_then_restore(tree: Path, monkeypatch: pytest.MonkeyPatch,
                                  capsys: pytest.CaptureFixture[str]) -> None:
    stdin(monkeypatch, "y\n")
    assert main(["clean", str(tree), "--confirm"]) == 0
    out = capsys.readouterr().out
    assert "Proceed? [y/N]" in out and "Total: 2 file(s)" in out
    assert not (tree / "R/a.url").exists() and (tree / "R/b.nfo").exists()  # level 1 only
    assert main(["history"]) == 0
    line = capsys.readouterr().out.splitlines()[0]
    batch_id = line.split()[0]
    assert "cleanup" in line
    assert main(["restore", batch_id[:8]]) == 0
    assert (tree / "R/a.url").exists() and (tree / "R/c.log").exists()
    assert not (tree / ".cleanname-quarantine").exists()
    assert main(["restore", batch_id]) == 2  # already restored
    assert "[restored]" in (main(["history"]), capsys.readouterr().out)[1]


def test_confirm_no_changes_nothing(tree: Path, monkeypatch: pytest.MonkeyPatch,
                                    capsys: pytest.CaptureFixture[str], _isolated_home: Path) -> None:
    stdin(monkeypatch, "n\n")
    assert main(["clean", str(tree), "--confirm"]) == 0
    assert "Aborted" in capsys.readouterr().out
    assert (tree / "R/a.url").exists() and not _isolated_home.exists()
    stdin(monkeypatch, "")  # EOF counts as "no"
    assert main(["clean", str(tree), "--confirm", "--level", "all"]) == 0
    assert (tree / "R/b.nfo").exists()


def test_confirm_level_all(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stdin(monkeypatch, "y\n")
    assert main(["clean", str(tree), "--confirm", "--level", "all"]) == 0
    assert not (tree / "R/b.nfo").exists() and (tree / "R/Movie.mkv").exists()


def test_delete_requires_typed_word(tree: Path, monkeypatch: pytest.MonkeyPatch,
                                    capsys: pytest.CaptureFixture[str]) -> None:
    stdin(monkeypatch, "y\nnope\n")
    assert main(["clean", str(tree), "--confirm", "--delete"]) == 0
    assert (tree / "R/a.url").exists() and "Aborted" in capsys.readouterr().out
    stdin(monkeypatch, "y\ndelete\n")
    assert main(["clean", str(tree), "--confirm", "--delete"]) == 0
    assert not (tree / "R/a.url").exists() and not (tree / ".cleanname-quarantine").exists()
    assert main(["history"]) == 0
    batch_id = capsys.readouterr().out.splitlines()[-1].split()[0]
    assert main(["restore", batch_id]) == 1
    assert "cannot be restored" in capsys.readouterr().out


def test_auto_refused_outside_auto_mode(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["clean", str(tree), "--auto"]) == 2
    err = capsys.readouterr().err
    assert "cleanup.mode" in err and "auto" in err
    assert (tree / "R/a.url").exists()


def test_auto_runs_when_enabled(tree: Path) -> None:
    s = Settings()
    s.cleanup.mode = "auto"
    save_settings(s, settings_path())
    assert main(["clean", str(tree), "--auto"]) == 0
    assert not (tree / "R/a.url").exists() and (tree / "R/b.nfo").exists()


def test_refused_root_exit_code(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["clean", "/"]) == 1
    assert "refused" in capsys.readouterr().out


def test_volume_root_refused_by_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                    capsys: pytest.CaptureFixture[str]) -> None:
    from cleanname.core import cleanup as cu
    vol = tmp_path / "Films"
    vol.mkdir()
    (vol / "x.url").write_bytes(b"12345")
    real = os.path.realpath(vol)
    monkeypatch.setattr(cu, "_is_volume_root", lambda r: r == real)
    assert main(["clean", str(vol)]) == 1
    assert "refused" in capsys.readouterr().out and (vol / "x.url").exists()


def test_restore_unknown_batch(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["restore", "deadbeef"]) == 2
    assert "unknown" in capsys.readouterr().err
    assert main(["history"]) == 0
    assert "no batch" in capsys.readouterr().out
