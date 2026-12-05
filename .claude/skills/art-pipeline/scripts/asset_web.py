#!/usr/bin/env python3
"""asset_web — a small local web server for reviewing game assets.

Serves one or more named *sections*, each a folder of per-issue subfolders
(e.g. `visual` → `<repo>/art/concepts`, `audio` → `<repo>/audio/concepts`):

  /                     index: every section and its issue folders, newest first
  /<section>/           that section's issue folders, newest first
  /<section>/<ID>/...   files as-is (a folder's index.html, e.g. a contact sheet)

Old links without a section (`/<ID>/...`) redirect (302) to the `--legacy`
section when that folder exists there. Paths never leave a section's folder.
Audio files are served with audio/* types so <audio> players work.

  python3 asset_web.py --section visual=<dir> --section audio=<dir> \\
      [--legacy visual] [--port 9090]

Binds 127.0.0.1 only. Stdlib only. Section folders that don't exist yet are
created. The section → folder table is the one place to add more roots.
"""
from __future__ import annotations

import argparse
import html
import mimetypes
import sys
import urllib.parse
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BIND = "127.0.0.1"
EXTRA_TYPES = {
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".opus": "audio/ogg",
    ".webp": "image/webp",
}

PAGE_CSS = """
:root{--bg:#f6f6f4;--fg:#1b1b1b;--muted:#666;--line:#ddd;--accent:#d9480f}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#eee;--muted:#999;--line:#333;--accent:#ff8a4c}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
h1{font-size:20px;margin:0 0 12px}h2{font-size:16px;margin:18px 0 6px}
ul{list-style:none;padding:0;margin:0}li{padding:4px 0;border-bottom:1px solid var(--line)}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.muted{color:var(--muted);font-size:13px}
"""


def issue_folders(root: Path) -> list[Path]:
    """The section's subfolders, newest (last modified) first."""
    if not root.is_dir():
        return []
    dirs = [p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")]
    return sorted(dirs, key=lambda p: p.stat().st_mtime, reverse=True)


def page(title: str, body: str) -> bytes:
    e = html.escape
    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{e(title)}</title><style>{PAGE_CSS}</style></head><body>{body}</body></html>"
    ).encode()


def folder_list(section: str, root: Path, limit: int | None = None) -> str:
    e = html.escape
    folders = issue_folders(root)
    if not folders:
        return "<p class=muted>Nothing here yet.</p>"
    shown = folders[:limit] if limit else folders
    items = "".join(
        f"<li><a href='/{e(section)}/{urllib.parse.quote(p.name)}/'>{e(p.name)}</a></li>" for p in shown
    )
    more = (f"<p class=muted><a href='/{e(section)}/'>all {len(folders)} →</a></p>"
            if limit and len(folders) > limit else "")
    return f"<ul>{items}</ul>{more}"


def make_handler(sections: dict[str, Path], legacy: str | None):
    class Handler(SimpleHTTPRequestHandler):
        extensions_map = {**SimpleHTTPRequestHandler.extensions_map, **EXTRA_TYPES}

        def log_message(self, fmt, *args):  # quieter: one line per request on stderr
            sys.stderr.write("asset_web: " + (fmt % args) + "\n")

        def _send_page(self, body: bytes):
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, to: str):
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _route(self):
            """Returns True if the request was answered here; otherwise sets
            self._root for SimpleHTTPRequestHandler to serve a file under it."""
            url = urllib.parse.urlsplit(self.path)
            parts = [p for p in urllib.parse.unquote(url.path).split("/") if p]
            if not parts:
                e = html.escape
                body = "<h1>Game assets</h1>" + "".join(
                    f"<h2><a href='/{e(name)}/'>{e(name.capitalize())}</a></h2>"
                    + folder_list(name, root, limit=20)
                    for name, root in sections.items()
                )
                self._send_page(page("Game assets", body))
                return True
            head = parts[0]
            if head not in sections:
                # Old links without a section: /<ID>/... → /<legacy>/<ID>/...
                if legacy and (sections[legacy] / head).is_dir():
                    rest = url.path if url.path.startswith("/") else "/" + url.path
                    self._redirect(f"/{legacy}{rest}" + (f"?{url.query}" if url.query else ""))
                    return True
                self.send_error(HTTPStatus.NOT_FOUND)
                return True
            if len(parts) == 1:
                if not url.path.endswith("/"):
                    self._redirect(f"/{head}/")
                    return True
                self._send_page(page(head.capitalize(),
                                     f"<p><a href='/'>← all</a></p><h1>{html.escape(head.capitalize())}</h1>"
                                     + folder_list(head, sections[head])))
                return True
            # Map /<section>/<rest> into the section's folder; refuse anything
            # that resolves outside it (.., encoded .., symlinks out).
            root = sections[head].resolve()
            target = (root / "/".join(parts[1:])).resolve()
            if target != root and root not in target.parents:
                self.send_error(HTTPStatus.NOT_FOUND)
                return True
            self._target = target
            return False

        def translate_path(self, path):
            return str(self._target)

        def do_GET(self):
            if not self._route():
                super().do_GET()

        def do_HEAD(self):
            if not self._route():
                super().do_HEAD()

    return Handler


def make_server(sections: dict[str, Path], legacy: str | None, port: int) -> ThreadingHTTPServer:
    for root in sections.values():
        root.mkdir(parents=True, exist_ok=True)
    if legacy and legacy not in sections:
        raise SystemExit(f"asset_web: --legacy {legacy!r} is not one of the sections")
    return ThreadingHTTPServer((BIND, port), make_handler(sections, legacy))


def parse_sections(specs: list[str]) -> dict[str, Path]:
    sections: dict[str, Path] = {}
    for spec in specs:
        name, sep, path = spec.partition("=")
        if not sep or not name or "/" in name:
            raise SystemExit(f"asset_web: bad --section {spec!r}, expected name=dir")
        sections[name] = Path(path).expanduser().resolve()
    if not sections:
        raise SystemExit("asset_web: give at least one --section name=dir")
    return sections


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(prog="asset_web", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--section", action="append", default=[], help="name=dir (repeatable, in index order)")
    ap.add_argument("--legacy", help="section that old /<ID>/ links redirect into")
    ap.add_argument("--port", type=int, default=9090)
    args = ap.parse_args(argv)
    mimetypes.init()
    try:
        server = make_server(parse_sections(args.section), args.legacy, args.port)
    except OSError as e:
        raise SystemExit(f"asset_web: can't listen on {BIND}:{args.port} ({e.strerror}); "
                         f"is another asset server already running?") from None
    print(f"asset_web: serving on http://{BIND}:{server.server_address[1]}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
