"""Serve the feed at an address that holds a secret."""
from __future__ import annotations

import hashlib
import hmac
import sys
from collections.abc import Callable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote_to_bytes

from .errors import ReconcilerError
from .ics import render_ics
from .model import Item


def feed_path(secret: str) -> str:
    return f"/feed/{quote(secret, safe='')}/calendar.ics"


def feed_url(base: str, secret: str) -> str:
    return base.rstrip("/") + feed_path(secret)


def make_server(host: str, port: int, *, secret: str, load: Callable[[], Sequence[Item]], name: str,
                title: str) -> ThreadingHTTPServer:
    """`load` is called for every request, so the feed is always current."""
    expected = unquote_to_bytes(feed_path(secret))

    class Handler(BaseHTTPRequestHandler):
        timeout = 15
        server_version, sys_version = "calendar-reconciler", ""

        def do_GET(self) -> None:
            if not hmac.compare_digest(unquote_to_bytes(self.path.split("?", 1)[0]), expected):
                return self._send(404, b"Not found\n")
            try:
                items = load()
                body = render_ics(items, name=name, title=title)
            except ReconcilerError as e:
                # An error, never an empty calendar: subscribers keep the events they have.
                print(f"feed error: {e}", file=sys.stderr, flush=True)
                return self._send(503, b"The item list can't be read right now.\n")
            etag = f'"{hashlib.sha256(repr((title, items)).encode()).hexdigest()[:32]}"'
            if self.headers.get("If-None-Match") == etag:
                return self._send(304, b"", etag)
            self._send(200, body, etag)

        do_HEAD = do_GET

        def _send(self, status: int, body: bytes, etag: str = "") -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/calendar; charset=utf-8" if status == 200
                             else "text/plain; charset=utf-8")
            if status != 304:
                self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, no-cache")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            if etag:
                self.send_header("ETag", etag)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def log_request(self, code="-", size="-") -> None:
            print(f"{self.log_date_time_string()} {self.command} feed {int(code)}", file=sys.stderr, flush=True)

        def log_message(self, format, *args) -> None:       # the default line would show the secret address
            pass

    return ThreadingHTTPServer((host, port), Handler)
