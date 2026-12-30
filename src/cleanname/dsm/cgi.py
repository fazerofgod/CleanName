"""DSM CGI: check the session and forward the request to the service (stdlib only, kept light)."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qsl, quote

from cleanname.dsm import MAX_REQUEST, READ_ACTIONS, SOCKET_NAME, WRITE_ACTIONS

AUTH_CGI = "/usr/syno/synoman/webman/modules/authenticate.cgi"
GROUP_FILE = "/etc/group"
SYNOGROUP = "/usr/syno/sbin/synogroup"
DEFAULT_HOME = "/var/packages/CleanName/var"
SERVICE_TIMEOUT = 60

COMPRESS_OVER = 100_000  # bytes

class _Refused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _read_body() -> bytes:
    try:
        length = max(int(os.environ.get("CONTENT_LENGTH") or 0), 0)
    except ValueError:
        length = 0
    body = sys.stdin.buffer.read(min(length, MAX_REQUEST + 1))
    # nginx wants the whole body consumed before the answer, even a refused one.
    remaining = length - len(body)
    while remaining > 0 and (chunk := sys.stdin.buffer.read(min(remaining, 65536))):
        remaining -= len(chunk)
    if length > MAX_REQUEST:
        raise _Refused("too_large", "request too large")
    return body


def _output(command: list[str], env: dict[str, str] | None = None) -> str:
    try:
        done = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.decode("utf-8", errors="replace").strip() if done.returncode == 0 else ""


def _authenticate() -> str:
    env = dict(os.environ)
    env["QUERY_STRING"] = "SynoToken=" + quote(env.get("HTTP_X_SYNO_TOKEN", ""), safe="")
    env["REQUEST_METHOD"] = "GET"
    env.pop("CONTENT_LENGTH", None)
    env.pop("CONTENT_TYPE", None)
    user = _output([AUTH_CGI], env)
    if not user:
        raise _Refused("not_logged_in", "no valid DSM session, sign in to DSM again")
    return user


def _is_admin(user: str) -> bool:
    try:
        lines = Path(GROUP_FILE).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        fields = line.split(":")
        if fields[0] == "administrators" and user in fields[-1].split(","):
            return True
    listing = _output([SYNOGROUP, "--get", "administrators"])
    return user in re.findall(r"^\s*\d+:\[(.*)\]\s*$", listing, re.MULTILINE)


def _forward(request: dict[str, object]) -> bytes:
    path = Path(os.environ.get("CLEANNAME_HOME") or DEFAULT_HOME) / SOCKET_NAME
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(SERVICE_TIMEOUT)
            sock.connect(str(path))
            sock.sendall(json.dumps(request).encode() + b"\n")
            answer = b"".join(iter(lambda: sock.recv(65536), b""))
    except (FileNotFoundError, ConnectionRefusedError):
        raise _Refused("service_down", "the CleanName service is not running "
                       "(start the package in Package Center)") from None
    except OSError as exc:
        raise _Refused("service_error", f"cannot talk to the CleanName service: {exc}") from None
    if not answer:
        raise _Refused("service_error", "the CleanName service did not answer")
    return answer


def _handle() -> bytes:
    body = _read_body()
    if os.environ.get("HTTP_SEC_FETCH_SITE", "") not in ("", "same-origin", "none"):
        raise _Refused("cross_site", "cross-site request refused")
    user = _authenticate()
    if not _is_admin(user):
        raise _Refused("not_admin", "CleanName is reserved to DSM administrators")
    params: object = dict(parse_qsl(os.environ.get("QUERY_STRING", "")))
    action = params.pop("action", "")
    params.pop("SynoToken", None)
    if action in WRITE_ACTIONS:
        content_type = os.environ.get("CONTENT_TYPE", "").split(";")[0].strip().lower()
        if os.environ.get("REQUEST_METHOD") != "POST" or content_type != "application/json":
            raise _Refused("bad_request", "this action needs a POST of application/json")
        try:
            params = json.loads(body)
        except (ValueError, RecursionError):
            params = None
        if not isinstance(params, dict):
            raise _Refused("bad_request", "the body must be a JSON object")
    elif action not in READ_ACTIONS:
        raise _Refused("unknown_action", "unknown action")
    return _forward({"action": action, "params": params, "user": user})


def main() -> None:
    try:
        answer = _handle()
    except Exception as exc:  # noqa: BLE001 - nginx would replace an error status with HTML
        if isinstance(exc, _Refused):
            code, message = exc.code, exc.message
        else:
            print(f"CleanName CGI: {exc!r}", file=sys.stderr)
            code, message = "internal", "internal error"
        answer = json.dumps({"success": False,
                             "error": {"code": code, "message": message}}).encode()
    encoding = b""
    if len(answer) > COMPRESS_OVER and "gzip" in os.environ.get("HTTP_ACCEPT_ENCODING", ""):
        import gzip  # only for the long lists: every request starts a new interpreter

        answer = gzip.compress(answer, 1)
        encoding = b"Content-Encoding: gzip\r\n"
    sys.stdout.buffer.write(b"Status: 200 OK\r\n" + encoding + b"Vary: Accept-Encoding\r\n"
                            b"Content-Type: application/json; charset=utf-8\r\n"
                            b"Cache-Control: no-store\r\n"
                            b"X-Content-Type-Options: nosniff\r\n\r\n" + answer)
    sys.stdout.buffer.flush()
