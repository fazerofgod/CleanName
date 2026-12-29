"""TMDB client, cache and analysis hooks, on a fake transport (never the network)."""

from __future__ import annotations

import email.message
import io
import json
import logging
import stat
import time
import urllib.error
import urllib.request
import urllib.response
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import file_contents, snapshot_tree

from cleanname.core import analysis_cache, tmdb
from cleanname.core import naming_format as nf
from cleanname.core.config import (
    Settings,
    app_support_dir,
    save_settings,
    save_tmdb_token,
    tmdb_token,
)
from cleanname.core.executor import execute
from cleanname.core.history import HistoryStore
from cleanname.core.models import Mode
from cleanname.core.pipeline import make_plan

TOKEN = "secret.token-123"
MOVIES = {  # query -> (year, collection, studio)
    "Raiders of the Lost Ark": (1981, "Indiana Jones Collection", "Lucasfilm Ltd."),
    "Indiana Jones and the Temple of Doom": (1984, "Indiana Jones Collection", "Lucasfilm Ltd."),
    "Indiana Jones and the Last Crusade": (1989, "Indiana Jones Collection", "Lucasfilm Ltd."),
    "Up": (2009, None, "Pixar"),
    "Coco": (2017, None, "Pixar"),
}


def answer(path: str, query: dict) -> object:
    if path == "/search/movie":
        title = query["query"]
        if title not in MOVIES:
            return {"results": []}
        return {"results": [{"id": list(MOVIES).index(title), "title": title,
                             "release_date": f"{MOVIES[title][0]}-06-01"}]}
    if path.startswith("/movie/"):
        year, collection, studio = list(MOVIES.values())[int(path.rsplit("/", 1)[1])]
        return {"release_date": f"{year}-06-01", "production_companies": [{"name": studio}],
                "belongs_to_collection": {"name": collection} if collection else None}
    if path == "/search/tv":
        return {"results": [{"id": 7, "name": query["query"], "first_air_date": "1994-09-22"}]}
    if path == "/tv/7/season/1":
        names = {1: "Celui qui déménage", 2: "Celui qui a du mal", 3: "Épisode 3", 4: "../../A/b: " + "Xy " * 150}
        return {"episodes": [{"episode_number": n, "name": v} for n, v in names.items()]}
    return 404


class Fake:
    def __init__(self) -> None:
        self.urls: list[str] = []
        self.replies: list = []  # forced replies, consumed first: (code, body, headers) or an exception

    def open(self, request: urllib.request.Request):
        self.urls.append(request.full_url)
        assert request.get_header("Authorization") == f"Bearer {TOKEN}"
        parts = urlsplit(request.full_url)
        assert parts.netloc == "api.themoviedb.org"
        headers = email.message.Message()
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            code, body, extra = reply
        else:
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            found = answer(parts.path.removeprefix("/3"), query)
            code, body, extra = (404, b"", {}) if found == 404 else (200, json.dumps(found).encode(), {})
        for key, value in extra.items():
            headers[key] = value
        response = urllib.response.addinfourl(io.BytesIO(body), headers, request.full_url, code)
        response.msg = "x"
        return response


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Fake:
    fake = Fake()
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", lambda _self, req: fake.open(req))
    monkeypatch.delenv("CLEANNAME_TMDB_TOKEN", raising=False)
    return fake


def online(mode: str = "off") -> Settings:
    s = Settings()
    s.metadata.online_enabled = True
    s.collections.mode = mode
    save_tmdb_token(TOKEN)
    return s


def write(root: Path, rels: list[str]) -> None:
    for rel in rels:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(rel)


def films(root: Path) -> list[str]:
    names = [f"dl/{t} ({y}).mkv" for t, (y, _, _) in MOVIES.items()]
    write(root, names)
    return names


