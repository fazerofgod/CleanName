"""Valeurs par défaut du nettoyage des fichiers parasites : source UNIQUE des règles.

Ce module ne contient que des constantes (aucune dépendance interne) : ``config.py`` les
importe pour construire ``Settings.cleanup`` et ``cleanup.py`` les lit via les réglages.

Principes
---------
* Niveau 1 : fichiers quasi certainement inutiles (système, raccourcis web, vérifications de
  release, journaux). Détectés ET éligibles au mode automatique par défaut.
* Niveau 2 : fichiers probablement inutiles (métadonnées texte, images, parité, torrents,
  extraits certifiés, preuves, noms promotionnels). Détectés, JAMAIS automatiques par défaut.
* PROTÉGÉS : vidéos, sous-titres, audio, structures DVD/Blu-ray, archives, extras vidéo et
  illustrations Plex ne sont jamais candidats sur la seule base d'une extension ou d'un motif.
  Ces ensembles sont volontairement NON configurables (garde-fou anti-suppression).
* Motifs : insensibles à la casse, appliqués sur des tokens entiers du nom (sans extension).
  Un motif FORT suffit (hors fichiers protégés) ; un motif FAIBLE exige en plus une extension
  de niveau 1 ou 2 ou un contexte de dossier.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

LEVEL_1 = 1
LEVEL_2 = 2

MODES = ("dry_run", "confirm", "auto")
ACTIONS = ("quarantine", "delete")
DEFAULT_MODE = "dry_run"
DEFAULT_ACTION = "quarantine"
QUARANTINE_DIR_NAME = ".cleanname-quarantine"
RECENT_SECONDS = 120
PARTIAL_MARKERS = (".part", ".!qB", ".crdownload", ".partial", ".aria2")

#: certified sample: smaller than this fraction of the main video AND than this many bytes
SAMPLE_MAX_RATIO = 0.10
SAMPLE_MAX_BYTES = 500 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class CategoryDefaults:
    """Defaults of one category (extensions in lower case, without dot; names are exact)."""

    level: int
    extensions: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    enabled: bool = True
    auto: bool = False


#: ordered: the order is the matching priority inside a level
CATEGORIES: dict[str, CategoryDefaults] = {
    # -- level 1: enabled and automatic by default
    "system_files": CategoryDefaults(
        LEVEL_1, names=(".DS_Store", "Thumbs.db", "desktop.ini"), auto=True),
    "web_shortcuts": CategoryDefaults(LEVEL_1, extensions=("url", "webloc", "website"), auto=True),
    "release_checks": CategoryDefaults(LEVEL_1, extensions=(
        "sfv", "diz", "md5", "md5sum", "sha1", "sha256", "sha512"), auto=True),
    "logs": CategoryDefaults(LEVEL_1, extensions=("log",), auto=True),
    # -- level 2: enabled, never automatic by default
    # ".web" is NEVER treated as a certain web shortcut: it lives here, at level 2.
    "text_metadata": CategoryDefaults(LEVEL_2, extensions=(
        "nfo", "txt", "html", "htm", "xml", "json", "web")),
    "images": CategoryDefaults(LEVEL_2, extensions=(
        "jpg", "jpeg", "png", "gif", "bmp", "webp", "avif", "ico", "tbn", "thumb")),
    "parity": CategoryDefaults(LEVEL_2, extensions=("par", "par2")),
    "torrents": CategoryDefaults(LEVEL_2, extensions=("torrent",)),
    # certified sample videos and Sample folders (no extension rule)
    "samples": CategoryDefaults(LEVEL_2),
    # proof / screenshots patterns and folders (no extension rule)
    "proofs_screens": CategoryDefaults(LEVEL_2),
    # promotional names (patterns below; no extension rule)
    "promo_names": CategoryDefaults(LEVEL_2),
}

STRONG_PATTERNS = ("uploaded-by", "tracked-by", "visit-us", "join-us", "homepage")
WEAK_PATTERNS = ("readme", "info", "website", "sample", "proof", "screenshots")
#: category of a weak pattern (anything else falls back to ``promo_names``)
WEAK_PATTERN_CATEGORIES = {"sample": "samples", "proof": "proofs_screens",
                           "screenshots": "proofs_screens"}

SAMPLE_FOLDERS = ("Sample", "Samples")
PROOF_FOLDERS = ("Proof", "Proofs")
SCREENSHOT_FOLDERS = ("Screenshots", "Screenshot")

# -- protected (fixed, not configurable) ----------------------------------------------------------

PROTECTED_VIDEO = frozenset({
    "mkv", "mp4", "m4v", "avi", "mov", "wmv", "mpg", "mpeg", "ts", "m2ts",
    "webm", "vob", "ogv", "divx"})
PROTECTED_SUBTITLE = frozenset({"srt", "ass", "ssa", "sub", "idx", "vtt", "sup", "smi"})
PROTECTED_AUDIO = frozenset({"ac3", "dts", "aac", "mka", "flac", "wav", "mp3", "m4a", "opus"})
PROTECTED_DISC = frozenset({"ifo", "bup", "mpls", "clpi", "bdmv"})
PROTECTED_ARCHIVE = frozenset({"rar", "zip", "7z", "iso", "img", "tar", "gz", "bz2", "xz"})
#: .r00 - .r99 and .001, .002... (split archives)
ARCHIVE_PART_RE = re.compile(r"^(r\d{2}|\d{3})$")
DISC_FOLDERS = frozenset({"video_ts", "bdmv"})

#: file names (stem, lower case) of Plex artwork, plus seasonNN-poster style names
PLEX_ARTWORK_NAMES = frozenset({
    "poster", "fanart", "folder", "cover", "background", "backdrop", "banner", "logo",
    "clearlogo", "landscape", "thumb", "default", "movie", "show", "art", "square", "squareart",
    "backgroundsquare", "theme"})
#: ``poster-2``, ``fanart-1``: Plex accepts a ``-N`` index after the name
ARTWORK_INDEX_RE = re.compile(r"-\d+$")
#: ``Season01``, ``Season01a``, ``Season01-poster``, ``Season01-bannera``, ``season-specials-poster``
PLEX_SEASON_ARTWORK_RE = re.compile(
    r"^season(?:\d{1,3}|-?specials)"
    r"(?:-(?:poster|banner|landscape|thumb|fanart|background|backdrop|cover|clearlogo|logo))?"
    r"[a-z]?(?:-\d+)?$")
#: every image extension: used only to recognise artwork, never to select candidates
IMAGE_EXTENSIONS = frozenset({
    "jpg", "jpeg", "png", "gif", "bmp", "webp", "avif", "ico", "tbn", "thumb", "tif", "tiff"})

TOKEN_SPLIT_RE = re.compile(r"[\s._\-\[\]()]+")
