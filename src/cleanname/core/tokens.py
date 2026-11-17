"""Technical-token vocabulary of release names, as data tables.

Nothing here touches the disk. The tables are used by the fallback parser, by
extension detection and by sanity checks on parsed titles.
"""

from __future__ import annotations

import re
from enum import Enum


class TokenKind(str, Enum):
    RESOLUTION = "resolution"
    SOURCE = "source"
    VIDEO_CODEC = "video_codec"
    HDR = "hdr"
    AUDIO = "audio"
    CHANNELS = "channels"
    FLAG = "flag"
    LANGUAGE = "language"
    STREAMING = "streaming"
    CONTAINER = "container"


RESOLUTIONS: frozenset[str] = frozenset(
    {"480p", "540p", "576p", "720p", "1080p", "1080i", "1440p", "2160p", "4k", "uhd", "8k"}
)
SOURCES: frozenset[str] = frozenset({
    "bluray", "blu-ray", "bdrip", "brrip", "bdremux", "remux", "web-dl", "webdl", "webrip",
    "web", "hdtv", "pdtv", "dvdrip", "dvd", "dvdscr", "hdrip", "hdcam", "cam", "ts", "tc",
    "telesync", "telecine", "r5", "vodrip", "sdtv",
})
VIDEO_CODECS: frozenset[str] = frozenset({
    "x264", "x265", "h264", "h.264", "h265", "h.265", "hevc", "avc", "xvid", "divx", "av1", "vp9",
})
HDR: frozenset[str] = frozenset(
    {"hdr", "hdr10", "hdr10+", "hdr10plus", "dv", "dovi", "hlg", "sdr"}
)
AUDIO: frozenset[str] = frozenset({
    "aac", "ac3", "dd", "ddp", "dd+", "eac3", "dts", "dts-hd", "dts-x", "dtshd", "truehd",
    "atmos", "flac", "opus", "lpcm", "mp3", "dts-hd.ma", "dts-hdma",
})
CHANNELS: frozenset[str] = frozenset({"1.0", "2.0", "2.1", "5.1", "6.1", "7.1", "7.2"})
FLAGS: frozenset[str] = frozenset({
    "proper", "repack", "rerip", "internal", "limited", "real", "dirfix", "nfofix", "10bit",
    "8bit", "hybrid", "dubbed", "subbed", "readnfo", "complete", "ws",
    "multisubs", "hardsub", "hc",
})
LANGUAGES: frozenset[str] = frozenset({
    "french", "truefrench", "vff", "vfq", "vf2", "vfi", "vof", "vostfr", "multi", "subfrench",
    "english", "german", "italian", "spanish", "portuguese", "russian", "japanese", "korean",
    "dutch", "swedish", "vo", "vostfr", "nordic", "hindi", "polish", "turkish",
})
STREAMING: frozenset[str] = frozenset({
    "amzn", "nf", "dsnp", "hmax", "max", "atvp", "hulu", "pcok", "pmtp", "cr", "itunes",
    "stan", "crav",
})
CONTAINERS: frozenset[str] = frozenset({"mkv", "mp4", "m4v", "avi", "mov", "wmv", "mpg", "mpeg", "webm"})

_TABLES: tuple[tuple[TokenKind, frozenset[str]], ...] = (
    (TokenKind.RESOLUTION, RESOLUTIONS),
    (TokenKind.SOURCE, SOURCES),
    (TokenKind.VIDEO_CODEC, VIDEO_CODECS),
    (TokenKind.HDR, HDR),
    (TokenKind.AUDIO, AUDIO),
    (TokenKind.CHANNELS, CHANNELS),
    (TokenKind.FLAG, FLAGS),
    (TokenKind.LANGUAGE, LANGUAGES),
    (TokenKind.STREAMING, STREAMING),
    (TokenKind.CONTAINER, CONTAINERS),
)

TOKEN_KINDS: dict[str, TokenKind] = {}
for _kind, _table in _TABLES:
    for _word in _table:
        TOKEN_KINDS.setdefault(_word, _kind)

#: Words that look like technical tokens but are also common title words.
AMBIGUOUS_TOKENS: frozenset[str] = frozenset(
    {"web", "cam", "ts", "tc", "dvd", "max", "real", "multi", "hra", "ma", "dd", "opus", "atmos",
     "french", "english", "german", "italian", "spanish", "dutch", "nordic", "hindi", "limited",
     "complete", "dv", "cr", "nf", "hybrid", "sdr", "hdr", "vo", "r5", "red", "stan", "hc", "ws"}
)

