"""on_disk_path: recover the on-disk spelling (NFD on SMB) of a path handed out in NFC by a drop."""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path

from cleanname.core.ondisk import on_disk_path

NFC = lambda s: unicodedata.normalize("NFC", s)  # noqa: E731
NFD = lambda s: unicodedata.normalize("NFD", s)  # noqa: E731


def _fake_fs(monkeypatch, tree: dict[str, list[str]]) -> None:
    """A normalization-sensitive file system: ``tree`` maps a directory to its (NFD) entry names."""
    existing = {"/"}
    for parent, names in tree.items():
        existing.add(parent)
        existing.update(f"{parent.rstrip('/')}/{n}" for n in names)
    monkeypatch.setattr(os.path, "lexists", lambda p: str(p) in existing)

    def listdir(p):
        if str(p) not in tree:
            raise FileNotFoundError(p)
        return list(tree[str(p)])

    monkeypatch.setattr(os, "listdir", listdir)


def test_existing_path_is_returned_as_is(monkeypatch) -> None:
    _fake_fs(monkeypatch, {"/Volumes": ["Films"], "/Volumes/Films": [NFD("Amélie.mkv")]})
    assert on_disk_path(Path(NFD("/Volumes/Films/Amélie.mkv"))) == Path(NFD("/Volumes/Films/Amélie.mkv"))


def test_nfc_spelling_is_recovered_as_nfd(monkeypatch) -> None:
    _fake_fs(monkeypatch, {"/Volumes": ["Films"], "/Volumes/Films": [NFD("Amélie.mkv")]})
    got = on_disk_path(Path(NFC("/Volumes/Films/Amélie.mkv")))
    assert str(got) == NFD("/Volumes/Films/Amélie.mkv")


def test_mixed_spelling_is_resolved_component_by_component(monkeypatch) -> None:
    # parent is NFC on disk, the file is NFD: neither whole-path form exists
    _fake_fs(monkeypatch, {"/Volumes": ["Films"], "/Volumes/Films": [NFC("Été")],
                           "/Volumes/Films/" + NFC("Été"): [NFD("Amélie.mkv")]})
    got = on_disk_path(Path(NFD("/Volumes/Films/Été/") + NFC("Amélie.mkv")))
    assert str(got) == "/Volumes/Films/" + NFC("Été") + "/" + NFD("Amélie.mkv")


def test_nothing_matching_returns_the_original(monkeypatch) -> None:
    _fake_fs(monkeypatch, {"/Volumes": ["Films"], "/Volumes/Films": ["a.mkv"]})
    path = Path("/Volumes/Films/missing.mkv")
    assert on_disk_path(path) == path
    assert on_disk_path(Path("/nowhere/x")) == Path("/nowhere/x")


def test_add_paths_uses_the_on_disk_spelling(tmp_path: Path, monkeypatch) -> None:
    from cleanname.core.config import Settings
    from cleanname.core.session import Session

    real = tmp_path / "Heat.1995.1080p.BluRay-GRP.mkv"
    real.write_bytes(b"x")
    seen: list[Path] = []
    import cleanname.core.session as session_mod

    real_scan = session_mod.scan
    monkeypatch.setattr(session_mod, "on_disk_path", lambda p: real)
    monkeypatch.setattr(session_mod, "scan", lambda paths, *a, **k: seen.extend(paths) or real_scan(paths, *a, **k))
    result = Session(Settings(), settings_file=tmp_path / "s.json").add_paths([tmp_path / "ghost.mkv"])
    assert seen == [real] and len(result.items) == 1
