"""Native fallback parser (no guessit): token scan around structural markers."""

from __future__ import annotations

import re
from datetime import date

from cleanname.core.models import MediaType, ReleaseInfo, RuleTrace
from cleanname.core.normalize import ACRONYM_RE, apply_title_case, normalize_separators
from cleanname.core.parsing.base import extract_provider_ids, resolve_media_type
from cleanname.core.tokens import (
    PLACEHOLDER,
    TokenKind,
    canonical_edition,
    classify_token,
    protect_compounds,
    restore_compounds,
)

_SXXEYY = re.compile(r"^[Ss](\d{1,2})[Ee](\d{1,3})((?:-?[Ee]\d{1,3})*)$")
_NXNN = re.compile(r"^(\d{1,2})[xX](\d{2,3})$")
_SEASON_ONLY = re.compile(r"^[Ss](\d{1,2})$")
_PART = re.compile(r"^(?:cd|disc|disk|dvd|part|pt)(\d{1,2})$", re.I)
_CRC = re.compile(r"^[0-9A-Fa-f]{8}$")
_LEADING_GROUP = re.compile(r"^\s*\[([^\]]+)\]\s*")
_TRAILING_GROUP = re.compile(r"-([A-Za-z0-9]{2,})$")
_SPLIT = re.compile(r"[ ._]+")
_COUNTRIES: frozenset[str] = frozenset({"US", "UK", "AU", "CA", "NZ"})
_AMBIGUOUS_TAIL = {"[", "]", "(", ")", "-"}


def _protect(text: str) -> str:
    text = protect_compounds(text)
    return ACRONYM_RE.sub(lambda m: m.group(0).replace(".", PLACEHOLDER), text)


def _is_tech(token: str) -> bool:
    return (
        classify_token(token) is not None
        or bool(_CRC.match(token) and any(c.isdigit() for c in token) and any(c.isalpha() for c in token))
        or bool(_PART.match(token))
    )


def _is_marker(token: str) -> bool:
    return bool(_SXXEYY.match(token) or _NXNN.match(token) or _SEASON_ONLY.match(token))


