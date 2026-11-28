"""Serve a local Hit editor for the browser."""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import store, studio_compose
from .studio_project import Project

COMMANDS = {"studio": "Open the local editor for clips, stills and Reel exports",
            "compose": "Render a checked sequence from a local edit JSON file"}
STATIC = {"/": "index.html", "/studio.css": "studio.css", "/studio.js": "studio.js",
          "/studio_fx.js": "studio_fx.js"}
STATIC_DIR = Path(__file__).with_name("studio_ui")
PROJECT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")
RANGE = re.compile(r"bytes=(\d{0,20})-(\d{0,20})")
MAX_IMPORT = 1024 * 1024 * 1024


def register(sub, common, account):
    compose = sub.add_parser("compose", parents=[common], help=COMMANDS["compose"],
                             description=COMMANDS["compose"],
                             formatter_class=argparse.RawDescriptionHelpFormatter,
                             epilog=studio_compose.help_text())
    compose.add_argument("edit", type=Path, metavar="EDIT.json", help="Local compose recipe")
    compose.add_argument("--out", type=Path, help="New directory for the MP4 and editable project")
    compose.add_argument("--cache-dir", type=Path, help="Reuse lossless shot renders in this local directory")
    compose.add_argument("--dry-run", action="store_true", help="Validate the edit and return its normalized shots")
    studio = sub.add_parser("studio", parents=[common], help=COMMANDS["studio"])
    studio.add_argument("--project", help="Name of a project to open or create")
    studio.add_argument("--source", type=Path, action="append", default=[], help="Add a local source file")
    studio.add_argument("--edit", type=Path, help="Load a saved Hit edit into the sequence")
    studio.add_argument("--demo", action="store_true", help="Load the Paris sources if they are on this machine")
    studio.add_argument("--port", type=int, default=39885)
    studio.add_argument("--no-open", action="store_true", help="Start without launching the browser")


class StudioServer(ThreadingHTTPServer):
    def __init__(self, port, project):
        super().__init__(("127.0.0.1", port), StudioHandler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = f"http://{self.host}"
        self.project = project


class StudioHandler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        # Project routes and asset names belong to the local editor.
        return

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _json(self, value, status=200):
        raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _status(self, status, message):
        self._json({"error": message}, status)

    def _allowed(self, changing=False):
        if self.headers.get("Host") != self.server.host:
            self._status(403, "Open the Studio using its 127.0.0.1 address.")
            return False
        if changing and (self.headers.get("X-Hit-Studio") != "1"
                         or self.headers.get("Origin") not in (None, self.server.url)
                         or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin")):
            self._status(403, "This request must come from the local editor.")
            return False
        return True

    def _file(self, path, download=False):
        with path.open("rb") as file:
            size = path.stat().st_size
            start, stop = 0, size - 1
            requested = self.headers.get("Range")
            if requested:
                matched = RANGE.fullmatch(requested)
                if matched:
                    first, last = matched.groups()
                    if first:
                        start = int(first)
                        stop = min(stop, int(last)) if last else stop
                    elif last:
                        start = max(0, size - int(last))
                if not matched or not any(matched.groups()) or start > stop:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send_response(206 if requested else 200)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            size_to_send = stop - start + 1
            self.send_header("Content-Length", str(size_to_send))
            if requested:
                self.send_header("Content-Range", f"bytes {start}-{stop}/{size}")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
            self.end_headers()
            file.seek(start)
            while size_to_send:
                chunk = file.read(min(1024 * 1024, size_to_send))
                if not chunk:
                    break
                self.wfile.write(chunk)
                size_to_send -= len(chunk)

    def do_GET(self):
        try:
            if not self._allowed():
                return
            url = urlsplit(self.path)
            if url.path == "/api/session":
                self._json(self.server.project.state())
                return
            if url.path in STATIC:
                path = STATIC_DIR / STATIC[url.path]
            else:
                path = self.server.project.file(url.path)
            if path is None or not path.is_file():
                self._status(404, "File not found in this project.")
                return
            self._file(path, download=url.path.startswith("/export/") and url.query == "download=1")
        except (BrokenPipeError, ConnectionResetError):
            return
        except (store.HitError, OSError) as exc:
            self._status(400, str(exc))

    def do_POST(self):
        try:
            if not self._allowed(changing=True):
                return
            self.connection.settimeout(90)
            length_text = self.headers.get("Content-Length", "")
            if not re.fullmatch(r"\d{1,10}", length_text):
                self._status(411, "Send a request with a known length.")
                return
            length = int(length_text)
            project = self.server.project
            if self.path == "/api/import":
                if not 0 < length <= MAX_IMPORT:
                    self._status(413, "Choose a file up to 1 GiB.")
                    return
                name = unquote(self.headers.get("X-Hit-Name", "")).replace("\\", "/").rsplit("/", 1)[-1]
                if not name or len(name) > 255 or any(ord(char) < 32 for char in name):
                    self._status(400, "Choose a file with a usable name.")
                    return
                self._json(project.import_media(self.rfile, length, name))
                return
            if self.path not in ("/api/scan", "/api/export"):
                self._status(404, "Unknown Studio command.")
                return
            if length > 65536:
                self._status(413, "The edit data is too large.")
                return
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                self._status(400, "Send one edit object.")
                return
            result = (project.scan(body.get("asset")) if self.path == "/api/scan"
                      else project.export(body.get("shots")))
            self._json(result)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (ValueError, UnicodeError):
            self._status(400, "Send valid edit data.")
        except (store.HitError, OSError) as exc:
            self._status(400, str(exc))


def run(args):
    if args.command == "compose":
        from . import ext_media

        try:
            data = studio_compose.compose(args.edit, args.out, args.dry_run, cache_dir=args.cache_dir)
        except OSError as exc:
            raise store.HitError("io_error", str(exc)) from None
        return "compose", data, ext_media.human
    if args.command != "studio":
        return None
    name = args.project or ("paris" if args.demo else "untitled")
    if not PROJECT_NAME.fullmatch(name) or not 0 <= args.port <= 65535:
        raise store.HitError("invalid_payload", "Use a short project name and a port between 0 and 65535.")
    project = Project(store.home() / "out" / "studio" / name)
    if args.demo:
        slides = store.home() / "out" / "paris-carousel-edit" / "slides"
        demo = (("13.mp4", "Paris · Dessert tower"), ("09.jpg", "Paris · Crow and statue"),
                ("03.mp4", "Paris · Street cut"))
        for filename, label in demo:
            if (slides / filename).is_file():
                project.add(slides / filename, label)
        generated = store.home() / "out" / "qwen" / "test-02-full.png"
        if generated.is_file():
            project.add(generated, "Paris café · Local AI edit")
        if (slides / "13.mp4").is_file() and not project.draft.is_file() and not args.edit:
            project.seed([{"source": str(slides / "13.mp4"), "start": 3.2, "end": 6.3,
                           "fit": "pad", "title": "", "effect": "none"}])
    for source in args.source:
        project.add(source)
    if args.edit:
        from .ext_media import _json

        project.seed(_json(args.edit).get("shots"), relative_to=args.edit.expanduser().resolve().parent)
    try:
        server = StudioServer(args.port, project)
    except OSError as exc:
        raise store.HitError("studio_port", f"Studio could not start on port {args.port}: {exc}") from None
    with server:
        print(f"Hit Studio is open at {server.url}/", file=sys.stderr, flush=True)
        if not args.no_open:
            webbrowser.open(f"{server.url}/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return "studio", {"project": str(project.directory)}, lambda data: data["project"]
