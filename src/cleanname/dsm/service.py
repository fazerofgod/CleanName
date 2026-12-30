"""The DSM daemon: one JSON request line per connection on a private Unix socket."""

from __future__ import annotations

import json
import logging
import os
import platform
import pwd
import re
import signal
import socketserver
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cleanname import __version__
from cleanname.core import fsops
from cleanname.core.cleaner import clean_name
from cleanname.core.config import app_support_dir
from cleanname.dsm import MAX_REQUEST, SOCKET_NAME
from cleanname.dsm.api import Api, ApiError, shares
from cleanname.logging_setup import setup_logging

log = logging.getLogger("cleanname.dsm.service")

DSM_VERSION_FILE = Path("/etc.defaults/VERSION")
READ_TIMEOUT = 30
SAMPLE_NAME = "The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv"


def _dsm_version() -> str:
    try:
        text = DSM_VERSION_FILE.read_text(encoding="utf-8")
    except OSError:
        return ""
    values = dict(re.findall(r'^(\w+)="([^"]*)"', text, re.MULTILINE))
    return "-".join(filter(None, (values.get("productversion"), values.get("buildnumber"))))


def _check_rename() -> dict[str, Any]:
    """Prove on the real data volume that a rename never replaces an existing file."""
    atomic = False
    try:
        with tempfile.TemporaryDirectory(dir=app_support_dir()) as tmp:
            first, second, target = (Path(tmp) / n for n in ("first", "second", "target"))
            first.write_bytes(b"first")
            fsops.rename_no_replace(first, target)
            second.write_bytes(b"second")
            try:
                fsops.rename_no_replace(second, target)
            except FileExistsError:
                pass
            else:
                return {"ok": False, "atomic": False, "message": "an existing file was replaced"}
            if target.read_bytes() != b"first" or second.read_bytes() != b"second":
                return {"ok": False, "atomic": False, "message": "files changed by a refused rename"}
            try:
                fsops._renamex(os.fsencode(second), os.fsencode(first), fsops.RENAME_EXCL)
                atomic = True
            except AttributeError:
                pass
            except OSError as exc:
                if exc.errno not in fsops._FALLBACK_ERRNOS:
                    raise
    except OSError as exc:
        return {"ok": False, "atomic": atomic, "message": str(exc)}
    return {"ok": True, "atomic": atomic, "message": ""}


def _probe(params: dict[str, Any], user: str) -> dict[str, Any]:
    uid = os.getuid()
    try:
        account = pwd.getpwuid(uid).pw_name
    except KeyError:
        account = ""
    release = clean_name(SAMPLE_NAME).release
    return {
        "version": __version__,
        "python": platform.python_version(),
        "machine": platform.machine(),
        "dsm": _dsm_version(),
        "uid": uid,
        "user": account,
        "shares": shares(),
        "rename": _check_rename(),
        "engine": {"sample": SAMPLE_NAME, "title": release.title, "year": release.year},
    }


# One handler per name of READ_ACTIONS | WRITE_ACTIONS: handler(params, DSM user) -> data (main adds Api's).
HANDLERS: dict[str, Callable[[dict[str, Any], str], Any]] = {"probe": _probe}


def _error(code: str, message: str) -> dict[str, Any]:
    return {"success": False, "error": {"code": code, "message": message}}


def handle_line(line: bytes) -> dict[str, Any]:
    if len(line) > MAX_REQUEST:
        return _error("too_large", "request too large")
    try:
        request = json.loads(line)
        action, params, user = request["action"], request["params"], request["user"]
        if not (isinstance(action, str) and isinstance(params, dict) and isinstance(user, str)):
            raise TypeError("wrong field types")
    except (ValueError, KeyError, TypeError, RecursionError):
        return _error("bad_request", "malformed request")
    handler = HANDLERS.get(action)
    if handler is None:
        return _error("unknown_action", "unknown action")
    try:
        return {"success": True, "data": handler(params, user)}
    except ApiError as exc:
        return _error(exc.code, exc.message)
    except Exception:
        log.exception("action %s failed", action)
        return _error("internal", "internal error, see the CleanName log")


class _Handler(socketserver.StreamRequestHandler):
    timeout = READ_TIMEOUT

    def handle(self) -> None:
        try:
            line = self.rfile.readline(MAX_REQUEST + 1)
        except TimeoutError:
            return
        if line:
            self.wfile.write(json.dumps(handle_line(line)).encode() + b"\n")


def create_server(path: Path) -> socketserver.ThreadingUnixStreamServer:
    """Bind the API socket, readable by the package user only (a stale one is replaced)."""
    path.unlink(missing_ok=True)
    # Only around bind: a process-wide restrictive umask would leak into the media folders.
    previous = os.umask(0o177)
    try:
        return socketserver.ThreadingUnixStreamServer(str(path), _Handler)
    finally:
        os.umask(previous)


def main() -> None:
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    app_support_dir().mkdir(parents=True, exist_ok=True)
    setup_logging()
    api = Api()
    HANDLERS.update(api.handlers())
    api.start()
    path = app_support_dir() / SOCKET_NAME
    server = create_server(path)
    threading.Thread(target=server.serve_forever, name="api").start()
    log.info("CleanName %s service listening on %s", __version__, path)
    try:
        stop.wait()
    finally:
        server.shutdown()
        path.unlink(missing_ok=True)
        server.server_close()  # waits for the requests in progress
        api.close()
        log.info("service stopped")


if __name__ == "__main__":
    main()
