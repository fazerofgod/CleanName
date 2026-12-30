from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from cleanname.core.config import (
    Settings, app_support_dir, history_dir, load_settings, logs_dir, save_settings, settings_path,
)


def test_defaults() -> None:
    s = Settings()
    assert s.version == 5 and s.verify_shortcuts_on_startup and s.default_mode == "clean" and s.review_threshold == 0.6
    assert s.scan.max_depth == 3 and s.scan.max_items == 2000
    assert s.scan.folder_drop_behavior["organize"] == "contents"
    assert "mkv" in s.extensions.video and s.extensions.metadata == ["nfo"]
    assert s.clean.colon_replacement == " - " and s.execution.verify == "hash"
    assert s.metadata.online_enabled is False
    assert Settings().scan.exclude_patterns is not s.scan.exclude_patterns


def test_load_missing_returns_defaults() -> None:
    assert load_settings() == Settings()


def test_roundtrip() -> None:
    s = Settings()
    s.default_mode = "organize"
    s.roots.movies = "/Volumes/Media/Movies"
    s.scan.exclude_patterns.append("*.bak")
    s.rename_presets["p"] = [{"op": "x"}]
    save_settings(s)
    assert load_settings() == s


def test_partial_file_completed() -> None:
    p = settings_path()
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"default_mode": "rename", "scan": {"max_depth": 5}, "unknown": 1,
                             "roots": {"tv": "/tv", "bogus": 2}}))
    s = load_settings()
    assert s.default_mode == "rename" and s.scan.max_depth == 5 and s.roots.tv == "/tv"
    assert s.scan.max_items == 2000 and s.clean.portable_names is True


def test_corrupt_json(caplog: pytest.LogCaptureFixture) -> None:
    p = settings_path()
    p.parent.mkdir(parents=True)
    p.write_text("{not json")
    with caplog.at_level(logging.WARNING):
        s = load_settings()
    assert s == Settings()
    assert not p.exists()
    assert len(list(p.parent.glob("settings.json.corrupt-*"))) == 1
    assert "Corrupt" in caplog.text


def test_invalid_types_use_defaults(caplog: pytest.LogCaptureFixture) -> None:
    p = settings_path()
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"review_threshold": "high", "scan": {"max_depth": True,
                 "exclude_patterns": [1, 2]}, "clean": "oops", "version": 2}))
    with caplog.at_level(logging.WARNING):
        s = load_settings()
    assert s.review_threshold == 0.6 and s.scan.max_depth == 3
    assert s.scan.exclude_patterns == Settings().scan.exclude_patterns
    assert s.clean == Settings().clean and s.version == 5
    assert "Invalid type" in caplog.text


def test_int_accepted_for_float() -> None:
    p = settings_path()
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"review_threshold": 1}))
    assert load_settings().review_threshold == 1.0


def test_atomic_write_leaves_no_temp_file() -> None:
    save_settings(Settings())
    save_settings(Settings())
    assert [f.name for f in settings_path().parent.iterdir()] == ["settings.json"]


def test_atomic_write_failure_keeps_original(monkeypatch: pytest.MonkeyPatch) -> None:
    save_settings(Settings())
    before = settings_path().read_text()

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("fail")

    monkeypatch.setattr("cleanname.core.config.os.replace", boom)
    s = Settings()
    s.default_mode = "rename"
    with pytest.raises(OSError):
        save_settings(s)
    assert settings_path().read_text() == before
    assert [f.name for f in settings_path().parent.iterdir()] == ["settings.json"]


def test_home_isolation_and_no_creation(tmp_path: Path) -> None:
    home = tmp_path / "cleanname_home"
    assert app_support_dir() == home
    assert logs_dir() == home / "logs"
    assert settings_path() == home / "settings.json"
    assert history_dir() == home / "history"
    assert not home.exists()


def test_default_locations_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLEANNAME_HOME")
    assert app_support_dir() == Path.home() / "Library" / "Application Support" / "CleanName"
    assert logs_dir() == Path.home() / "Library" / "Logs" / "CleanName"


def test_migration_v1_turns_startup_check_on_once() -> None:
    p = settings_path()
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"version": 1, "verify_shortcuts_on_startup": False, "default_mode": "plex"}))
    s = load_settings()
    assert s.verify_shortcuts_on_startup is True and s.version == 5 and s.default_mode == "plex"
    assert json.loads(p.read_text())["version"] == 5  # persisted: applied only once
    s.verify_shortcuts_on_startup = False  # the user unticks the box in Settings
    save_settings(s)
    assert load_settings().verify_shortcuts_on_startup is False


def test_migration_skipped_for_v2_and_applies_without_version() -> None:
    p = settings_path()
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"version": 2, "verify_shortcuts_on_startup": False}))
    assert load_settings().verify_shortcuts_on_startup is False
    p.write_text(json.dumps({"verify_shortcuts_on_startup": False}))
    assert load_settings().verify_shortcuts_on_startup is True


def test_preferences_collections_group(qtbot) -> None:
    from cleanname.ui.preferences_dialog import PreferencesDialog

    dialog = PreferencesDialog(Settings(), neurelease_available=False)
    qtbot.addWidget(dialog)
    assert dialog.result_settings().collections == Settings().collections
    dialog.collection_mode_combo.setCurrentIndex(dialog.collection_mode_combo.findData("sequels"))
    dialog.collection_sort_combo.setCurrentIndex(dialog.collection_sort_combo.findData("date"))
    result = dialog.result_settings().collections
    assert (result.mode, result.sort) == ("sequels", "date")


def test_migration_v4_turns_collections_on_once(tmp_path: Path) -> None:
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"version": 4, "collections": {"mode": "off"}}))
    s = load_settings(p)
    assert s.collections.mode == "sequels"
    s.collections.mode = "off"  # the user turns it off: kept from now on
    save_settings(s, p)
    assert load_settings(p).collections.mode == "off"
    p.write_text(json.dumps({"version": 4, "collections": {"mode": "distributor"}}))
    assert load_settings(p).collections.mode == "distributor"
