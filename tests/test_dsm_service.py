"""The DSM service on a real socket, and the CGI in front of it with fake DSM tools."""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from cleanname import __version__
from cleanname.dsm import MAX_REQUEST, READ_ACTIONS, WRITE_ACTIONS, api, cgi, service

SRC = str(Path(__file__).resolve().parents[1] / "src")


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # A macOS socket path is limited to 104 bytes: tmp_path is too long.
    path = Path(tempfile.mkdtemp(prefix="cn-", dir="/tmp"))
    monkeypatch.setenv("CLEANNAME_HOME", str(path))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def server(home: Path) -> Iterator[Path]:
    path = home / "api.sock"
    running = service.create_server(path)
    threading.Thread(target=running.serve_forever).start()
    yield path
    running.shutdown()
    running.server_close()


def _ask(path: Path, line: bytes) -> dict:
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(path))
        sock.sendall(line)
        return json.loads(b"".join(iter(lambda: sock.recv(65536), b"")))


def test_probe(server: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("volume1/video", "volume1/@eaDir", "volumeUSB1/disk", "other/nope"):
        (tmp_path / "root" / name).mkdir(parents=True)
    monkeypatch.setattr(api, "VOLUMES_ROOT", tmp_path / "root")
    assert server.stat().st_mode & 0o777 == 0o600
    answer = _ask(server, b'{"action": "probe", "params": {}, "user": "admin"}\n')
    data = answer["data"]
    assert answer["success"] and data["version"] == __version__
    assert [Path(s["path"]).name for s in data["shares"]] == ["video", "disk"]
    assert data["shares"][0]["writable"]
    assert data["rename"]["ok"], data["rename"]
    assert data["engine"]["title"] == "The Matrix" and data["engine"]["year"] == 1999
    assert set(service.HANDLERS) | set(api.Api().handlers()) == READ_ACTIONS | WRITE_ACTIONS


@pytest.mark.parametrize(("line", "code"), [
    (b'{"action": "nope", "params": {}, "user": "a"}\n', "unknown_action"),
    (b"not json\n", "bad_request"),
    (b"[1]\n", "bad_request"),
    (b"x" * (MAX_REQUEST + 1), "too_large"),
])
def test_refused_requests(server: Path, line: bytes, code: str) -> None:
    assert _ask(server, line)["error"]["code"] == code


def test_main_stops_cleanly_on_sigterm(home: Path) -> None:
    (home / "api.sock").write_text("stale")
    env = {**os.environ, "PYTHONPATH": SRC}
    process = subprocess.Popen([sys.executable, "-m", "cleanname.dsm.service"], env=env,
                               stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while not (home / "api.sock").is_socket():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=10) == 0
    finally:
        process.kill()
    assert not (home / "api.sock").exists()


@pytest.fixture
def dsm(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fake DSM: a session for the user of HTTP_X_SYNO_TOKEN, ``boss`` is the only administrator."""
    auth = home / "authenticate.cgi"
    auth.write_text('#!/bin/sh\n[ "$QUERY_STRING" = "SynoToken=$HTTP_X_SYNO_TOKEN" ] && echo "$HTTP_X_SYNO_TOKEN"\n')
    auth.chmod(0o755)
    (home / "group").write_text("users:x:100:guest\nadministrators:x:101:root,boss\n")
    monkeypatch.setattr(cgi, "AUTH_CGI", str(auth))
    monkeypatch.setattr(cgi, "GROUP_FILE", str(home / "group"))
    monkeypatch.setattr(cgi, "SYNOGROUP", str(home / "missing"))
    return home


def _call(monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes], *,
          body: bytes = b"", **env: str) -> dict:
    values = {"QUERY_STRING": "action=probe", "REQUEST_METHOD": "GET", "HTTP_X_SYNO_TOKEN": "boss",
              "HTTP_SEC_FETCH_SITE": "same-origin", "CONTENT_TYPE": "",
              "CONTENT_LENGTH": str(len(body)), **env}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(body)))
    cgi.main()
    head, _, payload = capsysbinary.readouterr().out.partition(b"\r\n\r\n")
    assert head.startswith(b"Status: 200") and b"no-store" in head and b"nosniff" in head
    return json.loads(payload)


def test_cgi(dsm: Path, monkeypatch: pytest.MonkeyPatch,
             capsysbinary: pytest.CaptureFixture[bytes]) -> None:
    def code(**kwargs: object) -> str:
        return _call(monkeypatch, capsysbinary, **kwargs)["error"]["code"]

    assert code(HTTP_X_SYNO_TOKEN="") == "not_logged_in"
    assert code(HTTP_X_SYNO_TOKEN="guest") == "not_admin"
    assert code(HTTP_SEC_FETCH_SITE="cross-site") == "cross_site"
    assert code(QUERY_STRING="action=nope") == "unknown_action"
    assert code() == "service_down"
    monkeypatch.setattr(cgi, "WRITE_ACTIONS", frozenset({"write"}))
    post = {"QUERY_STRING": "action=write", "REQUEST_METHOD": "POST", "CONTENT_TYPE": "application/json"}
    assert code(QUERY_STRING="action=write") == "bad_request"
    assert code(**{**post, "CONTENT_TYPE": "text/plain"}, body=b"{}") == "bad_request"
    assert code(**post, body=b"[]") == "bad_request"
    assert code(**post, body=b"x" * (MAX_REQUEST + 1)) == "too_large"
    assert code(**post, body=b"{}") == "service_down"

    running = service.create_server(dsm / "api.sock")
    threading.Thread(target=running.serve_forever).start()
    try:
        answer = _call(monkeypatch, capsysbinary)
    finally:
        running.shutdown()
        running.server_close()
    assert answer["success"] and answer["data"]["version"] == __version__


def test_admin_from_synogroup(dsm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = dsm / "synogroup"
    tool.write_text("#!/bin/sh\necho 'Group Name: [administrators]'\necho '0:[domain-admin]'\n")
    tool.chmod(0o755)
    monkeypatch.setattr(cgi, "SYNOGROUP", str(tool))
    assert cgi._is_admin("domain-admin") and not cgi._is_admin("guest")


@pytest.mark.parametrize(("module", "banned"), [
    ("cleanname.dsm.service", ["PySide6"]),
    ("cleanname.dsm.cgi", ["PySide6", "cleanname.core", "cleanname.dsm.service"]),
])
def test_light_imports(module: str, banned: list[str]) -> None:
    code = f"import sys, {module}; print([m for m in {banned!r} if m in sys.modules])"
    done = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": SRC},
                          capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"