class RulesParser:
    """Heuristic parser used when guessit fails. Confidence never exceeds 0.5."""

    name = "rules"

    def __init__(self, title_case: str | None = None) -> None:
        self.title_case = title_case

    def parse(self, stem: str, *, is_dir: bool = False) -> ReleaseInfo | None:
        work, ids = extract_provider_ids(stem)
        info = ReleaseInfo(parser=self.name, provider_ids=ids)
        group = None
        m = _LEADING_GROUP.match(work)
        if m:
            group, work = m.group(1), work[m.end():]
        work = re.sub(r"[\[\]()]", " ", work).strip()
        work, tail_group = self._strip_group(work)
        group = group or tail_group
        tokens = [restore_compounds(t) for t in _SPLIT.split(_protect(work))]
        tokens = [t for t in tokens if t and t != "-"]
        if not tokens:
            return None

        year, y_idx = self._find_year(tokens)
        marker_idx, episodes_end = self._scan_markers(tokens, info, year, y_idx)
        starts = [i for i in (marker_idx, y_idx) if i is not None]
        if starts:
            end = min(starts)
        else:
            end = len(tokens)
            while end > 1 and _is_tech(tokens[end - 1]):
                end -= 1
        title_tokens = tokens[:end]
        if not title_tokens or all(_is_tech(t) for t in title_tokens):
            return None
        info.year = year
        country = None
        if (
            info.season is not None and len(title_tokens) > 1
            and title_tokens[-1] in _COUNTRIES
        ):
            country = title_tokens.pop()
            info.country = country
        title = normalize_separators(" ".join(title_tokens))
        if country:
            title += f" ({country})"
        if self.title_case:
            title = apply_title_case(title, self.title_case)
        if not title:
            return None
        info.title = title
        info.release_group = group or None
        removed = self._scan_tail(tokens, end if not starts else (episodes_end or end), info)
        info.traces.append(RuleTrace("title-zone", work, title, f"title tokens={end}"))
        if removed:
            info.traces.append(RuleTrace(
                "technical-tokens", work, title,
                "removed technical tokens: " + ", ".join(removed + ([group] if group else [])),
            ))
        resolve_media_type(info, is_dir)
        has_marker = bool(starts)
        info.confidence = 0.5 if has_marker else 0.4
        if info.media_type is MediaType.MOVIE and info.year is None:
            info.warnings.append("year missing")
            info.confidence = 0.4
        info.warnings.append("parsed by fallback rules")
        return info

    # -- steps ---------------------------------------------------------------

    @staticmethod
    def _strip_group(text: str) -> tuple[str, str | None]:
        m = _TRAILING_GROUP.search(text)
        if not m:
            return text, None
        left = text[: m.start()]
        words = [t for t in _SPLIT.split(left.strip()) if t]
        if not words:
            return text, None
        last = words[-1]
        if classify_token(f"{last}-{m.group(1)}") is not None:
            return text, None  # WEB-DL, DTS-HD, Blu-ray...
        looks_technical = (
            classify_token(last) is not None or _is_marker(last) or bool(_SXXEYY.match(last))
            or bool(re.fullmatch(r"(19|20)\d\d", last))
        )
        if not looks_technical:
            return text, None
        return left.rstrip(" ._-"), m.group(1)

    @staticmethod
    def _find_year(tokens: list[str]) -> tuple[int | None, int | None]:
        limit = date.today().year + 1
        cands = [
            i for i, t in enumerate(tokens)
            if i > 0 and re.fullmatch(r"(?:19|20)\d\d", t) and 1900 <= int(t) <= limit
        ]
        # a year inside YYYY.MM.DD belongs to the date
        cands = [i for i in cands if not RulesParser._date_at(tokens, i)]

        def ok_after(i: int) -> bool:
            if i + 1 >= len(tokens):
                return True
            nxt = tokens[i + 1]
            two = f"{nxt} {tokens[i + 2]}" if i + 2 < len(tokens) else nxt
            return bool(
                _is_tech(nxt) or _is_marker(nxt) or canonical_edition(nxt) or canonical_edition(two)
            )

        good = [i for i in cands if ok_after(i)]
        pick = good[-1] if good else (cands[-1] if cands else None)
        return (int(tokens[pick]), pick) if pick is not None else (None, None)

    @staticmethod
    def _date_at(tokens: list[str], i: int) -> date | None:
        if i + 2 < len(tokens) and re.fullmatch(r"(?:19|20)\d\d", tokens[i]) \
                and re.fullmatch(r"\d\d", tokens[i + 1]) and re.fullmatch(r"\d\d", tokens[i + 2]):
            try:
                return date(int(tokens[i]), int(tokens[i + 1]), int(tokens[i + 2]))
            except ValueError:
                return None
        return None

    def _scan_markers(
        self, tokens: list[str], info: ReleaseInfo, year: int | None, y_idx: int | None
    ) -> tuple[int | None, int | None]:
        """Find the first episode/season/date marker; fill info; return (index, index after it)."""
        for i, tok in enumerate(tokens):
            if i == 0:
                continue
            m = _SXXEYY.match(tok)
            if m:
                info.season = int(m.group(1))
                info.episodes = [int(m.group(2))] + [int(n) for n in re.findall(r"\d+", m.group(3))]
                return i, i + 1
            m = _NXNN.match(tok)
            if m:
                info.season, info.episodes = int(m.group(1)), [int(m.group(2))]
                return i, i + 1
            if tok.lower() == "season" and i + 1 < len(tokens) and tokens[i + 1].isdigit():
                info.season = int(tokens[i + 1])
                return i, i + 2
            m = _SEASON_ONLY.match(tok)
            if m:
                info.season = int(m.group(1))
                return i, i + 1
            d = self._date_at(tokens, i)
            if d:
                info.air_date = d
                return i, i + 3
        return None, None

    def _scan_tail(self, tokens: list[str], start: int, info: ReleaseInfo) -> list[str]:
        """Classify tokens after the title; return the removed raw tokens."""
        removed: list[str] = []
        ep_title: list[str] = []
        in_title = bool(info.episodes) or info.air_date is not None
        i = start
        # skip the year/marker tokens already consumed
        while i < len(tokens) and (
            re.fullmatch(r"(?:19|20)\d\d", tokens[i]) or _is_marker(tokens[i])
            or tokens[i].lower() == "season" or tokens[i].isdigit()
        ):
            i += 1
        while i < len(tokens):
            tok = tokens[i]
            edition = canonical_edition(tok)
            if not edition and i + 1 < len(tokens):
                edition = canonical_edition(f"{tok} {tokens[i + 1]}")
                if edition:
                    removed.append(tok)
                    i += 1
                    tok = f"{tok} {tokens[i]}"
            pm = _PART.match(tok)
            kind = classify_token(tok)
            if edition:
                info.edition = info.edition or edition
                in_title = False
            elif pm:
                info.part = pm.group(1)
                in_title = False
            elif kind is not None:
                self._store(info, tok, kind)
                in_title = False
            elif _CRC.match(tok) and any(c.isdigit() for c in tok):
                in_title = False
            elif in_title:
                ep_title.append(tok)
                i += 1
                continue
            else:
                i += 1
                continue
            removed.append(tok)
            i += 1
        if ep_title:
            text = normalize_separators(" ".join(ep_title))
            info.episode_title = apply_title_case(text, self.title_case) if self.title_case else text
        return removed

    @staticmethod
    def _store(info: ReleaseInfo, tok: str, kind: TokenKind) -> None:
        if kind is TokenKind.RESOLUTION and not info.resolution:
            info.resolution = tok
        elif kind is TokenKind.SOURCE and not info.source:
            info.source = tok
        elif kind is TokenKind.VIDEO_CODEC and not info.video_codec:
            info.video_codec = tok
        elif kind is TokenKind.HDR:
            info.hdr.append(tok)
        elif kind is TokenKind.AUDIO:
            info.audio_codecs.append(tok)
        elif kind is TokenKind.CHANNELS and not info.audio_channels:
            info.audio_channels = tok
        elif kind is TokenKind.LANGUAGE:
            info.languages.append(tok)
        elif kind is TokenKind.STREAMING and not info.streaming_service:
            info.streaming_service = tok
        elif kind is TokenKind.FLAG:
            info.other_tags.append(tok)
