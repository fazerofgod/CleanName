from __future__ import annotations

from pathlib import Path

import pytest

from cleanname.core.associations import associate, language_from_name, split_sidecar_suffix
from cleanname.core.models import FileRole, MediaItem


@pytest.mark.parametrize(("stem", "base", "lang", "flags"), [
    ("Movie.fr", "Movie", "fr", []), ("Movie.en.forced", "Movie", "en", ["forced"]),
    ("Movie.forced.en", "Movie", "en", ["forced"]), ("Movie.eng.sdh", "Movie", "eng", ["sdh"]),
    ("Movie.pt-BR", "Movie", "pt-BR", []), ("Movie.hi", "Movie", "hi", []),
    ("Movie.cc", "Movie", None, ["cc"]), ("Movie.English", "Movie", "English", []),
    ("Movie.2010.1080p.BluRay.x264-GROUP", "Movie.2010.1080p.BluRay.x264-GROUP", None, []),
    ("Movie.TS", "Movie.TS", None, []),
])
def test_split_sidecar_suffix(stem: str, base: str, lang: str | None, flags: list[str]) -> None:
    out_base, info = split_sidecar_suffix(stem)
    assert (out_base, info.lang, info.flags) == (base, lang, flags)


@pytest.mark.parametrize(("text", "code"), [
    ("2_English", "en"), ("French", "fr"), ("3_fr", "fr"), ("17_Portuguese", "pt"), ("12_xyz", None), ("cover", None),
])
def test_language_from_name(text: str, code: str | None) -> None:
    assert language_from_name(text) == code


def _item(path: str, role: FileRole) -> MediaItem:
    return MediaItem(source=Path(path), role=role)


def test_rule_a_same_stem_strong_link() -> None:
    video = _item("/d/Movie.2010.mkv", FileRole.VIDEO)
    sub = _item("/d/movie.2010.EN.forced.srt", FileRole.SUBTITLE)
    nfo = _item("/d/Movie.2010.nfo", FileRole.METADATA)
    other = _item("/d/Other.srt", FileRole.SUBTITLE)
    associate([video, sub, nfo, other])
    assert sub.parent_id == video.id and nfo.parent_id == video.id
    assert set(video.linked_ids) == {sub.id, nfo.id}
    assert sub.sidecar is not None and sub.sidecar.lang == "EN" and sub.sidecar.flags == ["forced"]
    assert "0.95" in sub.traces[-1].detail
    assert other.parent_id is None


def test_rule_a_is_nfc_casefold() -> None:
    import unicodedata
    video = _item("/d/" + unicodedata.normalize("NFD", "Amélie.mkv"), FileRole.VIDEO)
    sub = _item("/d/AMÉLIE.fr.srt", FileRole.SUBTITLE)
    associate([video, sub])
    assert sub.parent_id == video.id


def test_rule_b_subs_folder_single_video() -> None:
    video = _item("/m/Movie/Movie.mkv", FileRole.VIDEO)
    sub = _item("/m/Movie/Subs/2_English.srt", FileRole.SUBTITLE)
    associate([video, sub])
    assert sub.parent_id == video.id and sub.sidecar is not None and sub.sidecar.lang == "en"
    assert "0.85" in sub.traces[-1].detail


def test_rule_b_requires_exactly_one_video() -> None:
    v1, v2 = _item("/m/M/a.mkv", FileRole.VIDEO), _item("/m/M/b.mkv", FileRole.VIDEO)
    sub = _item("/m/M/subtitles/English.srt", FileRole.SUBTITLE)
    associate([v1, v2, sub])
    assert sub.parent_id is None


def test_rule_c_rarbg_style() -> None:
    v1, v2 = _item("/m/M/a.b.mkv", FileRole.VIDEO), _item("/m/M/c.d.mkv", FileRole.VIDEO)
    sub = _item("/m/M/Subs/c.d/3_French.srt", FileRole.SUBTITLE)
    associate([v1, v2, sub])
    assert sub.parent_id == v2.id and sub.sidecar is not None and sub.sidecar.lang == "fr"
    assert "0.9" in sub.traces[-1].detail


def test_images_only_rule_a_and_orphans() -> None:
    video = _item("/m/M/Movie.mkv", FileRole.VIDEO)
    poster = _item("/m/M/Subs/poster.jpg", FileRole.IMAGE)
    orphan = _item("/x/lonely.srt", FileRole.SUBTITLE)
    associate([video, poster, orphan])
    assert poster.parent_id is None and orphan.parent_id is None and not video.linked_ids


def test_rule_a_full_stem_wins_over_a_language_lookalike() -> None:
    video = _item("/d/Dr.No.mkv", FileRole.VIDEO)
    sub = _item("/d/Dr.No.srt", FileRole.SUBTITLE)
    associate([video, sub])
    assert sub.parent_id == video.id
    assert sub.sidecar is not None and sub.sidecar.lang is None
