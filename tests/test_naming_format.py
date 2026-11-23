"""Naming formats: tokens, optional groups, validation, defaults == Plex naming, presets, migration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cleanname.core import naming_format as nf
from cleanname.core.config import NamingSettings, Settings, load_settings
from cleanname.core.formatting import SEASON_DIR_RE, season_dir_number
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode
from cleanname.core.session import Session

FIELDS = {
    "title": "The Matrix: Reloaded", "year": 2003, "edition": "Director's Cut",
    "ids": {"imdb": "tt1", "tmdb": "2", "tvdb": "3"}, "quality_full": "BluRay 1080p",
    "resolution": "1080p", "language": "English", "season": 1, "episodes": [1],
    "episode_title": "Pilot", "absolute": 7,
}


@pytest.fixture(autouse=True)
def _reset_season_patterns():
    nf.activate(None)
    yield
    nf.activate(None)


@pytest.mark.parametrize("template,expected", [
    ("{Movie Title}", "The Matrix: Reloaded"),
    ("{Movie CleanTitle}", "The Matrix Reloaded"),
    ("{Series Title}|{Series CleanTitle}", "The Matrix: Reloaded|The Matrix Reloaded"),
    ("{Release Year}", "2003"), ("{Series Year}", "2003"),
    ("{Edition Tags}", "{edition-Director's Cut}"),
    ("{imdb-id}{tmdb-id}{tvdb-id}", "{imdb-tt1}{tmdb-2}{tvdb-3}"),
    ("{Quality Full}|{Resolution}|{Language}", "BluRay 1080p|1080p|English"),
    ("{season}|{season:0}|{season:00}", "1|1|01"),
    ("{episode:00}|{episode:000}", "01|001"),
    ("{Absolute:000}|{Episode Title}", "007|Pilot"),
])
def test_render_every_token(template: str, expected: str) -> None:
    assert nf.render(template, FIELDS) == expected


def test_optional_groups() -> None:
    assert nf.render("S{season:00}{ - Episode Title}", FIELDS) == "S01 - Pilot"
    assert nf.render("S{season:00}{ - Episode Title}", {**FIELDS, "episode_title": None}) == "S01"
    assert nf.render("A{ {Edition Tags}}", FIELDS) == "A {edition-Director's Cut}"
    assert nf.render("A{ {Edition Tags}}", {**FIELDS, "edition": None}) == "A"
    assert nf.render("{Movie Title} ({Release Year})", {"title": "X", "year": None}) == "X"


def test_multi_episode_and_dates() -> None:
    f = {**FIELDS, "episodes": [1, 2]}
    assert nf.render("S{season:00}E{episode:00}", f) == "S01E01-E02"
    assert nf.render("S{season:00}E{episode:000}", f) == "S01E001-E002"


@pytest.mark.parametrize("template,kind,fragment", [
    ("{Movie Titel}", "movie_file", "Unknown token"),
    ("{Movie Title", "movie_file", "closing"),
    ("a/b", "movie_file", "'/'"),
    ("", "movie_file", "empty"),
    ("{Series Title}", "movie_file", "not available"),
    ("Season", "season_folder", "{season"),
    ("{Series Title}", "episode_file", "{episode"),
    ("{Movie Title}{Release Year}", "movie_file", None),
])
def test_validation(template: str, kind: str, fragment: str | None) -> None:
    errors = nf.validate(template, kind)
    if fragment is None:
        assert errors == []
    else:
        assert any(fragment in e for e in errors), errors


def test_defaults_valid_and_templates_fall_back() -> None:
    for kind in nf.KINDS:
        assert nf.validate(nf.DEFAULTS[kind], kind) == []
    naming = NamingSettings(movie_file="{nope}")
    assert nf.template_for(naming, "movie_file") == nf.DEFAULTS["movie_file"]


def test_preview_sanitises_and_separates() -> None:
    from cleanname.core.config import CleanSettings
    out = nf.preview(nf.DEFAULTS, {"movie_file": FIELDS}, CleanSettings())
    assert out["movie_file"] == "The Matrix - Reloaded (2003) {edition-Director's Cut}"
    dots = nf.preview(nf.DEFAULTS, None, CleanSettings(word_separator="dot"))
    assert dots["episode_file"] == "Marsupilami.(1993).S01E01.Pilot"
    assert dots["season_folder"] == "Marsupilami.Saison.1"  # the format names the show: dotted
    assert nf.preview({"movie_file": "{bad}"}, None)["movie_file"] == ""


def test_golden_defaults_reproduce_plex_names() -> None:
    from cleanname.core.formatting import format_movie_stem, format_episode_stem
    n = NamingSettings()
    f = nf.fields_for("Show", 2008, season=2, episodes=[3], episode_title="T")
    assert nf.episode_stem(n, f) == format_episode_stem("Show", 2008, 2, [3], episode_title="T")
    assert nf.episode_stem(n, f, part="1") == format_episode_stem(
        "Show", 2008, 2, [3], episode_title="T", part="1")
    f = nf.fields_for("Show", None, season=1, episodes=[1, 2])
    assert nf.episode_stem(n, f) == format_episode_stem("Show", None, 1, [1, 2])
    m = nf.fields_for("Movie", 1999, edition="Extended")
    assert nf.movie_stem(n, m, part="2", version="1080p") == format_movie_stem(
        "Movie", 1999, edition="Extended", part="2", version="1080p")
    ids = nf.fields_for("Movie", 1999, ids={"tvdb": "3", "imdb": "tt1"})
    assert nf.render_kind(n, "movie_folder", ids) == "Movie (1999) {imdb-tt1} {tvdb-3}"


def test_presets_valid() -> None:
    for preset in nf.PRESETS.values():
        for kind in nf.KINDS:
            assert nf.validate(preset["templates"][kind], kind) == []
    assert nf.plex_warnings(nf.PRESETS["Default"]["templates"]) == []
    assert nf.plex_warnings(nf.PRESETS["Plex (Season 01)"]["templates"]) == []
    assert nf.PRESETS["Plex (Season 01)"]["templates"]["season_folder"] == "Season {season:00}"
    warn = nf.plex_warnings(nf.PRESETS["Compact (Show.Saison1/Show.S01E01)"]["templates"])
    assert any("season folder" in w for w in warn)


def test_season_folder_detection_follows_template() -> None:
    assert season_dir_number("Marsupilami.Saison1") is None
    nf.activate(NamingSettings(season_folder="{Series Title}.Saison{season:0}"))
    assert season_dir_number("Marsupilami.Saison1") == 1
    assert season_dir_number("The Show.Saison12") == 12
    assert SEASON_DIR_RE.match("Season 01") and season_dir_number("Specials") == 0
    assert season_dir_number("Marsupilami (1993)") is None


def _session(tmp_path: Path, naming: NamingSettings) -> tuple[Session, Path]:
    dl = tmp_path / "dl"
    dl.mkdir()
    (dl / "Marsupilami.1993.S01E01.1080p-GRP").mkdir()
    (dl / "Marsupilami.1993.S01E01.1080p-GRP" / "Marsupilami.1993.S01E01.1080p-GRP.mkv").write_bytes(b"x")
    (dl / "Marsupilami.1993.S01E02.mkv").write_bytes(b"y")
    settings = Settings()
    settings.naming = naming
    session = Session(settings, Mode.PLEX, settings_file=tmp_path / "settings.json")
    session.set_bookmarks([dl])
    session.verify()
    return session, dl


def _files(dl: Path) -> set[str]:
    return {p.relative_to(dl).as_posix() for p in dl.rglob("*") if p.is_file()}


def test_compact_preset_apply_and_reverify(tmp_path: Path) -> None:
    templates = nf.PRESETS["Compact (Show.Saison1/Show.S01E01)"]["templates"]
    session, dl = _session(tmp_path, NamingSettings(**templates))
    session.refresh_plan()
    assert session.apply(HistoryStore(tmp_path / "history")) is not None
    assert _files(dl) == {
        "Marsupilami (1993)/Marsupilami.Saison1/Marsupilami.S01E01.mkv",
        "Marsupilami (1993)/Marsupilami.Saison1/Marsupilami.S01E02.mkv"}
    # re-analysis: the Saison folder is a season folder, everything is already compliant
    again = Session(session.settings, Mode.PLEX, settings_file=tmp_path / "settings.json")
    again.set_bookmarks([dl])
    again.verify()
    again.refresh_plan()
    videos = [i for i in again.items if not i.is_dir and i.source.suffix == ".mkv"]
    assert len(videos) == 2 and all(i.target_path == i.source for i in videos)
    assert not again.build_plan().operations or all(
        op.source == op.target for op in again.build_plan().operations)


def test_apply_naming_in_memory_and_restore(tmp_path: Path) -> None:
    session, dl = _session(tmp_path, NamingSettings())
    before = {i.id: i.target_path for i in session.items}
    custom = NamingSettings(episode_file="{Series Title}.S{season:00}E{episode:00}")
    session.apply_naming(custom)
    changed = {i.id: i.target_path for i in session.items}
    assert changed != before
    assert any(p is not None and p.name == "Marsupilami.S01E02.mkv" for p in changed.values())
    session.apply_naming(NamingSettings())
    assert {i.id: i.target_path for i in session.items} == before
    assert load_settings(tmp_path / "settings.json").naming == NamingSettings()  # never saved


def test_settings_migration(tmp_path: Path) -> None:
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"version": 2, "default_mode": "plex"}))
    s = load_settings(p)
    assert s.version == 4 and s.naming == NamingSettings()
    assert json.loads(p.read_text())["naming"]["season_folder"] == "{Series Title} - Saison {season}"
    p.write_text(json.dumps({"version": 2, "naming": {"season_folder": "  ", "movie_file": "{Movie Title}"}}))
    s = load_settings(p)
    assert s.naming.season_folder == "{Series Title} - Saison {season}" and s.naming.movie_file == "{Movie Title}"


def test_migration_v3_new_default_season_folder_unless_customised(tmp_path: Path) -> None:
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"version": 3, "naming": {"season_folder": "Season {season:00}"}}))
    s = load_settings(p)
    assert s.version == 4 and s.naming.season_folder == "{Series Title} - Saison {season}"
    p.write_text(json.dumps({"version": 3, "naming": {"season_folder": "S{season:00}"}}))
    s = load_settings(p)
    assert s.version == 4 and s.naming.season_folder == "S{season:00}"
    assert json.loads(p.read_text())["version"] == 4


@pytest.mark.parametrize("name, number", [
    ("HE, OUA-OUA - Saison 1", 1), ("Marsupilami - Saison 12", 12), ("Show - Season 03", 3),
    ("Season 01", 1), ("Staffel 1", 1), ("Specials", 0)])
def test_season_dir_recognises_show_dash_saison(name: str, number: int) -> None:
    assert season_dir_number(name) == number


def test_season_dir_rejects_non_season_names() -> None:
    assert season_dir_number("Marsupilami (1993)") is None
    assert season_dir_number("Show - Saisonal 1") is None
