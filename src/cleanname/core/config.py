"""Application settings and standard locations (no directory is created on lookup)."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import tempfile
import types
import typing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from cleanname.core import cleanup_rules as _rules

log = logging.getLogger(__name__)

ENV_HOME = "CLEANNAME_HOME"


def app_support_dir() -> Path:
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env)
    return Path.home() / "Library" / "Application Support" / "CleanName"


def logs_dir() -> Path:
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env) / "logs"
    return Path.home() / "Library" / "Logs" / "CleanName"


def settings_path() -> Path:
    return app_support_dir() / "settings.json"


def history_dir() -> Path:
    return app_support_dir() / "history"


@dataclass(slots=True)
class LibraryRoots:
    movies: str = ""
    tv: str = ""
    downloads: str = ""
    staging: str = ""


def _default_excludes() -> list[str]:
    return [
        ".DS_Store", "._*", ".AppleDouble", "@eaDir", "#recycle", "#snapshot", "$RECYCLE.BIN",
        "*.part", "*.!qB", "*.crdownload", "*.tmp", "*.partial", ".cleanname-partial-*",
    ]


@dataclass(slots=True)
class ScanSettings:
    max_depth: int = 3
    max_items: int = 2000
    follow_symlinks: bool = False
    include_hidden: bool = False
    exclude_patterns: list[str] = field(default_factory=_default_excludes)
    duplicate_check: str = "path"  # path | content
    folder_drop_behavior: dict[str, str] = field(
        default_factory=lambda: {"clean": "both", "rename": "both", "organize": "contents"}
    )


@dataclass(slots=True)
class ExtensionSettings:
    video: list[str] = field(default_factory=lambda: [
        "mkv", "mp4", "m4v", "avi", "mov", "wmv", "ts", "m2ts",
        "mpg", "mpeg", "webm", "flv", "ogm", "divx",
    ])
    subtitle: list[str] = field(default_factory=lambda: [
        "srt", "ass", "ssa", "vtt", "sub", "idx", "smi", "sup",
    ])
    metadata: list[str] = field(default_factory=lambda: ["nfo"])
    image: list[str] = field(default_factory=lambda: ["jpg", "jpeg", "png", "webp", "tbn"])


@dataclass(slots=True)
class CleanSettings:
    title_case: str = "auto"  # auto | preserve | title
    portable_names: bool = True
    colon_replacement: str = " - "
    word_separator: str = "space"  # space | dot
    keep_edition_tags: bool = True
    keep_quality_suffix: bool = False
    clean_unknown_files: bool = False


@dataclass(slots=True)
class ExtrasSettings:
    enabled: bool = True
    keyword_requires_review: bool = True


@dataclass(slots=True)
class ExecutionSettings:
    verify: str = "hash"  # size | hash
    remove_empty_source_dirs: bool = False


@dataclass(slots=True)
class MetadataSettings:
    online_enabled: bool = False
    language: str = "fr-FR"
    replace_episode_titles: bool = False


ENV_TMDB_TOKEN = "CLEANNAME_TMDB_TOKEN"


def _tmdb_token_path() -> Path:
    return app_support_dir() / "tmdb_token"


def tmdb_token() -> str:
    """The TMDB v4 token: environment variable, else its own file; "" when there is none.
    Never part of the settings, never logged."""
    text = os.environ.get(ENV_TMDB_TOKEN, "").strip()
    if not text:
        try:
            text = _tmdb_token_path().read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""
    return text


def save_tmdb_token(text: str) -> None:
    """Atomically store the token readable by the user only; empty removes the file."""
    path = _tmdb_token_path()
    text = text.strip()
    if not text:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmdb_token.")  # created 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


@dataclass(slots=True)
class ParsingSettings:
    second_opinion: bool = True  # neurelease cross-check (no effect when it is not installed)


@dataclass(slots=True)
class CleanupCategorySettings:
    """One cleanup category: ``enabled`` = detected and shown, ``auto`` = eligible to auto mode."""

    enabled: bool = True
    auto: bool = False
    extensions: list[str] = field(default_factory=list)  # lower case, no dot
    names: list[str] = field(default_factory=list)  # exact file names (case-insensitive)


def _category(name: str) -> CleanupCategorySettings:
    d = _rules.CATEGORIES[name]
    return CleanupCategorySettings(d.enabled, d.auto, list(d.extensions), list(d.names))


def _cat_field(name: str):  # noqa: ANN202
    return field(default_factory=lambda: _category(name))


@dataclass(slots=True)
class CleanupCategories:
    """Settings of every category (level 1 first); defaults come from ``cleanup_rules``."""

    system_files: CleanupCategorySettings = _cat_field("system_files")
    web_shortcuts: CleanupCategorySettings = _cat_field("web_shortcuts")
    release_checks: CleanupCategorySettings = _cat_field("release_checks")
    logs: CleanupCategorySettings = _cat_field("logs")
    text_metadata: CleanupCategorySettings = _cat_field("text_metadata")
    images: CleanupCategorySettings = _cat_field("images")
    parity: CleanupCategorySettings = _cat_field("parity")
    torrents: CleanupCategorySettings = _cat_field("torrents")
    samples: CleanupCategorySettings = _cat_field("samples")
    proofs_screens: CleanupCategorySettings = _cat_field("proofs_screens")
    promo_names: CleanupCategorySettings = _cat_field("promo_names")


@dataclass(slots=True)
class CleanupSettings:
    """Junk-file cleanup. ``max_depth`` (0 = unlimited) is independent of ``scan.max_depth``."""

    max_depth: int = 0  # 0 = unlimited
    max_entries: int = 200_000  # safety cap on examined entries (0 = no cap); beyond: partial report

    mode: str = _rules.DEFAULT_MODE  # dry_run | confirm | auto
    action: str = _rules.DEFAULT_ACTION  # quarantine | delete
    quarantine_dir_name: str = _rules.QUARANTINE_DIR_NAME
    recent_seconds: int = _rules.RECENT_SECONDS
    partial_markers: list[str] = field(default_factory=lambda: list(_rules.PARTIAL_MARKERS))
    extra_excludes: list[str] = field(default_factory=list)  # fnmatch patterns
    strong_patterns: list[str] = field(default_factory=lambda: list(_rules.STRONG_PATTERNS))
    weak_patterns: list[str] = field(default_factory=lambda: list(_rules.WEAK_PATTERNS))
    sample_folders: list[str] = field(default_factory=lambda: list(_rules.SAMPLE_FOLDERS))
    proof_folders: list[str] = field(default_factory=lambda: list(_rules.PROOF_FOLDERS))
    screenshot_folders: list[str] = field(default_factory=lambda: list(_rules.SCREENSHOT_FOLDERS))
    categories: CleanupCategories = field(default_factory=CleanupCategories)


_IDS = "{ {imdb-id}}{ {tmdb-id}}{ {tvdb-id}}"


@dataclass(slots=True)
class NamingSettings:
    """Name formats (see ``core/naming_format``); the defaults reproduce the Plex naming."""

    movie_folder: str = "{Movie Title} ({Release Year})" + _IDS
    movie_file: str = "{Movie Title} ({Release Year}){ {Edition Tags}}"
    series_folder: str = "{Series Title} ({Series Year})" + _IDS
    season_folder: str = "{Series Title} - Saison {season}"
    episode_file: str = (
        "{Series Title} ({Series Year}) - S{season:00}E{episode:00}{ - Episode Title}")
    #: False: a loose movie is only renamed where it is (no ``Title (Year)/`` folder is created)
    movie_folders: bool = True


@dataclass(slots=True)
class CollectionSettings:
    """Optional ``… Collection`` folders for movies (see ``core/film_collections``)."""

    mode: str = "sequels"  # off | sequels | distributor (anything else: off)
    sort: str = "name"  # name | date (anything else: name)
    overrides: dict[str, str] = field(default_factory=dict)  # "Title (Year)" or "Title" -> collection
    studios: dict[str, str] = field(default_factory=dict)  # studio alias -> label

    @property
    def active(self) -> bool:
        return self.mode in ("sequels", "distributor")


@dataclass(slots=True)
class WatchSettings:
    """Watched folders (see ``core/watch``). A folder is a mapping: ``path``, ``type``,
    ``destination``, ``collections``, ``preset``, ``enabled``; validated by ``watch.parse_folders``."""

    folders: list[dict] = field(default_factory=list)
    interval_seconds: int = 10
    grace_seconds: int = 60
    max_queue: int = 100
    max_attempts: int = 3


SETTINGS_VERSION = 5  # 2: verify_shortcuts_on_startup on by default; 3: ``naming`` section; 4: new default season folder;
# 5: films grouped by collection by default


@dataclass(slots=True)
class Settings:
    version: int = SETTINGS_VERSION
    default_mode: str = "clean"
    review_threshold: float = 0.6
    ambiguous_behavior: str = "ask"  # ask | skip | include
    roots: LibraryRoots = field(default_factory=LibraryRoots)
    scan: ScanSettings = field(default_factory=ScanSettings)
    extensions: ExtensionSettings = field(default_factory=ExtensionSettings)
    clean: CleanSettings = field(default_factory=CleanSettings)
    extras: ExtrasSettings = field(default_factory=ExtrasSettings)
    execution: ExecutionSettings = field(default_factory=ExecutionSettings)
    metadata: MetadataSettings = field(default_factory=MetadataSettings)
    parsing: ParsingSettings = field(default_factory=ParsingSettings)
    cleanup: CleanupSettings = field(default_factory=CleanupSettings)
    naming: NamingSettings = field(default_factory=NamingSettings)
    collections: CollectionSettings = field(default_factory=CollectionSettings)
    watch: WatchSettings = field(default_factory=WatchSettings)
    rename_presets: dict[str, list[dict]] = field(default_factory=dict)
    bookmarks: list[str] = field(default_factory=list)  # folders re-scanned by "Verify"
    verify_shortcuts_on_startup: bool = True  # quietly look for new items in the shortcuts at launch
    check_for_updates: bool = True  # quietly ask GitHub for a newer release at launch, once a day


def _type_ok(value: Any, tp: Any) -> bool:
    """Shallow runtime check of a JSON value against a resolved annotation."""
    origin = typing.get_origin(tp)
    if tp is Any:
        return True
    if tp is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if tp is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if tp in (str, bool):
        return isinstance(value, tp)
    if origin is list:
        (arg,) = typing.get_args(tp)
        return isinstance(value, list) and all(_type_ok(v, arg) for v in value)
    if origin is dict:
        key_t, val_t = typing.get_args(tp)
        return isinstance(value, dict) and all(
            _type_ok(k, key_t) and _type_ok(v, val_t) for k, v in value.items()
        )
    if origin in (typing.Union, types.UnionType):
        return any(_type_ok(value, a) for a in typing.get_args(tp))
    return True


def _merge(instance: Any, data: Any, where: str = "") -> None:
    """Merge a JSON mapping into a dataclass instance in place (unknown keys ignored)."""
    if not isinstance(data, dict):
        log.warning("Settings section %r is not an object; using defaults", where or "<root>")
        return
    hints = typing.get_type_hints(type(instance))
    for f in dataclasses.fields(instance):
        if f.name not in data:
            continue
        value = data[f.name]
        current = getattr(instance, f.name)
        path = f"{where}.{f.name}" if where else f.name
        if dataclasses.is_dataclass(current):
            _merge(current, value, path)
        elif _type_ok(value, hints[f.name]):
            if isinstance(current, float) and isinstance(value, int):
                value = float(value)
            setattr(instance, f.name, value)
        else:
            log.warning("Invalid type for setting %r (%r); using default", path, value)


def load_settings(path: Path | None = None) -> Settings:
    """Load settings, falling back to defaults on any problem."""
    path = path or settings_path()
    settings = Settings()
    if not path.exists():
        return settings
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = path.with_name(f"{path.name}.corrupt-{stamp}")
        log.warning("Corrupt settings file %s (%s); moved to %s", path, exc, backup)
        try:
            path.rename(backup)
        except OSError as err:
            log.warning("Could not rename corrupt settings file: %s", err)
        return Settings()
    stored = data.get("version") if isinstance(data, dict) else None
    _merge(settings, data)
    if not isinstance(stored, int) or isinstance(stored, bool) or stored < SETTINGS_VERSION:
        if not isinstance(stored, int) or isinstance(stored, bool) or stored < 2:
            _migrate_v1(settings)
        _migrate_v2(settings)
        _migrate_v3(settings)
        _migrate_v4(settings)
        try:
            save_settings(settings, path)  # so the migration is applied only once
        except OSError as exc:
            log.warning("Could not save the migrated settings: %s", exc)
    return settings


def _migrate_v1(settings: Settings) -> None:
    """v1 -> v2: the launch check (old default: off) is switched on once; the user may turn it off."""
    settings.verify_shortcuts_on_startup = True
    settings.version = 2


def _migrate_v2(settings: Settings) -> None:
    """v2 -> v3: the ``naming`` section appears with the Plex defaults (blank formats reset)."""
    default = NamingSettings()
    for f in dataclasses.fields(default):
        if not isinstance(getattr(default, f.name), str):
            continue
        if not str(getattr(settings.naming, f.name)).strip():
            setattr(settings.naming, f.name, getattr(default, f.name))
    settings.version = 3


OLD_SEASON_FOLDER = "Season {season:00}"


def _migrate_v3(settings: Settings) -> None:
    """v3 -> v4: the old default season folder becomes ``{Series Title} - Saison {season}``."""
    if settings.naming.season_folder.strip() == OLD_SEASON_FOLDER:
        settings.naming.season_folder = NamingSettings().season_folder


def _migrate_v4(settings: Settings) -> None:
    """v4 -> v5: grouping by collection (old default: off) is switched on once; the user may turn it off."""
    if settings.collections.mode == "off":
        settings.collections.mode = CollectionSettings().mode
    settings.version = SETTINGS_VERSION


def save_settings(settings: Settings, path: Path | None = None) -> None:
    """Atomically write settings as indented UTF-8 JSON."""
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(dataclasses.asdict(settings), indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