#: Tokens that contain separators; ``(pattern, kind)`` with full-token semantics.
COMPOUND_PATTERNS: tuple[tuple[re.Pattern[str], TokenKind], ...] = (
    (re.compile(r"H[. ]26[45]", re.I), TokenKind.VIDEO_CODEC),
    (re.compile(r"WEB[-. ]?DL", re.I), TokenKind.SOURCE),
    (re.compile(r"Blu[-. ]?Ray", re.I), TokenKind.SOURCE),
    (re.compile(r"HDR10\+", re.I), TokenKind.HDR),
    (re.compile(r"DTS-HD(?:[. ](?:MA|HRA))?", re.I), TokenKind.AUDIO),
    (re.compile(r"(?:DDP?|DD\+|EAC3|AAC|AC3|DTS)[. ]?[1-7][. ][01]", re.I), TokenKind.AUDIO),
    (re.compile(r"(?:TrueHD|DTS-HD|DTS-X|Atmos|FLAC|LPCM)[. ]?[1-7][. ][01]", re.I), TokenKind.AUDIO),
    (re.compile(r"(?<![0-9])[1-7]\.[01](?![0-9])"), TokenKind.CHANNELS),
)

_GENERIC_RESOLUTION = re.compile(r"\d{3,4}[pi]", re.I)
_BIT_DEPTH = re.compile(r"\d{1,2}bit", re.I)

PLACEHOLDER = "․"  # one dot leader: stands for a protected "." during splitting


def protect_compounds(text: str) -> str:
    """Replace the ``.`` and spaces inside compound tokens by PLACEHOLDER."""
    out = text
    for pattern, _kind in COMPOUND_PATTERNS[:-1]:
        out = pattern.sub(lambda m: re.sub(r"[. ]", PLACEHOLDER, m.group(0)), out)
    return out


def restore_compounds(text: str) -> str:
    """Undo :func:`protect_compounds`."""
    return text.replace(PLACEHOLDER, ".")


def classify_token(token: str) -> TokenKind | None:
    """Return the technical kind of a single token (case-insensitive), or None."""
    if not token:
        return None
    low = token.lower()
    kind = TOKEN_KINDS.get(low)
    if kind is not None:
        return kind
    if _GENERIC_RESOLUTION.fullmatch(low):
        return TokenKind.RESOLUTION
    if _BIT_DEPTH.fullmatch(low):
        return TokenKind.FLAG
    for pattern, pkind in COMPOUND_PATTERNS:
        if pattern.fullmatch(token):
            return pkind
    return None


def is_strong_technical(token: str) -> bool:
    """True for tokens that can hardly be real title words (not ambiguous)."""
    return classify_token(token) is not None and token.lower() not in AMBIGUOUS_TOKENS


EDITION_WHITELIST: frozenset[str] = frozenset({
    "Director's Cut", "Extended Edition", "Theatrical Cut", "Unrated", "Uncut", "Remastered",
    "IMAX", "Final Cut", "Ultimate Edition", "Special Edition", "Collector's Edition",
    "Criterion Collection", "Deluxe Edition", "Alternative Cut",
})

_EDITION_ALIASES: dict[str, str] = {
    "directors cut": "Director's Cut", "director cut": "Director's Cut",
    "extended": "Extended Edition", "extended edition": "Extended Edition",
    "extended cut": "Extended Edition",
    "theatrical": "Theatrical Cut", "theatrical cut": "Theatrical Cut",
    "unrated": "Unrated", "uncut": "Uncut", "remastered": "Remastered", "imax": "IMAX",
    "final cut": "Final Cut",
    "ultimate": "Ultimate Edition", "ultimate edition": "Ultimate Edition",
    "special": "Special Edition", "special edition": "Special Edition",
    "collector": "Collector's Edition", "collectors": "Collector's Edition",
    "collectors edition": "Collector's Edition",
    "criterion": "Criterion Collection", "criterion collection": "Criterion Collection",
    "deluxe": "Deluxe Edition", "deluxe edition": "Deluxe Edition",
    "alternative cut": "Alternative Cut", "alternate cut": "Alternative Cut",
}


def canonical_edition(value: str) -> str | None:
    """Map a raw edition string to its canonical whitelisted name, else None."""
    key = re.sub(r"[\s._-]+", " ", value.lower().replace("'", "").replace("’", "")).strip()
    return _EDITION_ALIASES.get(key)
