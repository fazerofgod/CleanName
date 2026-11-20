"""Word separator option (clean.word_separator): dots instead of spaces in generated names."""

from __future__ import annotations

from pathlib import Path

from cleanname.core.analysis_cache import config_fingerprint
from cleanname.core.cleaner import clean_name
from cleanname.core.config import LibraryRoots, Settings
from cleanname.core.formatting import apply_word_separator
from cleanname.core.history import HistoryStore
from cleanname.core.library import LibraryIndex
from cleanname.core.models import (
    ExtraCategory, ExtraInfo, ExtraScope, MediaType, Mode, ReleaseInfo, SidecarInfo,
)
from cleanname.core.plex import build_episode_target, build_extra_target, build_movie_target
from cleanname.core.session import Session

ROOTS = LibraryRoots(movies="/lib/Movies", tv="/lib/TV Shows")
EMPTY = LibraryIndex.from_folder_names([], [])


def dots() -> Settings:
    s = Settings()
    s.clean.word_separator = "dot"
    return s


def test_apply_word_separator() -> None:
    assert apply_word_separator("A  B - C (2000)", "dot") == "A.B.C.(2000)"
    assert apply_word_separator("Mr. Robot (2015)", "dot") == "Mr.Robot.(2015)"
    assert apply_word_separator("A B", "space") == "A B"
    assert apply_word_separator("{edition-Director's Cut}", "dot") == "{edition-Director's.Cut}"


def test_clean_movie_episode_and_subtitle() -> None:
    s = dots()
    assert clean_name("The.Matrix.1999.1080p.BluRay.x264-GRP.mkv", settings=s).new_name == \
        "The.Matrix.(1999).mkv"
    ep = clean_name("Breaking.Bad.S02E03.720p.mkv", settings=s).new_name
    assert ep == "Breaking.Bad.S02E03.mkv"
    sub = clean_name("The.Matrix.1999.1080p.en.srt", settings=s).new_name
    assert sub == "The.Matrix.(1999).en.srt"
    folder = clean_name("The.Matrix.1999.1080p", is_dir=True, settings=s).new_name
    assert folder == "The.Matrix.(1999)"


def test_idempotent_in_dot_mode() -> None:
    s = dots()
    for name, is_dir in (("The.Matrix.(1999).mkv", False), ("The.Matrix.(1999)", True),
                         ("Breaking.Bad.(2008).S02E03.Bit.by.a.Dead.Bee.mkv", False),
                         ("The.Matrix.(1999).en.srt", False)):
        assert not clean_name(name, is_dir=is_dir, settings=s).changed, name


def test_plex_targets_in_dot_mode() -> None:
    s = dots()
    movie = ReleaseInfo(media_type=MediaType.MOVIE, title="The Matrix", year=1999, edition="Director's Cut")
    t = build_movie_target(movie, ".mkv", roots=ROOTS, library=EMPTY, settings=s)
    assert t.folders == ["The.Matrix.(1999)"]
    assert t.filename == "The.Matrix.(1999).{edition-Director's.Cut}.mkv"
    release = ReleaseInfo(media_type=MediaType.EPISODE, title="Breaking Bad", year=2008, season=2,
                          episodes=[3], episode_title="Bit by a Dead Bee")
    t = build_episode_target(release, ".mkv", roots=ROOTS, library=EMPTY, settings=s)
    # Plex needs the English word "Season" + number: the season folder keeps its space
    assert t.folders == ["Breaking.Bad.(2008)", "Season 02"]
    assert t.filename == "Breaking.Bad.(2008).S02E03.Bit.by.a.Dead.Bee.mkv"
    extra = ExtraInfo(category=ExtraCategory.BEHINDTHESCENES, scope=ExtraScope.MOVIE, confidence=1.0, reason="t")
    t = build_extra_target(movie, extra, ".mkv", "x", context=movie, roots=ROOTS, library=EMPTY,
                           settings=s)
    assert t.folders[0] == "The.Matrix.(1999)" and t.filename == "X.mkv"
    inline = ExtraInfo(category=ExtraCategory.BEHINDTHESCENES, scope=ExtraScope.EPISODE, confidence=1.0, reason="t")
    t = build_extra_target(release, inline, ".mkv", "Making Of", context=release, roots=ROOTS,
                           library=EMPTY, settings=s, episode_stem="Breaking Bad (2008) - S02E03")
    assert t.filename == "Breaking.Bad.(2008).S02E03-behindthescenes.mkv"


def test_setting_changes_fingerprint() -> None:
    assert config_fingerprint(Settings()) != config_fingerprint(dots())


def test_plex_session_dot_mode_is_idempotent(tmp_path: Path) -> None:
    root = tmp_path / "dl"
    movie = root / "The.Matrix.1999.1080p.BluRay.x264-GRP"
    movie.mkdir(parents=True)
    (movie / "The.Matrix.1999.1080p.BluRay.x264-GRP.mkv").write_bytes(b"1" * 10)
    (movie / "The.Matrix.1999.1080p.BluRay.x264-GRP.en.srt").write_bytes(b"2" * 5)
    session = Session(dots(), Mode.PLEX, settings_file=tmp_path / "s.json")
    session.set_bookmarks([root])
    session.verify()
    session.apply(HistoryStore(tmp_path / "h"))
    names = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    assert names == ["The.Matrix.(1999)/The.Matrix.(1999).en.srt",
                     "The.Matrix.(1999)/The.Matrix.(1999).mkv"]
    session.verify()
    assert session.pending_count == 0


def test_setting_is_persisted_and_exposed_in_preferences(tmp_path: Path, qtbot) -> None:
    from cleanname.core.config import load_settings, save_settings
    from cleanname.ui.preferences_dialog import PreferencesDialog
    path = tmp_path / "settings.json"
    save_settings(dots(), path)
    assert load_settings(path).clean.word_separator == "dot"
    dialog = PreferencesDialog(load_settings(path))
    qtbot.addWidget(dialog)
    assert dialog.separator_combo.currentData() == "dot"
    dialog.separator_combo.setCurrentIndex(0)
    assert dialog.result_settings().clean.word_separator == "space"
