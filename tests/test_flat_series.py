"""Flat series folder: episodes of several seasons directly in the show folder."""

from __future__ import annotations

from pathlib import Path

from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode
from cleanname.core.session import Session


def _tree(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() + ("/" if p.is_dir() else "") for p in root.rglob("*")}


def _session(tmp_path: Path, files: list[str]) -> tuple[Session, Path]:
    dl = tmp_path / "dl"
    dl.mkdir()
    for rel in files:
        p = dl / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    session = Session(Settings(), Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([dl])
    session.verify()
    return session, dl


def _final(tmp_path: Path, files: list[str]) -> tuple[Session, Path, set[str]]:
    session, dl = _session(tmp_path, files)
    assert session.apply(HistoryStore(tmp_path / "history")) is not None
    return session, dl, _tree(dl)


def test_he_oua_oua_flat(tmp_path: Path, qapp) -> None:
    show = "HE, OUA-OUA"
    files = [f"{show}/{show} S01-0{n}.mkv" for n in range(1, 7)]
    files += [f"{show}/{show} S02-0{n}.mkv" for n in range(1, 4)]
    files += [f"{show}/{show} S01-01.fr.srt", f"{show}/{show} S02-03.fr.srt"]
    session, dl, tree = _final(tmp_path, files)
    expected = {f"{show}/", f"{show}/{show} - Saison 1/", f"{show}/{show} - Saison 2/"}
    expected |= {f"{show}/{show} - Saison 1/{show} - S01E0{n}.mkv" for n in range(1, 7)}
    expected |= {f"{show}/{show} - Saison 2/{show} - S02E0{n}.mkv" for n in range(1, 4)}
    expected |= {f"{show}/{show} - Saison 1/{show} - S01E01.fr.srt",
                 f"{show}/{show} - Saison 2/{show} - S02E03.fr.srt"}
    assert tree == expected
    session.verify()
    assert not [i for i in session.items if i.included and i.target_path not in (None, i.source)]


def test_marsupilami_year_folder(tmp_path: Path, qapp) -> None:
    files = [f"Marsupilami (1993)/Marsupilami S01-0{n}.mkv" for n in (1, 2)]
    files += ["Marsupilami (1993)/Marsupilami S02-01.mkv", "Marsupilami (1993)/Marsupilami S02-01.fr.srt"]
    _, _, tree = _final(tmp_path, files)
    base = "Marsupilami (1993)"
    assert tree == {
        f"{base}/", f"{base}/Marsupilami - Saison 1/", f"{base}/Marsupilami - Saison 2/",
        f"{base}/Marsupilami - Saison 1/Marsupilami (1993) - S01E01.mkv",
        f"{base}/Marsupilami - Saison 1/Marsupilami (1993) - S01E02.mkv",
        f"{base}/Marsupilami - Saison 2/Marsupilami (1993) - S02E01.mkv",
        f"{base}/Marsupilami - Saison 2/Marsupilami (1993) - S02E01.fr.srt",
    }