def test_token_stays_private(net: Fake, caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    caplog.set_level(logging.DEBUG)
    settings = online("sequels")
    path = app_support_dir() / "tmdb_token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    save_settings(settings)
    films(tmp_path)
    net.replies = [(500, b"", {}), urllib.error.URLError(TOKEN)]
    make_plan([tmp_path / "dl"], settings, Mode.PLEX)
    assert TOKEN not in caplog.text
    assert TOKEN not in (app_support_dir() / "settings.json").read_text()
    assert not any(TOKEN in u for u in net.urls)
    save_tmdb_token("")
    assert not path.exists() and tmdb_token() == ""


def test_match_rules(net: Fake) -> None:
    client = tmdb.TmdbClient(TOKEN, "fr-FR")
    assert client.match("movie", "Up", 2009)[0] == tmdb.FOUND
    assert client.match("movie", "Up", 2010)[0] == tmdb.AMBIGUOUS  # another year
    assert client.match("movie", "Up", None)[0] == tmdb.FOUND  # the only film of that title
    assert client.match("movie", "Upside Down", 2009)[0] == tmdb.NOT_FOUND  # a look-alike is no match
    assert client.match("movie", "Nothing", 2000)[0] == tmdb.NOT_FOUND
    two = [{"id": i, "title": "Up", "release_date": "2009-01-01"} for i in (1, 2)]
    net.replies = [(200, json.dumps({"results": two}).encode(), {})]
    assert client.match("movie", "Up", 2009)[0] == tmdb.AMBIGUOUS


@pytest.mark.parametrize(("replies", "message"), [
    ([(401, b"", {})], "401"),
    ([(429, b"", {"Retry-After": "0"})] * 2, "429"),
    ([TimeoutError()], "URLError"),
    ([(200, b"x" * (tmdb.MAX_BYTES + 1), {})], "too large"),
    ([(200, b"{nope", {})], "invalid response"),
    ([(302, b"", {"Location": "https://evil.example/x"})], "redirect"),
])
def test_failures_are_not_cached(net: Fake, replies: list, message: str) -> None:
    client = tmdb.TmdbClient(TOKEN, "fr-FR")
    net.replies = list(replies)
    with pytest.raises(tmdb.TmdbError) as err:
        client.movie("Up", 2009)
    assert message in str(err.value) or isinstance(replies[0], TimeoutError)
    assert TOKEN not in str(err.value)
    assert not tmdb.cache_path().exists()


def test_429_retried_once(net: Fake) -> None:
    net.replies = [(429, b"", {"Retry-After": "0"})]
    assert tmdb.TmdbClient(TOKEN, "fr-FR").movie("Up", 2009)["status"] == tmdb.FOUND


def test_401_stops_the_lookup(net: Fake, tmp_path: Path) -> None:
    films(tmp_path)
    settings = online()
    items = make_plan([tmp_path / "dl"], settings, Mode.PLEX, online=False).scan.items
    net.replies = [(401, b"", {})]
    report = tmdb.lookup(items, settings)
    assert len(net.urls) == 1 and "401" in report.message


@pytest.mark.parametrize(("mode", "folder", "members"), [
    ("sequels", "Indiana Jones Collection", list(MOVIES)[:3]),
    ("distributor", "Pixar Collection", ["Up", "Coco"]),
])
def test_collections_from_the_cache(net: Fake, tmp_path: Path, mode: str, folder: str, members: list) -> None:
    root = tmp_path / "root"
    films(root)
    settings = online(mode)
    before, tree = file_contents(root), snapshot_tree(root)
    result = make_plan([root / "dl"], settings, Mode.PLEX)
    assert snapshot_tree(root) == tree
    store = HistoryStore()
    report = execute(result.plan, settings, history=store)
    assert all(list((root / "dl" / folder).rglob(f"{t} ({MOVIES[t][0]}).mkv")) for t in members), file_contents(root)
    seen = len(net.urls)
    again = make_plan([root / "dl"], settings, Mode.PLEX)  # the cache answers everything
    assert again.plan.operations == [] and len(net.urls) == seen
    execute(store.build_undo_plan(report.batch_id, settings), settings, history=store, kind="undo",
            undo_of=report.batch_id)
    assert file_contents(root) == before


def test_ambiguous_film_is_reviewed_and_stays(net: Fake, tmp_path: Path) -> None:
    write(tmp_path, ["dl/Up (2010).mkv"])
    result = make_plan([tmp_path / "dl"], online("sequels"), Mode.PLEX)
    (item,) = [i for i in result.scan.items if not i.is_dir]
    assert any("several online matches" in w for w in item.warnings)
    assert not any("Collection" in str(o.target) for o in result.plan.operations)


@pytest.mark.parametrize("mode", [Mode.PLEX, Mode.ORGANIZE])
def test_episode_titles(net: Fake, tmp_path: Path, mode: Mode) -> None:
    write(tmp_path, ["dl/Friends (1994)/Friends.S01E01E02.mkv", "dl/Friends (1994)/Friends.S01E03.mkv",
                     "dl/Friends (1994)/Friends.S01E04.mkv"])
    settings = online()
    nf.apply_preset(settings, "seasons")
    if mode is Mode.ORGANIZE:
        (tmp_path / "tv").mkdir()
        settings.roots.tv = str(tmp_path / "tv")
    before = analysis_cache.config_fingerprint(settings)
    result = make_plan([tmp_path / "dl" / "Friends (1994)"], settings, mode)
    assert analysis_cache.config_fingerprint(settings) != before
    names = sorted(o.target.name for o in result.plan.operations if o.target.suffix == ".mkv")
    assert names[0] == "01 - 01-E02 - Celui qui déménage & Celui qui a du mal.mkv"
    assert names[1] == "01 - 03.mkv"  # generic title ignored
    assert names[2].startswith("01 - 04 - ") and len(names[2].encode()) <= 255 and "/" not in names[2]
    execute(result.plan, settings, history=HistoryStore())
    target = tmp_path / ("tv" if mode is Mode.ORGANIZE else "dl")
    assert len(list(target.rglob("Saison 01/*.mkv"))) == 3
    show = "Friends (1994)" if mode is Mode.PLEX else "Friends"
    assert make_plan([target / show], settings, mode).plan.operations == []


def test_expiry(net: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    for status, days in ((tmdb.FOUND, 90), (tmdb.NOT_FOUND, 7)):
        tmdb._put({"status": status}, "movie", status, 2000, "fr-FR")
        now = time.time()
        with monkeypatch.context() as m:
            m.setattr(time, "time", lambda t=now + (days - 1) * 86400: t)
            assert tmdb._get("movie", status, 2000, "fr-FR")
            m.setattr(time, "time", lambda t=now + (days + 1) * 86400: t)
            assert tmdb._get("movie", status, 2000, "fr-FR") is None


def test_disabled_means_no_call(net: Fake, tmp_path: Path) -> None:
    films(tmp_path)
    settings = online("sequels")
    make_plan([tmp_path / "dl"], settings, Mode.PLEX)
    settings.metadata.online_enabled = False
    net.urls.clear()
    fingerprint = analysis_cache.config_fingerprint(settings)
    result = make_plan([tmp_path / "dl"], settings, Mode.PLEX)
    assert tmdb.lookup(result.scan.items, settings).found == 0 and net.urls == []
    assert not any("Indiana Jones Collection" in str(o.target) and "Raiders" in str(o.target)
                   for o in result.plan.operations)
    tmdb._put({"status": tmdb.FOUND}, "movie", "other", 2000, "fr-FR")
    assert analysis_cache.config_fingerprint(settings) == fingerprint


def test_gui_action_and_preferences(net: Fake, qtbot, tmp_path: Path) -> None:
    from helpers import wait_idle, wait_worker

    from cleanname.ui.main_window import MainWindow
    from cleanname.ui.preferences_dialog import PreferencesDialog

    films(tmp_path)
    dialog = PreferencesDialog(Settings())
    qtbot.addWidget(dialog)
    dialog.online_check.setChecked(True)
    dialog.token_edit.setText(TOKEN)
    dialog.accept()
    settings = dialog.result_settings()
    assert tmdb_token() == TOKEN and settings.metadata.online_enabled
    saved = PreferencesDialog(settings)
    qtbot.addWidget(saved)
    assert saved.token_edit.text() == "" and TOKEN not in saved.token_edit.placeholderText()
    window = MainWindow(settings)
    qtbot.addWidget(window)
    assert not window.act_lookup.isEnabled()
    with wait_worker(qtbot, window.worker.finished):
        window.add_paths([tmp_path / "dl"])
    wait_idle(qtbot, window)
    assert net.urls == [] and window.act_lookup.isEnabled()  # adding never calls
    with wait_worker(qtbot, window.worker.finished):
        window.act_lookup.trigger()
    wait_idle(qtbot, window)
    assert net.urls and "5 found" in window.statusBar().currentMessage()
    window.close()
