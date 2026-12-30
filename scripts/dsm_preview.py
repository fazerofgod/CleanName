#!/usr/bin/env python3
"""Preview packaging/dsm/ui/cleanname.js in a browser, without a NAS (development tool, 127.0.0.1 only).

Real Ext JS 3.4.1 (downloaded once into build/) plus small shims for the DSM classes. api.cgi is answered
by the real service handlers on ``--root`` (a folder holding volume1/<share>/...) or, with ``--fake``,
by canned data with a simulated job.

    PYTHONPATH=src python scripts/dsm_preview.py --fake
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

REPO = Path(__file__).resolve().parent.parent
CACHE = REPO / "build" / "extjs-3.4.1"
CDN = "https://cdnjs.cloudflare.com/ajax/libs/extjs/3.4.1-1/"
API = "/webman/3rdparty/CleanName/api.cgi"

PAGE = """<!doctype html><meta charset="utf-8"><title>CleanName preview</title>
<link rel="stylesheet" href="/ext/resources/css/ext-all.css">
<style>body{background:#2b5d8c;font-family:arial}
/* what DSM's global style sheet may impose: the app must not depend on any default */
/* :where() keeps the specificity of the bare selectors while sparing the preview's own Ext frame */
:where(.x-window-body) * {box-sizing:content-box}
:where(.x-window-body) :is(button,input,select){font:11px verdana;margin:3px}
:where(.x-window-body) div{line-height:20px}
:where(.x-window-body) svg{overflow:visible}
:where(.x-window-body) label{font-weight:bold}
.x-window-body{padding:4px}</style><body>
<script src="/ext/adapter/ext/ext-base.js"></script><script src="/ext/ext-all.js"></script>
<script>
Ext.BLANK_IMAGE_URL = "/ext/resources/images/default/s.gif";
window.errors = [];
window.addEventListener("error", function (e) { window.errors.push(String(e.message)); });
Ext.define = function (name, def) {
    var dot = name.lastIndexOf("."), body = {};
    var base = def.extend.split(".").reduce(function (o, k) { return o[k]; }, window);
    Object.keys(def).forEach(function (k) {
        var v = def[k];
        if (k === "extend") { return; }
        body[k] = typeof v !== "function" ? v : function () {
            var previous = this.$super;
            this.$super = base.prototype[k];
            try { return v.apply(this, arguments); } finally { this.$super = previous; }
        };
    });
    Ext.ns(name.slice(0, dot))[name.slice(dot + 1)] = Ext.extend(base, body);
};
Ext.ns("SYNO.SDS");
SYNO.SDS.AppInstance = Ext.extend(Object, {
    constructor: function () {
        var Window = this.appWindowName.split(".").reduce(function (o, k) { return o[k]; }, window);
        this.window = new Window({appInstance: this});
        this.window.show();
    },
    callParent: function (args) { return this.$super.apply(this, args); }
});
SYNO.SDS.AppWindow = Ext.extend(Ext.Window, {
    callParent: function (args) { return this.$super.apply(this, args); }
});
window._S = function () { return "preview-token"; };
</script><script src="/cleanname.js"></script>
<script>Ext.onReady(function () {
    window.app = new SYNO.SDS.App.CleanName.Instance({});
});</script>
"""

HOSTILE = 'Evil <img src=x onerror="window.pwned=1"> \'quoted\' & "more".2020.mkv'
DOWNLOADS, LIBRARY, USB = "/volume1/downloads", "/volume1/video/library", "/volumeUSB1/usbshare/Old <disk>"
LABELS = {"ready": "Ready", "review": "Review", "conflict": "Conflict", "error": "Error",
          "unchanged": "Unchanged", "excluded": "Excluded"}


def pairs(*values):
    return [[key, label] for key, label in values]


CHOICES = {
    "preset": pairs(("", "Custom"), ("plex", "Plex"), ("compact", "Compact")),
    "title_case": pairs(("auto", "Auto"), ("preserve", "Preserve"), ("title", "Title Case")),
    "word_separator": pairs(("space", "Spaces"), ("dot", "Dots")),
    "collections_mode": pairs(("off", "Off"), ("sequels", "Sagas and sequels"), ("distributor", "Studio")),
    "collections_sort": pairs(("name", "By name"), ("date", "By release date")),
    "cleanup_action": pairs(("quarantine", "Quarantine"), ("delete", "Delete permanently")),
    "content_type": pairs(("", "Automatic"), ("movie", "Movie"), ("episode", "Episode"),
                          ("featurette", "Featurette"), ("sample", "Sample")),
    "type_filter": pairs(("all", "All types"), ("movies", "Movies"), ("episodes", "Episodes"),
                         ("season_packs", "Season packs"), ("extras", "Extras"), ("subtitles", "Subtitles"),
                         ("other", "Other"), ("linked", "With extras / linked files")),
    "status_filter": pairs(("all", "All statuses"), ("to_rename", "To rename"), ("ready", "Ready"),
                           ("review", "Needs review"), ("problems", "Conflicts & errors"),
                           ("unchanged", "Unchanged"), ("excluded", "Excluded"), ("ignored", "Ignored")),
    "watch_type": pairs(("auto", "Films and series"), ("film", "Films"), ("serie", "Series")),
    "watch_preset": pairs(("", "Default for this type"), ("plex", "Plex")),
}


class Fake:
    """Canned answers for the API contract (docs/DSM_API.md); a reading job lasts about 8 s."""

    def __init__(self, count: int = 0, empty: bool = False) -> None:
        self.now = time.time()
        self.rows: list[dict] = []
        self.folders: list[dict] = []
        self.shortcuts = [] if empty else [
            self._shortcut(DOWNLOADS), self._shortcut(LIBRARY),
            {**self._shortcut(USB), "available": False, "scanned": False}]
        self.demo(count)
        if empty:
            self.rows, self.folders = [], []
        self.revision, self.job, self.last, self.next = 1, None, None, 0
        self.values = {"preset": "", "movie_folders": True, "title_case": "auto", "word_separator": "space",
                       "colon_replacement": " - ", "collections_mode": "off", "collections_sort": "date",
                       "online_enabled": False, "language": "en-US", "replace_episode_titles": False,
                       "cleanup_action": "quarantine"}
        self.token = self.paused = False
        self.measured = {DOWNLOADS: self.now - 3600}
        self.watched = [{"path": DOWNLOADS, "type": "auto", "destination": "/volume1/video",
                         "collections": "off", "preset": "", "enabled": True}]

    @staticmethod
    def _shortcut(path, magic=False):
        return {"path": path, "name": path.rsplit("/", 1)[1], "count": 0, "scanned": True,
                "verified_at": time.time(), "available": True, "magic": magic}

    def row(self, depth, name, new="", *, origin=DOWNLOADS, is_dir=False, folder=False, kind="movie",
            label="Movie", key="ready", count=0, age=0):
        ident = f"r{len(self.rows)}"
        checkable = key in ("ready", "review") and bool(new)
        types = {"movie": ["movies"], "episode": ["episodes"], "featurette": ["extras"],
                 "sample": ["other"], "": ["subtitles"] if name.endswith(".srt") else []}[kind]
        problems = [] if key in ("ready", "unchanged", "excluded") else [
            {"cause": "Several films match this title", "solution": "Check the year and edit the name"}]
        self.rows.append({
            "id": ident, "depth": depth, "folder": folder, "is_dir": is_dir or folder, "count": count,
            "origin": origin, "name": name, "folder_path": origin, "new_name": "" if key == "unchanged" else new,
            "type": kind, "type_label": label, "types": types, "can_type": bool(kind) and not folder,
            "can_rename": not folder, "checkable": checkable, "checked": checkable and key == "ready",
            "status": key, "status_label": LABELS[key], "ignored": False, "added": self.now - age,
            "size": None if folder else 1 << 30, "message": "", "problems": problems})

    def demo(self, count):
        row = self.row
        row(0, "The Matrix (1999)", folder=True, kind="", label="", key="unchanged", count=1)
        row(1, "The Matrix (1999).mkv", key="unchanged")
        row(0, "House.of.the.Dragon.S01E01.2160p.UHD.BluRay.DDP5.1.H.264-GROUP.mkv",
            "House of the Dragon/House of the Dragon - S01E01.mkv", kind="episode", label="Episode", age=60)
        row(0, "Breaking.Bad.S02.1080p.BluRay.x264-GROUP", "Breaking Bad - Saison 2", is_dir=True, kind="",
            label="", count=4, age=120)
        row(1, "Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv", "Breaking Bad - S02E04.mkv", kind="episode",
            label="Episode", age=120)
        row(1, "Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv", "Breaking Bad - S02E03.mkv", kind="episode",
            label="Episode", count=2, age=130)
        for lang in ("en", "fr"):
            row(2, f"Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.{lang}.srt", f"Breaking Bad - S02E03.{lang}.srt",
                kind="", label=f"Subtitle ({lang})", age=130)
        row(0, "Dune.Part.Two.2024.2160p.TrueHD.7.1-GROUP.mkv", "Dune Part Two (2024)/Dune Part Two (2024).mkv",
            age=200)
        row(0, HOSTILE, HOSTILE, age=210)
        row(0, "The.Matrix.1999.1080p.BluRay.x264-GROUP", "The Matrix (1999)", is_dir=True, kind="", label="",
            count=8, age=300)
        row(1, "Sample", folder=True, kind="", label="", key="unchanged", count=1, age=300)
        row(2, "the.matrix.1999.sample.mkv", kind="sample", label="Sample", key="excluded", age=300)
        row(1, "Subs", "Subs", is_dir=True, kind="", label="", count=3, age=300)
        row(2, "und.srt", "The Matrix (1999).und.srt", kind="", label="Subtitle (und)", key="review", age=300)
        row(2, "French.srt", "The Matrix (1999).fr.srt", kind="", label="Subtitle (fr)", age=300)
        row(0, "Alien.mkv", "Alien (1979).mkv", key="conflict", age=400)
        row(0, "Inception.2010.1080p.mkv", "Inception (2010).mkv", origin=LIBRARY, key="unchanged", age=500)
        for i in range(count):
            key = ("ready", "ready", "review", "ready", "unchanged")[i % 5]
            row(0, f"The.Extraordinarily.Long.Title.Of.A.Film.Part.{i:05}.2019.MULTi.2160p.x265-GROUP.mkv",
                f"The Extraordinarily Long Title Part {i:05} (2019).mkv", key=key, age=1000 + i)
        for name, new in (("Breaking.Bad.S02.1080p.BluRay.x264-GROUP", "Breaking Bad/Breaking Bad - Saison 2"),
                          ("The.Matrix.1999.1080p.BluRay.x264-GROUP", "The Matrix (1999)")):
            self.folders.append({"id": f"dir:{len(self.folders)}", "origin": DOWNLOADS, "name": name,
                                 "folder_path": DOWNLOADS, "new_name": new, "checkable": True, "checked": True,
                                 "status": "ready", "status_label": "Ready", "message": ""})

    def pending(self):
        return {"files": sum(r["checked"] for r in self.rows if not r["is_dir"]),
                "folders": sum(f["checked"] for f in self.folders)}

    def start(self, kind, path="", seconds=None):
        self.next += 1
        self.job = {"id": self.next, "kind": kind, "path": path, "at": time.time(),
                    "seconds": seconds or {"shortcut_add": 8, "refresh": 8, "apply": 6}.get(kind, 2)}
        return {"job": self.next}

    def tick(self):
        job = self.job
        if not job or time.time() < job["at"] + job["seconds"]:
            return
        kind = job["kind"]
        if kind == "shortcut_add":
            for shortcut in self.shortcuts:
                if shortcut["path"] == job["path"]:
                    shortcut["scanned"] = True
            for i in range(12):
                self.row(0, f"New.Film.{i}.2020.mkv", f"New Film {i} (2020).mkv", origin=job["path"])
        if kind == "size_scan":
            self.measured.update({p: time.time() for p in job["paths"]})
        failed = kind in ("apply", "undo")
        self.finish(job["id"], kind, f"{kind.replace('_', ' ').capitalize()} done: 40 items, {int(failed)} failed",
                    ['<img src=x onerror="window.pwned=2">.mkv: permission denied'] * failed)

    def finish(self, ident, kind, message, details, cancelled=False):
        self.last = {"id": ident, "kind": kind, "ok": not details and not cancelled, "cancelled": cancelled,
                     "code": "", "message": message, "details": details}
        self.job = None
        self.revision += 1

    def job_status(self):
        job = self.job
        if not job:
            return None
        spent = time.time() - job["at"]
        ratio = min(1.0, spent / job["seconds"])
        phase, done, total, began = {"apply": "applying", "undo": "undoing", "size_scan": "measuring",
                                     "cleanup_scan": "scanning", "cleanup_run": "cleaning"}.get(job["kind"]), \
            int(40 * ratio), 40, job["at"]
        if not phase:
            if ratio < .4:
                phase, done, total = "scanning", 0, 0
            elif ratio < .9:
                phase, done, total, began = "analyzing", int(1240 * (ratio - .4) * 2), 1240, \
                    job["at"] + .4 * job["seconds"]
            else:
                phase, done, total = "planning", 0, 0
        return {"id": job["id"], "kind": job["kind"], "phase": phase, "done": done, "total": total,
                "files": int(min(ratio / .4, 1) * 1240), "folders": int(min(ratio / .4, 1) * 187),
                "found": int(max(ratio - .4, 0) * 1500), "shortcut": job["path"], "shortcut_index": 1,
                "shortcut_count": 1 if job["kind"] == "shortcut_add" else 3,
                "current": f"Show <S0{int(spent) % 7}>/Episode.{int(spent * 9):04}.1080p.WEB.x264-GROUP.mkv",
                "started_at": job["at"], "phase_started_at": began, "cancelling": False}

    def actions(self):
        def action(ident, media, text, row, hint="", fixable=True):
            return {"id": ident, "media": media, "folder": "downloads", "text": text, "hint": hint,
                    "fixable": fixable, "origin": DOWNLOADS, "path": f"{DOWNLOADS}/{media}", "item_ids": [row]}

        if not self.rows:
            return []
        return [
            {"key": "alerts", "title": "Errors", "explanation": "These items cannot be renamed as they are. Fix "
             "gives another name to the files that clash.", "actions": [
                 action("e1", "Alien", "Two files would get the name Alien (1979).mkv", "r16")]},
            {"key": "collections", "title": "Collections", "explanation": "These films belong to the same saga.",
             "actions": []},
            {"key": "renames", "title": "Renames", "explanation": "These names do not follow your naming format. "
             "Fix renames them where they are.", "actions": [
                 action(f"n{i}", "Breaking Bad" if i < 3 else HOSTILE, f"Rename to Breaking Bad - S02E0{i}.mkv",
                        "r4") for i in range(5)]},
            {"key": "moves", "title": "Moves into folders", "explanation": "These files are not in the folder of "
             "their film or season. Fix moves them there.", "actions": [
                 action("m1", "Dune Part Two", "Move into Dune Part Two (2024)", "r8", "(new folder)")]},
        ]

    def node(self, path, size, depth, seed):
        name = path.rsplit("/", 1)[1]
        node = {"name": name, "path": path, "size": size, "is_dir": depth < 4, "children": []}
        if depth < 4:
            shares = [.42, .23, .14, .08, .05] + [.008] * 8
            for i, share in enumerate(shares[(seed % 3):]):
                child = f"{path}/" + ("Film <b>%d</b>.mkv" % i if depth == 3 else f"Season {depth}{i}")
                node["children"].append(self.node(child, int(size * share), depth + 1, seed + i + 1))
        return node

    def sizes(self, path):
        wanted = [s["path"] for s in self.shortcuts if s["available"]]
        missing = [p for p in wanted if p not in self.measured]
        root = None
        if path and not any(path == m or path.startswith(m + "/") for m in self.measured):
            missing = [path]
        elif path:
            root = self.node(path, 300 << 30, 0, len(path))
        else:
            kids = [self.node(p, (500 >> i) << 30, 1, i) for i, p in enumerate(wanted) if p in self.measured]
            if kids:
                root = {"name": "All", "path": "", "size": sum(k["size"] for k in kids), "is_dir": True,
                        "children": kids}
        return {"path": path, "measured_at": self.now if root else None, "missing": missing, "root": root}

    def cleanup(self):
        def entry(ident, name, size, rule, selected=True):
            return {"id": ident, "name": name, "location": "downloads/Dune.2160p-GROUP", "size": size,
                    "is_dir": size is None, "rule": rule, "action_label": "Quarantine", "selected": selected}

        return {"id": "c1", "scanned": 412, "partial": False, "partial_reason": "", "warnings": [], "notes": [],
                "default_action": "quarantine", "protected": [{"name": "a", "location": "b", "rule": "c"}],
                "errors": [], "groups": [
                    {"level": 1, "title": "Level 1 — almost certainly useless", "categories": [
                        {"key": "system", "title": "System files", "entries": [
                            entry("1", "Thumbs.db", 18000, "name:Thumbs.db")]},
                        {"key": "web", "title": "Web shortcuts", "entries": [
                            entry("2", HOSTILE, 120, "ext:.url")]}]},
                    {"level": 2, "title": "Level 2 — probably useless", "categories": [
                        {"key": "text", "title": "Text & metadata", "entries": [
                            entry("3", "Dune.Part.Two.2024.nfo", 2200, "ext:.nfo", False)]},
                        {"key": "samples", "title": "Samples", "entries": [
                            entry("4", "Sample", None, "sample-folder"),
                            entry("5", "dune.sample.mkv", 8000, "certified-sample", False)]}]}]}

    def handle(self, action, params):
        self.tick()
        if action == "status":
            rows = [r for r in self.rows if r["checked"]]
            for shortcut in self.shortcuts:
                shortcut["count"] = sum(r["origin"] == shortcut["path"] for r in rows)
            return {"version": "preview", "revision": self.revision, "job": self.job_status(), "last": self.last,
                    "shortcuts": self.shortcuts, "pending": self.pending(), "watch": "Watching",
                    "watch_active": True}
        if action == "browse":
            base = params.get("path") or "/volume1"
            names = ["downloads", "video", "music <i>x</i>", "readonly"] if base == "/volume1" else ["New", "Old"]
            return {"path": base, "folders": [
                {"path": f"{base}/{n}", "name": n, "readable": True, "writable": n != "readonly"} for n in names]}
        if action == "items":
            files = [r for r in self.rows if not r["folder"]]
            return {"revision": self.revision, "rows": self.rows, "folders": self.folders,
                    "pending": self.pending(), "counts": {
                        "total": len(files), **{k: sum(r["status"] == k for r in files) for k in LABELS},
                        "ignored": sum(r["ignored"] for r in files)}}
        if action == "actions":
            return {"revision": self.revision, "collections_active": self.values["collections_mode"] != "off",
                    "tabs": self.actions()}
        if action == "sizes":
            return self.sizes(params.get("path", ""))
        if action == "check":
            for row in self.rows + self.folders:
                if row["checkable"] and row["id"] in params["ids"]:
                    row["checked"] = params["value"]
            self.revision += 1
            return {"checked": {r["id"]: r["checked"] for r in self.rows + self.folders if r["checkable"]},
                    "pending": self.pending(), "revision": self.revision}
        if action == "shortcut_add":
            path = params["path"]
            self.shortcuts.append({**self._shortcut(path, params["magic"]), "scanned": False})
            return self.start(action, path)
        if action == "shortcut_remove":
            self.shortcuts = [s for s in self.shortcuts if s["path"] != params["path"]]
            self.rows = [r for r in self.rows if r["origin"] != params["path"]]
            self.revision += 1
        if action == "size_scan":
            result = self.start(action)
            self.job["paths"] = params["paths"] or [s["path"] for s in self.shortcuts if s["available"]]
            return result
        if action in ("refresh", "apply", "undo", "edit", "ignore", "fix", "cleanup_scan", "cleanup_run",
                      "quarantine_empty"):
            return self.start(action, (params.get("paths") or [""])[0])
        if action == "cancel" and self.job:
            self.finish(self.job["id"], self.job["kind"], "Cancelled.", [], cancelled=True)
        if action == "cleanup":
            return self.cleanup()
        if action == "quarantine":
            return {"roots": [{"root": DOWNLOADS, "files": 12, "size": 4 << 20}]}
        if action == "history":
            return {"batches": [
                {"id": f"b{i}", "created_at": time.time() - i * 86400, "kind": "apply", "done": 12 - i,
                 "failed": i, "skipped": 0, "complete": i != 1, "undone": i == 2, "undoable": i != 2}
                for i in range(3)]}
        if action == "history_detail":
            return {"id": params["id"], "ops": [
                {"source": "/volume1/downloads/<img src=x onerror=window.pwned=3>.mkv",
                 "target": "/volume1/video/A film (2019)/A film (2019).mkv", "state": "done", "message": ""}]}
        if action == "watch_save":
            self.watched = params["folders"]
        if action == "watch_pause":
            self.paused = params["value"]
        if action in ("watch", "watch_save"):
            return {"paused": self.paused, "status": "Watching", "folders": self.watched, "errors": [],
                    "entries": [{"id": f"e{i}", "path": f"/volume1/downloads/Show <S0{i}> & more", "state": state,
                                 "message": "Waiting for the download to finish", "batch_id": "",
                                 "updated": time.time()} for i, state in enumerate(("held", "done", "waiting"))],
                    "events": [{"at": time.time(), "level": "info", "path": "/volume1/downloads/<b>x</b>",
                                "message": "Organised"}]}
        if action == "settings_save":
            self.values.update(params.get("values", {}))
            self.token = bool(params["token"]) if "token" in params else self.token
            return {"job": None}
        if action == "settings":
            return {"values": self.values, "token_set": self.token, "choices": CHOICES}
        return {}


def real_handler(root: Path):
    """The service in-process: ``handle_line`` on the folder ``root`` standing for ``/``."""
    os.environ.setdefault("CLEANNAME_HOME", tempfile.mkdtemp(prefix="cleanname-preview-"))
    import importlib

    from cleanname.dsm import service

    modules = [service]
    try:
        modules.append(importlib.import_module("cleanname.dsm.api"))
    except ModuleNotFoundError:
        pass
    for module in modules:
        if hasattr(module, "VOLUMES_ROOT"):
            module.VOLUMES_ROOT = root.resolve()
    if len(modules) > 1 and hasattr(modules[1], "Api"):
        api = modules[1].Api()
        service.HANDLERS.update(api.handlers())
        api.start()

    def answer(action, params):
        line = json.dumps({"action": action, "params": params, "user": "preview"}).encode()
        return service.handle_line(line)

    return answer


def ext_file(name: str) -> bytes:
    target = (CACHE / name).resolve()
    if not target.is_relative_to(CACHE.resolve()):
        raise FileNotFoundError(name)
    if not target.exists():
        with urllib.request.urlopen(CDN + name, timeout=30) as response:
            data = response.read()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return target.read_bytes()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--fake", action="store_true", help="canned data")
    group.add_argument("--root", type=Path, help="temporary folder standing for / (holds volume1/...)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--rows", type=int, default=0, help="with --fake: that many more rows")
    parser.add_argument("--empty", action="store_true", help="with --fake: no shortcut yet")
    args = parser.parse_args()
    if args.fake:
        fake = Fake(args.rows, args.empty)
        answer = lambda action, params: {"success": True, "data": fake.handle(action, params)}  # noqa: E731
    else:
        answer = real_handler(args.root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, body: bytes, kind: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            # A page of another site must not reach the real handlers through this local server.
            if self.headers.get("Host", "") != f"127.0.0.1:{args.port}":
                return self.send_error(403)
            url = urlsplit(self.path)
            if url.path == API:
                if self.headers.get("X-SYNO-TOKEN") != "preview-token":
                    return self.send_error(403)
                params = dict(parse_qsl(url.query, keep_blank_values=True))
                if self.command == "POST":
                    params = {"action": params["action"]}
                    body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                action = params.pop("action")
                if self.command == "POST":
                    params = json.loads(body or b"{}")
                self.send(json.dumps(answer(action, params)).encode(), "application/json")
            elif url.path == "/":
                self.send(PAGE.encode(), "text/html; charset=utf-8")
            elif url.path == "/cleanname.js":
                self.send((REPO / "packaging/dsm/ui/cleanname.js").read_bytes().replace(b"@VERSION@", b"preview"),
                          "text/javascript; charset=utf-8")
            elif url.path.startswith("/ext/"):
                try:
                    data = ext_file(url.path[5:])
                except OSError:
                    return self.send_error(404)
                kinds = {".js": "text/javascript", ".css": "text/css", ".gif": "image/gif", ".png": "image/png"}
                self.send(data, kinds.get(Path(url.path).suffix, "application/octet-stream"))
            else:
                self.send_error(404)

        do_POST = do_GET

    print(f"http://127.0.0.1:{args.port}/", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())
