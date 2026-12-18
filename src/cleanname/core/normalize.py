"""Pure string normalisation: separators, case, file-name safety, extensions."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from cleanname.core.tokens import classify_token

#: Extra extensions recognised in addition to the ones configured in Settings.
EXTRA_KNOWN_EXTENSIONS: frozenset[str] = frozenset(
    {"txt", "pdf", "zip", "rar", "7z", "par2", "sfv", "md5", "url", "iso", "exe", "nzb", "torrent"}
)

#: Dotted acronyms made of single letters: ``S.H.I.E.L.D`` (the final dot is optional).
ACRONYM_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z](?:\.[A-Za-z])+(?![A-Za-z0-9])")

_ACRONYM_DOT = "․"

SMALL_WORDS: frozenset[str] = frozenset({
    "a", "an", "the", "of", "and", "or", "in", "on", "at", "to", "for", "by", "with",
    "de", "la", "le", "les", "des", "du", "et",
})
#: Elided prefixes kept in lower case (``d'Amélie``).
_ELISION_PREFIXES: frozenset[str] = frozenset({"d", "l", "j", "qu", "c", "n", "s", "m", "t"})
_ROMAN = re.compile(r"^(?:II|III|IV|V|VI|VII|VIII|IX|X|XI|XII|XIII|XIV|XV|XVI|XVII|XVIII|XIX|XX)$", re.I)
# C0/C1 controls plus invisible format marks (zero-width space, LRM/RLM, bidi embeddings/overrides/isolates, BOM);
# ZWJ/ZWNJ are kept: emoji sequences and Persian/Indic scripts need them.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_PORTABLE_FORBIDDEN = re.compile(r"[?*<>|]")


def to_nfc(text: str) -> str:
    """Return the NFC form of ``text``."""
    return unicodedata.normalize("NFC", text)


def collapse_spaces(text: str) -> str:
    """Merge runs of whitespace into one space and strip the ends."""
    return re.sub(r"\s+", " ", text).strip()


def normalize_separators(raw: str) -> str:
    """Turn ``.`` and ``_`` into spaces, keeping inner hyphens, apostrophes and acronyms."""
    def protect(m: re.Match[str]) -> str:
        return m.group(0).replace(".", _ACRONYM_DOT) + _ACRONYM_DOT

    text = ACRONYM_RE.sub(protect, to_nfc(raw))
    text = text.replace("_", " ").replace(".", " ")
    text = text.replace(_ACRONYM_DOT, ".")
    text = collapse_spaces(text)
    return text.strip(" -")


def _is_acronym(word: str) -> bool:
    return bool(re.fullmatch(r"(?:[A-Za-z]\.){2,}", word)) or bool(ACRONYM_RE.fullmatch(word))


def _cap(part: str) -> str:
    return part[:1].upper() + part[1:].lower() if part else part


def _case_word(word: str, first: bool) -> str:
    if not word or any(c.isdigit() for c in word) or _is_acronym(word):
        return word
    if _ROMAN.match(word):
        return word.upper()
    if "-" in word:
        return "-".join(_case_word(p, first and i == 0) for i, p in enumerate(word.split("-")))
    if "'" in word or "’" in word:
        apos = "'" if "'" in word else "’"
        head, _, tail = word.partition(apos)
        if head.lower() in _ELISION_PREFIXES and tail:
            head_out = _cap(head) if first else head.lower()
            return head_out + apos + _cap(tail)
        if len(tail) <= 2:  # possessive / contraction: don't, Bob's
            return _cap(head) + apos + tail.lower()
        return _cap(head) + apos + _cap(tail)
    if not first and word.lower() in SMALL_WORDS:
        return word.lower()
    return _cap(word)


def _title_case(text: str) -> str:
    return " ".join(_case_word(w, i == 0) for i, w in enumerate(text.split(" ")))


def apply_title_case(text: str, policy: str) -> str:
    """Apply a case policy: ``preserve``, ``title`` or ``auto`` (only for all-lower/all-upper)."""
    if policy == "preserve" or not text:
        return text
    if policy == "title":
        return _title_case(text)
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return text
    all_lower = not any(c.isupper() for c in letters)
    all_upper = not any(c.islower() for c in letters) and len(letters) >= 4
    return _title_case(text) if (all_lower or all_upper) else text


def sanitize_component(name: str, *, portable: bool = True, colon_replacement: str = " - ") -> str:
    """Make ``name`` a safe single path component (never empty, ``.`` or ``..``)."""
    out = to_nfc(name)
    out = out.replace("/", "-").replace("\\", "-")
    out = out.replace(":", colon_replacement)
    if portable:
        out = _PORTABLE_FORBIDDEN.sub("", out).replace('"', "'")
    out = _CONTROL_CHARS.sub("", out)
    out = collapse_spaces(out)
    out = out.lstrip(". ").rstrip(". ")
    return out if out else "_"


def truncate_name(stem: str, suffix: str, max_bytes: int = 255) -> tuple[str, bool]:
    """Cut ``stem`` on a character boundary so ``stem + suffix`` fits in ``max_bytes`` UTF-8 bytes."""
    budget = max_bytes - len(suffix.encode("utf-8"))
    if len(stem.encode("utf-8")) <= budget:
        return stem, False
    out: list[str] = []
    used = 0
    for ch in stem:
        size = len(ch.encode("utf-8"))
        if used + size > budget:
            break
        out.append(ch)
        used += size
    # Never leave a base letter whose combining marks were cut off.
    cut_next = stem[len(out):len(out) + 1]
    if cut_next and unicodedata.combining(cut_next) and out:
        out.pop()
    return "".join(out).rstrip(" ."), True


def split_extension(name: str, is_dir: bool, known_exts: Iterable[str]) -> tuple[str, str]:
    """Split ``name`` into ``(stem, ".ext")``; the extension keeps its exact case."""
    if is_dir:
        return name, ""
    idx = name.rfind(".")
    if idx <= 0:
        return name, ""
    suffix = name[idx + 1:]
    known = {e.lower().lstrip(".") for e in known_exts}
    if suffix.lower() in known:
        return name[:idx], name[idx:]
    if (
        2 <= len(suffix) <= 4
        and suffix.isalnum()
        and not suffix.isdigit()
        and classify_token(suffix) is None
    ):
        return name[:idx], name[idx:]
    return name, ""
