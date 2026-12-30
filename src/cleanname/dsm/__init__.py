"""Synology DSM front end: a Python service behind a CGI; action names are shared here."""

from __future__ import annotations

READ_ACTIONS = frozenset({"probe", "status", "browse", "items", "actions", "sizes", "cleanup", "quarantine",
                          "history", "history_detail", "watch", "settings"})
WRITE_ACTIONS = frozenset({"shortcut_add", "shortcut_remove", "refresh", "edit", "ignore", "check", "apply", "fix",
                           "cancel", "undo", "size_scan", "cleanup_scan", "cleanup_run", "quarantine_empty",
                           "watch_save", "watch_retry", "watch_accept", "watch_pause", "settings_save"})  # POST only
SOCKET_NAME = "api.sock"
MAX_REQUEST = 1024 * 1024
